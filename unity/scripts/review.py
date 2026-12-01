"""Quality review runner. Reviewers get the same commit and the same material, and score at the same time without seeing each other's results.

    # Minimal review: every slice PR. The machine guards the merge door; only slices that are expensive to catch late get one reviewer checking that slice's acceptance criteria against the diff.
    python -I review.py --level minimal --base origin/loop/<name> --pr <number> [--unit <state file>]
    # Detailed review: when a milestone unit (loop branch) is done and the loop -> base branch PR is open. Check out that PR commit and use that PR's CI.
    python -I review.py --level detailed --base origin/<base branch> --ci-run <run id> --spec <spec issue numbers...>

Refuses if there are uncommitted changes (a review is tied to one commit). Changes that do not touch the review paths (config.review_paths) are skipped.
Results are left in ci-results/quality/<first 7 of sha>-<level>/ as per-reviewer JSON and logs plus verdict.json. quality_gate.py makes the verdict.
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quality_gate as qg  # noqa: E402
import shape  # noqa: E402
import unit as units  # noqa: E402
from loopconfig import CONFIG, MODELS, ROOT, effort  # noqa: E402
from scope import REVIEW_PATHS, is_test, touches_review  # noqa: E402

TIMEOUT_S = 1800
CONTEXT_FILES = tuple(CONFIG["context_files"])
CONTEXT_LIMIT = 400_000  # characters
LEVELS = MODELS["review"]


def changed_rows(base, sha):
    """(status letter, paths) of changed files. A rename gives both the old and new path (same as previous_filename in the CI changes job)."""
    rows = [line.split("\t") for line in git("diff", "--name-status", "-M", f"{base}...{sha}").splitlines()]
    return [(row[0][0], row[1:]) for row in rows]


def changed_paths(base, sha):
    return [path for _, paths in changed_rows(base, sha) for path in paths]


def outside_declared(rows, piece):
    """Changed non-test files outside the slice's files (files or folders). Unity .meta follows its paired file."""
    declared = [entry.rstrip("/") for entry in piece["files"]]
    paths = dict.fromkeys(path.removesuffix(".meta") for _, row in rows for path in row if not is_test(path))
    return [path for path in paths if not any(path == entry or path.startswith(entry + "/") for entry in declared)]


def machine_facts(rows, piece, dependents, hard_fails):
    """What the machine decides in minimal review: the evidence commands' hard_fails, the reasons to call a reviewer, and the acceptance criteria to check.
    A reviewer is called only for slices that are expensive to catch late: depended on, complex, or touching files outside those declared."""
    if piece is None:
        return {"hard_fails": hard_fails, "review": ["could not find this PR's slice in the state file"], "criteria": ["all acceptance criteria written in the PR body"]}
    review = []
    if dependents:
        review.append(f"other slices depend on it ({', '.join(dependents)})")
    if piece["complexity"] == "complex":
        review.append("it is a complex slice")
    outside = outside_declared(rows, piece)
    if outside:
        review.append(f"touched files outside those declared ({', '.join(outside[:5])})")
    return {"hard_fails": hard_fails, "review": review, "criteria": list(piece["acceptance"])}


def load_state(state_path):
    with open(state_path, encoding="utf-8") as file:
        return json.load(file)


def slice_of(state_path, branch):
    """(slice, ids of slices depending on it) for this PR branch from the state file. (None, []) if no state file was given or the slice is missing."""
    if not state_path:
        return None, []
    state = load_state(state_path)
    piece = next((piece for piece in state["slices"] if units.task_branch(state, piece) == branch), None)
    if piece is None:
        return None, []
    return piece, [other["id"] for other in state["slices"] if piece["id"] in other["depends_on"]]


