---
name: loop-test-audit
description: Audit whether tests protect the spec's behavior or hold the code's structure in place. Find structure kept alive by tests and tests that should retire. Use for "테스트 점검", "테스트 효용", "테스트에 묶인 구조", "테스트 때문에 못 바꾼다", and before planning a cleanup loop (test audit, tests tying structure).
---

# Test audit

Tests are the means of protecting behavior the spec defined. They are not a constraint that holds the current code's shape in place. Authority runs spec, then implementation, then tests (the test rules in the repository `CLAUDE.md` are the source of truth).
This skill audits tests now and then by that standard. It does not change code. The result is shown to the user, and the fixing is handed to the `loop-refactor` and `loop` skills. Write everything the user reads in Korean.
`$L` below is `${CLAUDE_PLUGIN_ROOT}/scripts`.

## 1. Machine audit

```bash
python -I "$L/audit_tests.py"            # candidate list
python -I "$L/audit_tests.py" --json
```

It costs no tokens. What it produces are candidates, not verdicts.

| List | Meaning | Common false positive |
| --- | --- | --- |
| Types used only by tests | Types that no non-test code uses anywhere but tests reference. Could be structure kept alive by tests | Types used only through reflection or DI registration (types XAML uses by name are excluded by the machine) |
| Interfaces made for test fakes | The real implementation is only one, and the other implementations are inside tests | Keep interfaces at external boundaries (network, files, time) |
| Tests that look inside | Read private members by reflection. Break when internals change | Framework internal state that truly has no public entry point |
| Tests that check nothing | No assertion and no call to an asserting helper | Tests where not throwing is itself the check |
| Disabled tests | `[Ignore]`, `[Explicit]`, `Skip =` | |

## 2. Compare with the spec

Do one area at a time. Do not read the whole project at once.

1. Pull the behavior the area requires from the bodies of its spec issues (`spec` label).
2. Read the list of test names for that area (fixture and method names). Open bodies only for the ones you cannot judge from the name and for the candidates from step 1.
3. Sort each test into one of three.
   - **Behavior**: checks some spec requirement through the public entry point. A guard test.
   - **Structure**: checks changeable internals such as classes, fields, or call order. A candidate to retire. Also note whether any spec requirement would lose its check if the test disappeared.
   - **Unknown**: found no basis in the spec. Ask the user. Do not sort by guessing.
4. Write down behavior the spec requires that no test checks.

## 3. Find tied structure

Look one by one at "types used only by tests" and "interfaces made for test fakes" from step 1.

- Can it be deleted together with its tests? If a test that passes only when that type exists was sorted as "structure" in step 2, retire it together.
- Must it stay? If it is an entry point the framework calls (XAML, DI) or an external boundary, keep it and note the reason.
- Look with the same eye at branches, parameters, and visibility kept to make tests pass (`internal` widened to `public`, `InternalsVisibleTo`).

## 4. Result

Show the user four lists. Attach the area, the target, and the basis (spec issue number, or file and line).

| List | Where it goes next |
| --- | --- |
| Guard tests (tests that check behavior) | `guards` of a cleanup loop slice |
| Tests to retire, with reasons | `retire` of a cleanup loop slice |
| Structure tied by tests | Add to the to-fix list of the `loop-refactor` skill |
| Gaps (spec requires it but no test) | Make issues. Get user approval |

Do not delete or change tests here. They must be listed in a slice's `retire` and go through the slice check (the "Proof contract" in the `loop` skill).

## What not to do

- This is not an audit to raise pass rate or coverage. Reducing the number of tests is not a goal either.
- Do not retire a test only because the spec gives no basis for it. If unsure, ask.
