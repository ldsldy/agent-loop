"""Self-check of the line lint: python -I tests/test_lint_rules.py"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "templates", "github", "scripts"))
import lint_rules  # noqa: E402

RULE = {"id": "no-suppress", "why": "correction", "globs": ["src/*.cs"], "pattern": r"#pragma\s+warning\s+disable",
        "message": "fix the cause", "bad": "#pragma warning disable CS0618", "good": "client.Send(message);"}


def rules(*overrides):
    return lint_rules.parse_rules(json.dumps({"rules": [{**RULE, **override} for override in overrides or ({},)]}))


@contextlib.contextmanager
def repo(files):
    with tempfile.TemporaryDirectory() as tmp:
        def run(*args):
            return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=tmp, check=True,
                                  capture_output=True, text=True, encoding="utf-8").stdout
        run("init", "-q")
        run("config", "user.email", "t@example.com")
        run("config", "user.name", "t")
        for path, text in files.items():
            write(tmp, path, text)
        run("add", "-A")
        run("commit", "-qm", "base")
        yield tmp, run


def write(root, path, text):
    os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
    with open(os.path.join(root, path), "w", encoding="utf-8", newline="\n") as file:
        file.write(text)


def quiet(call, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = call(*args, **kwargs)
    return code, out.getvalue()


class RuleTests(unittest.TestCase):
    def test_a_rule_must_catch_its_bad_example_and_pass_its_good_one(self):
        self.assertEqual(lint_rules.broken(rules()), [])
        self.assertEqual(lint_rules.broken(rules({"bad": "client.Send(message);"})), ["no-suppress"])
        self.assertEqual(lint_rules.broken(rules({"good": "#pragma warning disable"})), ["no-suppress"])

    def test_a_malformed_rules_file_is_refused_with_a_value_error(self):
        for text in ('{"rule": []}', "not json", '{"rules": ["x"]}',
                     json.dumps({"rules": [{**RULE, "why": ""}]}),
                     json.dumps({"rules": [{**RULE, "globs": "src/*.cs"}]}),
                     json.dumps({"rules": [{**RULE, "pattern": "("}]}),
                     json.dumps({"rules": [{**RULE, "allow": {"src/A.cs": " "}}]})):
            with self.assertRaises(ValueError, msg=text):
                lint_rules.parse_rules(text)

    def test_a_byte_order_mark_is_accepted_and_no_file_means_no_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lint_rules.load_rules(tmp), [])
            write(tmp, ".agent-loop/lint.json", "﻿" + json.dumps({"rules": [RULE]}))
            self.assertEqual([rule["id"] for rule in lint_rules.load_rules(tmp)], ["no-suppress"])


class CommentRuleTests(unittest.TestCase):
    def test_the_comment_part_skips_string_and_char_literals(self):
        self.assertEqual(lint_rules.comment('var u = "http://x"; // note'), "// note")
        self.assertIsNone(lint_rules.comment('var u = "http://x";'))
        self.assertIsNone(lint_rules.comment('var s = "a\\"b // not"; x();'))
        self.assertEqual(lint_rules.comment('var p = @"C:\\dir\\"; // note'), "// note")
        self.assertEqual(lint_rules.comment("var c = '\"'; /* note */"), "/* note */")

    def test_the_seed_rule_allows_only_one_line_why_comments(self):
        seed = lint_rules.load_rules(HERE, os.path.join(os.path.dirname(HERE), "templates", "agent-loop", "lint.json"))
        self.assertEqual(lint_rules.broken(seed), [])
        why = next(rule for rule in seed if rule["id"] == "comments-why-only")
        caught = {line: lint_rules.hits(why, line) for line in (
            "x(); // WHY: the engine lays out one frame late", "/// <summary>Doc</summary>", "// quick fix",
            "/* block */", 'var u = "http://x";', "x();")}
        self.assertEqual(caught, {"x(); // WHY: the engine lays out one frame late": False, "/// <summary>Doc</summary>": True,
                                  "// quick fix": True, "/* block */": True, 'var u = "http://x";': False, "x();": False})

    def test_an_unknown_scope_is_refused(self):
        with self.assertRaises(ValueError):
            rules({"in": "strings"})


class NewLinesTests(unittest.TestCase):
    def test_only_added_lines_in_matching_files_are_caught(self):
        old = "class A {\n#pragma warning disable CS0001\n}\n"
        with repo({"src/A.cs": old, "src/Gone.cs": "#pragma warning disable\n"}) as (root, run):
            write(root, "src/A.cs", old.replace("}\n", "#pragma warning disable CS0618\n}\n"))
            write(root, "src/B.cs", "#pragma  warning disable\n")
            write(root, "docs/c.md", "#pragma warning disable\n")
            os.remove(os.path.join(root, "src/Gone.cs"))
            run("add", "-A")
            found = lint_rules.violations(rules(), lint_rules.added_lines(run("diff", *lint_rules.DIFF_OPTIONS, "--cached")))
            self.assertEqual([(path, number) for _, path, number, _ in found], [("src/A.cs", 3), ("src/B.cs", 1)])

    def test_a_moved_file_is_not_new_code_even_when_the_repo_turns_renames_off(self):
        with repo({"src/Old/A.cs": "#pragma warning disable\nclass A {}\n"}) as (root, run):
            run("config", "diff.renames", "false")
            run("config", "diff.noprefix", "true")
            os.makedirs(os.path.join(root, "src/New"))
            run("mv", "src/Old/A.cs", "src/New/A.cs")
            self.assertEqual(lint_rules.violations(rules(), lint_rules.added_lines(run("diff", *lint_rules.DIFF_OPTIONS, "--cached"))), [])

    def test_paths_with_spaces_or_korean_are_still_checked(self):
        names = ["src/한 글/A B.cs", "src/B.cs"]
        with repo({"src/keep.cs": "x\n"}) as (root, run):
            run("config", "diff.noprefix", "true")
            for name in names:
                write(root, name, "#pragma warning disable\n")
            run("add", "-A")
            found = lint_rules.violations(rules(), lint_rules.added_lines(run("diff", *lint_rules.DIFF_OPTIONS, "--cached")))
            self.assertEqual(sorted(path for _, path, _, _ in found), sorted(names))

    def test_a_quoted_header_path_is_unquoted(self):
        # A path containing quotes cannot be created as a file on Windows, so only the header is checked.
        self.assertEqual(lint_rules.header_path('+++ "b/src/q\\"uote.cs"'), 'src/q"uote.cs')
        self.assertIsNone(lint_rules.header_path("+++ /dev/null"))

    def test_a_unicode_line_separator_does_not_hide_the_rest_of_the_line(self):
        diff = "diff --git a/src/A.cs b/src/A.cs\n+++ b/src/A.cs\n@@ -0,0 +1 @@\n+x(); #pragma warning disable\n"
        self.assertEqual(len(lint_rules.violations(rules(), lint_rules.added_lines(diff))), 1)

    def test_a_path_in_the_rules_allow_is_not_reported(self):
        diff = "diff --git a/src/Gen/A.cs b/src/Gen/A.cs\n+++ b/src/Gen/A.cs\n@@ -0,0 +1 @@\n+#pragma warning disable\n"
        self.assertEqual(lint_rules.violations(rules({"allow": {"src/Gen/*": "generated code"}}), lint_rules.added_lines(diff)), [])

    def test_a_line_starting_with_plus_signs_is_content_not_a_header(self):
        diff = "diff --git a/src/A.cs b/src/A.cs\n--- a/src/A.cs\n+++ b/src/A.cs\n@@ -0,0 +1,2 @@\n+++ #pragma warning disable\n+x\n"
        self.assertEqual([(p, n) for _, p, n, _ in lint_rules.violations(rules(), lint_rules.added_lines(diff))], [("src/A.cs", 1)])


class MainTests(unittest.TestCase):
    def test_new_fails_on_a_violation_and_audit_counts_old_ones(self):
        with repo({".agent-loop/lint.json": json.dumps({"rules": [RULE]}), "src/A.cs": "#pragma warning disable\n",
                   "src/Gone.cs": "#pragma warning disable\n"}) as (root, run):
            diff = b"diff --git a/src/B.cs b/src/B.cs\n+++ b/src/B.cs\n@@ -0,0 +1,2 @@\n+\xc7\xd1\n+#pragma warning disable CS1\n"
            self.assertEqual(new(root, diff), 1, "a non-UTF-8 line does not crash the check")
            self.assertEqual(new(root, b""), 0)
            os.remove(os.path.join(root, "src/Gone.cs"))
            code, out = quiet(lint_rules.main, ["audit", "--json"], root)
            self.assertEqual((code, json.loads(out)), (0, {"no-suppress": ["src/A.cs:1"]}), "a deleted tracked file is skipped")

    def test_new_reads_the_rules_given_by_flag_instead_of_the_checked_out_ones(self):
        with repo({".agent-loop/lint.json": json.dumps({"rules": []})}) as (root, _):
            write(root, "base-lint.json", json.dumps({"rules": [RULE]}))
            diff = b"diff --git a/src/B.cs b/src/B.cs\n+++ b/src/B.cs\n@@ -0,0 +1 @@\n+#pragma warning disable\n"
            self.assertEqual(new(root, diff), 0)
            self.assertEqual(new(root, diff, "--rules", os.path.join(root, "base-lint.json")), 1)

    def test_a_broken_rule_stops_every_mode(self):
        with repo({".agent-loop/lint.json": json.dumps({"rules": [{**RULE, "good": "#pragma warning disable"}]})}) as (root, _):
            self.assertEqual(quiet(lint_rules.main, ["audit"], root)[0], 2)
            self.assertEqual(new(root, b""), 2)


def new(root, diff, *flags):
    stdin, sys.stdin = sys.stdin, types.SimpleNamespace(buffer=io.BytesIO(diff))
    try:
        return quiet(lint_rules.main, ["new", *flags], root)[0]
    finally:
        sys.stdin = stdin


if __name__ == "__main__":
    unittest.main()
