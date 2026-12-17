"""Symlink-proof file operations rooted at an open stateDir descriptor.

Every path under stateDir is walked one segment at a time through ``dir_fd``
with ``O_NOFOLLOW | O_NONBLOCK`` and verified with ``fstat``, so symlinks,
FIFOs, sockets, devices, and swapped entries are rejected with
``PathSafetyError`` instead of being followed or blocked on.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

from reconciler.canonical import sha256_bytes
from reconciler.errors import PathSafetyError, ValidationError
from reconciler.validation import validate_relative_path

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOCTTY = getattr(os, "O_NOCTTY", 0)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _NOCTTY | _CLOEXEC
CREATE_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK | _NOCTTY | _CLOEXEC
)
# ELOOP is the POSIX result for O_NOFOLLOW on a symlink; FreeBSD uses EMLINK,
# and O_DIRECTORY on a non-directory (including a symlink) gives ENOTDIR.
# Opening a Unix socket fails with ENXIO (Linux) or EOPNOTSUPP (macOS).
_UNSAFE_ERRNOS = frozenset(
    {errno.ELOOP, errno.EMLINK, errno.ENOTDIR, errno.ENXIO, errno.EOPNOTSUPP}
    | {getattr(errno, "ENOTSUP", errno.EOPNOTSUPP)}
)
_CHUNK = 1 << 16


def _close(fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def _label(segments: tuple[str, ...] | list[str]) -> str:
    return "/".join(segments) or "."


def _check_segment(segment: str) -> None:
    if (
        not isinstance(segment, str)
        or segment in ("", ".", "..")
        or "/" in segment
        or "\x00" in segment
    ):
        raise PathSafetyError("unsafe path segment")


def _open_checked(
    name: str, flags: int, dir_fd: int | None, label: str, *, want_dir: bool
) -> int:
    """Open one entry without following symlinks and verify its type."""
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError as error:
        if error.errno in _UNSAFE_ERRNOS:
            raise PathSafetyError(f"{label}: symlink or unexpected file type") from None
        raise
    try:
        mode = os.fstat(fd).st_mode
        if not (stat.S_ISDIR(mode) if want_dir else stat.S_ISREG(mode)):
            kind = "directory" if want_dir else "regular file"
            raise PathSafetyError(f"{label}: expected a {kind}")
    except BaseException:
        _close(fd)
        raise
    return fd


def _read_all(fd: int) -> bytes:
    chunks = []
    while True:
        chunk = os.read(fd, _CHUNK)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _split(rel_path: str) -> tuple[tuple[str, ...], str]:
    segments = validate_relative_path(rel_path, "path", allow_reserved=True)
    return segments[:-1], segments[-1]


def _fsync_fd(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as error:
        # Some filesystems refuse fsync on directories; data fsyncs still ran.
        if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
            raise


def open_state_dir(state_dir: Path, *, create: bool) -> int | None:
    """Open stateDir itself without following a final symlink.

    Ancestors above stateDir may be symlinks (``/tmp`` and ``/var`` on macOS).
    """
    path = os.fspath(state_dir)
    label = "stateDir"
    try:
        return _open_checked(path, DIR_FLAGS, None, label, want_dir=True)
    except FileNotFoundError:
        if not create:
            return None
    parent = os.path.dirname(os.path.abspath(path))
    Path(parent).mkdir(parents=True, exist_ok=True)
    created = True
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        created = False
    fd = _open_checked(path, DIR_FLAGS, None, label, want_dir=True)
    if created:
        try:
            os.fchmod(fd, 0o700)
            pfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | _CLOEXEC)
            try:
                _fsync_fd(pfd)
            finally:
                _close(pfd)
        except BaseException:
            _close(fd)
            raise
    return fd


def open_dir_relative(
    state_dir_fd: int,
    segments: tuple[str, ...] | list[str],
    *,
    create: bool,
    mode: int = 0o755,
) -> tuple[int, list[tuple[str, ...]]]:
    """Walk ``segments`` below stateDir and return a new directory fd.

    Returns the fd and the prefixes of directories created by this call.
    Raises ``FileNotFoundError`` for a missing segment when ``create`` is false.
    """
    segments = tuple(segments)
    for segment in segments:
        _check_segment(segment)
    created: list[tuple[str, ...]] = []
    current = os.dup(state_dir_fd)
    try:
        for index, segment in enumerate(segments):
            prefix = segments[: index + 1]
            label = _label(prefix)
            try:
                next_fd = _open_checked(segment, DIR_FLAGS, current, label, want_dir=True)
            except FileNotFoundError:
                if not create:
                    raise
                made = True
                try:
                    os.mkdir(segment, mode, dir_fd=current)
                except FileExistsError:
                    made = False
                next_fd = _open_checked(segment, DIR_FLAGS, current, label, want_dir=True)
                if made:
                    try:
                        os.fchmod(next_fd, mode)
                    except BaseException:
                        _close(next_fd)
                        raise
                    created.append(prefix)
            _close(current)
            current = next_fd
    except BaseException:
        _close(current)
        raise
    return current, created


def fsync_dir_relative(state_dir_fd: int, segments: tuple[str, ...] | list[str]) -> None:
    fd, _ = open_dir_relative(state_dir_fd, segments, create=False)
    try:
        _fsync_fd(fd)
    finally:
        _close(fd)


def _fsync_created(state_dir_fd: int, created: list[tuple[str, ...]]) -> None:
    """Persist the directory entries of newly created directories."""
    for parent in sorted({prefix[:-1] for prefix in created}, key=len, reverse=True):
        fsync_dir_relative(state_dir_fd, parent)


def read_file_relative(state_dir_fd: int, rel_path: str) -> bytes | None:
    """Return the bytes of a regular file under stateDir, or None if absent."""
    parent, name = _split(rel_path)
    try:
        pfd, _ = open_dir_relative(state_dir_fd, parent, create=False)
    except FileNotFoundError:
        return None
    try:
        try:
            fd = _open_checked(name, READ_FLAGS, pfd, rel_path, want_dir=False)
        except FileNotFoundError:
            return None
        try:
            return _read_all(fd)
        finally:
            _close(fd)
    finally:
        _close(pfd)


def stat_regular_relative(
    state_dir_fd: int, rel_path: str
) -> tuple[bool, str | None, int | None]:
    """Return ``(exists, sha256 hex, permission bits)`` for a regular file."""
    parent, name = _split(rel_path)
    try:
        pfd, _ = open_dir_relative(state_dir_fd, parent, create=False)
    except FileNotFoundError:
        return False, None, None
    try:
        try:
            fd = _open_checked(name, READ_FLAGS, pfd, rel_path, want_dir=False)
        except FileNotFoundError:
            return False, None, None
        try:
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            return True, sha256_bytes(_read_all(fd)), mode
        finally:
            _close(fd)
    finally:
        _close(pfd)


def write_staged_file(
    state_dir_fd: int,
    rel_path: str,
    data: bytes,
    mode: int,
    *,
    dir_mode: int = 0o755,
) -> list[tuple[str, ...]]:
    """Exclusively create, write, and fsync a new file and any parent dirs.

    Returns the prefixes of directories created on the way.
    """
    parent, name = _split(rel_path)
    pfd, created = open_dir_relative(state_dir_fd, parent, create=True, mode=dir_mode)
    try:
        try:
            fd = os.open(name, CREATE_FLAGS, mode, dir_fd=pfd)
        except FileExistsError:
            raise PathSafetyError(f"{rel_path}: staged file already exists") from None
        except OSError as error:
            if error.errno in _UNSAFE_ERRNOS:
                raise PathSafetyError(f"{rel_path}: symlink or unexpected file type") from None
            raise
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise PathSafetyError(f"{rel_path}: expected a regular file")
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        except BaseException:
            _close(fd)
            try:
                os.unlink(name, dir_fd=pfd)
            except OSError:
                pass
            raise
        _close(fd)
        _fsync_fd(pfd)
    finally:
        _close(pfd)
    _fsync_created(state_dir_fd, created)
    return created


def replace_relative(
    state_dir_fd: int,
    src_rel_path: str,
    dst_rel_path: str,
    *,
    mode: int | None = None,
) -> None:
    """Atomically rename a staged regular file over a regular file (or nothing)."""
    src_parent, src_name = _split(src_rel_path)
    dst_parent, dst_name = _split(dst_rel_path)
    if src_parent != dst_parent:
        raise PathSafetyError("staged file and destination must share a directory")
    pfd, _ = open_dir_relative(state_dir_fd, src_parent, create=False)
    try:
        src_fd = _open_checked(src_name, READ_FLAGS, pfd, src_rel_path, want_dir=False)
        try:
            if mode is not None:
                os.fchmod(src_fd, mode)
                os.fsync(src_fd)
            src_stat = os.fstat(src_fd)
            try:
                dst_fd = _open_checked(dst_name, READ_FLAGS, pfd, dst_rel_path, want_dir=False)
            except FileNotFoundError:
                pass
            else:
                _close(dst_fd)
            os.replace(src_name, dst_name, src_dir_fd=pfd, dst_dir_fd=pfd)
            placed = os.stat(dst_name, dir_fd=pfd, follow_symlinks=False)
            if (placed.st_dev, placed.st_ino) != (src_stat.st_dev, src_stat.st_ino):
                raise PathSafetyError(f"{dst_rel_path}: file changed during replace")
        finally:
            _close(src_fd)
        _fsync_fd(pfd)
    finally:
        _close(pfd)


def unlink_relative(state_dir_fd: int, rel_path: str, *, missing_ok: bool = False) -> bool:
    """Unlink a regular file. Never unlinks symlinks, directories, or FIFOs."""
    parent, name = _split(rel_path)
    try:
        pfd, _ = open_dir_relative(state_dir_fd, parent, create=False)
    except FileNotFoundError:
        if missing_ok:
            return False
        raise
    try:
        try:
            fd = _open_checked(name, READ_FLAGS, pfd, rel_path, want_dir=False)
        except FileNotFoundError:
            if missing_ok:
                return False
            raise
        _close(fd)
        os.unlink(name, dir_fd=pfd)
        _fsync_fd(pfd)
        return True
    finally:
        _close(pfd)


def list_dir_names_relative(
    state_dir_fd: int, segments: tuple[str, ...] | list[str]
) -> list[str]:
    """Sorted entry names of a directory under stateDir, or [] if missing."""
    try:
        fd, _ = open_dir_relative(state_dir_fd, segments, create=False)
    except FileNotFoundError:
        return []
    try:
        return sorted(os.listdir(fd))
    finally:
        _close(fd)


def read_external_regular_file(path: Path, *, max_bytes: int) -> bytes:
    """Read a regular file outside stateDir, such as a Nix store theme.

    Symlinks are followed (store paths and temp dirs may be links), but the
    final file must be regular and at most ``max_bytes`` long.
    """
    label = os.fspath(path)
    try:
        fd = os.open(label, os.O_RDONLY | os.O_NONBLOCK | _NOCTTY | _CLOEXEC)
    except FileNotFoundError:
        raise ValidationError(f"{label}: file not found") from None
    except OSError as error:
        code = errno.errorcode.get(error.errno or 0, "unknown")
        raise ValidationError(f"{label}: cannot open file ({code})") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PathSafetyError(f"{label}: expected a regular file")
        limit = max(max_bytes, 0)
        chunks = []
        total = 0
        while total <= limit:
            chunk = os.read(fd, min(_CHUNK, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > limit:
            raise ValidationError(f"{label}: file exceeds the size limit")
        return b"".join(chunks)
    finally:
        _close(fd)
