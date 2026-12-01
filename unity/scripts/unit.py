"""State and next-action rules for a milestone unit (one milestone = one loop branch). Never calls GitHub (this is what the tests cover).

State lives in <shared git folder>/agent-loop/loop/<loop name>.json (all worktrees see it). Slice progress (PR opened, merged) is read from GitHub PRs, not stored.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import slice_check  # noqa: E402
from loopconfig import CONFIG, MODELS, effort  # noqa: E402

COMPLEXITY = ("simple", "medium", "complex")
# A slice's proof contract (checked by slice_check.py):
# kind    change = changes behavior (needs a test that fails before the implementation and passes after), keep = preserves behavior
# guards  existing test files that must still pass unmodified after this slice
# allow   (optional) exceptions to the shape rules -> reason. Targets: a type name, Type.member, a file path, or a folder name (shape.py)
# retire  existing test files this slice may rewrite or delete -> reason. Existing tests not listed here cannot be touched
KINDS = ("change", "keep")
SLICE_FIELDS = ("id", "title", "issues", "acceptance", "files", "complexity", "depends_on", "kind", "guards", "retire")
DETAILED = ("pending", "failed", "passed")
LOOP_PREFIX = "loop/"


def loop_name(unit):
    return unit["loop_branch"].split("/", 1)[1]


def task_branch(unit, piece):
    return slice_check.task_branch(loop_name(unit), piece)


def new_unit(milestone, loop_branch):
    if not loop_branch.startswith(LOOP_PREFIX) or loop_branch == LOOP_PREFIX:
        raise ValueError(f"The loop branch must be loop/<name>: {loop_branch}")
    return {"milestone": milestone, "loop_branch": loop_branch, "slices": [], "improvements": 0,
            "detailed": {"state": "pending", "verdict": None}}


def slice_errors(slices, existing=()):
    """Problems in a slice list. An empty list is accepted. existing is the slices already there (dependency targets when adding)."""
    errors, known = [], {piece["id"] for piece in existing}
    ids = [piece.get("id") for piece in slices]
    for piece in slices:
        missing = [field for field in SLICE_FIELDS if field not in piece]
        if missing:
            errors.append(f"{piece.get('id')}: missing fields {missing}")
        if piece.get("complexity") not in COMPLEXITY:
            errors.append(f"{piece.get('id')}: complexity must be one of {COMPLEXITY}")
        if piece.get("kind") not in KINDS:
            errors.append(f"{piece.get('id')}: kind must be one of {KINDS}")
        guards, retire = piece.get("guards", []), piece.get("retire", {})
        if not isinstance(guards, list) or not isinstance(retire, dict):
            errors.append(f"{piece.get('id')}: guards must be a list, retire must be {{test file: reason}}")
        elif not all(str(why).strip() for why in retire.values()):
            errors.append(f"{piece.get('id')}: give a retirement reason for every test in retire")
        elif not isinstance(piece.get("allow", {}), dict) or not all(str(why).strip() for why in piece.get("allow", {}).values()):
            errors.append(f"{piece.get('id')}: allow must be {{target: reason}} with no empty reason")
        elif set(guards) & set(retire):
            errors.append(f"{piece.get('id')}: the same test is in both guards and retire {sorted(set(guards) & set(retire))}")
    duplicates = {i for i in ids if ids.count(i) > 1} | (set(ids) & known)
    if duplicates:
        errors.append(f"duplicate id {sorted(duplicates)}")
    graph = {piece["id"]: piece.get("depends_on", []) for piece in slices if "id" in piece}
    for piece_id, deps in graph.items():
        unknown = [d for d in deps if d not in graph and d not in known]
        if unknown:
            errors.append(f"{piece_id}: depends on nonexistent slice {unknown}")
    if not errors and _has_cycle(graph):
        errors.append("dependencies form a cycle")
    return errors


def _has_cycle(graph):
    state = {}

    def visit(node):
        if state.get(node) == "visiting":
            return True
        if state.get(node) == "done" or node not in graph:
            return False
        state[node] = "visiting"
        found = any(visit(dep) for dep in graph[node])
        state[node] = "done"
        return found

    return any(visit(node) for node in graph)


def implement_model(piece):
    section = MODELS["implement"]
    model = section["by_complexity"].get(piece["complexity"], section["by_complexity"]["default"])
    return {"model": model, "effort": effort(section)}


def next_actions(unit, prs, live_branches, max_improvements):
    """The things to do now. prs = {branch: "OPEN"|"MERGED"|"CLOSED"}, live_branches = task branches that still exist."""
    if not unit["slices"]:
        design = MODELS["design"]
        return [{"action": "design", "why": "no slice list", "models": design["by_complexity"], "effort": effort(design)}]
    merged = {piece["id"] for piece in unit["slices"] if prs.get(task_branch(unit, piece)) == "MERGED"}
    actions = []
    for piece in unit["slices"]:
        branch = task_branch(unit, piece)
        state = prs.get(branch)
        if state == "MERGED":
            continue
        if state == "OPEN":
            actions.append({"action": "review", "slice": piece["id"], "branch": branch,
                            "why": "PR is open: minimal review (slice PRs have no CI). If it passes, merge and cleanup without asking; if it fails, the implementation session fixes it"})
        elif all(dep in merged for dep in piece["depends_on"]):
            actions.append({"action": "implement", "slice": piece["id"], "branch": branch, **implement_model(piece),
                            "why": ("all dependency slices are merged" if piece["depends_on"] else "no dependencies")
                            + ". Hand it to the implementation session opened at start via SendMessage (loop skill, \"Session operation\"). "
                            "Before pushing, pass the slice check (slice_check.py: compile and changed tests) in that worktree, then commit that exact state and open the PR"})
    gone = [task_branch(unit, p) for p in unit["slices"] if p["id"] in merged and task_branch(unit, p) in live_branches]
    if gone:
        actions.append({"action": "cleanup", "branches": gone, "why": "merged slice branches still exist"})
    if len(merged) < len(unit["slices"]):
        return actions
    detailed = unit["detailed"]["state"]
    if detailed == "pending":
        previous = unit["detailed"].get("previous")
        actions.append({"action": "detailed-review", "base": f"origin/{CONFIG['base_branch']}",
                        "why": f"all slices are merged: open a loop -> {CONFIG['base_branch']} PR and run the detailed review on that PR's CI run (the only CI)"
                        + (". This is a re-review after improvements, so pass --previous to review.py (it sees only the previous scoring and the diff since)" if previous else ""),
                        "loop_branch": unit["loop_branch"], **({"previous": previous} if previous else {})})
    elif detailed == "failed" and unit["improvements"] < max_improvements:
        actions.append({"action": "improve", "why": f"detailed review failed (improvement {unit['improvements']}/{max_improvements})",
                        "verdict": unit["detailed"]["verdict"]})
    elif detailed == "failed":
        actions.append({"action": "stop", "why": f"detailed review still failed after {max_improvements} improvements. Report to the user"})
    else:
        retired = {path: why for piece in unit["slices"] for path, why in piece["retire"].items()}
        actions.append({"action": "notify-user", "why": f"detailed review passed. The user merges into {CONFIG['base_branch']}. Report the retired tests with their reasons",
                        "retired": retired})
    return actions


def add_slices(unit, slices, improvement):
    """Add slices. improvement=True (slices after a failed detailed review) counts one improvement and sends the detailed review back to pending."""
    errors = slice_errors(slices, unit["slices"])
    if errors:
        raise ValueError("; ".join(errors))
    unit["slices"] += slices
    if improvement:
        unit["improvements"] += 1
        # The next detailed review sees only the failed scoring and the diff since, not the whole change.
        unit["detailed"] = {"state": "pending", "verdict": None, "previous": unit["detailed"]["verdict"]}
    return unit


def record_detailed(unit, state, verdict):
    if state not in DETAILED:
        raise ValueError(f"detailed review state must be one of {DETAILED}")
    unit["detailed"] = {"state": state, "verdict": verdict}
    return unit
