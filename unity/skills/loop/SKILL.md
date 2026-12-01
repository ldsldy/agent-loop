---
name: loop
description: Orchestrator procedure that opens one milestone as a loop branch, splits it into slice PRs, and runs it to the end. Use for "루프", "다음 큰 단위", "마일스톤 시작", and when deciding the next action for a loop's slices, review, merge, or cleanup (loop, milestone unit, slice PR, orchestrator).
---

# Loop orchestrator

Pick a milestone unit (one GitHub milestone = one loop branch), split it into slices, hand them to the implementation session one at a time, run checks and reviews, and clean up at the end.
The coordinator session decides only order and cleanup. Pass/fail is decided by machine checks and reviews; product judgment is decided by the user. This plugin is for Unity repositories only.

Repository values live in `.agent-loop/` (`config.json`, `models.json`, `rubric.json`). If they are missing, create them first with the `loop-init` skill.
Project rules (design principles, test rules) are defined by the repository `CLAUDE.md`. Run commands from the repository root. `$L` below is `${CLAUDE_PLUGIN_ROOT}/scripts`.

## Flow

```
pick → (user approval) loop/<name> → design: slice list
     → for each slice in turn: implement → slice check → PR (→loop, no CI) → machine verdict / minimal review → merge
     → when all are merged: loop → base branch PR (the only CI) → detailed review (if short, improvement slices → re-review of the improvements) → the user merges
```

1. **Pick**: run `python -I "$L/orchestrator.py" status` to see what blocks each milestone, then choose with `pick`.
   A milestone can start only when all its open issues are `ready-for-agent` and none is blocked by an open issue outside the milestone (`Blocked by: #N` in the body).
   Do not take issues labeled `human`. If nothing can start, report why it is blocked and stop.
2. **Start**: with the user's approval, create `loop/<name>` from the base branch (if `config.loop_branch_ruleset` exists, turn it off briefly, create the branch, and turn it back on).
   `orchestrator.py start --milestone <number> --branch loop/<name>` creates the state file (`<git common dir>/agent-loop/loop/<name>.json`, shared by all worktrees).
   After that, `orchestrator.py next --unit <name>` tells you the current job and model as JSON. Slice progress is not stored; it is read from the PRs.
3. **Split**: the design session writes the slice list (a JSON array) and loads it with `orchestrator.py plan --unit <name> --slices <file>`. Make slices small enough to PR and review separately.
   For each slice write `id`, `title`, `issues`, `acceptance`, `files`, `complexity` (simple|medium|complex), `depends_on`, and the `kind`, `guards`, `retire` of the "Proof contract" below.
   `files` (files or folders) is used for the machine scope check, and `complexity` for the implementation model and for whether review may be skipped, so write them truthfully.
4. **Implement**: hand slices to the implementation session one at a time with SendMessage. The session re-cuts `task/<loop name>-<slice id>` from `origin/loop/<name>` (`git switch -C`) and implements.
   Before pushing, pass `python -I "$L/slice_check.py"` (the slice check) in that worktree, commit everything exactly as it passed, and open the PR. Write the acceptance criteria in the PR body.
   If a choice comes up that needs a product-behavior decision, stop that slice and ask the user.
5. **Merge**: `bash "$L/pr_chain.sh" <loop name> <PR>` chains: slice check record check → minimal review → merge → branch cleanup → `next` output (the `loop-review` skill).
6. **Cleanup**: if `next` returns cleanup, run `python -I "$L/orchestrator.py" cleanup`.
7. **Detailed review**: when all slices are merged, open the loop → base branch PR and run the detailed review on that PR's CI run (the `loop-review` skill). Pass the state file with `--unit`.
   Record the result with `orchestrator.py record --unit <name> --detailed passed|failed --verdict <verdict.json>`.
   If it falls short, turn the reviewer's issues into improvement slices, load them with `plan --improvement`, and go through 4-5. Later detailed reviews pass the `previous` that `next` gave as `--previous`.
   When the number of improvements reaches `max_improvements` in `rubric.json`, `next` issues stop.
   If the detailed review flags the same kind of issue again across loops, do not just repeat the instruction in prose; make a rule with the `loop-correct` skill.
8. **End**: on pass, tell the user four things: the score and remaining findings; retired tests and their reasons (`retired` in `next`); allowed shape exceptions;
   and the shape change (`python -I "$L/shape.py" report --base origin/<base branch>`: change in file and type counts, new and removed folders; the user judges folders here).
   The user merges into the base branch.

## Proof contract

A slice is done when the slice check has passed everything in the contract the design wrote. The design session writes it for each slice.

