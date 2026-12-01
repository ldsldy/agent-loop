"""Slice check: verifies via Unity batchmode that the implementation worktree's current tree keeps the slice's proof contract, and records a pass by tree hash.

    python -I slice_check.py [--again]   # in the worktree of a task/<loop>-<slice> branch. Pass 0, fail 1
    python -I slice_check.py has <commit>   # if that commit's tree has a pass record, print the summary and exit 0, else 1 (pr_chain.sh checks before merging)
    python -I slice_check.py guard       # PreToolUse hook (hooks/hooks.json): blocks git push of a tree with no pass record, with exit code 2

The check verifies the slice's proof contract (kind, guards, retire in unit.py):
- It compiles, and the tests this slice created or changed plus the guard tests pass. No new files appear during the run.
- Of the existing tests, only those listed in retire are changed or deleted. Guards are not touched.
- A changing slice (kind=change) fails or does not compile when only its tests are laid on the pre-implementation code (red to green).
- Added lines pass the repository's line lint (.agent-loop/lint.json, lint_rules.py).
- New files and types keep the shape rules (shape.py). No existing asset's GUID changes.
- After BUDGET failures on the same slice, it does not run again. Reopen it with --again after getting a ruling.

The record is <git common dir>/agent-loop/slice-check/<tree hash>.json (all worktrees see it). The tree hash covers uncommitted changes and untracked files,
so commit exactly what was checked.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# Line lint lives in one place, the template that is copied into the repository CI.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "github", "scripts"))
import ensure_runner  # noqa: E402
import lint_rules  # noqa: E402
import shape  # noqa: E402
import unity_tests  # noqa: E402

TASK_PREFIX = "task/"  # here, not in unit.py: unit.py imports loopconfig, which exits in a repo with no loop settings, and the guard hook runs in every repo
# A command where only option pairs like -C <path> sit between git and push. A push inside a commit message is not caught.
PUSH = re.compile(r"\bgit\s+(?:-\S+\s+\S+\s+)*push\b")
BATCHMODE = re.compile(r"\s-batchmode\b", re.I)
CI_BUSY = "This PC's CI runner is busy. Launching Unity on the same PC at the same time conflicts with CI. Try again after CI finishes."
BUDGET = 3
STOP = (f"The check for this slice has failed {BUDGET} times. Stop fixing. Report the failures so far to the coordinator session and get a ruling. "
        "After getting a ruling, run again with --again.")
ASK = ("Do not bend code to pass tests, and do not quietly edit tests. Stop and ask the coordinator session for a ruling: "
       "is what this test blocks a real regression, or is it tied to the old structure (the test rules in the repository CLAUDE.md).")


def git(*args, cwd, env=None):
    done = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
    if done.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed: {done.stderr.strip()[:300]}")
    return done.stdout.strip()


def work_tree(root):
    """Tree hash of the working tree (untracked files included, ignored files excluded). Uses a temporary index and leaves the real index untouched."""
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        real = git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=root)
        if os.path.exists(real):
            # Copy the modification time too. git uses the index file's time to decide whether to re-read a file edited in the same second with the same size.
            # If the time becomes "now", such a file is seen as unchanged and an old tree hash comes out.
            shutil.copy2(real, index)
        env = {**os.environ, "GIT_INDEX_FILE": index}
        git("add", "-A", cwd=root, env=env)
        return git("write-tree", cwd=root, env=env)


def shared_dir(root):
    """The loop folder all worktrees share (<git common dir>/agent-loop). State files and slice check records live here."""
    return os.path.join(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=root), "agent-loop")


def task_branch(loop, piece):
    return f"{TASK_PREFIX}{loop}-{piece['id']}"


def state_path(root, loop):
    return os.path.join(shared_dir(root), "loop", f"{loop}.json")


def record_path(root, tree):
    return os.path.join(shared_dir(root), "slice-check", f"{tree}.json")


def attempts_path(root, branch):
    return os.path.join(shared_dir(root), "slice-check", "attempts", branch.replace("/", "__") + ".json")


def loop_base(root, branch):
    """The origin/loop/<loop name> that task/<loop name>-<slice id> forked from. The name may contain -, so pick the longest matching loop."""
    if not branch.startswith(TASK_PREFIX):
        return None
    rest = branch[len(TASK_PREFIX):]
    loops = git("for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/loop/", cwd=root).split()
    return max((ref for ref in loops if rest.startswith(ref.split("loop/", 1)[1] + "-")), key=len, default=None)


def slice_of(root, branch, base):
    """This branch's slice from the state file. If the state file or the slice is missing, the contract is empty (only compile and changed tests are checked)."""
    loop = base.split("loop/", 1)[1]
    path = state_path(root, loop)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as file:
        slices = json.load(file)["slices"]
    return next((piece for piece in slices if task_branch(loop, piece) == branch), {})


