# agent-loop 설계

개발 루프(마일스톤 → 루프 브랜치 → 조각 PR → 조각 검사 → 최소 리뷰 → 머지 → 상세 리뷰)를 돌리는 Claude Code 플러그인 둘이 이 저장소에 있다.
`unity/`는 Unity 저장소용 `agent-loop-unity`, `wpf/`는 C# WPF(.NET) 저장소용 `agent-loop-wpf`다. 스택마다 플러그인을 따로 둔다.
저장소 하나에는 둘 중 하나만 켠다. 아래 경로는 각 플러그인 폴더 안의 것이다.
절차는 `skills/loop`, 리뷰는 `skills/loop-review`, 설치는 `skills/loop-init`, 교정은 `skills/loop-correct`, 이미 있는 코드의 정리 계획은 `skills/loop-refactor`, 테스트 점검은 `skills/loop-test-audit`가 정본이다.

## 두 플러그인이 함께 쓰는 파일

플러그인은 설치될 때 자기 폴더만 복사되므로 폴더 밖의 파일을 못 쓴다. 그래서 공통 파일을 `unity/`와 `wpf/`에 똑같이 복사해 둔다.
`tests/test_common.py`가 둘이 같은지 검사한다. 공통 파일은 양쪽을 함께 고치고, 일부러 다르게 두는 파일은 그 테스트의 `DIFFERENT`에 적는다.
다른 곳은 테스트를 돌리는 방법(`unity_tests.py` / `dotnet_tests.py`)과 그것에 닿는 조각 검사·모양 검사·테스트 점검·리뷰 실행기, 스킬 본문, 채점 규칙(`references/scoring.md`), 설정 씨앗이다.

| | Unity | WPF |
|---|---|---|
| 컴파일·테스트 | Unity batchmode, EditMode·PlayMode | 저장소 루트의 `dotnet build`, 테스트 프로젝트별 `dotnet test` |
| 조각 검사만의 것 | `.meta` GUID 보존, CI 중 Unity 실행 가드 | 없음 |
| 모양 규칙만의 것 | Unity 메시지 상속, 직렬화 필드 | `bin`·`obj`를 읽지 않음 |
| 테스트 점검이 "쓰인다"고 보는 것 | Unity가 찾아 쓰는 베이스·속성 | XAML에 이름이 나오는 타입 |
| CI 결과 | NUnit3 XML | TRX |

## 원칙

- **사람이 빠진 자리는 기계가 맡는다.** 통과·실패로 떨어지는 것(컴파일, 테스트, 범위, 테스트 보존)은 스크립트와 훅이 정한다.
  LLM 리뷰는 판단이 필요한 항목에만 쓴다. 기계 검사는 토큰이 들지 않는다.
- **반드시 지켜야 하는 것은 글이 아니라 하네스에 둔다.** 조각 검사 없는 push, CI 중의 Unity 실행은 훅이 막는다.
- **교정은 린트부터.** 에이전트를 교정한 내용은 글보다 기계 규칙으로 둔다. 새것을 먼저 막고(더한 줄에만 거는 줄 린트, 새 파일·타입에만 거는 모양 규칙), 옛것은 그다음 정리 루프가 치운다.
  나쁜 루프는 나쁜 결과를 계속 낸다. 규칙은 자기 나쁜 예·좋은 예로 돌 때마다 검증한다(`skills/loop-correct`).
- **지금 필요한 만큼만 만든다.** 평가표와 모양 규칙은 미리 만든 추상화와 잘게 쪼갠 파일을 보상하지 않는다. 구조 리뷰는 뺄셈부터 본다.
- **절차와 판정 로직은 플러그인에, 저장소마다 다른 값은 그 저장소의 `.agent-loop/`에 둔다.** 플러그인 코드는 저장소 값을 모른다.

## 어디에 무엇이 있나

