"""Line lint: keeps anti-patterns the repo has corrected (.agent-loop/lint.json) from reappearing.

New ones are blocked first, so the check applies only to lines the diff adds. Old violations are counted by audit and removed by the cleanup loop (loop-refactor skill).
The source of truth for this code is this file in the plugin's templates/github/scripts/. The plugin's slice_check.py imports it,
and the one in the repo's .github/scripts/ is a copy placed by loop-init. The repo CI checks the PR diff with the base branch's rules (--rules).

    git -c core.quotepath=false diff -U0 --no-color --no-ext-diff --src-prefix=a/ --dst-prefix=b/ -M <base>...<head> \\
      | python3 .github/scripts/lint_rules.py new [--rules <lint.json>]      # 1 if there are violations
    python3 .github/scripts/lint_rules.py audit [--json]                      # old violations across the whole repo

Produce the diff with the options above (DIFF_OPTIONS), so repo or user git settings (noprefix, external diff, color) cannot silently disable the check.
Rule: {"id", "why" (reason for the correction), "globs" (list of path globs; * also matches /), "pattern" (regex applied to a single line), "message" (what to do instead),
"bad", "good", "allow" (optional, {path glob: reason}), "in" (optional: "line", the default, or "comments": the pattern is applied
only to the comment part of a C-style line, '//...' or '/*...', so string literals such as URLs never count)}. Exceptions live only inside the rule. The slice check and CI both read the one lint.json that the user merges.
Every run checks the rules first. A rule that does not match bad, or matches good, cannot be trusted to block, so it stops with exit code 2.
"""
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys

RULES_PATH = ".agent-loop/lint.json"
DIFF_OPTIONS = ["-U0", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "-M"]
TEXT_FIELDS = ("id", "why", "pattern", "message", "bad", "good")
SCOPES = ("line", "comments")


def load_rules(root, path=None):
    """The rules in lint.json. No file means no rules."""
    path = path or os.path.join(root, RULES_PATH)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as file:
        return parse_rules(file.read())


def parse_rules(text):
    """lint.json body -> rules. A ValueError saying what is wrong if the format is wrong."""
    try:
        rules = json.loads(text.lstrip("﻿"))["rules"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"cannot read {RULES_PATH}: {error!r}") from None
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise ValueError(f"rules in {RULES_PATH} must be a list of rule objects")
    for rule in rules:
        name = rule.get("id", "?")
        missing = [field for field in TEXT_FIELDS if not isinstance(rule.get(field), str) or not rule[field]]
        globs, allow = rule.get("globs"), rule.get("allow", {})
        if not isinstance(globs, list) or not globs or not all(isinstance(glob, str) and glob for glob in globs):
            missing.append("globs (list of path globs)")
        if not isinstance(allow, dict) or not all(isinstance(why, str) and why.strip() for why in allow.values()):
            missing.append("allow ({path glob: reason})")
        if rule.get("in", "line") not in SCOPES:
            missing.append(f"in (one of {', '.join(SCOPES)})")
        if missing:
            raise ValueError(f"{RULES_PATH} rule {name}: missing or invalid {', '.join(missing)}")
        try:
            rule["regex"] = re.compile(rule["pattern"])
        except re.error as error:
            raise ValueError(f"{RULES_PATH} rule {name}: pattern is not a valid regex ({error})") from None
    return rules


def comment(text):
    """The comment part of a C-style source line ('//...' or '/*...'), skipping string and char literals. None if it has none."""
    # shortcut: one line at a time, so later lines of a block comment and multi-line strings are not seen; upgrade if block comments appear.
    i, quote, verbatim = 0, None, False
    while i < len(text):
        char = text[i]
        if quote:
            if char == "\\" and not verbatim:
                i += 1
            elif char == quote and verbatim and text[i + 1:i + 2] == '"':
                i += 1
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote, verbatim = char, char == '"' and "@" in text[max(0, i - 2):i]
        elif text.startswith(("//", "/*"), i):
            return text[i:]
        i += 1
    return None