def changed(root, base, tree):
    """The fork point from the loop branch, and the (status letter, path) pairs changed from there to this tree. A rename counts as a delete plus an add."""
    fork = git("merge-base", "HEAD", base, cwd=root)
    rows = [line.split("\t") for line in git("diff", "--name-status", "--no-renames", fork, tree, cwd=root).splitlines()]
    return fork, [(status[0], path) for status, path in rows]


def restore(root, source, paths):
    for start in range(0, len(paths), 100):  # command line length limit
        git("restore", f"--source={source}", "--worktree", "--", *paths[start:start + 100], cwd=root)


def reset_to(root, tree, remove_new=False):
    """Restore working tree files to the contents of tree -> (restored files, new files not in tree). With remove_new, the new files are deleted too."""
    rows = [line.split("\t") for line in git("diff", "--name-status", "--no-renames", tree, work_tree(root), cwd=root).splitlines()]
    made = [path for status, path in rows if status == "A"]
    touched = [path for status, path in rows if status != "A"]
    restore(root, tree, touched)
    for path in made if remove_new else ():
        os.remove(os.path.join(root, path))
    return touched, made


def contract_errors(root, piece, rows, is_test):
    """Contract violations that can be known before launching Unity."""
    guards, retire = piece.get("guards", []), piece.get("retire", {})
    errors = []
    hit = [path for _, path in rows if path in guards]
    if hit:
        errors.append(f"Guard tests were modified: {', '.join(hit)}. {ASK}")
    unplanned = [path for status, path in rows if status != "A" and is_test(path) and path not in retire and path not in guards]
    if "retire" in piece and unplanned:
        errors.append(f"Existing tests not in the retired tests (retire) were modified or deleted: {', '.join(unplanned)}. {ASK}")
    missing = [path for path in guards if not os.path.exists(os.path.join(root, path))]
    if missing:
        errors.append(f"Guard test files are missing: {', '.join(missing)}")
    if piece.get("kind") == "change" and not any(status != "D" and is_test(path) and path.endswith(".cs") for status, path in rows):
        errors.append("A changing slice (kind=change) needs a test that proves the behavior. Write a test that fails before the implementation and passes after it.")
    return errors


def red(root, fork, tree, rows, tests, is_test, runner, out, marker):
    """Run only this slice's tests on the pre-implementation code (the fork point from the loop branch) -> (proven?, report lines).
    The tests prove the implementation only if they fail or do not compile there. Afterward the working tree is restored to tree."""
    code = [(status, path) for status, path in rows if not is_test(path)]
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w", encoding="utf-8") as file:  # If interrupted midway, the next check restores this tree
        file.write(tree)
    try:
        for path in (path for status, path in code if status == "A"):
            os.remove(os.path.join(root, path))
        restore(root, fork, [path for status, path in code if status != "A"])
        status, lines = unity_tests.run(root, out, unity_tests.plan(root, tests), runner)
    finally:
        reset_to(root, tree, remove_new=True)
        if work_tree(root) != tree:
            sys.exit(f"Could not restore the working tree to its pre-check state. Restore it by hand: git restore --source={tree} --worktree -- .")
        os.remove(marker)
    if status == unity_tests.COMPILE:
        return True, ["Red to green: it does not compile on the pre-implementation code and passes after the implementation"]
    if status == unity_tests.FAIL:
        return True, ["Red to green: it fails on the pre-implementation code and passes after the implementation"]
    if status == unity_tests.PASS:
        return False, ["This slice's tests also pass on the pre-implementation code. They do not prove the implementation. Fix them into assertions that fail without the implementation."]
    return False, ["Could not rule on the run against the pre-implementation code:"] + lines