| 플러그인 | 저장소 (`.agent-loop/`) |
|---|---|
| 상태와 다음 행동 규칙 (`orchestrator.py`, `unit.py`) | `config.json`: 기준 브랜치, 리뷰 대상 경로, 테스트·자산 경로, diff 통계 처리 경로, 규칙 문서 목록, CI 아티팩트 이름, 모양 규칙 설정, 에디터 코드 경로(Unity), 증거 명령, 실행기 |
| 조각 검사·모양 검사·테스트 점검 (`slice_check.py`, `unity_tests.py` 또는 `dotnet_tests.py`, `shape.py`, `audit_tests.py`) | `models.json`: 역할별 모델·노력 |
| 조각 PR 잇기 (`pr_chain.sh`) | `rubric.json`: 상세 리뷰 항목·배점, 게이트, 통과 점수, 개선 한도 |
| 리뷰 실행기·채점 공식·판정 (`review.py`, `quality_gate.py`), 리뷰어 지침 (`references/scoring.md`) | `CLAUDE.md`의 프로젝트 규칙 |
| 리뷰 대상 판정 (`review_scope.py`)·줄 린트 판정 (`lint_rules.py`)의 원본 (`templates/github/scripts/`) | `.github/scripts/` 아래 복사본(`loop-init`이 넣음) |
| 교정 절차 (`skills/loop-correct`) | `lint.json`: 교정한 안티패턴의 줄 린트 규칙 |
| 훅: push 가드(Unity는 CI 중 Unity 실행 가드도), PR 뒤 실행기 확인 | |

## 계약

- **설정 읽기**: 스크립트는 현재 작업 디렉터리의 git 루트에서 `.agent-loop/config.json`을 읽는다. 없으면 `loop-init`을 쓰라고 하고 멈춘다.
  선택이라고 적힌 것(`evidence`, `loop_branch_ruleset`, `runner`) 말고는 모두 필수다. `asset_globs`와 `shape`(`roots`, `max_depth`)도 필수이고, Unity는 `editor_globs`도 필수다.
- **증명 계약**: 조각의 `kind`(change|keep)·`guards`(고치지 않고 통과해야 하는 기존 테스트)·`retire`(고치거나 지워도 되는 기존 테스트와 이유). 설계가 정하고 조각 검사가 확인한다.
  바꾸는 조각은 구현 전 코드에 테스트만 얹으면 실패해야 한다. 계획에 없는 테스트가 막으면 코드를 굽히지 않고 멈춰서 판정을 받는다. 같은 조각의 실패가 3번이면 멈춘다.
- **상태 파일**: `<git 공용 폴더>/agent-loop/loop/<루프>.json`. 조정 세션과 구현 세션이 다른 worktree에 있어도 같은 계약을 읽는다.
- **조각 검사 기록**: `<git 공용 폴더>/agent-loop/slice-check/<트리 해시>.json`. 트리 해시는 커밋하지 않은 변경과 추적 안 된 파일까지 담은 작업 트리의 것이다.
  PR 커밋의 트리와 같아야 머지된다. Unity나 빌드가 실행 중 고친 추적 파일은 되돌리고, 새로 생긴 파일은 실패다.
