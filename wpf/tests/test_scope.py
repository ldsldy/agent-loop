"""변경 경로 판정 자체 검사: python -I tests/test_scope.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["AGENT_LOOP_ROOT"] = os.path.join(HERE, "fixture")  # ShalomEng 값의 .agent-loop 고정물
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from scope import assets_only, no_review, touches_review  # noqa: E402


class TouchesReviewTests(unittest.TestCase):
    def test_unity_inputs_and_the_test_workflow_count(self):
        for path in ("Assets/Scripts/A.cs", "Packages/manifest.json", "ProjectSettings/ProjectSettings.asset",
                     ".github/workflows/editmode-tests.yml\n"):
            self.assertTrue(touches_review([path]), path)

    def test_tools_docs_and_agent_settings_do_not(self):
        self.assertFalse(touches_review(["tools/quality/review.py", "docs/agents/design-qa.md", ".claude/skills/x/SKILL.md",
                                        "CLAUDE.md", ".gitignore", ".github/workflows/auto-merge-guard.yml", "AssetsNote.md"]))

    def test_one_unity_file_among_others_is_enough(self):
        self.assertTrue(touches_review(["docs/a.md", "Assets/UI/Uxml/Main.uxml"]))

    def test_assets_inside_review_paths_do_not_count_but_code_beside_them_does(self):
        self.assertFalse(touches_review(["Assets/Art/Hero.png\n", "Assets/Art/Hero.png.meta", "Assets/Audio/Hit.wav"]))
        self.assertTrue(touches_review(["Assets/Art/Hero.png", "Assets/Scripts/A.cs"]))


class NoReviewTests(unittest.TestCase):
    def test_tests_and_assets_alone_or_together_need_no_review(self):
        self.assertTrue(no_review(["Assets/UI/Tests/EditMode/A.cs\n", "Assets/UI/Tests/PlayMode/B.cs"]))
        self.assertTrue(no_review(["Assets/Art/Hero.png", "Assets/UI/Tests/A.cs"]))

    def test_one_other_file_or_an_empty_list_needs_review(self):
        self.assertFalse(no_review(["Assets/UI/Tests/A.cs", "Assets/Scripts/B.cs"]))
        self.assertFalse(no_review(["Assets/Art/Hero.png", "Assets/Art/Hero.asset"]))
        self.assertFalse(no_review([]))
        self.assertFalse(no_review(["\n"]))

    def test_assets_only_excludes_tests(self):
        self.assertTrue(assets_only(["Assets/Art/Hero.png", "Assets/Audio/Hit.wav"]))
        self.assertFalse(assets_only(["Assets/Art/Hero.png", "Assets/UI/Tests/A.cs"]))
        self.assertFalse(assets_only([]))


if __name__ == "__main__":
    unittest.main()
