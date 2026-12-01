"""Pick the tests to run from the changed test files, run them with dotnet, and rule pass or fail. Does not call git (so it is testable).

Used by the slice check (slice_check.py). If no test file changed, it only checks the build.
"""
import os
import re
import subprocess
import xml.etree.ElementTree as ET

ATTRIBUTES = "Test|TestCase|TestCaseSource|Fact|Theory|TestMethod|DataTestMethod|WpfFact|WpfTheory|StaFact|StaTheory"  # NUnit, xUnit, MSTest
TEST_MARK = re.compile(rf"\[(?:{ATTRIBUTES})\b")
NAMESPACE = re.compile(r"^\s*namespace\s+([\w.]+)", re.M)
CLASS = re.compile(r"^\s*(?:(?:public|internal|private|protected|sealed|abstract|static|partial)\s+)*class\s+(\w+)", re.M)
COMPILE_ERROR = re.compile(r"error (?:CS|MC)\d+")  # C# and XAML markup compile errors
MAX_LINES = 20  # Failure output goes into the implementation session's context. Do not make it long.


def fixtures(source):
    """Test file source -> full test class names for the filter. A file with no test marker (a helper) gives an empty list."""
    if not TEST_MARK.search(source):
        return []
    space = NAMESPACE.search(source)
    prefix = f"{space.group(1)}." if space else ""
    return sorted({prefix + name for name in CLASS.findall(source)})


def project(root, path):
    """The project a test file belongs to (the .csproj in the nearest folder above). If none, "" (the solution at the repository root)."""
    folder = os.path.dirname(path)
    while True:
        full = os.path.join(root, folder)
        found = sorted(name for name in os.listdir(full) if name.endswith(".csproj")) if os.path.isdir(full) else []
        if found:
            return f"{folder}/{found[0]}".lstrip("/")
        if not folder:
            return ""
        folder = os.path.dirname(folder)


def plan(root, paths):
    """Changed test file paths -> {test project: [full test class names...]}. Empty dict if there is nothing to run."""
    chosen = {}
    for path in paths:
        if not path.endswith(".cs"):
            continue
        with open(os.path.join(root, path), encoding="utf-8-sig") as file:
            names = fixtures(file.read())
        if names:
            chosen.setdefault(project(root, path), set()).update(names)
    return {name: sorted(chosen[name]) for name in sorted(chosen)}


def label(target):
    """The name used for result and log file names. If target is None, the run only builds."""
    return "build" if target is None else os.path.splitext(os.path.basename(target))[0] or "tests"


def command(root, out, target, names=()):
    """The dotnet command. If target is None, it only checks the build. Given the repository root, dotnet finds the solution there."""
    # shortcut: only the VSTest-style dotnet test is known (--filter, trx logger); split the command if a repository moves to Microsoft.Testing.Platform.
    if target is None:
        return ["dotnet", "build", root, "-nologo"]
    return ["dotnet", "test", os.path.join(root, target) if target else root, "--nologo",
            "--filter", "|".join(f"FullyQualifiedName~{name}." for name in names),
            "--logger", f"trx;LogFileName={label(target)}.trx", "--results-directory", out]


def execute(cmd, log):
    """Run the command and write its output to log."""
    with open(log, "w", encoding="utf-8") as file:
        return subprocess.run(cmd, stdout=file, stderr=subprocess.STDOUT)


def _compile_errors(log):
    if not os.path.exists(log):
        return []
    with open(log, encoding="utf-8", errors="replace") as file:
        return list(dict.fromkeys(line.strip() for line in file if COMPILE_ERROR.search(line)))


PASS, FAIL, COMPILE, UNKNOWN = "pass", "fail", "compile", "unknown"


def judge(target, code, results, log):
    """The ruling on one run -> (status, report lines). results (trx) and log are the file paths that run left.
    Status: PASS, FAIL (a test failed), COMPILE (compile error), UNKNOWN (the tests could not run, or nothing matched the filter)."""
    name = "build" if target is None else label(target)
    errors = _compile_errors(log)
    if errors:
        return COMPILE, [f"{name}: {len(errors)} compile errors"] + errors[:MAX_LINES]
    if target is None:
        return (PASS, ["Build passed"]) if code == 0 else (UNKNOWN, [f"Build failed (dotnet exit code {code})"])
    if not os.path.exists(results):
        return UNKNOWN, [f"{name}: no result file (dotnet exit code {code}). Either no test matched the filter or the run failed. Check the log"]
    root = ET.parse(results).getroot()
    counters = root.find(".//{*}Counters")
    total, passed, failed = (int(counters.get(key, 0)) if counters is not None else 0 for key in ("total", "passed", "failed"))
    if total == 0:
        return UNKNOWN, [f"{name}: 0 tests match the filter"]
    if code == 0 and passed == total:
        return PASS, [f"{name} passed {passed}/{total}"]
    lines = [f"{name} failed {total - passed}/{total} (dotnet exit code {code})"]
    for case in root.findall(".//{*}UnitTestResult"):
        if case.get("outcome") != "Passed":
            message = (case.findtext(".//{*}Message") or "").strip().splitlines()
            lines.append(f"- {case.get('testName')}: {message[0][:300] if message else case.get('outcome')}")
    return FAIL, lines[:MAX_LINES + 1]


def run(root, out, chosen, runner=execute):
    """Run chosen ({test project: test classes}) in turn. If empty, only check the build. Stops at the first failure -> (status, report lines)."""
    lines = []
    for target, names in list(chosen.items()) or [(None, ())]:
        results, log = (os.path.join(out, f"{label(target)}.{kind}") for kind in ("trx", "log"))
        for stale in (results, log):  # Stops an old result from looking like a pass when this run fails to produce one
            if os.path.exists(stale):
                os.remove(stale)
        status, report = judge(target, runner(command(root, out, target, names), log).returncode, results, log)
        lines += report
        if status != PASS:
            return status, lines
    return PASS, lines