- **줄 린트**: `lint_rules.py`가 `.agent-loop/lint.json` 규칙을 diff가 더한 줄에만 건다. 조각 검사(갈라진 지점의 규칙)와 기준 브랜치 PR CI(기준 브랜치의 규칙)가 돌린다. 예외는 규칙 안의 `allow`에만 둔다(사용자가 정하고, 둘이 같은 예외를 본다). 옛 위반은 `audit`가 센다.
- **주석**: 새 C# 주석은 한 줄 `// WHY: <이유>`만 허용한다(씨앗 규칙 `comments-why-only`, `"in": "comments"`로 문자열을 빼고 주석만 본다). 에이전트가 잘못 간 길을 주석으로 정당화하고 다음 에이전트가 그 우회책을 베끼기 때문이다. WHY가 사실인지는 상세 리뷰가 대조한다.
- **모양 규칙**: `shape.py`가 조각이 새로 만든 파일·타입에 파일·타입·상속·폴더 규칙을 건다. 예외는 조각의 `allow`에 이유와 함께 적는다. 옛 코드는 정리 루프가 맞춘다.
- **최소 리뷰**: 머지 문은 기계가 지킨다. 리뷰어는 다른 조각이 의존하는 조각, `complex` 조각, 선언 밖을 건드린 조각에만 부르고 그 조각의 수용 기준을 하나씩 대조한다.
- **상세 리뷰**: 조각별 수용 기준 대조와 과잉 설계 없음은 게이트다. 과잉 설계는 감점이 아니라, 하나라도 새로 생기면 점수와 상관없이 막는다.
  리뷰어 지침은 `references/scoring.md` 한 곳에 두고 상세 리뷰 자료 맨 앞에 붙인다. 폴더 구조는 채점하지 않고, 루프 끝 모양 보고(`shape.py report`)에서 사용자가 본다.
- **증거 명령**: `{"title": "...", "cmd": [...]}`. 저장소 루트에서 돌고, 인자의 `{base}`·`{sha}`·`{tree}`(대상 커밋을 그대로 푼 폴더)를 바꿔 받는다.
  출력이 JSON 객체면 그 `hard_fails`가 최소 리뷰를 실패시킨다. 0이 아닌 종료는 리뷰를 멈춘다.
- **CI 결과**: `config.ci.results_artifact`의 결과 파일(Unity는 NUnit3 XML, WPF는 TRX)을 요약한다.
- **리뷰 대상 경로**: 값은 `config.review_paths`와 그 안에서 빼는 자산 `config.asset_globs`, 판정 코드는 `templates/github/scripts/review_scope.py` 한 곳.
  플러그인 스크립트가 그 템플릿을 가져다 쓰고, 저장소 CI는 `loop-init`이 복사한 같은 파일을 돌린다.
- **플러그인 관리 파일과 저장소 소유 파일**: `init.py`는 `.github/scripts/`의 `review_scope.py`·`lint_rules.py`를 플러그인 것으로 맞추고(`--update`),
  `.agent-loop/`는 처음 한 번만 씨앗을 넣는다. 플러그인은 `loop/**` 룰셋에 필수 체크를 요구하지 않는다.
- **브랜치 이름**: `loop/<이름>`, `task/<루프>-<조각 id>`는 플러그인 규칙으로 고정한다. 기준 브랜치만 설정이다.

## 열린 위험

- 구현 세션이 멈추지 않고 테스트에 맞춰 옛 구조를 남기는 것은 조각 검사가 못 잡는다(통과하는 코드다). 상세 리뷰의 구조 항목이 봐야 한다.
- 빨강 단계에서 컴파일 불가를 인정하므로, 테스트가 새 코드에 의존한다는 것만 증명하고 단언이 옳다는 것은 증명하지 못할 수 있다.
- 조각 검사 기록은 에이전트가 직접 만들 수 있다. 막으려는 것은 잊어버리는 것이지 속이는 것이 아니다. 전체 테스트는 루프 끝 CI가 본다.
- Unity 실행 파일은 Unity Hub 기본 설치 경로(Windows)에서만 찾는다.
- WPF: `dotnet test`는 VSTest 방식(`--filter`, trx 로거)만 안다. 저장소 루트에 솔루션이 하나라고 본다. xUnit 프로젝트 하나로만 실제 실행을 확인했다.
- WPF: 모양 검사는 `.cs`만 읽어 XAML에서만 쓰는 곳을 세지 못한다. 바인딩 경로와 리소스 키가 끊기는 것은 빌드도 검사도 못 잡는다.
- push 가드 훅은 `claude -p --plugin-dir` 세션에서만 확인했다. Desktop 앱 세션에서는 확인하지 않았다.