def loop_parts(state_path, base):
    """Detailed review material: per-slice acceptance criteria (with retired tests and allowed shape exceptions) and the shape change since the base branch."""
    parts = []
    if state_path:
        lines = []
        for piece in load_state(state_path)["slices"]:
            lines.append(f"#### {piece['id']} {piece['title']} ({piece['kind']})")
            lines += [f"- {wanted}" for wanted in piece["acceptance"]]
            lines += [f"- retired test {path}: {why}" for path, why in piece["retire"].items()]
            lines += [f"- allowed shape exception {subject}: {why}" for subject, why in piece.get("allow", {}).items()]
        parts.append("### Per-slice acceptance criteria (check against the diff)\n" + "\n".join(lines))
    parts.append(f"### Shape change ({base} -> this commit, C# excluding tests)\n" + "\n".join(shape.report(ROOT, base, CONFIG["shape"], is_test)))
    return parts


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def claude_command(level, schema, schema_path, tmp):
    section = LEVELS[level]
    tools = ["Read", "Grep", "Glob", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)"]
    if level == "minimal":  # read the issues the acceptance criteria point to
        tools.append("Bash(gh issue view:*)")
    me = section["reviewers"]["claude"]
    return ["claude", "-p", "--model", me["model"], "--effort", effort(me),
            "--output-format", "json", "--json-schema", json.dumps(schema, ensure_ascii=False), "--allowedTools", *tools]


def read_claude(tmp):
    with open(os.path.join(tmp, "claude.stdout"), encoding="utf-8") as file:
        return json.load(file)["structured_output"]


def codex_command(level, schema, schema_path, tmp):
    # The default model in user settings is rejected on a ChatGPT account, so pin the model and do not read user settings (MCP etc.).
    # On this PC the Codex sandbox cannot launch commands (read-only: policy denied, elevated: CryptUnprotectData fails), so the material is given in the prompt.
    me = LEVELS[level]["reviewers"]["codex"]
    return ["codex", "exec", "-m", me["model"], "-c", f'model_reasoning_effort="{effort(me)}"', "-s", "read-only", "--ephemeral", "--ignore-user-config", "--color", "never",
            "-C", ROOT, "--output-schema", schema_path, "-o", os.path.join(tmp, "codex.out"), "-"]


def read_codex(tmp):
    with open(os.path.join(tmp, "codex.out"), encoding="utf-8") as file:
        return json.load(file)


# reviewer name -> (command, output reader)
REVIEWERS = {"claude": (claude_command, read_claude), "codex": (codex_command, read_codex)}
LEVEL_REVIEWERS = {level: tuple(section["reviewers"]) for level, section in LEVELS.items()}
assert all(set(names) <= set(REVIEWERS) for names in LEVEL_REVIEWERS.values()), "a reviewer has no command"


