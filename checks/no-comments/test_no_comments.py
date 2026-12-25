#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_no_comments", HERE / "check_no_comments.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_no_comments"] = module
    spec.loader.exec_module(module)
    return module


cnc = _load_checker()


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def run_main(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = cnc.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class TestPythonLexer(unittest.TestCase):
    def test_detects_comments_and_ignores_shebang_and_strings(self) -> None:
        src = (
            "#!/usr/bin/env python3\n"
            'url = "https://example.com/#frag"\n'
            'doc = """\n'
            "# not a comment inside docstring\n"
            '"""\n'
            "x = 1  # trailing comment\n"
            "# standalone comment\n"
        )
        spans = cnc.scan_python(src)
        self.assertEqual([s.line for s in spans], [6, 7])
        self.assertEqual([s.text for s in spans], ["# trailing comment", "# standalone comment"])

    def test_shebang_only_ignored_on_line_one_col_zero(self) -> None:
        src = "\n#!/usr/bin/env python3\n"
        spans = cnc.scan_python(src)
        self.assertEqual([s.line for s in spans], [2])


class TestNixLexer(unittest.TestCase):
    def test_strings_interpolations_and_comments(self) -> None:
        src = (
            "{\n"
            '  url = "https://example.com/#anchor /* not comment */";\n'
            '  esc = "quote \\" # still string";\n'
            "  interp = \"val ${ /* inside interp */ toString 1 }\";\n"
            "  multi = ''\n"
            "    # inside indented string\n"
            "    /* also inside indented string */\n"
            "    ''${not_interp # still string}\n"
            "    '''still string # nope\n"
            "    ''\\n# still string\n"
            "    $${not_interp # still string}\n"
            "    ${ # comment in indented interp\n"
            '      "ok"\n'
            "    }\n"
            "  '';\n"
            "  # real line comment\n"
            "  /* real\n"
            "     block comment */\n"
            "}\n"
        )
        spans = cnc.scan_nix(src)
        self.assertEqual([s.line for s in spans], [4, 12, 16, 17])
        self.assertEqual(spans[0].text, "/* inside interp */")
        self.assertEqual(spans[1].text, "# comment in indented interp")
        self.assertEqual(spans[2].text, "# real line comment")
        self.assertTrue(spans[3].text.startswith("/* real"))

    def test_identifiers_with_apostrophes_do_not_open_indented_strings(self) -> None:
        src = "let x'' = 3; # real\nin x''\n"
        spans = cnc.scan_nix(src)
        self.assertEqual([(s.line, s.text) for s in spans], [(1, "# real")])

    def test_identifier_apostrophes_and_dashes_then_real_strings(self) -> None:
        src = (
            "let f' = a: a; my-attr'' = f' ''\n"
            "  # inside string\n"
            "''; in my-attr'' /* real */\n"
        )
        spans = cnc.scan_nix(src)
        self.assertEqual([(s.line, s.text) for s in spans], [(3, "/* real */")])

    def test_line_one_shebang_is_exempt(self) -> None:
        self.assertEqual(cnc.scan_nix("#!/usr/bin/env nix\n{ }\n"), [])
        spans = cnc.scan_nix("#!/usr/bin/env nix\n# real\n")
        self.assertEqual([s.line for s in spans], [2])
        spans = cnc.scan_nix("\n#!/usr/bin/env nix\n")
        self.assertEqual([s.line for s in spans], [2])


class TestShellLexer(unittest.TestCase):
    def test_shell_false_positives_and_real_comments(self) -> None:
        src = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'echo "https://example.com/#frag"\n'
            "echo '# single quoted'\n"
            "echo $'ansi \\'# still string'\n"
            "echo \\#escaped\n"
            "echo foo#midword\n"
            "echo ${#arr[@]} ${var#prefix} ${var##*/} $#\n"
            "echo $(( 16#ff + 1 ))\n"
            "cat <<'EOF'\n"
            "# inside single-quoted heredoc\n"
            "EOF\n"
            "cat <<-END # comment on heredoc line\n"
            "\t# inside indented heredoc\n"
            "\tEND\n"
            "x=$(echo ok # comment inside cmdsub\n"
            ")\n"
            "echo hi; # comment after semicolon\n"
            "# real shell comment\n"
        )
        spans = cnc.scan_shell(src)
        self.assertEqual([s.line for s in spans], [13, 16, 18, 19])
        self.assertEqual(
            [s.text for s in spans],
            [
                "# comment on heredoc line",
                "# comment inside cmdsub",
                "# comment after semicolon",
                "# real shell comment",
            ],
        )

    def test_here_string_not_treated_as_heredoc(self) -> None:
        src = (
            'grep -q foo <<<"bar"\n'
            "# caught after here-string\n"
        )
        spans = cnc.scan_shell(src)
        self.assertEqual([s.line for s in spans], [2])

    def test_comments_inside_double_bracket_conditionals(self) -> None:
        src = (
            "[[ x == x && # comment one\n"
            "   y == y ]]\n"
            "[[ ( # comment two\n"
            "   1 == 1 ) ]]\n"
            "[[ -n x ]] # comment three\n"
        )
        spans = cnc.scan_shell(src)
        self.assertEqual(
            [(s.line, s.text) for s in spans],
            [(1, "# comment one"), (3, "# comment two"), (5, "# comment three")],
        )

    def test_double_bracket_strings_and_regex_operands_are_not_comments(self) -> None:
        src = (
            '[[ $x == "#a" || $x == \'#b\' || $x == a#b ]]\n'
            "[[ $x =~ ^(a|#b)$ ]]\n"
            "[[ $x =~ (#b) && -n ${#x} ]]\n"
            '[[ "a b" =~ (a #b) ]]\n'
            "[[ $x =~ ^#a ]] && echo ok\n"
        )
        self.assertEqual(cnc.scan_shell(src), [])
        spans = cnc.scan_shell("[[ $x =~ ^#a ]] # real\n")
        self.assertEqual([s.text for s in spans], ["# real"])