def hits(rule, text):
    if rule.get("in") == "comments":
        text = comment(text)
        if text is None:
            return False
    return bool(rule["regex"].search(text))


def broken(rules):
    """Ids of rules that do not match bad or that match good."""
    return [rule["id"] for rule in rules if not hits(rule, rule["bad"]) or hits(rule, rule["good"])]


def matches(path, globs):
    return any(fnmatch.fnmatchcase(path, glob) for glob in globs)


def header_path(line):
    """The path in a '+++ b/path' header. None for a deleted file (/dev/null). git appends a tab if the path has a space and quotes it if it has special characters."""
    path = line[4:].rstrip("\t")
    if path.startswith('"'):
        path = ast.literal_eval(path)
    return path[2:] if path.startswith("b/") else None


def added_lines(diff):
    """git diff output made with DIFF_OPTIONS -> (path, line number in the new file, line). Deleted files and headers are skipped."""
    path, number, header = None, 0, False
    # splitlines also breaks at characters like U+2028 and would miss what follows. A diff's only line ending is \n.
    for line in diff.replace("\r\n", "\n").split("\n"):
        if line.startswith("diff --git "):
            header = True
        elif header and line.startswith("+++ "):
            path = header_path(line)
        elif line.startswith("@@"):
            header, number = False, int(re.search(r"\+(\d+)", line).group(1))
        elif not header and line.startswith("+") and path:
            yield path, number, line[1:]
            number += 1


def violations(rules, lines):
    """Of the (path, line number, line) items, those that hit a rule -> (rule, path, line number, line). Paths matching the rule's allow are left out."""
    return [(rule, path, number, text.strip()) for path, number, text in lines for rule in rules
            if matches(path, rule["globs"]) and not matches(path, rule.get("allow", {})) and hits(rule, text)]


def tracked_lines(root, rules):
    """Lines of tracked files across the whole repo that any rule could hit. Files missing from the working tree and submodules are skipped."""
    paths = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", check=True).stdout.splitlines()
    for path in paths:
        full = os.path.join(root, path)
        if os.path.isfile(full) and any(matches(path, rule["globs"]) for rule in rules):
            with open(full, encoding="utf-8", errors="replace", newline="") as file:
                for number, text in enumerate(file.read().split("\n"), 1):
                    yield path, number, text


def report(found):
    return [f"{path}:{number}: [{rule['id']}] {rule['message']} ← {text}" for rule, path, number, text in found]


def main(argv, root=None):
    root = root or os.getcwd()
    rules_path = None
    if argv[1:2] == ["--rules"] and len(argv) == 3:
        argv, rules_path = argv[:1], argv[2]
    try:
        rules = load_rules(root, rules_path)
    except ValueError as error:
        print(error)
        return 2
    bad = broken(rules)
    if bad:
        print(f"A rule fails its own examples (does not match bad, or matches good): {', '.join(bad)}. Fix the pattern or the examples.")
        return 2
    if argv == ["new"]:
        found = violations(rules, added_lines(sys.stdin.buffer.read().decode("utf-8", "replace")))
        print("\n".join(report(found)) if found else f"no new violations ({len(rules)} rules)")
        return 1 if found else 0
    if argv in (["audit"], ["audit", "--json"]) and not rules_path:
        found = violations(rules, tracked_lines(root, rules))
        if argv[1:]:
            counts = {rule["id"]: [f"{path}:{number}" for r, path, number, _ in found if r is rule] for rule in rules}
            print(json.dumps(counts, ensure_ascii=False, indent=2))
        else:
            for rule in rules:
                print(f"{rule['id']}: {sum(1 for r, *_ in found if r is rule)} violations ({rule['why']})")
            print("\n".join(report(found)))
        return 0
    print("usage: lint_rules.py new [--rules <lint.json>] < diff | audit [--json]")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
