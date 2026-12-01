"""Test audit: mechanically finds the structure tests hold on to, and tests that check nothing. Does not launch Unity and costs no tokens.

    python -I audit_tests.py [--json]

What it finds are candidates. What to delete or fix is decided by checking against the spec (loop-test-audit skill). It does not edit code.
- Test-only types: types that no non-test code uses but tests reference. They may be structure kept only because of tests.
- Interfaces for test fakes: interfaces with only one real implementation, the rest being inside tests.
- Tests that peek inside: test files that read private members through reflection. They break when the internal structure changes.
- Tests that check nothing: test methods with no assertion at all. Calling a helper that asserts counts as asserting.
- Disabled tests: [Ignore], [Explicit].
"""
import collections
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shape  # noqa: E402

# Types Unity finds and uses by name or attribute. They are used even without a reference in code, so they are not treated as "test-only".
ENGINE_ENTRY = re.compile(r"\[\s*(?:UxmlElement|InitializeOnLoad|RuntimeInitializeOnLoadMethod|MenuItem|CustomEditor|CreateAssetMenu)\b")
ENGINE_BASES = shape.UNITY_OBJECTS | {"AssetPostprocessor", "VisualElement", "PropertyDrawer"}
PEEK = re.compile(r"BindingFlags\.NonPublic|\bGetField\s*\(|\bGetMethod\s*\(|\bGetProperty\s*\(|\bFieldInfo\b|\bMethodInfo\b|\bPrivateObject\b")
TEST_METHOD = re.compile(r"\[\s*(?:Test|UnityTest|TestCase|TestCaseSource)\b[^\]]*\](?:\s*\[[^\]]*\])*\s*(?:public|private|internal|protected)?\s*(?:static\s+)?(?:async\s+)?[\w<>\[\],.?]+\s+(\w+)\s*\(")
# What counts as an assertion: names containing Assert, Expect, Should, Verify or Throws (helpers like AssertStep included) and NUnit constraints (Is., Does., Has.)
ASSERTS = re.compile(r"\b\w*(?:Assert|Expect|Should|Verify|Throws)\w*\b|\bIs\.|\bDoes\.|\bHas\.|\bReceived\s*\(")
METHOD = re.compile(r"(?:^|[;{}\]])\s*(?:(?:public|private|internal|protected|static|async|override|virtual)\s+)*[\w<>\[\],.?()]+\s+(\w+)\s*\([^;{}]*\)\s*(?=\{|=>)", re.M)
OFF = re.compile(r"(?:\[|,)\s*(Ignore|Explicit)\b")


def method_body(text, start):
    """The method body from start (the opening parenthesis after the method name). An expression body (=>) runs to the end of that statement."""
    brace, arrow = text.find("{", start), text.find("=>", start)
    if arrow != -1 and (brace == -1 or arrow < brace):
        return text[arrow:text.find(";", arrow) + 1]
    depth = 0
    for position in range(brace, len(text)):
        depth += {"{": 1, "}": -1}.get(text[position], 0)
        if depth == 0:
            return text[brace:position + 1]
    return text[brace:]


def asserting_helpers(texts):
    """Names of methods that assert. A method that calls an asserting method also counts as asserting (a check through a helper)."""
    bodies = {}
    for text in texts:
        for match in METHOD.finditer(text):
            bodies.setdefault(match.group(1), []).append(method_body(text, match.end() - 1))
    helpers = {name for name, found in bodies.items() if any(ASSERTS.search(body) for body in found)}
    while True:
        calls = re.compile(r"\b(?:" + "|".join(map(re.escape, helpers)) + r")\s*\(") if helpers else None
        more = {name for name, found in bodies.items() if name not in helpers and calls and any(calls.search(body) for body in found)}
        if not more:
            return helpers
        helpers |= more


def audit(code, tests):
    """code, tests = {path: source} -> {list name: [(target, explanation)]}."""
    project = shape.Project(code)
    test_text = {path: shape.clean(text) for path, text in tests.items()}
    test_types = [entry for path, text in tests.items() for entry in shape.parse(path, text)]
    found = collections.defaultdict(list)

    for entry in project.types:
        name = entry["name"]
        if not entry["top"] or ENGINE_ENTRY.search(code[entry["path"]]):
            continue
        if entry["kind"] == "class" and ({project.engine_root(name), project.parent.get(name)} & ENGINE_BASES):
            continue
        word = re.compile(rf"\b{re.escape(name)}\b")
        own_file_uses = len(word.findall(project.text[entry["path"]])) > 1
        in_tests = [path for path, text in test_text.items() if word.search(text)]
        if in_tests and not project.users(entry) and not own_file_uses:
            found["test-only types"].append((name, f"{entry['path']}. Only {len(in_tests)} test files use it: {', '.join(os.path.basename(p) for p in in_tests[:3])}"))
        if entry["kind"] == "interface":
            fakes = [other["name"] for other in test_types if name in other["bases"]]
            if fakes and project.implementations[name] <= 1:
                found["interfaces for test fakes"].append((name, f"{project.implementations[name]} real implementations, test implementations {', '.join(fakes[:3])}. If it is not an external boundary, test with the real object"))

    helpers = asserting_helpers(test_text.values())
    checks = re.compile(r"\b(?:" + "|".join(map(re.escape, helpers)) + r")\s*\(") if helpers else None
    for path, text in test_text.items():
        peeks = PEEK.findall(text)
        if peeks:
            found["tests that peek inside"].append((path, f"{len(peeks)} reflection uses ({', '.join(dict.fromkeys(p.strip('( ') for p in peeks))}). Change the test to check through a public entry point, or retire it"))
        for match in TEST_METHOD.finditer(text):
            body = method_body(text, match.end())
            if not ASSERTS.search(body) and not (checks and checks.search(body)):
                found["tests that check nothing"].append((f"{os.path.basename(path)}:{match.group(1)}", "No assertion. If it only checks that no exception is thrown, write that intent as an assertion"))
        for kind in OFF.findall(text):
            found["disabled tests"].append((path, f"[{kind}]"))
    return dict(found)


def count(tests):
    """The size of the tests: file count and test method count."""
    return {"files": len(tests), "tests": sum(len(TEST_METHOD.findall(shape.clean(text))) for text in tests.values())}


def tests_now(root, is_test):
    listed = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "*.cs"], cwd=root, capture_output=True, text=True, encoding="utf-8").stdout.split("\n")
    files = {}
    for path in (path for path in listed if path and is_test(path)):
        with open(os.path.join(root, path), encoding="utf-8-sig", errors="replace") as file:
            files[path] = file.read()
    return files


def main(argv):
    from loopconfig import CONFIG, ROOT
    from scope import is_test
    if argv not in ([], ["--json"]):
        sys.exit("Usage: python -I audit_tests.py [--json]")
    tests = tests_now(ROOT, is_test)
    found = audit(shape.code_now(ROOT, CONFIG["shape"]["roots"], is_test), tests)
    if argv:
        print(json.dumps({"count": count(tests), "found": found}, ensure_ascii=False, indent=1))
        return 0
    size = count(tests)
    print(f"{size['files']} test files, {size['tests']} tests")
    for name, items in found.items():
        print(f"## {name} ({len(items)} items)")
        print("\n".join(f"- {subject}: {why}" for subject, why in items))
    print(f"{sum(len(items) for items in found.values())} items in all")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