def prove(root, piece, fork, tree, rows, is_test, runner, marker):
    """Verify the contract with Unity -> (passed?, report lines)."""
    out = os.path.join(os.path.dirname(marker), "slice-check-run")
    os.makedirs(out, exist_ok=True)
    tests = [path for status, path in rows if status != "D" and is_test(path)]
    status, lines = unity_tests.run(root, out, unity_tests.plan(root, tests + piece.get("guards", [])), runner)
    # Unity rewrites tracked files just by opening (defines in ProjectSettings, etc.). Restore them to the checked tree so the commit matches the record.
    # New files are not reverted. They are something the slice missed, like a .meta left out of the commit, so report a failure.
    touched, made = reset_to(root, tree)
    if touched:
        lines.append(f"Restored {len(touched)} files that Unity modified during the run to their pre-check contents: {', '.join(touched[:5])}")
    if made:
        return False, lines + ["New files appeared during the check (a .meta left out of the commit, etc.). Add them to the commit or delete them, then run again:"] + made[:unity_tests.MAX_LINES]
    if status != unity_tests.PASS:
        return False, lines + [f"Log: {out}"]
    if piece.get("kind") == "change":
        proven, report = red(root, fork, tree, rows, tests, is_test, runner, out, marker)
        lines += report
        if not proven:
            return False, lines
    retired = [f"{path}({piece['retire'][path]})" for _, path in rows if path in piece.get("retire", {})]
    if retired:
        lines.append(f"Retired tests: {', '.join(retired)}")
    return True, lines


def changed_guids(root, fork, rows):
    """Existing assets whose .meta GUID changed. A changed GUID breaks the references that pointed at that asset."""
    def guid(text):
        found = re.search(r"^guid:\s*(\w+)", text, re.M)
        return found.group(1) if found else None
    changed = []
    for path in (path for status, path in rows if status == "M" and path.endswith(".meta")):
        with open(os.path.join(root, path), encoding="utf-8", errors="replace") as file:
            if guid(git("show", f"{fork}:{path}", cwd=root)) != guid(file.read()):
                changed.append(path)
    return changed


def lint_errors(root, fork, tree):
    """Report lines for line lint violations on the lines this slice added. Checked before launching Unity.
    The rules (and their exceptions) are read from lint.json at the fork point, so a slice cannot edit lint.json to escape the check (the same as CI reading the base branch's rules).
    A broken rules file is not the slice's fault, so it stops without counting as a failure."""
    listed = git("ls-tree", "--name-only", fork, "--", lint_rules.RULES_PATH, cwd=root)
    try:
        rules = lint_rules.parse_rules(git("show", f"{fork}:{lint_rules.RULES_PATH}", cwd=root)) if listed else []
    except ValueError as error:
        sys.exit(f"{error}. Tell the coordinator session (the implementation session does not edit lint.json).")
    if lint_rules.broken(rules):
        sys.exit(f"Line lint rules fail their own examples: {', '.join(lint_rules.broken(rules))}. Tell the coordinator session (the implementation session does not edit lint.json).")
    # Take bytes and replace only the broken characters, so one non-UTF-8 source line cannot kill the check.
    diff = subprocess.run(["git", "-c", "core.quotepath=false", "diff", *lint_rules.DIFF_OPTIONS, fork, tree],
                          cwd=root, capture_output=True, check=True).stdout.decode("utf-8", "replace")
    report = lint_rules.report(lint_rules.violations(rules, lint_rules.added_lines(diff)))
    if report:
        report = [f"{len(report)} line lint violations (corrected antipatterns). Fix them as the messages say. If you think an exception is justified, stop and tell the coordinator session (the user sets exceptions in that rule's allow in lint.json):"] + report
    return report