| Field | Meaning | What the slice check does |
| --- | --- | --- |
| `kind` | `change` is a slice that changes behavior; `keep` is a slice that preserves behavior (refactoring, cleanup, asset moves). If mixed, split the slice | For `change`, it puts this slice's tests on the pre-implementation code and runs once more. They must fail or fail to compile there (a test that passes even before the implementation proves nothing) |
| `guards` | Existing test files that must still pass unmodified after this slice | Runs them together. Touching them fails the check |
| `retire` | Existing test files this slice may rewrite or delete, with reasons `{path: reason}` | Modifying or deleting an existing test not listed here fails the check |
| `allow` (optional) | Exceptions to the shape rules, with reasons `{target: reason}`. A target is a type name, type.member, file path, or folder name | Lets that target's shape violation pass and records it |

- **Set up as guards only tests that check behavior through the public entry point.** A guard that looks inside internal structure would block refactoring.
- **Decide retired tests at design time.** The reason is one of two: it was tied to a structure that will be removed or changed, or the spec changed that behavior. The criterion for judging is the test rules in the repository `CLAUDE.md`.
- **If a test not in the plan blocks you during implementation, stop.** The implementation session must not keep the old structure to make the test pass, and must not quietly edit the test.
  The coordinator session judges, by `CLAUDE.md`, whether that test caught a real regression or was tied to the old structure. If it depends on the old structure, add it with a reason to that slice's `retire` in the state file and let work continue.
  If it means changing behavior the spec defined, ask the user.
- **Stop budget**: if the slice check fails three times on the same slice, do not loop further. When the implementation session reports the failure, the coordinator session looks at the cause, decides a direction, and reopens it with `--again`.

## Shape rules

`shape.py` applies them to files and types a slice newly creates; its messages say how to fix each violation. The design session writes `files` to fit them. Existing code is brought into line with the `loop-refactor` skill.

- New `.cs` files exist only if the design listed them in the slice's `files`.
- Folders are role under area, within `config.shape` (depth and folder names).
- Judgment, not checked by the machine: one class per file; gather variants of the same thing into a base class; use interfaces only for capabilities that cut across unrelated class hierarchies.

## Line lint

The rules in `.agent-loop/lint.json` apply to lines a slice adds. A lint exception is the user's call: a PR to the base branch that adds it to the rule's `allow`, then bring the loop branch up to date with the base branch. A slice's `allow` does not apply to lint.
A new comment is only one line `// WHY: <reason>` for what the code cannot show; do not explain a workaround in a comment, fix the root cause.

## Where to ask the user and stop

Starting a milestone unit, product-behavior choices (including a test ruling that changes behavior the spec defined), merging a PR whose review was skipped, line-lint exceptions, merging into the base branch, and falling short past the improvement limit.
Do not stop anywhere else. A loop runs from start approval to the detailed review report with no user turn.

## Session operation

The Desktop app cannot open a new session in a turn started by an automatic event (another session's report, a background completion). So **open sessions in the start-approval turn, which is a user turn.**

- Write everything the user reads in Korean: PR titles, bodies and comments, issues, commit messages, and reports to the user. Agent-facing material (prompts, slice lists, state files, notes between sessions) is English.
- **What to open**: one design session and one implementation session (`use_worktree`, `source_branch: loop/<name>`). The implementation session briefing is "wait until the coordinator session's message".
  Keep only one implementation session. A Unity project can have only one Unity open at a time and every worktree must rebuild `Library`, so slices run one after another.
- **Starting a slice**: when `next` returns implement, send that session via SendMessage the slice id, the state file location, the design notes,
  and `git fetch origin && git switch -C task/<loop name>-<slice id> origin/loop/<name>`.
  If the model `next` gave differs from the session's current model, change it with `set_session_model` before sending. If it cannot be changed, proceed as is and note it in a PR comment.
- **Between slices**: when a slice PR merges, clear the implementation session with `clear_session` before sending the next slice. A slice's state is in git and the state file, so nothing is lost.
  If refused, proceed as is.
- **Chaining the merge**: run `pr_chain.sh` in the background, and when it ends read the output and send the next slice in the same turn.
  On `slice-check=missing` or `minimal=fail`, send the reason from the PR comment to the implementation session to fix, and when the fix commit arrives, run it again (review is separate per commit).
  If the reviewer returns unknown for lack of permission, the coordinator session checks it directly and corrects it with evidence.
- The coordinator session's checkout becomes detached during the detailed review. When it ends, return to `loop/<name>` and run `git pull --ff-only`.
- Archive finished sessions (design after plan, implementation at the end of the loop).
