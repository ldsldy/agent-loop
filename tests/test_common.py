"""Checks that the files shared by the two plugins (unity, wpf) are identical: python -I tests/test_common.py

A plugin cannot use files outside its own folder, so shared files are copied into both. Editing only one fails here.
Files that are deliberately different (including files present in only one) are listed in DIFFERENT.
"""
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS = ("unity", "wpf")
DIFFERENT = {
    ".claude-plugin/plugin.json",
    "scripts/unity_tests.py", "scripts/dotnet_tests.py",  # how tests are run differs per stack
    "scripts/slice_check.py", "scripts/shape.py", "scripts/audit_tests.py", "scripts/review.py",
    "skills/loop/SKILL.md", "skills/loop-init/SKILL.md", "skills/loop-refactor/SKILL.md",
    "skills/loop-review/SKILL.md", "skills/loop-test-audit/SKILL.md",
    "templates/agent-loop/config.json", "templates/agent-loop/rubric.json", "references/scoring.md",
    "tests/fixture/.agent-loop/config.json",  # only Unity has editor_globs
    "tests/test_slice_check.py", "tests/test_shape.py", "tests/test_audit_tests.py", "tests/test_review.py",
}


def files(plugin):
    found = {}
    for folder, folders, names in os.walk(os.path.join(ROOT, plugin)):
        folders[:] = [name for name in folders if name != "__pycache__"]
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as file:
                found[os.path.relpath(path, os.path.join(ROOT, plugin)).replace("\\", "/")] = file.read().replace(b"\r\n", b"\n")
    return found


class CommonFileTests(unittest.TestCase):
    def test_every_file_not_listed_as_different_is_the_same_in_both_plugins(self):
        first, second = (files(plugin) for plugin in PLUGINS)
        drifted = sorted(path for path in set(first) | set(second) if path not in DIFFERENT and first.get(path) != second.get(path))
        self.assertEqual(drifted, [], "A shared file exists in only one plugin or differs. Make both the same or list it in DIFFERENT")

    def test_the_different_list_names_only_files_that_exist(self):
        present = set().union(*(files(plugin) for plugin in PLUGINS))
        self.assertEqual(sorted(DIFFERENT - present), [])


if __name__ == "__main__":
    unittest.main()
