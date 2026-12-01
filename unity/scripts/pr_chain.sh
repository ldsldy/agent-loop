#!/usr/bin/env bash
# Chains one slice PR through minimal review, merge, and cleanup. Procedure: loop skill, "Session operation".
# Slice PRs (-> loop) run no CI. CI runs only on the base-branch PR at the end of the loop.
#   bash <plugin>/scripts/pr_chain.sh <loop name> <PR number>     # from the repo root, usually in the background. Slices go one after another, so run only one at a time
# - A commit with no slice-check pass record is neither reviewed nor merged (slice-check=missing).
# - Nothing merges unless the minimal review is pass (minimal=...). A PR that changes only test and asset files (config.test_globs, config.asset_globs) merges without review.
# - The review runs in a dedicated worktree (.claude/worktrees/review). The original checkout may be open in an editor, so it is not changed.
# - After the merge, orchestrator.py cleanup removes the merged branches and detaches their worktrees (the implementation session keeps using them).
U=$1; PR=$2; L=loop/$U
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(git rev-parse --show-toplevel)"; REV="$MAIN/.claude/worktrees/review"
[ -d "$REV" ] || git worktree add -q --detach "$REV" origin/$L
SHA=$(gh pr view $PR --json headRefOid -q .headRefOid)
echo "PR=$PR sha=${SHA:0:7}"
FILES=$(gh pr view $PR --json files -q '.files[].path') || exit 1
[ -n "$FILES" ] || { echo "could not read the file list"; exit 1; }  # an empty list is not treated as "tests only"
git -C "$REV" fetch -q origin && git -C "$REV" switch -q --detach $SHA || exit 1
# There must be a record that this commit's tree passed the slice check (compile and changed tests, slice_check.py). Without it, neither review nor merge happens.
CHECK=$(cd "$REV" && python -I "$HERE/slice_check.py" has $SHA) || {
  echo "slice-check=missing"
  gh pr comment $PR -b "## 조각 검사 기록 없음 (${SHA:0:7})
이 커밋의 트리로 조각 검사를 통과한 기록이 없어 리뷰·머지를 하지 않았다. 구현 worktree에서 \`python -I <플러그인>/scripts/slice_check.py\`를 통과시키고, 그 상태 그대로 전부 커밋해 푸시한다." >/dev/null
  exit 0; }
echo "slice-check=pass ($CHECK)"
# The scope decision and the review use the PR commit's .agent-loop settings (the original checkout's settings may differ or be missing).
ONLY=$(cd "$REV" && printf '%s\n' "$FILES" | python -I "$HERE/scope.py" no-review)
case "$ONLY" in true|false) ;; *) echo "scope decision failed: $ONLY"; exit 1 ;; esac
# A PR that changes only test and asset files merges without minimal review (loop-review skill, "Minimal review").
if [ "$ONLY" = true ]; then
  echo "minimal=skipped(tests/assets only)"
  gh pr comment $PR -b "## 최소 리뷰: 생략 (${SHA:0:7})
테스트·자산 파일만 바뀌어 리뷰하지 않는다(loop-review 스킬 \"Minimal review\" 절). 조각 검사: $CHECK. 전체 테스트 근거는 루프 끝 기준 브랜치 PR의 CI." >/dev/null
else
# Machine checks use the slice (files, complexity) from the state file. If the machine decides everything, no reviewer is called.
STATE="$(git rev-parse --path-format=absolute --git-common-dir)/agent-loop/loop/$U.json"; [ -f "$STATE" ] || STATE=
( cd "$REV" && python -I "$HERE/review.py" --level minimal --base origin/$L --pr $PR ${STATE:+--unit "$STATE"} 2>&1 | tail -4 )
VERDICT="$REV/ci-results/quality/${SHA:0:7}-minimal/verdict.json"
mkdir -p "$MAIN/ci-results/quality" && cp -r "$REV/ci-results/quality/${SHA:0:7}-minimal" "$MAIN/ci-results/quality/" 2>/dev/null
V=$(python -I -c "import json,sys;print(json.load(open(sys.argv[1],encoding='utf-8'))['verdict'])" "$VERDICT"); echo "minimal=$V"
[ "$V" = pass ] || exit 0
HOW=$(python -I -c "import json,sys;m=json.load(open(sys.argv[1],encoding='utf-8'))['machine'];print('수용 기준 대조 통과(리뷰한 이유: '+'; '.join(m['review'])+')' if m['review'] else '기계 검사만으로 머지(수용 기준 대조는 루프 끝 상세 리뷰)')" "$VERDICT")
gh pr comment $PR -b "## 최소 리뷰: 통과 (${SHA:0:7})
$HOW. 조각 검사: $CHECK(조각 PR은 CI 없음, 전체 테스트 근거는 루프 끝 기준 브랜치 PR의 CI). 결과 원본: \`ci-results/quality/${SHA:0:7}-minimal/\`" >/dev/null
fi
gh pr merge $PR --squash || exit 0
cd "$MAIN" && python -I "$HERE/orchestrator.py" cleanup
python -I "$HERE/orchestrator.py" next --unit $U | grep -E '"action"|"slice"' | paste - - | head -12
