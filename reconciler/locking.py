"""Profile lock and optional guard against a running T3 server owning the DB."""

from __future__ import annotations

import errno
import fcntl
import os
import sqlite3
import stat
import time
from pathlib import Path
from urllib.parse import quote

from reconciler.errors import LockError, PathSafetyError

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_UNSAFE_ERRNOS = frozenset({errno.ELOOP, errno.EMLINK, errno.ENXIO, errno.EOPNOTSUPP})


class ProfileLock:
    """Exclusive ``flock`` on ``<stateDir>/.iced-t3.lock``, held until release.

    ``timeout=None`` blocks; otherwise ``LockError`` after ``timeout`` seconds.
    """

    def __init__(
        self,
        state_dir_fd: int,
        lock_name: str = ".iced-t3.lock",
        *,
        timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> None:
        self.state_dir_fd = state_dir_fd
        self.lock_name = lock_name
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.fd: int | None = None

    def __enter__(self) -> ProfileLock:
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
        try:
            fd = os.open(self.lock_name, flags, 0o600, dir_fd=self.state_dir_fd)
        except OSError as error:
            if error.errno in _UNSAFE_ERRNOS:
                raise PathSafetyError(f"{self.lock_name}: symlink or unexpected file type") from None
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise PathSafetyError(f"{self.lock_name}: expected a regular file")
            if st.st_nlink != 1:
                # fchmod on a hard link would change another file's permissions.
                raise PathSafetyError(f"{self.lock_name}: unexpected hard link")
            os.fchmod(fd, 0o600)
            self._acquire(fd)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return self

    def _acquire(self, fd: int) -> None:
        if self.timeout is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LockError("another reconciler holds the profile lock") from None
                time.sleep(self.poll_interval)

    def release(self) -> None:
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __exit__(self, *exc: object) -> None:
        self.release()


def _busy(error: sqlite3.Error) -> bool:
    name = getattr(error, "sqlite_errorname", "") or ""
    message = str(error).lower()
    return name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")) or (
        "locked" in message or "busy" in message
    )


def _readonly(error: sqlite3.Error) -> bool:
    name = getattr(error, "sqlite_errorname", "") or ""
    message = str(error).lower()
    return name.startswith("SQLITE_READONLY") or "readonly" in message or "read-only" in message


class ServerOwnerDbGuard:
    """Hold an exclusive SQLite transaction on T3's server DB while reconciling.

    A running T3 server cannot start writing while the guard holds the lock, and
    an active T3 writer makes the guard fail with ``LockError``. The database
    is never created, modified, or unlinked: the transaction is always rolled
    back. A missing database is a no-op.
    """

    def __init__(
        self, db_path: Path | None, *, timeout: float = 5.0, poll_interval: float = 0.05
    ) -> None:
        self.db_path = db_path
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.conn: sqlite3.Connection | None = None

    def __enter__(self) -> ServerOwnerDbGuard:
        if self.db_path is None:
            return self
        path = os.fspath(self.db_path)
        identity = self._identity(path)
        if identity is None:
            return self
        deadline = time.monotonic() + self.timeout
        conn = self._connect(path, "rw")
        try:
            try:
                self._retry(conn, "BEGIN EXCLUSIVE", deadline)
            except sqlite3.OperationalError as error:
                if not _readonly(error):
                    raise
                conn.close()
                conn = self._connect(path, "ro")
                # A shared read lock detects an active exclusive writer and, in
                # rollback-journal mode, keeps T3 from committing until release.
                self._retry(conn, "BEGIN", deadline)
                self._retry(conn, "SELECT name FROM sqlite_schema LIMIT 1", deadline)
            self._verify(path, identity)
        except sqlite3.Error as error:
            self._close(conn)
            if _busy(error):
                raise LockError("T3 server database is busy; stop T3 and retry") from None
            raise LockError("cannot lock the T3 server database") from None
        except BaseException:
            self._close(conn)
            raise
        self.conn = conn
        return self

    @staticmethod
    def _identity(path: str) -> tuple[int, int] | None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC)
        except FileNotFoundError:
            return None
        except OSError as error:
            if error.errno in _UNSAFE_ERRNOS:
                raise PathSafetyError("server database: symlink or unexpected file type") from None
            raise
        try:
            st = os.fstat(fd)
        finally:
            # Close before SQLite opens the file: closing any descriptor of a
            # file drops every POSIX fcntl lock this process holds on it.
            os.close(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PathSafetyError("server database: expected a regular file")
        return st.st_dev, st.st_ino

    @staticmethod
    def _connect(path: str, mode: str) -> sqlite3.Connection:
        try:
            return sqlite3.connect(
                f"file:{quote(path)}?mode={mode}",
                uri=True,
                timeout=0.0,
                isolation_level=None,
            )
        except sqlite3.Error:
            raise LockError("cannot open the T3 server database") from None

    def _retry(self, conn: sqlite3.Connection, sql: str, deadline: float) -> None:
        while True:
            try:
                conn.execute(sql).fetchall()
                return
            except sqlite3.OperationalError as error:
                if not _busy(error) or time.monotonic() >= deadline:
                    raise
                time.sleep(self.poll_interval)

    @staticmethod
    def _verify(path: str, identity: tuple[int, int]) -> None:
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            raise PathSafetyError("server database was replaced while locking") from None
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != identity:
            raise PathSafetyError("server database was replaced while locking")

    @staticmethod
    def _close(conn: sqlite3.Connection | None) -> None:
        if conn is None:
            return
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    def release(self) -> None:
        conn, self.conn = self.conn, None
        self._close(conn)

    def __exit__(self, *exc: object) -> None:
        self.release()
