"""Reads the repo's .agent-loop/ settings. Plugin scripts get every per-repo value from here.

- config.json: base branch, review paths, test paths, diff handling, rules docs, CI results, evidence commands, runner
- models.json: model and effort per role
- rubric.json: detailed review rubric and gates, passing score, improvement limit

The repo root is AGENT_LOOP_ROOT (for tests); if unset, the git root of the current directory.
"""
import json
import os
import subprocess
import sys


def _root():
    if os.environ.get("AGENT_LOOP_ROOT"):
        return os.path.abspath(os.environ["AGENT_LOOP_ROOT"])
    done = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8")
    if done.returncode != 0:
        sys.exit("Run this inside a git repository.")
    return os.path.normpath(done.stdout.strip())


ROOT = _root()
DIR = os.path.join(ROOT, ".agent-loop")


def _load(name):
    path = os.path.join(DIR, name)
    if not os.path.exists(path):
        sys.exit(f"{path} does not exist. Create the settings first in this repo with the loop-init skill.")
    with open(path, encoding="utf-8") as file:
        return json.load(file)


CONFIG = _load("config.json")
REQUIRED = ("base_branch", "review_paths", "test_globs", "asset_globs", "stats_only_globs", "full_diff_dirs",
            "context_files", "ci", "evidence", "shape")
_missing = [key for key in REQUIRED if key not in CONFIG] + [f"shape.{key}" for key in ("roots", "max_depth") if key not in CONFIG.get("shape", {})]
if _missing:
    sys.exit(f"{os.path.join(DIR, 'config.json')} lacks required keys: {', '.join(_missing)}. Add them (loop-init skill lists each key).")
MODELS = _load("models.json")
RUBRIC = _load("rubric.json")


def effort(section):
    """The effort of a role section (dict). default_effort if not set."""
    return section.get("effort", MODELS["default_effort"])
