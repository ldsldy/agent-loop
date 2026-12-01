# Scoring rules

The review runner (`review.py`) puts this document at the very top of a detailed reviewer's review material. Items, weights, and gates are in the repo's `.agent-loop/rubric.json`,
and the rubric in the review material is that content. The design principles and test rules that serve as the standard are in the repo rules document (usually `CLAUDE.md`) included with the review material.

## Detailed review scoring

- For each item, write a quantitative grade, a qualitative grade (0-4), and evidence. Evidence must be verifiable: file:line, a test name, or a run result.
  4 met, 3 mostly, 2 partly, 1 weak, 0 not met. Leave quant and qual null for items you could not confirm. Unrated is neither zero nor a pass.
- For items the change does not touch, score "no regression" with evidence (CI passed, change scope). Do not give a 4 without evidence.
- Start from subtraction. First look for types, layers, files, or parameters the change could delete, merge, or inline, and record them in issues. The "Shape change" numbers in the review material are evidence too. Suggest splitting or abstracting only when the same knowledge now lives in three or more places.
- Do not score as good structure an extension point with no current user, an interface with only one implementation, or a base class with only one child. If one is new, set the over-design gate to fail (if the slice's allow gives a reason, check that the reason holds).
- Check editor code (`config.editor_globs`) only against the acceptance criteria. Do not use it as evidence for the structure or runtime items. Read tests as evidence only.
- Count `hard_fails` from the evidence commands as critical defects.
- Do not deduct for file line count alone. A long file is fine if it holds related content of one responsibility. The standard is whether that one file can be read top to bottom in one pass.
  Propose a split, with this as the grounds, only when different responsibilities are mixed or understanding requires jumping between files.
- Do not deduct for the same fact in two groups. A structural cause goes to the structure group; an actual behavior defect goes to the implementation/verification group.
- Judge whether behavior meets the requirements from the spec issue body in the review material.
- Check every comment the diff adds that starts with `WHY:` against the code. A WHY that is false, stale, or justifies a workaround instead of fixing the root cause is an issue; say what the code should do instead.
- Write each problem in issues as **file and line -> violated principle or requirement -> evidence -> impact -> suggested fix**. Do not record a test you did not run as passing.

## Gates

- Fill the test and build gates from the CI results in the review material. Fill the other gates from the review of the changed parts and the evidence command output.
- Fill the acceptance criteria check gate by checking the review material's per-slice acceptance criteria against the diff one by one (including numeric values in UXML and USS). Record any unmet criterion in issues together with the slice id.
- Not-applicable (`na`) may be used only for gates marked "na allowed" in the rubric, and give a reason. Unverified (`unchecked`) is not a pass.
- A failed gate or a critical defect blocks regardless of score.

## Verdict

- Judge each reviewer separately; approval requires every reviewer to pass on the same commit (`git_sha`). Scores are not averaged.
- The worst verdict wins. On disagreement, look at the evidence and re-review only the disputed items. Do not overwrite a shortfall score without evidence.