class TestRustLexer(unittest.TestCase):
    def test_rust_strings_raw_lifetimes_attributes_and_nested_comments(self) -> None:
        src = (
            "#![allow(dead_code)]\n"
            "#[derive(Debug)]\n"
            "struct S<'a> { s: &'a str }\n"
            'const U: &str = "https://example.com//x /* y */";\n'
            'const R: &str = r#"raw // not comment /* nope */ "quote""#;\n'
            'const BR: &[u8] = br##"byte raw // # nope"##;\n'
            "const C: char = '/';\n"
            "const Q: char = '\\'';\n"
            "/// doc comment\n"
            "/* outer /* inner */ still outer */\n"
            "fn f() {} // trailing\n"
        )
        spans = cnc.scan_rust(src)
        self.assertEqual([s.line for s in spans], [9, 10, 11])
        self.assertEqual(spans[0].text, "/// doc comment")
        self.assertEqual(spans[1].text, "/* outer /* inner */ still outer */")
        self.assertEqual(spans[2].text, "// trailing")


class TestBloodLexer(unittest.TestCase):
    def assert_comments(self, src: str, expected: list[tuple[int, str]]) -> None:
        self.assertEqual([(s.line, s.text) for s in cnc.scan_blood(src)], expected)

    def test_line_and_doc_comments_are_found(self) -> None:
        self.assert_comments(
            "namespace app\n"
            "/// doc comment\n"
            "pub fn half(n: u64) -> u64 { n / 2 } // trailing\n"
            "//// four slashes\n"
            "// at end of file",
            [
                (2, "/// doc comment"),
                (3, "// trailing"),
                (4, "//// four slashes"),
                (5, "// at end of file"),
            ],
        )

    def test_string_literals_are_not_comments(self) -> None:
        self.assert_comments(
            'let url = "https://example.com/* x */"\n'
            'let quote = "say \\"// no\\" \\\\" // after escapes\n'
            'let raw = r"C:\\" // after raw backslash\n'
            'let hashed = r#"a "// no" b"# // after raw hashes\n'
            'let more = r##"a "# // no"## // after two hashes\n'
            'let bytes = b"${ // no \\"" // after bytes\n'
            'let name = c"// no \\"" // after C string\n'
            'let empty = "" // after empty\n'
            'let lines = "one\n'
            '// still text"\n',
            [
                (2, "// after escapes"),
                (3, "// after raw backslash"),
                (4, "// after raw hashes"),
                (5, "// after two hashes"),
                (6, "// after bytes"),
                (7, "// after C string"),
                (8, "// after empty"),
            ],
        )

    def test_char_literals_do_not_open_strings(self) -> None:
        self.assert_comments(
            "let a: u8 = '\"' // double quote\n"
            "let b: u8 = '\\'' // single quote\n"
            "let c: u8 = '\\\\' // backslash\n"
            "let d: u32 = '\\u{2f}' // unicode escape\n"
            "if x == '/' && y == '/' { z() }\n",
            [
                (1, "// double quote"),
                (2, "// single quote"),
                (3, "// backslash"),
                (4, "// unicode escape"),
            ],
        )

    def test_interpolation_holes_nest_strings_and_braces(self) -> None:
        self.assert_comments(
            'let a = "${f("// no")}// no" // one\n'
            'let b = "${xs.map { x => "}//${x}" }.join("//")}// no" // two\n'
            'let c = "$${ // no" // three\n'
            "let d = \"${'}'}// no\" // four\n"
            'let e = "${r#"}"//"#}// no" // five\n'
            'let f = "$name // no" // six\n',
            [
                (1, "// one"),
                (2, "// two"),
                (3, "// three"),
                (4, "// four"),
                (5, "// five"),
                (6, "// six"),
            ],
        )

    def test_block_strings_keep_quotes_and_holes(self) -> None:
        self.assert_comments(
            'let sql = """\n'
            "    // not a comment\n"
            '    "quoted" and "" and \\""" // no\n'
            '    6" tall // no\n'
            '    ${f("""\n'
            "        // nested text\n"
            '        """)} // no\n'
            '    """ // after block\n',
            [(8, "// after block")],
        )

    def test_escaped_identifiers_are_not_string_prefixes(self) -> None:
        self.assert_comments(
            'let a = r#r"\\" // no" // raw name\n'
            'let b = r#b"${"//"}" // byte name\n'
            'let c = var"\\" // no" // suffix r\n',
            [(1, "// raw name"), (2, "// byte name"), (3, "// suffix r")],
        )

    def test_comments_blood_refuses_are_still_found(self) -> None:
        self.assert_comments(
            "/* block\n"
            "comment */ let a = 1\n"
            'let b = "${a /* hole */}" // after hole\n'
            'let c = "${a // hole line\n'
            '}"\n'
            "/* unterminated\n",
            [
                (1, "/* block\ncomment */"),
                (3, "/* hole */"),
                (3, "// after hole"),
                (4, "// hole line"),
                (6, "/* unterminated\n"),
            ],
        )

    def test_shebang_is_exempt_only_on_line_one(self) -> None:
        self.assert_comments(
            "#!/usr/bin/env -S blood run // it's \"fine\"\nnamespace app // found\n",
            [(2, "// found")],
        )

    def test_blood_files_are_scanned_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "app/main.blood", 'const URL: str = "https://example.com"\n')
            code, out, _ = run_main(["--root", str(root), "--verbose"])
            self.assertEqual(code, 0)
            self.assertIn("checked [blood] app/main.blood", out)
            write(root, "app/package.blood", 'Package { name: "app" }\n/// doc\n')
            code, out, _ = run_main(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertIn("app/package.blood:2: /// doc", out)


class TestCLexer(unittest.TestCase):
    def test_c_objc_preprocessor_and_comments(self) -> None:
        src = (
            "#include <stdio.h>\n"
            "#import <Foundation/Foundation.h>\n"
            '#define URL "https://example.com//path"\n'
            'NSString *s = @"/* not a comment */";\n'
            "char c = '/';\n"
            "#ifdef DEBUG\n"
            "int x = 1; // line comment\n"
            "/* block\n"
            "   comment */\n"
            "#endif\n"
        )
        spans = cnc.scan_c(src)
        self.assertEqual([s.line for s in spans], [7, 8])
        self.assertEqual(spans[0].text, "// line comment")
        self.assertTrue(spans[1].text.startswith("/* block"))


class TestLuaLexer(unittest.TestCase):
    def test_lua_strings_long_brackets_and_comments(self) -> None:
        src = (
            'local u = "https://example.com/--not"\n'
            "local b = [=[-- not a comment\n"
            "--[[ also not ]]=]\n"
            "local t = a[b[1]]\n"
            "-- line comment\n"
            "--[==[\n"
            "multiline comment ]=]\n"
            "]==]\n"
        )
        spans = cnc.scan_lua(src)
        self.assertEqual([s.line for s in spans], [5, 6])
        self.assertEqual(spans[0].text, "-- line comment")
        self.assertTrue(spans[1].text.startswith("--[==["))


class TestJsLexer(unittest.TestCase):
    def test_js_strings_templates_regexes_and_comments(self) -> None:
        src = (
            "#!/usr/bin/env node\n"
            'const u = "https://example.com//a/*b*/";\n'
            "const re = /https?:\\/\\//gi;\n"
            "const re2 = /[/*]+/;\n"
            "const ratio = a / b / c;\n"
            "const t = `url // not ${ /* in template */ 1 } /* not */`;\n"
            "// real line comment\n"
            "/* real block */\n"
        )
        spans = cnc.scan_js(src)
        self.assertEqual([s.line for s in spans], [6, 7, 8])
        self.assertEqual(spans[0].text, "/* in template */")
        self.assertEqual(spans[1].text, "// real line comment")
        self.assertEqual(spans[2].text, "/* real block */")


class TestHclLexer(unittest.TestCase):
    def test_hcl_strings_heredocs_and_comments(self) -> None:
        src = (
            'url = "https://example.com/#x //y"\n'
            "script = <<-EOF\n"
            "  # inside heredoc\n"
            "  // inside heredoc\n"
            "  /* inside heredoc */\n"
            "  EOF\n"
            "# hash comment\n"
            "// slash comment\n"
            "/* block comment */\n"
        )
        spans = cnc.scan_hcl(src)
        self.assertEqual([s.line for s in spans], [7, 8, 9])


class TestElispAndGoLexers(unittest.TestCase):
    def test_elisp_chars_strings_and_comments(self) -> None:
        src = (
            '(setq s "; not a comment")\n'
            "(setq c ?\\;)\n"
            "(setq d ?;)\n"
            "(setq ok? t) ; real comment\n"
            ";; full line comment\n"
        )
        spans = cnc.scan_elisp(src)
        self.assertEqual([s.line for s in spans], [4, 5])

    def test_go_raw_strings_runes_and_comments(self) -> None:
        src = (
            "var u = `https://example.com//x /* y */`\n"
            "var r = '/'\n"
            "// real line\n"
            "var s = \"//\" /* real block */\n"
        )
        spans = cnc.scan_go(src)
        self.assertEqual([s.text for s in spans], ["// real line", "/* real block */"])


class TestYamlAndTomlLexers(unittest.TestCase):
    def test_yaml_anchors_quotes_blocks_and_comments(self) -> None:
        src = (
            "keys:\n"
            "  - &user_a age1pq1abc\n"
            "url: https://example.com/#frag\n"
            'quoted: "# not a comment"\n'
            "single: '# also not ''#'' comment'\n"
            "script: |- # header comment\n"
            "  #!/usr/bin/env bash\n"
            "  # inside block scalar\n"
            "# real yaml comment\n"
            "after: *user_a  # trailing comment\n"
        )
        spans = cnc.scan_yaml(src)
        self.assertEqual([s.line for s in spans], [6, 9, 10])
        self.assertEqual(spans[0].text, "# header comment")
        self.assertEqual(spans[1].text, "# real yaml comment")
        self.assertEqual(spans[2].text, "# trailing comment")

    def test_yaml_quotes_inside_plain_scalars_do_not_hide_comments(self) -> None:
        src = (
            "msg: don't panic\n"
            "key: v # real comment\n"
            "other: it's # c2\n"
            'plain_dq: x"y # c3\n'
            'anchored: &a "# not a comment"\n'
            'tagged: !!str "# also not a comment"\n'
            'flow: {"#k":"#v", x: don\'t} # c4\n'
        )
        spans = cnc.scan_yaml(src)
        self.assertEqual([s.line for s in spans], [2, 3, 4, 7])
        self.assertEqual(
            [s.text for s in spans],
            ["# real comment", "# c2", "# c3", "# c4"],
        )

    def test_toml_strings_and_comments(self) -> None:
        src = (
            'url = "https://example.com/#anchor"\n'
            "lit = '# literal'\n"
            'multi = """\n'
            "# inside multiline\n"
            '"""\n'
            "key = 1 # trailing toml comment\n"
            "# full line toml comment\n"
        )
        spans = cnc.scan_toml(src)
        self.assertEqual([s.line for s in spans], [6, 7])


class TestMakeAndJustLexers(unittest.TestCase):
    def test_make_escaped_hash_and_comments(self) -> None:
        src = (
            "VAL := foo\\#bar\n"
            "# make comment\n"
            "all:\n"
            '\t@echo "ok # string"\n'
            "\t# recipe comment\n"
        )
        spans = cnc.scan_make(src)
        self.assertEqual([s.line for s in spans], [2, 5])

    def test_just_doc_attr_shebang_and_comments(self) -> None:
        src = (
            '[doc("Build target #1")]\n'
            "build:\n"
            "    nix build --dry-run .#pkg 'git+file://{{justfile_directory()}}#out'\n"
            "\n"
            '[doc("Shebang recipe")]\n'
            'run user="ubuntu":\n'
            "    #!/usr/bin/env bash\n"
            '    grep "^# public key" /tmp/k\n'
            "    # comment inside shebang recipe\n"
            "\n"
            "# top-level just comment\n"
            "clean:\n"
            "    # comment inside linewise recipe\n"
            "    rm -rf /tmp/x\n"
        )
        spans = cnc.scan_just(src)
        self.assertEqual([s.line for s in spans], [9, 11, 13])


class TestExemptionsAndWalk(unittest.TestCase):
    def test_designated_fixtures_and_non_code_are_exempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "tests/modules/fixtures/sample.py", "# fixture comment\n")
            write(root, "tests/fixtures/deep/sample.nix", "# fixture comment\n")
            write(root, "README.md", "# heading\n")
            write(root, "LICENSE", "# license text\n")
            write(root, "LICENSE.md", "# license text\n")
            write(root, "LICENSE.txt", "# license text\n")
            write(root, ".editorconfig", "# editor config\n")
            write(root, ".terraform.lock.hcl", "# auto generated\n")
            write(root, "clean.nix", "{ a = 1; }\n")
            write(root, "script", "#!/usr/bin/env bash\necho ok\n")
            self.assertEqual(cnc.check_files(root=root, explicit_paths=[]), (2, []))

    def test_tightened_exemptions_scan_former_escape_hatches(self) -> None:
        bad = {
            "src/fixtures/helper.py": "x = 1  # bad\n",
            "fixtures/top.py": "# bad\n",
            "target/app.py": "# bad\n",
            "nested/target/real.sh": "echo ok # bad\n",
            ".github/secrets/sample.yml": "# bad\nfoo: bar\n",
            "secrets/app.yaml": "# bad\ntoken: ENC[AES256_GCM,data:abc]\nsops:\n  mac: x\n",
            "LICENSE.py": "# bad\n",
            "COPYING.sh": "# bad\n",
            "result-log.nix": "# bad\n",
            "result.nix": "# bad\n",
            "stubs/mod.pyi": "# bad\n",
            "bin/run.ksh": "# bad\n",
            "conf/config.fish": "# bad\n",
            "recipes/extra.just": "# bad\n",
            "web/app.ts": "// bad\n",
            "cmd/main.go": "// bad\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in bad.items():
                write(root, rel, text)
            checked, hits = cnc.check_files(root=root, explicit_paths=[])
            self.assertEqual(checked, len(bad))
            self.assertEqual(sorted({h.path for h in hits}), sorted(bad))

    def test_unrelated_formats_are_not_code_and_must_be_accounted_for(self) -> None:
        for rel in ("config.winget", "layout.kbd", "tool.rb"):
            with self.subTest(rel=rel):
                self.assertIsNone(cnc.account_for(Path(rel), Path(rel)))

    def test_result_symlinks_are_skipped_but_regular_files_are_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = write(root, "store/out.py", "x = 1\n")
            (root / "result").symlink_to(store.parent, target_is_directory=True)
            (root / "result-bin").symlink_to(store)
            write(root, "result-dir/real.py", "# bad\n")
            checked, hits = cnc.check_files(root=root, explicit_paths=[])
            self.assertEqual(checked, 2)
            self.assertEqual([h.path for h in hits], ["result-dir/real.py"])

    def test_blood_build_directories_are_skipped_but_blood_sources_are_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, ".blood/store/std.blood", "// bad\n")
            write(root, "blood/.blood/build/run.sh", "# bad\n")
            write(root, "blood/src/main.blood", "// bad\n")
            checked, hits = cnc.check_files(root=root, explicit_paths=[])
            self.assertEqual(checked, 1)
            self.assertEqual([h.path for h in hits], ["blood/src/main.blood"])

    def test_shell_files_without_shebangs(self) -> None:
        names = (".envrc", "profile.bash", "profile.zsh")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in names:
                (root / name).write_text('echo "# literal" ${value#prefix}\n', encoding="utf-8")
            self.assertEqual(cnc.check_files(root=root, explicit_paths=[]), (len(names), []))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in names:
                (root / name).write_text("echo ok\necho hi # comment\n", encoding="utf-8")
            checked, hits = cnc.check_files(root=root, explicit_paths=[])
            self.assertEqual(checked, len(names))
            self.assertEqual(
                [(h.path, h.line, h.col, h.preview) for h in hits],
                [(name, 2, 9, "# comment") for name in names],
            )