def gh(args, tries=3):
    """Call gh, retrying because the GitHub API sometimes fails momentarily."""
    for attempt in range(tries):
        done = subprocess.run(["gh", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        if done.returncode == 0:
            return done.stdout
        time.sleep(3 * (attempt + 1))
    sys.exit(f"gh {' '.join(args)} failed: {done.stderr.strip()[:300]}")


RESULTS_ARTIFACT = CONFIG["ci"]["results_artifact"]
RESULT_FILES = tuple(CONFIG["ci"]["result_files"])


def latest_artifact(artifacts, name):
    """The most recently created artifact of that name. A re-run CI uploads under the same name each attempt, so old attempts' artifacts remain. None if absent."""
    matches = [a for a in artifacts if a["name"] == name and not a.get("expired")]
    return max(matches, key=lambda a: a["created_at"], default=None)


def ci_run(run_id, sha):
    """Check that the CI run belongs to this commit and return (conclusion, test result summary)."""
    run = json.loads(gh(["run", "view", str(run_id), "--json", "headSha,conclusion,url"]))
    if run["headSha"] != sha:
        sys.exit(f"CI run {run_id} is for commit {run['headSha'][:7]} (target {sha[:7]}).")
    lines = [f"CI run {run_id} ({run['url']}): {run['conclusion']}"]
    artifacts = json.loads(gh(["api", f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/artifacts?per_page=100"]))["artifacts"]
    artifact = latest_artifact(artifacts, RESULTS_ARTIFACT)
    with tempfile.TemporaryDirectory() as tmp:
        downloaded = artifact is not None and subprocess.run(
            ["gh", "api", artifact["archive_download_url"]], cwd=ROOT, capture_output=True)
        if downloaded and downloaded.returncode == 0:
            with zipfile.ZipFile(io.BytesIO(downloaded.stdout)) as archive:
                archive.extractall(tmp)
        for name in RESULT_FILES:
            path = os.path.join(tmp, name)
            if downloaded and downloaded.returncode == 0 and os.path.exists(path):
                lines.append(f"{name}: {test_summary(ET.parse(path).getroot())}")
            else:
                lines.append(f"{name}: none (the test job was skipped or the result was not received)")
    return run["conclusion"], "\n".join(lines)


def counts(node):
    return f"passed {node.get('passed')}/{node.get('total')}, failed {node.get('failed')}, skipped {node.get('skipped')}"


def test_summary(root):
    """Pass counts from NUnit results: overall, per assembly, per fixture. Lets the reviewer confirm by name which tests ran."""
    lines = [f"{root.get('result')} {counts(root)}"]
    for assembly in root.iter("test-suite"):
        if assembly.get("type") != "Assembly":
            continue
        lines.append(f"- {assembly.get('name')}: {counts(assembly)}")
        lines += [f"  - {fixture.get('name')}: {counts(fixture)}"
                  for fixture in assembly.iter("test-suite") if fixture.get("type") == "TestFixture"]
    return "\n".join(lines)


def spec_part(numbers):
    """Spec issue bodies. The grounds on which the reviewer judges whether behavior matches the spec (Codex cannot use gh)."""
    parts = []
    for number in numbers:
        issue = json.loads(gh(["issue", "view", str(number), "--json", "number,title,body"]))
        parts.append(f"### spec #{issue['number']} {issue['title']}\n{issue['body']}")
    return parts


def evidence_part(base, sha):
    """Put each config.evidence command's output into the review material and collect hard_fails -> (material parts, hard_fails).
    Commands run at the repo root with {base}, {sha}, {tree} in their arguments substituted ({tree}: the target commit unpacked, no untracked files).
    If the output is a JSON object, its hard_fails fail the review. A non-zero exit stops it."""
    commands = CONFIG["evidence"]
    parts, hard_fails = [], []
    if not commands:
        return parts, hard_fails
    with tempfile.TemporaryDirectory() as tree:
        archive = subprocess.run(["git", "archive", "--format=tar", sha], cwd=ROOT, capture_output=True, check=True).stdout
        tarfile.open(fileobj=io.BytesIO(archive)).extractall(tree, filter="data")
        for item in commands:
            cmd = [arg.replace("{base}", base).replace("{sha}", sha).replace("{tree}", tree) for arg in item["cmd"]]
            if cmd[0] == "python":
                cmd[0] = sys.executable
            done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            if done.returncode != 0:
                sys.exit(f"evidence command {item['title']} failed (exit {done.returncode}): {done.stderr.strip()[:300]}")
            out = done.stdout.strip()
            try:
                data = json.loads(out)
            except ValueError:
                data = None
            if isinstance(data, dict):
                hard_fails += [f"{item['title']}: {fail}" for fail in data.get("hard_fails", [])]
                out = json.dumps(data, ensure_ascii=False, indent=2)
            parts.append(f"### {item['title']}\n{out}")
    return parts, hard_fails


SCORING = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "scoring.md")


def rule_files(sha, scoring=True):
    """Full text of the plugin scoring rules and the repo rules documents (config.context_files, target commit as is). Minimal review gives no scores, so it skips the scoring rules."""
    parts = []
    if scoring:
        with open(SCORING, encoding="utf-8") as file:
            parts.append(f"### Scoring rules (agent-loop references/scoring.md)\n{file.read()}")
    return parts + [f"### {path} (commit {sha[:7]})\n{git('show', f'{sha}:{path}')}" for path in CONTEXT_FILES]


# Files whose review diff carries only stats instead of the body: data, assets, tools, docs, and tests. Big data files exceed the material limit,
# and test results come from the CI artifact (detailed) or the slice check (minimal).
DATA_GLOBS = (*CONFIG["stats_only_globs"], *CONFIG["asset_globs"], *CONFIG["test_globs"])


# Folders whose body is carried regardless of extension (dependencies, build settings). Stats cannot judge them.
FULL_DIFF_DIRS = tuple(CONFIG["full_diff_dirs"])


def diff_part(base, sha):
    """The diff in the review material. Files matching DATA_GLOBS carry only stats instead of the body."""
    commits = f"{base}...{sha}"
    full = [f":(exclude){folder}" for folder in FULL_DIFF_DIRS]
    excludes = [f":(exclude){glob}" for glob in DATA_GLOBS]
    parts = [f"### git diff {commits} (excluding data and asset files and {', '.join(FULL_DIFF_DIRS)})\n{git('diff', commits, '--', '.', *full, *excludes)}"]
    settings = git("diff", commits, "--", *FULL_DIFF_DIRS)
    if settings:
        parts.append(f"### git diff {commits} -- {' '.join(FULL_DIFF_DIRS)} (full body)\n{settings}")
    stat = git("diff", "--stat=200", commits, "--", *DATA_GLOBS, *full)
    if stat:
        parts.append(f"### Change stats for data and asset files (body omitted: {', '.join(DATA_GLOBS)})\n{stat}")
    return parts


def previous_reviews(verdict_path):
    """(commit, {reviewer: scoring}) of the previous detailed review. Lets the re-review after an improvement continue from each reviewer's own previous scoring."""
    with open(verdict_path, encoding="utf-8") as file:
        sha = json.load(file)["git_sha"]
    reviews = {}
    for name in LEVEL_REVIEWERS["detailed"]:
        path = os.path.join(os.path.dirname(verdict_path), f"{name}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as file:
                reviews[name] = json.load(file)
    return sha, reviews


def context(base, sha, evidence, pr_text, level, specs=(), earlier=None, extra=()):
    """Material given to the reviewer. Codex cannot run commands in this PC's sandbox, so what it needs is included.
    earlier is (previous review commit, this reviewer's previous scoring); if present, the diff carries only what came after that commit."""
    minimal = level == "minimal"
    parts = rule_files(sha, scoring=not minimal)
    if pr_text:
        parts.append(f"### PR body (this slice's scope and acceptance criteria)\n{pr_text}")
    parts += spec_part(specs)
    parts += evidence
    parts += extra
    if earlier:
        base = earlier[0]
        parts.append(f"### Previous scoring (result from reviewing the whole change up to commit {base[:7]})\n{json.dumps(earlier[1], ensure_ascii=False, indent=1)}")
    parts.append(f"### git log {base}..{sha}\n{git('log', '--format=%h %s', f'{base}..{sha}')}")
    parts += diff_part(base, sha)
    text = "\n\n".join(parts)
    if len(text) > CONTEXT_LIMIT:
        sys.exit(f"The review material is {len(text)} characters, over the limit of {CONTEXT_LIMIT}. Split the change.")
    return text


# The "CI results" slot of the minimal review prompt. Slice PRs do not run CI.
MINIMAL_EVIDENCE = ("Slice PRs do not run CI. Instead the slice check (slice_check.py) ran the compile and the tests this slice created or changed on this commit's tree, "
                    "and a commit with no pass record is blocked before this review (pr_chain.sh). Do not question whether tests ran. "
                    "Evidence for the full test suite comes from the CI of the base branch PR at the end of the loop.")


INCREMENTAL = ("This is a re-review of the improvement after a detailed review fell short. The \"Previous scoring\" in the review material is the result this same reviewer gave after seeing the whole change up to the previous commit, "
               "and the diff holds only the improvement after that. Check whether each previous issue was fixed, then re-issue the whole rubric, changing only the grades and gates of items the improvement affected. "
               "For unaffected items, carry over the previous values and evidence as is. Record unfixed findings and newly arisen problems in issues. ")


def prompt(level, sha, evidence, material, machine=None, incremental=False):
    if level == "minimal":
        task = ("This is an acceptance-criteria check for one slice PR. For each criterion, check only that the diff meets it as written (including numeric values in UXML and USS). Do not look at structure or scope. "
                "That is the job of the machine checks and the detailed review at the end of the loop. The sources of the criteria are the list below, the PR body in the review material, and the issues that body points to. "
                "Write each problem in issues as file and line, violated principle, evidence, impact, and suggested fix. "
                f"Do not ask a human (non-interactive). Why this slice is being reviewed: {'; '.join(machine['review'])}.\n\n"
                f"{qg.minimal_text(machine['criteria'])}")
    else:
        task = (f"{qg.rubric_text()}\n\nThis is the detailed review of the whole milestone unit (loop branch). Score every rubric group and the required gates by the \"Scoring rules\" document in the review material. "
                f"Editor code (config.editor_globs) is: {', '.join(CONFIG['editor_globs'])}. " + (INCREMENTAL if incremental else ""))
    return f"""You are an independent reviewer of this repository. Do not modify files. Do not look for or read other reviewers' results (do not open ci-results/).

Target: commit {sha}. The rules documents and the changes are in the "Review material" below. If your tools can read more of the repository, you may.
If a tool run fails, do not guess its content. Take evidence only from the review material or from command results that actually succeeded.
Write everything, including all JSON string fields (issues, evidence, notes), in English. Output exactly the given JSON schema.

{task}

CI results:
{evidence}

## Review material
{material}"""


def run_reviewers(level, schema, texts, tmp):
    """Run reviewers concurrently. texts is {reviewer: prompt}."""
    schema_path = os.path.join(tmp, "schema.json")
    with open(schema_path, "w", encoding="utf-8") as file:
        json.dump(schema, file, ensure_ascii=False)
    processes = {}
    for name in LEVEL_REVIEWERS[level]:  # launch concurrently so all start before any result exists
        files = [open(os.path.join(tmp, f"{name}.{kind}"), "w", encoding="utf-8") for kind in ("stdout", "log")]
        process = subprocess.Popen(REVIEWERS[name][0](level, schema, schema_path, tmp), cwd=ROOT, stdin=subprocess.PIPE,
                                   stdout=files[0], stderr=files[1], text=True, encoding="utf-8")
        process.stdin.write(texts[name])
        process.stdin.close()
        processes[name] = (process, files)
    outputs = {}
    for name, (process, files) in processes.items():
        try:
            process.wait(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for file in files:
            file.close()
        try:
            outputs[name] = REVIEWERS[name][1](tmp)
        except (OSError, ValueError, KeyError, TypeError):
            outputs[name] = None  # a reviewer whose output could not be read is treated as absent, so the verdict is incomplete
    return outputs


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def main(argv):
    parser = argparse.ArgumentParser(description="Quality review (minimal, detailed)")
    parser.add_argument("--level", choices=("minimal", "detailed"), required=True)
    parser.add_argument("--base", required=True, help="comparison base. minimal: origin/loop/<name>, detailed: origin/<base branch>")
    parser.add_argument("--ci-run", help="detailed review: CI run id of the loop -> base branch PR commit (required). Not used by minimal review")
    parser.add_argument("--pr", help="PR number to review at minimal level (its body's acceptance criteria go to the reviewer)")
    parser.add_argument("--unit", help="milestone unit state file. Minimal review reads this PR slice's acceptance criteria and whether to call a reviewer from it; detailed review reads the per-slice acceptance criteria")
    parser.add_argument("--previous", help="detailed review: verdict.json of the previous detailed review, for a re-review after an improvement. Each reviewer gets only its own previous scoring and the diff after it")
    parser.add_argument("--spec", type=int, nargs="+", default=[], help="spec issue numbers the change follows (bodies go into the review material). Required for detailed review: every spec the loop handled")
    args = parser.parse_args(argv)
    if args.level == "minimal" and not args.pr:
        parser.error("minimal review requires --pr")
    if args.level == "detailed" and not args.spec:
        parser.error("detailed review requires --spec <spec issue numbers...>")
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("There are uncommitted changes. A review targets one commit.")
    sha = git("rev-parse", "HEAD")
    out_dir = os.path.join(ROOT, "ci-results", "quality", f"{sha[:7]}-{args.level}")
    os.makedirs(out_dir, exist_ok=True)

    changed = changed_paths(args.base, sha)
    if not touches_review(changed):
        verdict = {"verdict": "skipped", "git_sha": sha, "level": args.level,
                   "reasons": [f"no change under the review paths ({', '.join(REVIEW_PATHS)})"], "changed": changed}
        write_json(os.path.join(out_dir, "verdict.json"), verdict)
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
        return 0

    if args.level == "detailed":
        if not args.ci_run:
            parser.error("detailed review requires the CI run id (--ci-run) of the loop -> base branch PR")
        conclusion, evidence = ci_run(args.ci_run, sha)
    else:
        conclusion, evidence = None, MINIMAL_EVIDENCE
    evidence_parts, hard_fails = evidence_part(args.base, sha)
    pr_text, machine = "", None
    if args.pr:
        pr = json.loads(gh(["pr", "view", args.pr, "--json", "title,body,headRefName"]))
        pr_text = f"{pr['title']}\n\n{pr['body']}"
        machine = machine_facts(changed_rows(args.base, sha), *slice_of(args.unit, pr["headRefName"]), hard_fails)
    minimal = args.level == "minimal"
    # Do not call reviewers for a slice with no reason to, or when the evidence commands already failed it.
    ask = not minimal or (machine["review"] and not hard_fails)
    extra = [] if minimal else loop_parts(args.unit, args.base)
    reviews = []
    # During review, keep results in a temp folder outside the repo (so reviewers cannot read each other's results).
    with tempfile.TemporaryDirectory() as tmp:
        outputs = {}
        if ask:
            schema = qg.minimal_schema(len(machine["criteria"])) if minimal else qg.review_schema()
            before, earlier = previous_reviews(args.previous) if args.previous else (None, {})
            texts = {}
            for name in LEVEL_REVIEWERS[args.level]:  # a reviewer with no previous scoring gets the full diff
                mine = (before, earlier[name]) if name in earlier else None
                material = context(args.base, sha, evidence_parts, pr_text, args.level, specs=args.spec, earlier=mine, extra=extra)
                texts[name] = prompt(args.level, sha, evidence, material, machine, incremental=bool(mine))
            outputs = run_reviewers(args.level, schema, texts, tmp)
        for name, data in outputs.items():
            for kind in ("stdout", "log"):
                shutil.copy(os.path.join(tmp, f"{name}.{kind}"), out_dir)
            if data is None:
                print(f"{name}: could not read output (log {os.path.join(out_dir, name + '.log')})")
                continue
            review = {"schema": qg.SCHEMA, "reviewer": name, "git_sha": sha, "level": args.level, **data}
            write_json(os.path.join(out_dir, f"{name}.json"), review)
            reviews.append(review)

    if args.level == "minimal":
        verdict = qg.judge_minimal(reviews, sha, machine)
        summary = {key: verdict[key] for key in ("verdict", "failed", "reasons", "machine")}
        passed = verdict["verdict"] == "pass"
    else:
        verdict = qg.judge_all(reviews, sha, conclusion)
        summary = {"verdict": verdict["verdict"], "reasons": verdict["reasons"],
                   "reviewers": {name: {"verdict": r["verdict"], "A": r["a"]["score"], "B": r["b"]["score"]}
                                 for name, r in verdict["reviewers"].items()}}
        passed = verdict["verdict"] == "approved"
    write_json(os.path.join(out_dir, "verdict.json"), verdict)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Result: {out_dir}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
