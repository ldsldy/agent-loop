"""Pick the tests to run from the changed Unity test files, run them in batchmode, and rule pass or fail. Does not call git (so it is testable).

Used by the slice check (slice_check.py). If no test file changed, it only checks that the code compiles.
"""
import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET

PLATFORMS = ("EditMode", "PlayMode")
TEST_MARK = re.compile(r"\[(?:Test|UnityTest|TestCase|TestCaseSource)\b")
NAMESPACE = re.compile(r"^\s*namespace\s+([\w.]+)", re.M)
CLASS = re.compile(r"^\s*(?:(?:public|internal|private|protected|sealed|abstract|static|partial)\s+)*class\s+(\w+)", re.M)
COMPILE_ERROR = re.compile(r"error CS\d+")
MAX_LINES = 20  # Failure output goes into the implementation session's context. Do not make it long.


def fixtures(source):
    """Test file source -> full fixture names for -testFilter. A file with no test marker (a helper) gives an empty list."""
    if not TEST_MARK.search(source):
        return []
    space = NAMESPACE.search(source)
    prefix = f"{space.group(1)}." if space else ""
    return sorted({prefix + name for name in CLASS.findall(source)})


def platform(root, path):
    """Tell EditMode from PlayMode by the asmdef the test file belongs to. If includePlatforms is only Editor, it is EditMode."""
    folder = os.path.dirname(path)
    while folder:
        full = os.path.join(root, folder)
        for name in sorted(os.listdir(full)) if os.path.isdir(full) else []:
            if name.endswith(".asmdef"):
                with open(os.path.join(full, name), encoding="utf-8-sig") as file:
                    return "EditMode" if json.load(file).get("includePlatforms") == ["Editor"] else "PlayMode"
        folder = os.path.dirname(folder)
    return "EditMode" if "/Editor/" in f"/{path}" else "PlayMode"


def plan(root, paths):
    """Changed test file paths -> {platform: [full fixture names...]}. Empty dict if there is nothing to run."""
    chosen = {}
    for path in paths:
        if not path.endswith(".cs"):
            continue
        with open(os.path.join(root, path), encoding="utf-8-sig") as file:
            names = fixtures(file.read())
        if names:
            chosen.setdefault(platform(root, path), set()).update(names)
    return {name: sorted(chosen[name]) for name in PLATFORMS if name in chosen}


def editor(root):
    """The Unity executable of the version the project uses."""
    # shortcut: only the default Unity Hub install path (Windows) is checked; move it into config if a PC installs elsewhere.
    with open(os.path.join(root, "ProjectSettings", "ProjectVersion.txt"), encoding="utf-8") as file:
        version = re.search(r"m_EditorVersion:\s*(\S+)", file.read()).group(1)
    return rf"C:\Program Files\Unity\Hub\Editor\{version}\Editor\Unity.exe"


def command(unity, root, out, mode, names=()):
    """The batchmode command. If mode is None, it only checks compilation. UI tests open an Editor window, so -nographics is not used."""
    base = [unity, "-batchmode", "-projectPath", root, "-logFile", os.path.join(out, f"{mode or 'compile'}.log")]
    if mode is None:
        return base + ["-quit"]
    return base + ["-runTests", "-testPlatform", mode, "-testFilter", ";".join(names), "-testResults", os.path.join(out, f"{mode}.xml")]


def _compile_errors(log):
    if not os.path.exists(log):
        return []
    with open(log, encoding="utf-8", errors="replace") as file:
        return list(dict.fromkeys(line.strip() for line in file if COMPILE_ERROR.search(line)))


PASS, FAIL, COMPILE, UNKNOWN = "pass", "fail", "compile", "unknown"


def judge(mode, code, results, log):
    """The ruling on one run -> (status, report lines). results and log are the file paths that run left.
    Status: PASS, FAIL (a test failed), COMPILE (compile error), UNKNOWN (the tests could not run, or nothing matched the filter)."""
    label = mode or "compile"
    errors = _compile_errors(log)
    if errors:
        return COMPILE, [f"{label}: {len(errors)} compile errors"] + errors[:MAX_LINES]
    if mode is None:
        return (PASS, ["Compile passed"]) if code == 0 else (UNKNOWN, [f"Compile failed (Unity exit code {code})"])
    if not os.path.exists(results):
        return UNKNOWN, [f"{label}: no result file (Unity exit code {code}). Check the log"]
    root = ET.parse(results).getroot()
    total, failed = int(root.get("total", 0)), int(root.get("failed", 0))
    if total == 0:
        return UNKNOWN, [f"{label}: 0 tests match the filter"]
    if code == 0 and failed == 0:
        return PASS, [f"{label} passed {root.get('passed')}/{total}"]
    lines = [f"{label} failed {failed}/{total} (Unity exit code {code})"]
    for case in root.iter("test-case"):
        if case.get("result") == "Failed":
            message = (case.findtext("failure/message") or "").strip().splitlines()
            lines.append(f"- {case.get('fullname')}: {message[0][:300] if message else ''}")
    return FAIL, lines[:MAX_LINES + 1]


def run(root, out, chosen, runner=subprocess.run):
    """Run chosen ({platform: fixtures}) in turn. If empty, only check compilation. Stops at the first failure -> (status, report lines).
    Two Unity instances cannot open the same project at once, so only one runs at a time."""
    unity = editor(root)
    lines = []
    for mode, names in list(chosen.items()) or [(None, ())]:
        results, log = (os.path.join(out, f"{mode or 'compile'}.{kind}") for kind in ("xml", "log"))
        for stale in (results, log):  # Stops an old result from looking like a pass when this run fails to produce one
            if os.path.exists(stale):
                os.remove(stale)
        status, report = judge(mode, runner(command(unity, root, out, mode, names)).returncode, results, log)
        lines += report
        if status != PASS:
            return status, lines
    return PASS, lines