def check(root, is_test, shape_config, assets_only, runner=subprocess.run, again=False):
    branch = git("branch", "--show-current", cwd=root)
    base = loop_base(root, branch)
    if not base:
        sys.exit(f"Not a slice branch (task/<loop>-<slice>), or origin/loop/<loop> is missing: {branch or 'detached'}")
    marker = os.path.join(git("rev-parse", "--path-format=absolute", "--git-dir", cwd=root), "agent-loop", "restore-tree")
    if os.path.exists(marker):
        with open(marker, encoding="utf-8") as file:
            reset_to(root, file.read().strip(), remove_new=True)
        os.remove(marker)
        print("The previous slice check was interrupted in the pre-implementation state, so the working tree was restored to its pre-check contents.")
    tree = work_tree(root)
    path = record_path(root, tree)
    if os.path.exists(path):
        print("This tree already passed the slice check. Commit and push it as is.")
        return 0
    tries_path = attempts_path(root, branch)
    tries = []
    if os.path.exists(tries_path):
        with open(tries_path, encoding="utf-8") as file:
            tries = json.load(file)
    if len(tries) >= BUDGET and not again:
        print(STOP)
        return 1
    piece = slice_of(root, branch, base)
    fork, rows = changed(root, base, tree)
    lines = contract_errors(root, piece, rows, is_test)
    moved = changed_guids(root, fork, rows)
    if moved:
        lines.append(f"GUIDs of existing assets changed (references break). Revert the .meta files: {', '.join(moved)}")
    lines += lint_errors(root, fork, tree)
    broken, excused = shape.slice_report(root, fork, rows, piece, shape_config, is_test)
    if broken:
        lines += [f"{len(broken)} shape rule violations. Fix them. If an exception is justified, stop and ask the coordinator session to add the reason to the slice's allow:"] + broken
    ok = not lines
    if ok and assets_only([path for _, path in rows]):
        lines = ["Only assets changed, so the Unity run is skipped"]
    elif ok:
        ok, lines = prove(root, piece, fork, tree, rows, is_test, runner, marker)
        if ok and excused:
            lines.append(f"Allowed shape exceptions: {', '.join(excused)}")
    print("\n".join(lines))
    if not ok:
        tries.append(lines[:5])
        os.makedirs(os.path.dirname(tries_path), exist_ok=True)
        with open(tries_path, "w", encoding="utf-8") as file:
            json.dump(tries, file, ensure_ascii=False, indent=1)
        print(f"Slice check failed {len(tries)}/{BUDGET}." + (f" {STOP}" if len(tries) >= BUDGET else ""))
        return 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"tree": tree, "branch": branch, "summary": lines}, file, ensure_ascii=False, indent=2)
    if os.path.exists(tries_path):
        os.remove(tries_path)
    print("Slice check passed. Commit and push exactly this state (if you change any more files, run it again).")
    return 0


def has(root, commit):
    path = record_path(root, git("rev-parse", f"{commit}^{{tree}}", cwd=root))
    if not os.path.exists(path):
        return 1
    with open(path, encoding="utf-8") as file:
        print(", ".join(json.load(file)["summary"]))
    return 0


def guard(data, ci_busy=ensure_runner.local_busy):
    """PreToolUse hook input -> exit code. 2 if the command should be blocked in a loop repository (block it and give the agent the reason).
    - A command that launches Unity batchmode while this PC's CI runner is busy
    - A command that pushes a tree with no slice check pass record on a slice branch"""
    command = data.get("tool_input", {}).get("command", "")
    push, unity = PUSH.search(command), BATCHMODE.search(command)
    if not push and not unity:
        return 0
    root = ensure_runner.repo_root(data.get("cwd"))
    if not root or not os.path.exists(os.path.join(root, ".agent-loop", "config.json")):
        return 0
    if unity and ensure_runner.runner_task(root) and ci_busy():
        print(CI_BUSY, file=sys.stderr)
        return 2
    if not push or not git("branch", "--show-current", cwd=root).startswith(TASK_PREFIX):
        return 0
    if os.path.exists(record_path(root, work_tree(root))):
        return 0
    print("This tree has no slice check pass record. Before pushing, run the following in this worktree and get it to pass (the slice's proof contract):\n"
          f'  python -I "{os.path.abspath(__file__)}"\n'
          "Commit everything exactly as it passed, then push.", file=sys.stderr)
    return 2


def main(argv):
    if argv[:1] == ["guard"]:
        try:
            return guard(json.load(sys.stdin))
        except ValueError:
            return 0
    from loopconfig import CONFIG, ROOT
    from scope import assets_only, is_test
    if argv[:1] == ["has"] and len(argv) == 2:
        return has(ROOT, argv[1])
    if argv not in ([], ["--again"]):
        sys.exit("Usage: python -I slice_check.py [--again | has <commit> | guard]")
    if ensure_runner.runner_task(ROOT) and ensure_runner.local_busy():
        sys.exit(CI_BUSY)
    return check(ROOT, is_test, CONFIG["shape"], assets_only, again=bool(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
