"""Orchestrator: picks, plans, and cleans up milestone units. Run it from the repo root.

    python -I orchestrator.py status     # issues and blockers per milestone
    python -I orchestrator.py pick       # the next milestone unit to take
    python -I orchestrator.py cleanup    # clean up merged task/* branches and detach their worktrees (--dry-run only lists)
    python -I orchestrator.py start --milestone 5 --branch loop/<name>   # start a milestone unit on an approved loop branch
    python -I orchestrator.py plan --unit <name> --slices slices.json [--improvement]
    python -I orchestrator.py next --unit <name>                     # what to do now (JSON)
    python -I orchestrator.py record --unit <name> --detailed passed|failed --verdict <verdict.json>

It makes no judgments (complexity, quality). State rules are in unit.py.
"""
import argparse
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import slice_check  # noqa: E402
import unit as units  # noqa: E402
from loopconfig import ROOT  # noqa: E402
from quality_gate import MAX_IMPROVEMENTS  # noqa: E402

READY_LABEL = "ready-for-agent"
HUMAN_LABEL = "human"
BLOCKED_BY = re.compile(r"Blocked by:?([^\n]*)", re.IGNORECASE)  # every #number on that line is a blocking issue


def run(args, check=True):
    done = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if check and done.returncode != 0:
        sys.exit(f"{' '.join(args)} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def gh_json(args):
    return json.loads(run(["gh", *args]) or "null")


def blockers(body):
    """Blocking issue numbers from the 'Blocked by: #N' lines in the body."""
    found = []
    for match in BLOCKED_BY.finditer(body or ""):
        found += [int(n) for n in re.findall(r"#(\d+)", match.group(1))]
    return found


def issue_state(issue, open_numbers, milestone_numbers):
    """Whether one issue can be taken now: ready, human, not-ready (label), or blocked (#N)."""
    labels = {label["name"] for label in issue["labels"]}
    if HUMAN_LABEL in labels:
        return "human", []
    outside = [n for n in blockers(issue.get("body")) if n in open_numbers and n not in milestone_numbers]
    if outside:
        return "blocked", outside
    if READY_LABEL not in labels:
        return "not-ready", []
    return "ready", []


def milestone_report(milestone, issues, open_numbers):
    """Per-issue state of one milestone and whether it is startable. Every open issue must be ready to start."""
    numbers = {issue["number"] for issue in issues}
    rows = []
    for issue in issues:
        state, by = issue_state(issue, open_numbers, numbers)
        rows.append({"number": issue["number"], "title": issue["title"], "state": state, "blocked_by": by})
    return {"number": milestone["number"], "title": milestone["title"], "issues": rows,
            "startable": bool(rows) and all(row["state"] == "ready" for row in rows)}


def pick(reports):
    """The lowest-numbered startable milestone (the earlier-created unit goes first). None if there is none."""
    startable = [report for report in reports if report["startable"]]
    return min(startable, key=lambda report: report["number"]) if startable else None


def load_reports():
    milestones = gh_json(["api", "repos/{owner}/{repo}/milestones?state=open&per_page=100"]) or []
    issues = gh_json(["issue", "list", "--state", "open", "--limit", "500",
                      "--json", "number,title,labels,body,milestone"]) or []
    open_numbers = {issue["number"] for issue in issues}
    reports = []
    for milestone in milestones:
        mine = [issue for issue in issues if (issue.get("milestone") or {}).get("number") == milestone["number"]]
        reports.append(milestone_report(milestone, mine, open_numbers))
    return reports


def print_status(reports):
    for report in reports:
        mark = "startable" if report["startable"] else "blocked"
        print(f"## {report['title']} (#{report['number']}) — {mark}")
        for row in report["issues"]:
            extra = f" ← #{', #'.join(map(str, row['blocked_by']))}" if row["blocked_by"] else ""
            print(f"  - #{row['number']} [{row['state']}]{extra} {row['title']}")


def worktrees():
    """Branch -> worktree path."""
    result, path = {}, None
    for line in run(["git", "worktree", "list", "--porcelain"]).splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("branch refs/heads/"):
            result[line[len("branch refs/heads/"):]] = path
    return result


def task_branches():
    """(local, remote) task/* branch names. loop/*, the base branch, main, and other sessions' claude/* are never touched."""
    local = run(["git", "branch", "--format=%(refname:short)"]).split()
    remote = [b[len("origin/"):] for b in run(["git", "branch", "-r", "--format=%(refname:short)"]).split()
              if b.startswith("origin/")]
    return [b for b in local if b.startswith(slice_check.TASK_PREFIX)], [b for b in remote if b.startswith(slice_check.TASK_PREFIX)]


def cleanup(dry_run):
    """Delete the merged task/* branches. The worktree that used a branch is detached, not deleted: the implementation session reuses it for the next slice."""
    run(["git", "fetch", "-q", "--prune", "origin"])
    local, remote = task_branches()
    candidates = sorted({*local, *remote})
    merged = {b for b in candidates
              if (gh_json(["pr", "list", "--head", b, "--state", "merged", "--json", "number"]) or [])}
    targets = [b for b in candidates if b in merged]
    trees = worktrees()
    for branch in targets:
        print(f"{'(dry run) ' if dry_run else ''}cleanup: {branch}" + (f" · worktree {trees[branch]}" if branch in trees else ""))
        if dry_run:
            continue
        if branch in trees:
            run(["git", "-C", trees[branch], "switch", "-q", "--detach"])
        if branch in local:
            run(["git", "branch", "-D", branch])
        if branch in remote:
            run(["git", "push", "-q", "origin", "--delete", branch])
    kept = [b for b in candidates if b not in merged]
    if kept:
        print(f"kept (not merged): {', '.join(kept)}")


def unit_path(name):
    return slice_check.state_path(ROOT, name)


def load_unit(name):
    path = unit_path(name)
    if not os.path.exists(path):
        sys.exit(f"no milestone unit state: {path} (run start first)")
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def save_unit(state):
    path = unit_path(units.loop_name(state))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
    return path


def pr_states(state):
    """State of the most recent PR for each slice branch."""
    result = {}
    for piece in state["slices"]:
        branch = units.task_branch(state, piece)
        listed = gh_json(["pr", "list", "--head", branch, "--state", "all", "--json", "state", "--limit", "1"]) or []
        if listed:
            result[branch] = listed[0]["state"]
    return result


def main(argv):
    parser = argparse.ArgumentParser(description="Orchestrator")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("pick")
    clean = sub.add_parser("cleanup")
    clean.add_argument("--dry-run", action="store_true")
    start = sub.add_parser("start")
    start.add_argument("--milestone", type=int, required=True)
    start.add_argument("--branch", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--unit", required=True)
    plan.add_argument("--slices", required=True, help="slice list JSON (array) written by the design session")
    plan.add_argument("--improvement", action="store_true", help="improvement slices after a failed detailed review")
    nxt = sub.add_parser("next")
    nxt.add_argument("--unit", required=True)
    record = sub.add_parser("record")
    record.add_argument("--unit", required=True)
    record.add_argument("--detailed", choices=units.DETAILED, required=True)
    record.add_argument("--verdict", required=True)
    args = parser.parse_args(argv)
    if args.command == "cleanup":
        cleanup(args.dry_run)
        return 0
    if args.command == "start":
        if not run(["git", "ls-remote", "--heads", "origin", args.branch]).strip():
            sys.exit(f"{args.branch} does not exist on the remote. Get user approval and create it first (loop skill, \"Flow\" step 2).")
        milestone = gh_json(["api", f"repos/{{owner}}/{{repo}}/milestones/{args.milestone}"])
        state = units.new_unit({"number": milestone["number"], "title": milestone["title"]}, args.branch)
        if os.path.exists(unit_path(units.loop_name(state))):
            sys.exit(f"milestone unit already started: {unit_path(units.loop_name(state))}")
        print(f"started: {save_unit(state)}")
        return 0
    if args.command == "plan":
        state = load_unit(args.unit)
        with open(args.slices, encoding="utf-8") as file:
            try:
                units.add_slices(state, json.load(file), args.improvement)
            except ValueError as error:
                sys.exit(f"slice list problem: {error}")
        print(f"saved {len(state['slices'])} slices: {save_unit(state)}")
        return 0
    if args.command == "record":
        state = units.record_detailed(load_unit(args.unit), args.detailed, args.verdict)
        print(f"recorded detailed review {args.detailed}: {save_unit(state)}")
        return 0
    if args.command == "next":
        state = load_unit(args.unit)
        local, remote = task_branches()
        actions = units.next_actions(state, pr_states(state), {*local, *remote}, MAX_IMPROVEMENTS)
        print(json.dumps(actions, ensure_ascii=False, indent=2))
        return 0
    reports = load_reports()
    if args.command == "status":
        print_status(reports)
        return 0
    chosen = pick(reports)
    print(json.dumps(chosen, ensure_ascii=False, indent=2) if chosen else "No startable milestone unit (run status to see what is blocked).")
    return 0 if chosen else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
