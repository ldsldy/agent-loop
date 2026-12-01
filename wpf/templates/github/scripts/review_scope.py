"""Decides whether a change touches the review paths (review_paths in .agent-loop/config.json), leaving out assets (asset_globs).

The source of truth is this file in the plugin's templates/github/scripts/. The plugin's scope.py imports it, and the repo's .github/scripts/ holds a copy placed by loop-init.
The repo CI's change-decision job runs only the base branch's copy and .agent-loop/config.json, no plugin (so a PR cannot change the decision).
    git diff --name-only --no-renames <base>...<head> | python3 .github/scripts/review_scope.py   # true / false
"""
import fnmatch
import json
import os
import sys


def load_scope(root):
    """(review_paths, asset_globs)"""
    with open(os.path.join(root, ".agent-loop", "config.json"), encoding="utf-8") as file:
        config = json.load(file)
    return tuple(config["review_paths"]), tuple(config["asset_globs"])


def is_asset(path, asset_globs):
    # fnmatch's * also matches /. Same meaning as config.test_globs.
    return any(fnmatch.fnmatchcase(path, glob) for glob in asset_globs)


def touches_review(paths, review_paths, asset_globs):
    """Whether any path is under a review path and is not an asset. Tooling, docs, agent settings and asset-only changes skip tests and review."""
    paths = (path.strip() for path in paths)
    return any(path.startswith(tuple(review_paths)) and not is_asset(path, asset_globs) for path in paths)


if __name__ == "__main__":
    print("true" if touches_review(sys.stdin, *load_scope(os.getcwd())) else "false")
