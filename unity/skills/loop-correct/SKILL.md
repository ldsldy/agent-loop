---
name: loop-correct
description: When correcting the agent, turn the correction into a machine rule, not prose. Block a new anti-pattern with lint first, then clear the old violations with a cleanup loop. Use for "이렇게 하지 마", "또 이랬네", "교정", "안티패턴", "린트 규칙 추가", and when the detailed review repeats the same finding (correction, anti-pattern, lint rule).
---

# Correction starts with lint

A bad loop keeps producing bad results. Agents miss prose in `CLAUDE.md`, and review catches things late. So each correction is fixed into the codebase in the order below. Write everything the user reads in Korean.
Block the new first (a rule PR). Clear the old afterward (a cleanup loop). Do not swap the order. If new ones keep appearing while you clear, it never ends.

## 1. Write the correction as one sentence and an example

What is wrong, why, and what to do instead. Get one line of bad code and one line of fixed code that actually came from the user's words or a review finding.
If the reason is the user's judgment, copy the user's words as they are. Do not widen it by guessing. One rule per correction.

## 2. Choose where it goes

Put it in the first place that fits, from the top.

| What the correction looks at | Where it goes | Example |
| --- | --- | --- |
| A pattern visible on one line | A `.agent-loop/lint.json` rule (`lint_rules.py`) | Suppressing a warning, calling a forbidden API, leftover debug output |
| The shape of a new file or type | The plugin's shape rules (`shape.py`). Open an issue in the plugin repository | A file holding only one type, an interface with a single implementation |
| Relations across files | `hard_fails` of the repository's evidence-command tool (`config.evidence`) | Assembly circular references, references that call the layers backwards |
| Judgment a machine cannot see | `CLAUDE.md` with a failing example, and a rubric item | Details of acceptance criteria, whether a name says what it means |

Do not leave in prose what can be written as a line pattern. Use prose only when a machine cannot see it.

## 3. Write the line lint rule

Add one to `rules` in `.agent-loop/lint.json`.

```json
{
  "id": "no-warning-suppression",
  "why": "User correction: do not suppress warnings; fix the cause",
  "globs": ["*.cs"],
  "pattern": "#pragma\\s+warning\\s+disable",
  "message": "Do not suppress warnings. Fix the cause of the warning",
  "bad": "#pragma warning disable CS0618",
  "good": "client.Send(message);"
}
```

- `pattern` is a regex applied to a single line. It also sees inside comments and strings. If there are many false positives, narrow the pattern. Do not make people use many exceptions.
- `*` in `globs` also matches `/`. If you must exclude tests, use a glob that matches only code folders (such as `src/*.cs`).
- Places to keep on purpose go inside the rule as `"allow": {"path glob": "reason"}`. The user decides exceptions. The slice check and CI see the same exceptions.
- `"in": "comments"` applies the pattern only to the comment part of a line (`//...` or `/*...`; string literals are skipped). Use it for rules about comments.
- `bad` and `good` are the real code from step 1. Every time it runs, `lint_rules.py` first checks that `bad` is caught and `good` is not, and stops if not.

Verify. From the repository root:

```bash
python -I .github/scripts/lint_rules.py audit      # whether the rule hits its own examples, and how many old violations there are
```

Open a few of the locations from `audit` and check they are not false positives. If they are, fix the pattern.

## 4. Block the new with a rule PR

Open a PR containing only the rule against the base branch (do not include code that fixes the old violations). Write the correction reason and the `audit` count in the PR body.
The user merges it. After it merges, the slice check and the base-branch PR CI block newly added lines.

## 5. Clear the old

If `audit` shows 0, you are done. Otherwise plan a cleanup loop with the `loop-refactor` skill. The starting point is the list from `lint_rules.py audit --json`.
Write the acceptance criteria so a machine can check them, such as "the count for this rule in `audit` becomes 0". Decide with the user the places to keep on purpose and put them in the rule's `allow`.

## 6. Shorten the prose

If the same content is in `CLAUDE.md` or a skill as prose, shorten it to one line saying it moved to a rule, or delete it. Do not keep the same rule in two places.

## What not to do

- Do not fix old code in the rule PR to fit the rule. Verify blocking and clearing separately.
- The implementation session does not edit `lint.json`. If flagged, it fixes the code, or stops and asks the coordinator session for an exception (the user decides it via the rule's `allow`).
- Code that only slightly changes the pattern to dodge a violation (spacing, aliasing) is evasion. When you see it, widen the rule and treat it as a correction.
