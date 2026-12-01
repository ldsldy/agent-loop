"""변경 경로 판정. 리뷰 대상인지(config.review_paths, config.asset_globs)와 리뷰 없이 머지할 조각인지(테스트·자산만 바뀜).

    git diff --name-only --no-renames <base>...<head> | python -I scope.py review       # true / false
    gh pr view <N> --json files -q '.files[].path' | python -I scope.py no-review      # true / false
"""
import fnmatch
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# 리뷰 대상 판정은 저장소 CI에 복사되는 템플릿 한 곳에 있다.
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "templates", "github", "scripts"))
from loopconfig import CONFIG  # noqa: E402
import review_scope  # noqa: E402

REVIEW_PATHS = tuple(CONFIG["review_paths"])
ASSET_GLOBS = tuple(CONFIG.get("asset_globs", ()))


def touches_review(paths):
    return review_scope.touches_review(paths, REVIEW_PATHS, ASSET_GLOBS)


def is_test(path):
    # fnmatch의 *는 /도 맞춘다. git pathspec 글롭과 같은 뜻이라 리뷰 diff의 통계 처리와 같은 목록을 쓴다.
    return any(fnmatch.fnmatchcase(path, glob) for glob in CONFIG["test_globs"])


def is_asset(path):
    return review_scope.is_asset(path, ASSET_GLOBS)


def assets_only(paths):
    """자산(config.asset_globs)만 바뀌었는가. 빈 목록은 아니다(파일 목록을 못 읽은 경우)."""
    paths = [path.strip() for path in paths if path.strip()]
    return bool(paths) and all(is_asset(path) for path in paths)


def no_review(paths):
    """테스트·자산 파일만 바뀌었는가. 이런 조각 PR은 최소 리뷰 없이 머지한다. 빈 목록은 아니다."""
    paths = [path.strip() for path in paths if path.strip()]
    return bool(paths) and all(is_test(path) or is_asset(path) for path in paths)


CHECKS = {"review": touches_review, "no-review": no_review}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in CHECKS:
        sys.exit(f"사용법: python -I scope.py {'|'.join(CHECKS)} < 경로 목록")
    print("true" if CHECKS[sys.argv[1]](sys.stdin.readlines()) else "false")
