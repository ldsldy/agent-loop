"""Puts the agent-loop files into the repo. Running it repeatedly gives the same result. From the repo root:

    python -I init.py            # add only missing files; report plugin-managed files that are out of date
    python -I init.py --update   # overwrite plugin-managed files with the plugin's copies
    python -I init.py --check    # writes nothing; exit 1 if any file is missing or differs (the repo's CI checks the copies)

- Plugin-managed files (review-scope decision, line lint): the plugin is the source of truth. They must run on the repo's base branch, so copies are kept there.
- Repo-owned files (.agent-loop/ settings): seeded once and never overwritten after that.
"""
import os
import shutil
import subprocess
import sys

TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")
PLUGIN, REPO = "plugin", "repo"
# (template path, repo path, owner)
FILES = [
    ("agent-loop/config.json", ".agent-loop/config.json", REPO),
    ("agent-loop/models.json", ".agent-loop/models.json", REPO),
    ("agent-loop/rubric.json", ".agent-loop/rubric.json", REPO),
    ("agent-loop/lint.json", ".agent-loop/lint.json", REPO),
    ("github/scripts/review_scope.py", ".github/scripts/review_scope.py", PLUGIN),
    ("github/scripts/lint_rules.py", ".github/scripts/lint_rules.py", PLUGIN),
]


def same_text(a, b):
    """Files that differ only in line endings are the same (a Windows checkout with core.autocrlf makes CRLF copies)."""
    with open(a, "rb") as first, open(b, "rb") as second:
        return first.read().replace(b"\r\n", b"\n") == second.read().replace(b"\r\n", b"\n")


def plan(root, update):
    """For each file (repo path, action): copy, same, keep (repo-owned, left as is), stale (differs from the plugin's), or overwrite."""
    actions = []
    for src, dst, owner in FILES:
        source, target = os.path.join(TEMPLATES, src), os.path.join(root, dst)
        if not os.path.exists(target):
            actions.append((dst, "copy"))
        elif owner == REPO:
            actions.append((dst, "keep"))
        elif same_text(source, target):
            actions.append((dst, "same"))
        else:
            actions.append((dst, "overwrite" if update else "stale"))
    return actions


def apply(root, actions):
    sources = {dst: src for src, dst, _ in FILES}
    for dst, action in actions:
        if action in ("copy", "overwrite"):
            target = os.path.join(root, dst)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(os.path.join(TEMPLATES, sources[dst]), target)


LABELS = {"copy": "added", "same": "up to date", "keep": "repo copy kept", "stale": "differs from the plugin's (overwrite with --update)", "overwrite": "overwritten"}


def main(argv):
    done = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8")
    if done.returncode != 0:
        sys.exit("Run this inside a git repository.")
    root = os.path.normpath(done.stdout.strip())
    actions = plan(root, "--update" in argv)
    if "--check" in argv:
        bad = [(dst, action) for dst, action in actions if action in ("copy", "stale")]
        for dst, action in bad:
            print(f"{dst}: {'missing' if action == 'copy' else 'differs from the plugin\'s'}")
        return 1 if bad else 0
    apply(root, actions)
    for dst, action in actions:
        print(f"{dst}: {LABELS[action]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