WORKFLOW_CLEAN = """\
name: CI
on: push
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Plain
        run: echo "https://example.com/#frag" ${{ github.sha }}
      - run: |
          echo "# not a comment" '# nor this' ${#arr[@]} ${var#x}
          cat <<'EOF'
          # heredoc text
          EOF
          echo ${{ github.event_name }}
      - name: Notes
        uses: actions/github-script@0123456789012345678901234567890123456789
        with:
          script: |
            # data passed to an action is not a shell run block
          body: >
            # heading inside a data scalar
"""


class TestWorkflowRunBlocks(unittest.TestCase):
    def test_workflow_paths_use_workflow_scanner(self) -> None:
        self.assertEqual(cnc.classify_file(Path("x"), Path(".github/workflows/ci.yml")), "workflow")
        self.assertEqual(cnc.classify_file(Path("x"), Path(".github/workflows/ci.yaml")), "workflow")
        self.assertEqual(cnc.classify_file(Path("x"), Path("config/ci.yml")), "yaml")

    def test_clean_run_blocks_and_data_scalars_have_no_hits(self) -> None:
        self.assertEqual(cnc.scan_workflow(WORKFLOW_CLEAN), [])

    def test_comments_inside_run_blocks_are_found(self) -> None:
        src = (
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - run: |\n"
            "          set -euo pipefail\n"
            "          # literal run comment\n"
            "          echo hi # trailing run comment\n"
            "      - name: folded\n"
            "        run: >-\n"
            "          echo a\n"
            "          # folded comment\n"
            "      - name: quoted\n"
            "        run: \"echo '#ok' # quoted comment\"\n"
            "      - name: single\n"
            "        run: 'echo ''#ok'' # single comment'\n"
            "      - name: conditional\n"
            "        run: |\n"
            "          if [[ -n x && # bracket comment\n"
            "                -n y ]]; then echo ok; fi\n"
        )
        spans = cnc.scan_workflow(src)
        self.assertEqual(
            [(s.line, s.col, s.text) for s in spans],
            [
                (6, 11, "# literal run comment"),
                (7, 19, "# trailing run comment"),
                (11, 11, "# folded comment"),
                (13, 26, "# quoted comment"),
                (15, 28, "# single comment"),
                (18, 25, "# bracket comment"),
            ],
        )

    def test_python_shell_steps_use_python_scanner(self) -> None:
        src = (
            "defaults:\n"
            "  run:\n"
            "    shell: python\n"
            "jobs:\n"
            "  a:\n"
            "    steps:\n"
            "      - run: |\n"
            "          print('#ok', \"\"\"\n"
            "          # docstring text\n"
            "          \"\"\")\n"
            "          x = 1  # python comment\n"
            "  b:\n"
            "    defaults:\n"
            "      run:\n"
            "        shell: bash -eo pipefail {0}\n"
            "    steps:\n"
            "      - run: echo ok\n"
            "      - shell: python3 {0}\n"
            "        run: |\n"
            "          print(${{ github.run_id }})  # step comment\n"
            "      - run: |\n"
            "          echo ${#x} # bash comment\n"
        )
        spans = cnc.scan_workflow(src)
        self.assertEqual(
            [(s.line, s.text) for s in spans],
            [(11, "# python comment"), (20, "# step comment"), (22, "# bash comment")],
        )

    def test_unsupported_shell_fails_closed(self) -> None:
        for src, expected_line in [
            ("jobs:\n  a:\n    steps:\n      - shell: pwsh\n        run: |\n          Write-Host ok\n", 5),
            ("jobs:\n  a:\n    steps:\n      - shell: pwsh\n        run: Write-Host ok\n", 5),
        ]:
            with self.subTest(src=src):
                with self.assertRaisesRegex(
                    cnc.ScanError,
                    f"line {expected_line}: cannot scan run block for shell 'pwsh'",
                ):
                    cnc.scan_workflow(src)

    def test_plain_anchored_flow_and_non_step_run_keys(self) -> None:
        plain_hit = "jobs:\n  a:\n    steps:\n      - run: echo ok;# hidden\n"
        self.assertEqual(
            [(s.line, s.col, s.text) for s in cnc.scan_workflow(plain_hit)],
            [(4, 22, "# hidden")],
        )

        plain_clean = "jobs:\n  a:\n    steps:\n      - run: echo foo#bar\n"
        self.assertEqual(cnc.scan_workflow(plain_clean), [])

        anchored_hit = "jobs:\n  a:\n    steps:\n      - run: &build |\n          echo ok # hidden\n"
        self.assertEqual(
            [(s.line, s.col, s.text) for s in cnc.scan_workflow(anchored_hit)],
            [(5, 19, "# hidden")],
        )

        non_step_env_run = (
            "jobs:\n"
            "  a:\n"
            "    steps:\n"
            "      - name: env key\n"
            "        env:\n"
            '          run: "build #52"\n'
            "        run: echo ok\n"
        )
        self.assertEqual(cnc.scan_workflow(non_step_env_run), [])

        standalone_dash_hit = "jobs:\n  a:\n    steps:\n      -\n        run: echo ok;# hidden\n"
        self.assertEqual(
            [(s.line, s.col, s.text) for s in cnc.scan_workflow(standalone_dash_hit)],
            [(5, 22, "# hidden")],
        )

        for unsupported in [
            'jobs:\n  a:\n    steps:\n      - {run: "echo hi # hidden"}\n',
            'jobs:\n  a:\n    steps:\n      -\n        {run: "echo ok # missed"}\n',
            "jobs:\n  a:\n    steps:\n      - run: *build\n",
            'jobs:\n  a:\n    steps: [{run: "echo hi # hidden"}]\n',
            'jobs:\n  a:\n    steps:\n      [{run: "echo ok # missed"}]\n',
            'jobs:\n  {a: {steps: [{run: "echo ok # missed"}]}}\n',
        ]:
            with self.subTest(unsupported=unsupported):
                with self.assertRaises(cnc.ScanError):
                    cnc.scan_workflow(unsupported)

    def test_explicit_block_indent_on_sequence_mapping_key(self) -> None:
        pwsh_after_pipe2 = (
            "jobs:\n"
            "  a:\n"
            "    steps:\n"
            "      - run: |2\n"
            "          Write-Host ok\n"
            "        shell: pwsh\n"
        )
        with self.assertRaisesRegex(cnc.ScanError, "line 4: cannot scan run block for shell 'pwsh'"):
            cnc.scan_workflow(pwsh_after_pipe2)

        run_after_name_pipe2 = (
            "jobs:\n"
            "  a:\n"
            "    steps:\n"
            "      - name: |2\n"
            "          build step\n"
            "        # sibling yaml comment\n"
            "        run: echo ok;# hidden\n"
        )
        self.assertEqual(
            [(s.line, s.col, s.text) for s in cnc.scan_workflow(run_after_name_pipe2)],
            [(6, 9, "# sibling yaml comment"), (7, 22, "# hidden")],
        )

    def test_workflow_files_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, ".github/workflows/clean.yml", WORKFLOW_CLEAN)
            write(root, ".github/workflows/dirty.yaml", "on: push\njobs:\n  a:\n    steps:\n      - run: |\n          # hidden\n")
            write(root, "config/data.yml", "script: |\n  # data, not a run block\n")
            write(root, ".github/workflows/pwsh.yml", "jobs:\n  a:\n    steps:\n      - shell: cmd\n        run: |\n          echo ok\n")
            code, _, err = run_main(["--root", tmp, ".github/workflows/clean.yml", ".github/workflows/dirty.yaml", "config"])
            self.assertEqual(code, 1)
            self.assertIn("checked 3 files, 1 comments found", err)
            code, _, err = run_main(["--root", tmp, ".github/workflows/pwsh.yml"])
            self.assertEqual(code, 2)
            self.assertIn(".github/workflows/pwsh.yml: line 5: cannot scan run block for shell 'cmd'", err)


