"""Changed-path decisions: whether a slice PR changed only tests and assets (config.test_globs, config.asset_globs) and so merges without review.

    gh pr view <N> --json files -q '.files[].path' | python -I scope.py no-review      # true / false
"""
import fnmatch
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# The review-target decision lives in one place: the template copied into the repo's CI.
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "templates", "github", "scripts"))
from loopconfig import CONFIG  # noqa: E402
import review_scope  # noqa: E402

REVIEW_PATHS = tuple(CONFIG["review_paths"])
ASSET_GLOBS = tuple(CONFIG["asset_globs"])


def touches_review(paths):
    return review_scope.touches_review(paths, REVIEW_PATHS, ASSET_GLOBS)


def is_test(path):
    # fnmatch's * also matches /, the same as git pathspec globs, so the review diff's stats handling can use the same list.
    return any(fnmatch.fnmatchcase(path, glob) for glob in CONFIG["test_globs"])


def is_asset(path):
    return review_scope.is_asset(path, ASSET_GLOBS)


def assets_only(paths):
    """Whether only assets changed. An empty list is not (the file list could not be read)."""
    paths = [path.strip() for path in paths if path.strip()]
    return bool(paths) and all(is_asset(path) for path in paths)


def no_review(paths):
    """Whether only test and asset files changed. An empty list is not."""
    paths = [path.strip() for path in paths if path.strip()]
    return bool(paths) and all(is_test(path) or is_asset(path) for path in paths)


if __name__ == "__main__":
    if sys.argv[1:] != ["no-review"]:
        sys.exit("usage: python -I scope.py no-review < path list")
    print("true" if no_review(sys.stdin.readlines()) else "false")
