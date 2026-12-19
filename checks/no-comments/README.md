# Zero-Comments Check

Code files in `iced-t3` contain no comments. Put intent, constraints, and trade-offs in docstrings or in `README.md` files next to the code.

## How It Works

`check_no_comments.py` scans code files with language-aware lexers that use only the Python standard library. A lexer reads only its host language, so string literals, multiline strings, interpolations, and line-1 `#!` shebangs never count as comments. The scanner ignores comment-like text inside strings or heredocs.

Languages used in this repository:

- Python (`.py`, extensionless `#!/...python`): `tokenize.COMMENT`. Docstrings are strings and are allowed.
- Nix (`.nix`): `#` and `/* ... */`, outside `"..."` and `''...''` strings and their `${...}` interpolations.
- Shell (`.sh`, `.bash`, `.zsh`, `.envrc`, or extensionless `#!/...sh`, `bash`, or `zsh`): `#` at word boundaries, outside quotes, `${...}`, `$((...))`, command substitutions, and heredocs.
- Justfile (`Justfile`): `#` outside strings at top level, plus comments inside recipe bodies. Recipe `#!` shebangs and `[doc("...")]` attributes are allowed.
- YAML (`.yaml`, `.yml`): `#` at line start or after whitespace, outside quoted and block scalars.

The checker also includes lexers for other common source formats (such as Makefiles, TOML, JavaScript, Rust, and C) if the repository adds them.

### Exemptions

- Non-code files: `*.md`, `*.txt`, `*.json`, `*.lock`, `*.patch`, `*.html`, images, `.gitignore`, `.gitattributes`, `LICENSE*`, and `COPYING*`.
- Ignored paths: `.git`, `.work`, `.direnv`, `.agents`, `__pycache__`, `.venv`, `node_modules`, `target`, any `fixtures` directory, and `result` or `result-*` build symlinks.

## Running

```sh
just no-comments
just no-comments --verbose
just no-comments --tracked
python3 -m unittest discover -s checks/no-comments
nix build --no-link .#checks.<system>.no-comments
```

Pass `--tracked` to scan only files tracked by git. `test.nix` takes `{ pkgs, src }` and builds `no-comments-check`. The build runs the unit tests and then scans `src`.