class TestCli(unittest.TestCase):
    def test_missing_root_and_paths_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_main(["--root", str(Path(tmp) / "missing-path")])
            self.assertEqual((code, out), (2, ""))
            self.assertIn("root is not a directory", err)
            for missing in ("missing.py", "missing-dir/"):
                with self.subTest(missing=missing):
                    code, out, err = run_main(["--root", tmp, missing])
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(f"path does not exist: {missing}", err)

    def test_violations_name_the_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), "dirty.py", "x = 1  # bad\n")
            code, out, err = run_main(["--root", tmp])
            self.assertEqual(code, 1)
            self.assertEqual(out, "dirty.py:1: # bad\n")
            self.assertIn("checked 1 files, 1 comments found", err)
            self.assertIn(cnc.REMEDIATION_HINT, err)
            code, out, err = run_main(["--root", tmp, "dirty.py"])
            self.assertEqual((code, out), (1, "dirty.py:1: # bad\n"))
            self.assertIn(cnc.REMEDIATION_HINT, err)

    def test_clean_scan_has_no_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), "clean.py", "x = 1\n")
            code, out, err = run_main(["--root", tmp])
            self.assertEqual((code, out, err), (0, "no-comments: checked 1 files, 0 comments found\n", ""))

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_tracked_filter_applies_to_explicit_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", tmp], check=True)
            write(root, "pkg/tracked.py", "x = 1  # tracked bad\n")
            write(root, "pkg/untracked.py", "x = 1  # untracked bad\n")
            subprocess.run(["git", "-C", tmp, "add", "pkg/tracked.py"], check=True)
            code, out, _ = run_main(["--root", tmp, "--tracked", "pkg"])
            self.assertEqual((code, out), (1, "pkg/tracked.py:1: # tracked bad\n"))
            code, out, _ = run_main(["--root", tmp, "--tracked", "pkg/untracked.py"])
            self.assertEqual(code, 0)
            code, out, _ = run_main(["--root", tmp, "pkg"])
            self.assertEqual(code, 1)
            self.assertEqual(out.count("bad"), 2)

    def test_tracked_outside_git_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, GIT_CEILING_DIRECTORIES=tmp)
            with mock.patch.dict(os.environ, env):
                code, out, err = run_main(["--root", tmp, "--tracked"])
            self.assertEqual((code, out), (2, ""))
            self.assertIn("--tracked needs a git checkout", err)


def repository_inventory() -> tuple[Path, list[Path]] | None:
    override = os.environ.get("NO_COMMENTS_INVENTORY_ROOT")
    if override:
        root = Path(override)
        return root, [rel for _, rel in cnc.iter_candidate_files(root, [], tracked_only=False)]
    root = HERE.parents[1]
    if shutil.which("git") is None or not (root / ".git").exists():
        return None
    return root, cnc.git_tracked_files(root)


class TestRepositoryInventory(unittest.TestCase):
    def test_every_tracked_file_is_accounted_for(self) -> None:
        inventory = repository_inventory()
        if inventory is None:
            self.skipTest("not running inside a git checkout and NO_COMMENTS_INVENTORY_ROOT is unset")
        root, files = inventory
        self.assertTrue(files)
        unaccounted = [
            rel.as_posix()
            for rel in files
            if not (root / rel).is_symlink() and cnc.account_for(root / rel, rel) is None
        ]
        self.assertEqual(
            unaccounted,
            [],
            "classify these files in check_no_comments.py as code, non-code, or test fixtures",
        )

if __name__ == "__main__":
    unittest.main()
