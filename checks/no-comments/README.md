# Zero-Comments Check

Code files in `iced-t3` contain no comments. Encode intent and invariants in names, types, lints, tests, and commit messages first; use docstrings or `README.md` prose only for what code cannot express.

## How It Works

`check_no_comments.py` scans code files with language-aware lexers that use only the Python standard library. Each lexer reads only its host language, so string literals, multiline strings, heredocs, and line-1 `#!` shebangs never count as comments; comments placed inside `${...}` interpolation expressions still count in Nix, Blood, and JavaScript.

Languages used in this repository:

- Python (`.py`, `.pyi`, extensionless `#!/...python`): `tokenize.COMMENT`. Docstrings are strings and are allowed.
- Nix (`.nix`): `#` and `/* ... */`, outside `"..."` and `''...''` string text, including inside `${...}` interpolations. Line-1 `#!` shebangs are allowed.
- Shell (`.sh`, `.bash`, `.zsh`, `.ksh`, `.dash`, `.fish`, `.envrc`, or extensionless `#!/...sh`, `bash`, or `zsh`): `#` at word boundaries (including inside `[[ ... ]]` conditionals), outside quotes, `${...}`, `$((...))`, command substitutions, and heredocs.
- Blood (`.blood`): `//` and `///` comments, plus `/* ... */` blocks and comments inside `${...}` interpolations, outside plain, raw, byte, C, and block strings. Unlike Python docstrings, `///` doc comments are not allowed. Line-1 `#!` shebangs are allowed.
- JavaScript (`.js`, `.mjs`, `.cjs`, `.jsx`, or extensionless `#!/...node`, `bun`, or `deno`): `//` and `/* ... */`, outside quoted strings, regex literals, and template literal text, but including `${...}` interpolations. Line-1 `#!` shebangs are allowed.
- Justfile (`Justfile`, `justfile`, `.justfile`, `*.just`): `#` outside strings at top level, plus comments inside recipe bodies. Recipe `#!` shebangs and `[doc("...")]` attributes are allowed.
- YAML (`.yaml`, `.yml`): `#` at line start or after whitespace, outside quoted and block scalars. In `.github/workflows/*.yml` and `.github/workflows/*.yaml`, `run:` values are also scanned with the shell lexer (or Python lexer when `shell: python`, exiting 2 on unsupported workflow shells).

The checker also scans these formats, which this repository does not use: TypeScript (`.ts`, `.mts`, `.cts`, `.tsx`), C, C++, and Objective-C (`.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hpp`, `.m`), Rust (`.rs`), Go (`.go`), Lua (`.lua`), HCL (`.tf`, `.hcl`), Emacs Lisp (`.el`), TOML (`.toml`), and Makefiles.

### Exemptions

- Non-code files: `*.md`, `*.txt`, `*.json`, `*.lock`, `*.patch`, `*.html`, images, `.editorconfig`, `.gitignore`, `.gitattributes`, and extensionless or text `LICENSE*` and `COPYING*`.
- Ignored paths: `.git`, `.work`, `.blood`, `.direnv`, `.agents`, `__pycache__`, `.venv`, `node_modules`, top-level `result` or `result-*` build symlinks, and test fixtures under `tests/**/fixtures/`.

## Running

```sh
just no-comments
just no-comments --verbose
just no-comments --tracked
python3 -m unittest discover -s checks/no-comments
nix build --no-link .#checks.<system>.no-comments
```

Pass `--tracked` to scan only files tracked by git. Missing `--root` or path arguments exit 2 rather than succeeding with zero checked files. `test.nix` takes `{ pkgs, src }` and builds `no-comments-check`. The build runs the unit tests and then scans `src`.
