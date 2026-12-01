---
name: loop-init
description: Install the agent-loop loop in a repository, or bring the plugin-managed files up to date.
disable-model-invocation: true
---

# Loop install

Install the loop in one C# WPF (.NET) repository. When done, you can pick the first milestone unit with the `loop` skill. Safe to run again. Write everything the user reads in Korean.

## 1. Put the files in

From the repository root:

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/scripts/init.py"            # puts in only files that are missing
python -I "${CLAUDE_PLUGIN_ROOT}/scripts/init.py" --update   # overwrites plugin-managed files marked "differs"
```

The output gives a status for each file. `.agent-loop/` is owned by the repository, so it is put in only the first time.
`.github/scripts/review_scope.py` and `.github/scripts/lint_rules.py` are plugin-managed files. Do not edit them in the repository.

## 2. Fill in the config

Change the seed values in `.agent-loop/config.json` to fit this repository. Read the code and CI settings to decide; ask the user only for values you cannot decide.
Every key not marked optional is required.

| Key | Meaning |
| --- | --- |
| `base_branch` | The branch loop branches are cut from and the PR goes to at the end of a loop |
| `review_paths` | Only changes touching these paths (prefixes) are tested and reviewed. Leave out tooling, docs, and agent settings; include files that change test results, such as CI workflows |
| `test_globs` | Test file globs (`*` also matches `/`). A slice PR that changes only tests is merged without review, and the detailed review diff includes only statistics for them |
| `asset_globs` | A change inside the review target paths that touches only these skips CI tests, slice check tests, and review, and slice PRs are merged without asking (images, sounds). Do not include files that can change behavior or agent rules, such as code, data, settings, and docs |
| `stats_only_globs` | Files that contribute only statistics, not bodies, to the detailed review diff (data, generated files, docs) |
| `full_diff_dirs` | Folders whose bodies are included regardless of extension (dependencies, build settings) |
| `context_files` | Repository rule documents included in the review material (where the design principles and test rules are) |
| `ci.results_artifact`, `ci.result_files` | The name of the test-result artifact CI uploads and the TRX file names inside it (`dotnet test --logger trx`) |
| `evidence` (optional) | Project-specific checks to attach to the review material. `{"title", "cmd"}`; `{base}`, `{sha}`, `{tree}` in the arguments are substituted. `hard_fails` in JSON output fails the minimal review |
| `shape` | Shape rule settings `{"roots": [code folders], "max_depth": 3, "folder_names": [allowed folder names]}`; `roots` and `max_depth` are required. Applied to non-test `.cs` files under `roots` (`bin` and `obj` are not read). If `folder_names` is empty, folder names are not checked. Arrange folders as role under area and decide the name list with the user |
| `loop_branch_ruleset` (optional) | The ruleset that blocks creating loop branches `{"name", "id"}`. Turned off briefly at start |
| `runner.task` (optional) | The Windows logon task that starts this PC's self-hosted runner. If present, a hook checks the runner after `gh pr create` |

The slice check runs `dotnet build` at the repository root and `dotnet test` in the project the changed tests belong to. There must be exactly one solution at the root,
and `bin/` and `obj/` must be in `.gitignore` (an untracked file created during the check is a failure).

`lint.json` (line lint rules) starts with one rule, `comments-why-only`: new C# comments are blocked except a one-line `// WHY: <reason>`. Narrow its `globs` to this repo's code folders. Existing comments are counted by `lint_rules.py audit` and cleared by a cleanup loop when the user chooses. Add further rules with the `loop-correct` skill when you correct the agent.
`models.json` (models per role) and `rubric.json` (rubric) may be used as seeded. The per-group points in the rubric must sum to 100. Edit the item descriptions to fit the project.
Do not add rubric items that reward extensibility.

When everything is changed, `python -I "${CLAUDE_PLUGIN_ROOT}/scripts/quality_gate.py" --rubric` must print the rubric (if it cannot read the config, it says why and stops).

## 3. GitHub settings

Do these after the user confirms (writes to an external service).

- `base_branch` exists on the remote. Allow only squash as the merge method. Block direct push and force push to the base branch with a ruleset (the user merges into the base branch).
- Labels: `ready-for-agent`, `human`, `spec`.
- A `loop/**` ruleset needs no required check from this plugin. If one blocks creating loop branches, record it in `loop_branch_ruleset`.
- Add `python -I <plugin>/scripts/init.py --check` to the repository CI to verify that plugin-managed files match the plugin's. Pin the plugin to a commit SHA when fetching it (`ref` of `actions/checkout`), and if fetching with a secret token, set `persist-credentials: false` (PR code runs afterward).
- Test CI runs only on PRs going to `base_branch` or `main`, and tests only PRs for which `.github/scripts/review_scope.py` is true. Upload results as an artifact named `ci.results_artifact`. The verdict job reads `review_scope.py` and `config.json` from the base branch commit, not from the PR side, and puts those two files and the test workflow into `review_paths` (so a PR cannot change the verdict and skip tests). Make it not run on slice PRs (targeting `loop/**`).
- Line lint CI runs on every PR going to `base_branch` or `main` (regardless of review target paths). Check out the PR side with `fetch-depth: 0`, and take the script and rules from the base branch commit (so a PR cannot delete the rules and slip through):
  `git show <base>:.github/scripts/lint_rules.py > $RUNNER_TEMP/lint_rules.py`, `git show <base>:.agent-loop/lint.json > $RUNNER_TEMP/lint.json` (if it does not exist, skip this step),
  `git -c core.quotepath=false diff -U0 --no-color --no-ext-diff --src-prefix=a/ --dst-prefix=b/ -M <base>...<head> | python3 $RUNNER_TEMP/lint_rules.py new --rules $RUNNER_TEMP/lint.json`. A PR pushed directly without going through a loop is blocked here too.

## 4. Agent rules

- Put this plugin's marketplace (`extraKnownMarketplaces`) and `enabledPlugins` in the repository's `.claude/settings.json` so it is enabled in every session.
- Put one line in the repository `CLAUDE.md`: follow the `loop` skill for milestone-unit work and the `loop-review` skill for review. Keep design principles and test rules in `CLAUDE.md` and list it in `context_files`.
- Put irreversible actions in `permissions.deny` of the repository `.claude/settings.json` (leave reversible ones to the model). Seed:
  `Read(./.env)`, `Read(./.env.*)`, `Read(./**/*.pfx)`, `Bash(git push --force:*)`, `Bash(git push -f:*)`, `Bash(git reset --hard:*)`, `Bash(git clean:*)`.
  With the user, add anything that cannot be undone after one mistake in this repository (secret files, deploy commands).
- Running reviewers needs the `claude` CLI, and the `codex` CLI if `models.json` has a `codex` reviewer. `gh` must be logged in.

## Done

The output has no "differs", `--rubric` runs, and `python -I "${CLAUDE_PLUGIN_ROOT}/scripts/orchestrator.py" status` prints the milestone list.
