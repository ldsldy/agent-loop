"""self-check of review material assembly: python -I tests/test_review.py"""
import contextlib
import io
import json
import os
import sys
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["AGENT_LOOP_ROOT"] = os.path.join(HERE, "fixture")  # fixture .agent-loop
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import review as rv  # noqa: E402

RESULTS = """<test-run result="Passed" total="3" passed="3" failed="0" skipped="0">
  <test-suite type="Assembly" name="FaultTrain.Tests.dll" total="1" passed="1" failed="0" skipped="0">
    <test-suite type="TestSuite" name="FaultTrain">
      <test-suite type="TestFixture" name="UiTests" total="1" passed="1" failed="0" skipped="0" />
    </test-suite>
  </test-suite>
  <test-suite type="Assembly" name="Pkg.Tests.dll" total="2" passed="2" failed="0" skipped="0">
    <test-suite type="TestFixture" name="SecurityTests" total="2" passed="2" failed="0" skipped="0" />
  </test-suite>
</test-run>"""

class ReviewMaterialTests(unittest.TestCase):
    def test_summary_lists_every_assembly_and_fixture_with_counts(self):
        text = rv.test_summary(ET.fromstring(RESULTS))
        self.assertEqual(text.splitlines(), [
            "Passed passed 3/3, failed 0, skipped 0",
            "- FaultTrain.Tests.dll: passed 1/1, failed 0, skipped 0",
            "  - UiTests: passed 1/1, failed 0, skipped 0",
            "- Pkg.Tests.dll: passed 2/2, failed 0, skipped 0",
            "  - SecurityTests: passed 2/2, failed 0, skipped 0",
        ])

    def test_latest_artifact_picks_the_newest_attempt_of_that_name(self):
        artifacts = [
            {"name": "unity-test-results", "created_at": "2026-11-17T08:00:00Z", "id": 1},
            {"name": "unity-test-results", "created_at": "2026-11-17T09:00:00Z", "id": 2},
            {"name": "unity-test-results", "created_at": "2026-11-17T10:00:00Z", "id": 3, "expired": True},
            {"name": "other", "created_at": "2026-11-17T11:00:00Z", "id": 4},
        ]
        self.assertEqual(rv.latest_artifact(artifacts, "unity-test-results")["id"], 2)
        self.assertIsNone(rv.latest_artifact(artifacts, "missing"))

    @staticmethod
    @contextlib.contextmanager
    def repo_with_changes():
        """Temp repo: after the base commit, change code, data, packages, and settings, and rename one file. Returns (base, head)."""
        import subprocess
        import tempfile

        def run(*args):
            return subprocess.run(["git", *args], cwd=tmp, check=True, capture_output=True, text=True).stdout.strip()

        def write(path, text):
            os.makedirs(os.path.dirname(os.path.join(tmp, path)), exist_ok=True)
            with open(os.path.join(tmp, path), "w", encoding="utf-8") as f:
                f.write(text)

        with tempfile.TemporaryDirectory() as tmp:
            run("init", "-q")
            run("config", "user.email", "t@example.com")
            run("config", "user.name", "t")
            for path in ("Assets/A.cs", "Assets/Data/T.asset", "Assets/Art/Hero.png", "Packages/manifest.json", "ProjectSettings/ProjectSettings.asset",
                         "Assets/Old.uss", "Assets/UI/Tests/EditMode/FooTests.cs", "tools/x.py", "docs/X.md"):
                write(path, "before\n" * 3)
            run("add", "-A")
            run("commit", "-qm", "base")
            base = run("rev-parse", "HEAD")
            for path in ("Assets/A.cs", "Assets/Data/T.asset", "Assets/Art/Hero.png", "Packages/manifest.json", "ProjectSettings/ProjectSettings.asset",
                         "Assets/UI/Tests/EditMode/FooTests.cs", "tools/x.py", "docs/X.md"):
                write(path, "after-" + os.path.basename(path) + "\n")
            run("mv", "Assets/Old.uss", "Assets/New.uss")
            run("add", "-A")
            run("commit", "-qm", "change")
            original, rv.ROOT = rv.ROOT, tmp
            try:
                yield base, run("rev-parse", "HEAD")
            finally:
                rv.ROOT = original

    def evidence_with(self, *commands):
        original = rv.CONFIG["evidence"]
        rv.CONFIG["evidence"] = list(commands)
        try:
            with self.repo_with_changes() as (base, head):
                return rv.evidence_part(base, head), base, head
        finally:
            rv.CONFIG["evidence"] = original

    def test_evidence_commands_get_base_sha_and_tree_and_json_hard_fails_count(self):
        text_cmd = {"title": "Text", "cmd": ["python", "-c", "import sys;print('base='+sys.argv[1]+' sha='+sys.argv[2])", "{base}", "{sha}"]}
        tree_cmd = {"title": "Tree", "cmd": ["python", "-c",
                                            "import json,os,sys;print(json.dumps({'cs': os.path.exists(os.path.join(sys.argv[1],'Assets','A.cs')),"
                                            "'hard_fails': ['cycle']}))", "{tree}"]}
        (parts, hard_fails), base, head = self.evidence_with(text_cmd, tree_cmd)
        self.assertEqual(parts[0], f"### Text\nbase={base} sha={head}")
        self.assertIn('"cs": true', parts[1], "the tree is the target commit")
        self.assertEqual(hard_fails, ["Tree: cycle"])

    def test_failing_evidence_command_stops_the_review(self):
        with self.assertRaises(SystemExit):
            self.evidence_with({"title": "Failing", "cmd": ["python", "-c", "raise SystemExit(3)"]})

    def test_no_evidence_commands_means_no_parts(self):
        self.assertEqual(self.evidence_with()[0], ([], []))

    def test_rules_start_with_the_plugin_scoring_doc_then_repo_files_at_the_target_commit(self):
        original, rv.CONTEXT_FILES = rv.CONTEXT_FILES, ("docs/X.md",)
        try:
            with self.repo_with_changes() as (base, head):
                parts = rv.rule_files(base)
        finally:
            rv.CONTEXT_FILES = original
        self.assertTrue(parts[0].startswith("### Scoring rules"))
        self.assertIn("## Detailed review scoring", parts[0])
        self.assertEqual(parts[1], f"### docs/X.md (commit {base[:7]})\n" + "before\n" * 2 + "before")

    def test_detailed_diff_keeps_code_packages_and_settings_but_only_stats_for_data_files(self):
        with self.repo_with_changes() as (base, head):
            text = "\n".join(rv.diff_part(base, head))
        self.assertIn("+after-A.cs", text)
        self.assertIn("+after-manifest.json", text, "Packages/ is shown in full")
        self.assertIn("+after-ProjectSettings.asset", text, "ProjectSettings/ is shown in full")
        self.assertNotIn("+after-T.asset", text, "data files show only stats")
        self.assertIn("Assets/Data/T.asset", text)

    def test_diff_shows_only_stats_for_tests_tools_docs_and_assets(self):
        with self.repo_with_changes() as (base, head):
            text = "\n".join(rv.diff_part(base, head))
        for name in ("FooTests.cs", "x.py", "X.md", "Hero.png"):
            self.assertNotIn("+after-" + name, text, f"{name} shows only stats")
        self.assertIn("Assets/UI/Tests/EditMode/FooTests.cs", text)
        self.assertIn("docs/X.md", text)

    def test_changed_paths_include_both_sides_of_a_rename(self):
        with self.repo_with_changes() as (base, head):
            changed = rv.changed_paths(base, head)
        self.assertIn("Assets/Old.uss", changed)
        self.assertIn("Assets/New.uss", changed)
        self.assertIn("Packages/manifest.json", changed)

    def test_minimal_material_has_stats_only_for_tests_and_leaves_out_the_scoring_doc(self):
        original, rv.CONTEXT_FILES = rv.CONTEXT_FILES, ("docs/X.md",)
        try:
            with self.repo_with_changes() as (base, head):
                text = rv.context(base, head, [], "PR body", "minimal")
        finally:
            rv.CONTEXT_FILES = original
        self.assertIn("+after-A.cs", text)
        self.assertNotIn("+after-FooTests.cs", text)
        self.assertNotIn("Scoring rules", text)

    def test_re_review_material_carries_the_earlier_scores_and_only_the_later_diff(self):
        original, rv.CONTEXT_FILES = rv.CONTEXT_FILES, ("docs/X.md",)
        try:
            with self.repo_with_changes() as (base, head):
                text = rv.context(base, head, [], "", "detailed", earlier=(head, {"ratings": {"a1": {"quant": 2}}}))
        finally:
            rv.CONTEXT_FILES = original
        self.assertIn("### Previous scoring", text)
        self.assertIn('"quant": 2', text)
        self.assertNotIn("+after-A.cs", text, "the diff up to the previous review commit is not carried again")
        self.assertIn("This is a re-review of the improvement", rv.prompt("detailed", head, "CI", text, incremental=True))
        self.assertNotIn("This is a re-review of the improvement", rv.prompt("detailed", head, "CI", text))

    def test_earlier_reviews_are_read_per_reviewer_next_to_the_verdict(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in (("verdict", {"git_sha": "abc"}), ("claude", {"ratings": {}})):
                with open(os.path.join(tmp, f"{name}.json"), "w", encoding="utf-8") as file:
                    json.dump(data, file)
            self.assertEqual(rv.previous_reviews(os.path.join(tmp, "verdict.json")), ("abc", {"claude": {"ratings": {}}}))

    def test_detailed_review_without_spec_is_refused_before_anything_runs(self):
        for argv in (["--level", "detailed", "--base", "origin/develop"], ["--level", "detailed", "--base", "origin/develop", "--spec"]):
            with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
                rv.main(argv)
            self.assertEqual(stop.exception.code, 2)


TEST = "Assets/UI/Tests/EditMode/FooTests.cs"
SLICE = {"id": "s1", "title": "First slice", "kind": "change", "files": ["Assets/A.cs", "Assets/UI/"], "complexity": "simple",
         "acceptance": ["Do A", "No B"], "depends_on": [], "retire": {TEST: "checks the removed structure"}}
ROWS = [("M", ["Assets/A.cs"]), ("A", ["Assets/A.cs.meta"]), ("A", ["Assets/UI/Panel/View.cs"]), ("M", [TEST])]


class MinimalReviewTests(unittest.TestCase):
    def test_ordinary_slice_merges_on_machine_checks_without_a_reviewer(self):
        machine = rv.machine_facts(ROWS, SLICE, [], [])
        self.assertEqual((machine["review"], machine["criteria"]), ([], ["Do A", "No B"]))

    def test_reviewer_is_called_only_where_a_late_catch_is_expensive(self):
        self.assertIn("depend", rv.machine_facts(ROWS, SLICE, ["s2", "s3"], [])["review"][0])
        self.assertIn("complex", rv.machine_facts(ROWS, {**SLICE, "complexity": "complex"}, [], [])["review"][0])
        outside = rv.machine_facts(ROWS + [("M", ["Assets/B.cs"])], SLICE, [], [])["review"]
        self.assertEqual(len(outside), 1)
        self.assertIn("Assets/B.cs", outside[0])
        self.assertEqual(rv.outside_declared(ROWS + [("M", ["Assets/A.csv"])], SLICE), ["Assets/A.csv"], "a different file with the same prefix")
        self.assertTrue(rv.machine_facts(ROWS, None, [], [])["review"], "if the slice is unknown, the reviewer goes by the PR body")

    def test_minimal_prompt_lists_the_criteria_of_this_slice(self):
        text = rv.prompt("minimal", "abc", "evidence", "material", rv.machine_facts(ROWS, SLICE, ["s2"], []))
        self.assertIn("- c1: Do A", text)
        self.assertIn("- c2: No B", text)
        self.assertIn("other slices depend on it (s2)", text)

    def state(self, tmp):
        path = os.path.join(tmp, "demo.json")
        with open(path, "w", encoding="utf-8") as file:
            json.dump({"loop_branch": "loop/demo", "slices": [SLICE, {**SLICE, "id": "s2", "depends_on": ["s1"]}]}, file)
        return path

    def test_slice_and_the_slices_depending_on_it_come_from_the_state_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = self.state(tmp)
            self.assertEqual(rv.slice_of(path, "task/demo-s1"), (SLICE, ["s2"]))
            self.assertEqual(rv.slice_of(path, "task/demo-s9"), (None, []))
        self.assertEqual(rv.slice_of(None, "task/demo-s1"), (None, []))

    def test_detailed_material_carries_every_slice_criteria_and_retired_tests(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rv.shape, "report", return_value=["2 files"]) as report:
            text = "\n".join(rv.loop_parts(self.state(tmp), "origin/develop"))
        report.assert_called_once_with(rv.ROOT, "origin/develop", rv.CONFIG["shape"], rv.is_test)
        self.assertIn("2 files", text)
        self.assertIn("#### s1 First slice (change)", text)
        self.assertIn("- No B", text)
        self.assertIn(f"- retired test {TEST}: checks the removed structure", text)

    def test_detailed_prompt_points_at_the_scoring_document_and_minimal_does_not(self):
        text = rv.prompt("detailed", "abc", "CI", "material")
        self.assertIn("\"Scoring rules\" document", text)
        with open(rv.SCORING, encoding="utf-8") as file:
            self.assertIn("starts with `WHY:` against the code", file.read(), "the detailed review checks every new WHY comment")
        with open(rv.SCORING, encoding="utf-8") as file:
            self.assertIn("subtraction", file.read().lower(), "the scoring document is what carries the subtraction rule")
        self.assertNotIn("Scoring rules", rv.prompt("minimal", "abc", "CI", "material", rv.machine_facts(ROWS, SLICE, ["s2"], [])))
        self.assertNotIn("judge by code, spec, and scope", rv.MINIMAL_EVIDENCE)


if __name__ == "__main__":
    unittest.main()
