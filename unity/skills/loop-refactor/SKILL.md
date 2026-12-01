---
name: loop-refactor
description: Plan a refactoring that brings existing Unity code in line with the shape rules. Find what to fix and turn it into draft slices for the loop. Use for "리팩터링", "정리 루프", "구조 정리", "파일이 너무 많다", "폴더를 다시 짜자" (refactoring, cleanup loop, restructuring, too many files, reorganizing folders).
---

# Refactoring plan

The `loop` skill carries out the refactoring. It is a set of behavior-preserving slices (`kind: keep`), and the slice check confirms for each slice that behavior is unchanged.
This skill is the stage before that. Find what to fix, decide the target shape with the user, and turn it into draft slices and issues. Write everything the user reads in Korean.
The rules are defined by the "Proof contract" and "Shape rules" in the `loop` skill. `$L` below is `${CLAUDE_PLUGIN_ROOT}/scripts`.

## 1. Find what to fix

```bash
python -I "$L/shape.py" audit            # applies the shape rules to the whole project. A list per rule
python -I "$L/shape.py" audit --json     # read this when grouping into slices
python -I .github/scripts/lint_rules.py audit [--json]   # old violations of corrected anti-patterns (.agent-loop/lint.json). Count and location per rule
```

The machine's list is the starting point. Do not skim the code with an LLM to find what to fix.
Take separately anything the user points to that is not on the list (such as code that repeats variants of the same thing without inheritance).

## 2. Decide the target shape

The user decides. Make a draft, show it, and get approval.

- **Folders**: show the current tree and the target tree side by side. Area on top, role below it, at most 3 levels deep. Decide the folder name list and put it in `config.shape.folder_names`.
  "You can tell where it is from the name" matters more than how full a folder is. Keep a folder with a single file if the name fits.
- **Types files**: decide, per area, which file collects the enums and structs that several places use (for example `Types/PartTypes.cs`).
- **Exceptions to keep**: decide which items on the list to keep on purpose, and why. An interface with a single implementation at an external boundary (network, files, time) is such a case. They go in the slice's `allow`.

## 3. Sort the tests

Use the method of the `loop-test-audit` skill. Run the machine audit (`audit_tests.py`) first, read only the tests that reference the types to be fixed, and sort them into two by the test rules in the repository `CLAUDE.md`.

- **Guard tests**: tests that check behavior through the public entry point. They become the slice's `guards`. They must pass after the refactoring, unmodified.
- **Tests to retire**: tests that check structure that will be removed or merged (classes, fields, call order). They go in the slice's `retire` with a reason.
  If retiring one would remove a test that checks behavior the spec requires, put a replacement test that checks through the public entry point in the same slice.

For an area with no guard tests at all, put a slice that first writes behavior tests ahead of the refactoring (it is not `kind: change`. It is a test that checks existing behavior, so it passes even before implementation. Add it to a `keep` slice as a new test).

## 4. Group into slices

A slice is one move that can be verified on its own. For each slice write `kind: keep`, `files` (including new files), `guards`, `retire`, `allow`, `acceptance`.
Write acceptance criteria so a machine can check them, in sentences like "these targets disappear from audit" and "the guard tests pass unmodified".

Order goes from the inside out.

1. Gather types: merge a file made for just one type into the types file or the using class's file.
2. Remove built-ahead abstractions: delete interfaces with a single implementation, base classes with a single child, and unused `virtual`.
3. Gather variants with inheritance: put a base class where variants of the same thing repeat.
4. Sealing and names: `sealed`, `...Base`.
5. Move folders: do this last. When paths change, the `files` of earlier slices go out of line.

If one slice touches too many files, split it by area. Moving folders is one slice per area.

## 5. Make issues

Do this after user approval (writes to an external service). Create one milestone and open issues, labeled `ready-for-agent`, holding the target shape and the target list.
Write the draft slices in the issue body. After that, run as usual from the pick step of the `loop` skill. The design session finalizes the draft into the slice list.

## 6. Final check

When the loop ends, show the user whether the counts in `shape.py audit` are down to only the exceptions chosen to keep, and whether the numbers in `shape.py report --base origin/<base branch>` moved in the decreasing direction.

## What to watch for in Unity

- When you move or rename a file, move its `.meta` with it. If the GUID changes, references to that asset break (the slice check blocks it).
- A MonoBehaviour or ScriptableObject must have the file name equal to the class name, one per file. Do not merge it into another file.
- By default, do not change type names or namespaces. Changing them can break custom element names in UXML, types stored via `[SerializeReference]`, and type names written as strings.
  If you must change them, put a check of the places that could break into that slice's acceptance criteria.
- Renaming a serialized field loses the stored values. Add `[FormerlySerializedAs]`.
- A move across an asmdef boundary changes reference direction. Before moving an area, check that asmdef references stay one-directional.

## What not to do

- Do not change behavior. If something comes up during the refactoring that requires changing product behavior, leave that slice out and tell the user.
- Do not try to bring all the old code into line at once. Pick an area and do one per loop.
