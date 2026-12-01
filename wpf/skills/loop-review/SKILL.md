---
name: loop-review
description: Quality review procedure for the loop. Use for the slice check, the minimal review of a slice PR, the detailed review at the end of a loop, and when re-issuing a review verdict or reading result files (slice check, minimal review, detailed review, review verdict).
---

# Loop quality review

Machines decide what a machine can decide; reviewers look only at what needs judgment. Write everything the user reads in Korean.
Items, points, gates, pass score, and improvement limit are set by the repository's `.agent-loop/rubric.json`; reviewers and models are set by `.agent-loop/models.json`.
`$L` below is `${CLAUDE_PLUGIN_ROOT}/scripts`. View the rubric with `python -I "$L/quality_gate.py" --rubric`.

| Stage | When | Who | Pass |
| --- | --- | --- | --- |
| **Slice check** | Before push, in the implementation worktree | `slice_check.py` (`dotnet build`, `dotnet test`) | Proof contract, shape rules, and line lint (the `loop` skill) |
| **Minimal review** | Every slice PR (no CI) | Machine. Only slices that are expensive to catch late get one `review.minimal` reviewer | No evidence-command `hard_fails`; if a reviewer was called, all acceptance criteria are pass |
| **Detailed review** | After all slices are merged | All `review.detailed` reviewers | Each reviewer at or above `pass_score` per group, 0 critical defects, gates pass |

## Slice check

```bash
python -I "$L/slice_check.py"      # in the worktree of the task/<loop>-<slice> branch
```

What it checks and when to stop are the "Proof contract", "Shape rules", and "Line lint" of the `loop` skill. Its failure messages say how to fix each item.

## Minimal review

```bash
python -I "$L/review.py" --level minimal --base origin/loop/<name> --pr <number> --unit <state file>
```

Check out the latest commit of the PR branch and run it. Normally `pr_chain.sh` runs it in a dedicated worktree (`.claude/worktrees/review`).

- The merge gate for a slice is kept by the machine. The slice check record and the evidence commands' `hard_fails` are all of it.
- Call a reviewer only for slices that are expensive to catch late: a slice other slices depend on, a `complex` slice, and a slice that touched anything outside its declared `files`.
- A reviewer does exactly one thing: check the slice's acceptance criteria against the diff. For each criterion (c1, c2, ...) it reports pass, fail, or unknown with evidence.
  Any fail fails the review; any unknown leaves it incomplete. It does not look at structure or scope.
- Acceptance criteria of slices that got no reviewer are checked by the detailed review at the end of the loop.
- A slice PR that changes only tests and assets (`config.test_globs`, `config.asset_globs`) merges without review; the slice check still runs. A change with nothing under `config.review_paths` other than assets is not reviewed (`skipped`); the user merges it after looking.

## Detailed review

```bash
gh pr create --base <base branch> --head loop/<name> ...                 # CI runs
gh run list --branch loop/<name> -L 1 --json databaseId,headSha,conclusion   # run id for that PR commit
git switch --detach origin/loop/<name>
python -I "$L/review.py" --level detailed --base origin/<base branch> --ci-run <run id> --spec <spec issue numbers...> --unit <state file> [--previous <previous verdict.json>]
```

- It reads each slice's acceptance criteria from the state file given with `--unit`, includes them in the material, and the reviewer checks them against the diff one by one (the acceptance-criteria check gate). The shape-change numbers are included too.
- Pass every spec issue the loop dealt with in `--spec`. Its body is the basis for whether behavior matches the spec.
- The diff includes only code and the bodies under `config.full_diff_dirs`; files in `config.stats_only_globs` and tests contribute statistics only. The basis for tests is the CI artifact (`config.ci`).
- The output of the `config.evidence` commands is also included in the material. Project-specific checks (dependency graph, package security, etc.) come in here.
- A re-review after improvement slices passes `--previous`. Each reviewer receives only its own previous scoring and the diff since then, and reissues the whole rubric. The full diff is not loaded again.
- If it falls short, make improvement slices from the reviewer's issues (step 7 of the `loop` skill). If past the limit, stop and report the score and remaining findings to the user.
- If the review material exceeds the limit (`CONTEXT_LIMIT`), the runner stops. Then decide with the user how to split the review.

## Result files

`ci-results/quality/<first 7 of sha>-<minimal|detailed>/` holds each reviewer's JSON (schema `agent-loop-quality-v1`), logs, and `verdict.json`.
The minimal review's `verdict.json` holds in `machine` the reason a reviewer was called (`review`; if empty, merged on machine checks alone) and the acceptance criteria it checked (`criteria`).
To reissue only the detailed review verdict, run `python -I "$L/quality_gate.py" <reviewer>.json ... --sha <commit>`.
A review whose `git_sha` differs from the target commit is invalid. A false positive can be corrected with evidence.

## What to write

Slice PR body: the issues covered, scope, acceptance criteria.
Detailed review report: final verdict, per-reviewer group scores, disagreements, each gate's status and evidence, number of critical defects, number of improvements, remaining findings.
