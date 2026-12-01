"""Scoring formula and verdicts for quality review. Items, weights, gates, and limits live in the repo's .agent-loop/rubric.json; reviewers and models in models.json.

- Minimal review (slice PRs): MINIMAL_REVIEWERS check one slice's acceptance criteria, only for slices that are expensive to catch late.
- Detailed review (a finished loop branch): REQUIRED_REVIEWERS score the rubric groups and gates.

    python -I quality_gate.py --rubric                  # detailed review items, weights, gates
    python -I quality_gate.py claude.json codex.json    # detailed review verdict (called by the review runner)

Review JSON (schema agent-loop-quality-v1) is one reviewer's scoring: ratings.<id> = {quant: 0-4, qual: 0-4, evidence},
gates.<id> = {status: pass|fail|na|unchecked, evidence}, critical, criticalEvidence, issues, notes.
Every REQUIRED_REVIEWER must score the target commit (git_sha) and pass to be approvable. Scores are not averaged.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from loopconfig import MODELS, RUBRIC as _RUBRIC  # noqa: E402

SCHEMA = "agent-loop-quality-v1"
PASS_SCORE = _RUBRIC["pass_score"]
MAX_IMPROVEMENTS = _RUBRIC["max_improvements"]
REQUIRED_REVIEWERS = tuple(MODELS["review"]["detailed"]["reviewers"])
MINIMAL_REVIEWERS = tuple(MODELS["review"]["minimal"]["reviewers"])
# group -> [(id, name, weight, hint)]
RUBRIC = {group: [(i["id"], i["name"], i["weight"], i["hint"]) for i in body["items"]] for group, body in _RUBRIC["groups"].items()}
GROUP_TITLES = {group: body["title"] for group, body in _RUBRIC["groups"].items()}
# (id, name, hint, na allowed)
GATES = [(g["id"], g["name"], g["hint"], g["allow_na"]) for g in _RUBRIC["gates"]]

_bad_weights = {group: total for group, items in RUBRIC.items() if (total := sum(item[2] for item in items)) != 100}
if _bad_weights:
    sys.exit(f".agent-loop/rubric.json: the weights in each group must sum to 100: {_bad_weights}")


def item_score(weight, rating):
    """weight x (quant/4 x 0.6 + qual/4 x 0.4). None if either grade is missing (unrated: neither zero nor a pass)."""
    grades = [rating.get("quant"), rating.get("qual")]
    if not all(isinstance(g, int) and not isinstance(g, bool) and 0 <= g <= 4 for g in grades):
        return None
    return weight * (grades[0] * 0.6 + grades[1] * 0.4) / 4


def group_score(review, group):
    ratings = review.get("ratings", {})
    scores = {item: item_score(weight, ratings.get(item, {})) for item, _, weight, _ in RUBRIC[group]}
    missing = [item for item, s in scores.items() if s is None]
    unevidenced = [item for item, *_ in RUBRIC[group] if not str(ratings.get(item, {}).get("evidence", "")).strip()]
    total = sum(s for s in scores.values() if s is not None)
    return {"score": None if missing else round(total, 1), "missing": missing, "unevidenced": unevidenced}


def gate_results(review):
    results = []
    for gate, _, _, allow_na in GATES:
        entry = review.get("gates", {}).get(gate, {})
        status, evidence = entry.get("status", "unchecked"), str(entry.get("evidence", "")).strip()
        ok = (status == "pass" or (allow_na and status == "na")) and bool(evidence)
        results.append({"id": gate, "status": status, "ok": ok})
    return results


def judge(review):
    """One detailed reviewer's verdict: approved (approvable), blocked, revise (fix then re-score), incomplete (rating or verification unfinished)."""
    if review.get("schema") != SCHEMA:
        raise ValueError(f"schema is not {SCHEMA}: {review.get('schema')!r}")
    result = {group: group_score(review, group) for group in RUBRIC}
    result["gates"] = gate_results(review)

    def verdict(name, reasons):
        return {"verdict": name, **result, "reasons": reasons}

    critical = review.get("critical")
    critical_known = isinstance(critical, int) and not isinstance(critical, bool) and critical >= 0
    if critical_known and critical > 0:
        return verdict("blocked", [f"{critical} critical defect(s)"])
    failed = [g["id"] for g in result["gates"] if g["status"] == "fail"]
    if failed:
        return verdict("blocked", [f"gate failures {failed}"])

    reasons = []
    groups = [(key.upper(), result[key]) for key in RUBRIC]
    for name, group in groups:
        if group["missing"]:
            reasons.append(f"{name} unrated items {group['missing']}")
        if group["unevidenced"]:
            reasons.append(f"{name} no evidence {group['unevidenced']}")
    if not critical_known or not str(review.get("criticalEvidence", "")).strip():
        reasons.append("no critical-defect review (critical, criticalEvidence)")
    unchecked = [g["id"] for g in result["gates"] if not g["ok"]]
    if unchecked:
        reasons.append(f"unverified gates {unchecked}")
    if reasons:
        return verdict("incomplete", reasons)
    low = [f"{name} {group['score']} < {PASS_SCORE}" for name, group in groups if group["score"] < PASS_SCORE]
    return verdict("revise" if low else "approved", low)


def judge_all(reviews, sha, ci="success"):
    """Judge each reviewer separately; all must pass on the same commit to be approvable. The worst verdict wins.
    ci is the CI conclusion for that commit as checked by the runner. Anything but success blocks regardless of score."""
    per_reviewer, reasons = {}, []
    for review in reviews:
        name = review.get("reviewer")
        if name in per_reviewer:
            reasons.append(f"reviewer {name} has more than one result")
        per_reviewer[name] = judge(review)
        if review.get("git_sha") != sha:
            reasons.append(f"{name} review git_sha {review.get('git_sha')} differs from target commit {sha} (invalid)")
    missing = [name for name in REQUIRED_REVIEWERS if name not in per_reviewer]
    if missing:
        reasons.append(f"missing reviewers {missing}")
    verdicts = {name: result["verdict"] for name, result in per_reviewer.items()}
    if ci != "success":
        reasons.append(f"CI conclusion {ci!r}")
    if ci != "success" or "blocked" in verdicts.values():
        overall = "blocked"
    elif reasons or "incomplete" in verdicts.values():
        overall = "incomplete"
    elif "revise" in verdicts.values():
        overall = "revise"
    else:
        overall = "approved"
    # On disagreement the design agent reads the evidence and re-reviews only the disputed items. A shortfall is never overwritten without evidence.
    return {"verdict": overall, "git_sha": sha, "level": "detailed", "disagreement": len(set(verdicts.values())) > 1,
            "reasons": reasons, "reviewers": per_reviewer}


def _grade():
    return {"type": ["integer", "null"], "minimum": 0, "maximum": 4}


def _strict(properties):
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


def _issue():
    return _strict({"severity": {"type": "string", "enum": ["critical", "major", "minor"]}, "file": {"type": "string"},
                    "line": {"type": ["integer", "null"]}, "principle": {"type": "string"},
                    "evidence": {"type": "string"}, "impact": {"type": "string"}, "fix": {"type": "string"}})


def criteria_ids(count):
    return [f"c{number}" for number in range(1, count + 1)]


def minimal_schema(count):
    """Output of the acceptance-criteria check. For each criterion (c1, c2, ...), whether it was met, with evidence."""
    check = _strict({"status": {"type": "string", "enum": ["pass", "fail", "unknown"]}, "evidence": {"type": "string"}})
    return _strict({"checks": _strict({item: check for item in criteria_ids(count)}),
                    "issues": {"type": "array", "items": _issue()}, "notes": {"type": "string"}})


def judge_minimal(reviews, sha, machine):
    """Minimal review verdict: pass, fail, incomplete. machine holds facts measured by the runner:
    {"hard_fails": [...], "review": [reasons the reviewer was called...], "criteria": [this slice's acceptance criteria...]}.
    If review is empty the slice merges on machine checks alone, so no reviewer result is required. Otherwise every acceptance criterion needs a reviewer pass.
    Slice PRs do not run CI, so no CI conclusion is consulted: the slice check covers tests here, and the base branch PR's CI covers them at the end of the loop."""
    reasons, failed = [], []
    if machine["hard_fails"]:
        failed.append(f"evidence-command hard_fails {machine['hard_fails']}")
    criteria = machine["criteria"] if machine["review"] else []
    names = [review.get("reviewer") for review in reviews]
    for name in MINIMAL_REVIEWERS if criteria else ():
        if name not in names:
            reasons.append(f"missing reviewer {name}")
    for review in reviews:
        name = review.get("reviewer")
        if review.get("schema") != SCHEMA or review.get("git_sha") != sha:
            reasons.append(f"{name} review schema/git_sha does not match target commit {sha} (invalid)")
            continue
        for item, wanted in zip(criteria_ids(len(criteria)), criteria):
            status = review.get("checks", {}).get(item, {}).get("status", "unknown")
            if status == "fail":
                failed.append(f"{name} {item} {wanted[:80]}")
            elif status != "pass":
                reasons.append(f"{name} {item} could not be confirmed: {wanted[:80]}")
    verdict = "fail" if failed else "incomplete" if reasons else "pass"
    return {"verdict": verdict, "git_sha": sha, "level": "minimal", "failed": failed, "reasons": reasons, "machine": machine}


def minimal_text(criteria):
    lines = ["## Acceptance criteria check (per criterion: pass, fail, or unknown, with evidence. Evidence is file and line)"]
    lines += [f"- {item}: {wanted}" for item, wanted in zip(criteria_ids(len(criteria)), criteria)]
    lines.append("Any fail means failure; anything you could not confirm (unknown) means incomplete. Do not give scores.")
    return "\n".join(lines)


def review_schema():
    """Output a reviewer (claude -p --json-schema, codex exec --output-schema) must produce. The runner adds reviewer and git_sha."""
    rating = _strict({"quant": _grade(), "qual": _grade(), "evidence": {"type": "string"}})
    properties = {
        "ratings": _strict({item: rating for items in RUBRIC.values() for item, *_ in items}),
        "critical": {"type": "integer", "minimum": 0}, "criticalEvidence": {"type": "string"},
        "issues": {"type": "array", "items": _issue()}, "notes": {"type": "string"},
    }
    gate = _strict({"status": {"type": "string", "enum": ["pass", "fail", "na", "unchecked"]}, "evidence": {"type": "string"}})
    properties["gates"] = _strict({g: gate for g, *_ in GATES})
    return _strict(properties)


def rubric_text():
    lines = []
    for group, items in RUBRIC.items():
        lines.append(f"## {GROUP_TITLES[group]} (100 points, pass at {PASS_SCORE} or above)")
        lines += [f"- {item} {name} [{weight}] {hint}" for item, name, weight, hint in items]
    lines.append("## Required gates (status: pass|fail|unchecked; na only where marked)")
    lines += [f"- {gate} {name}{' [na allowed]' if allow_na else ''}: {hint}" for gate, name, hint, allow_na in GATES]
    lines.append("Item score = weight x (quant/4 x 0.6 + qual/4 x 0.4). Grades 0-4. Unrated is neither zero nor a pass.")
    lines.append(f"Reviewers {', '.join(REQUIRED_REVIEWERS)} must each pass. After a shortfall, at most {MAX_IMPROVEMENTS} improvement rounds.")
    return "\n".join(lines)


def main(argv):
    parser = argparse.ArgumentParser(description="Detailed review verdict")
    parser.add_argument("reviews", nargs="*", help="per-reviewer scoring result JSON")
    parser.add_argument("--sha", help="target commit; defaults to current HEAD")
    parser.add_argument("--rubric", action="store_true", help="print scoring items, weights, gates")
    args = parser.parse_args(argv)
    if args.rubric:
        print(rubric_text())
        return 0
    if not args.reviews:
        parser.error("review JSON is required")
    sha = args.sha or subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    reviews = []
    for path in args.reviews:
        with open(path, encoding="utf-8") as file:
            reviews.append(json.load(file))
    try:
        result = judge_all(reviews, sha)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] == "approved" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
