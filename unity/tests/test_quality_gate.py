"""self-check of the quality_gate verdict rules: python -I tests/test_quality_gate.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["AGENT_LOOP_ROOT"] = os.path.join(HERE, "fixture")  # fixture .agent-loop
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import quality_gate as qg  # noqa: E402


def review(grade=4, gate="pass", **overrides):
    data = {
        "schema": qg.SCHEMA,
        "ratings": {item: {"quant": grade, "qual": grade, "evidence": "f.cs:1"}
                    for group in qg.RUBRIC.values() for item, *_ in group},
        "gates": {g: {"status": gate, "evidence": "CI run 1"} for g, *_ in qg.GATES},
        "critical": 0, "criticalEvidence": "reviewed",
    }
    data.update(overrides)
    return data


class JudgeTests(unittest.TestCase):
    def test_item_score_follows_the_60_40_formula(self):
        self.assertEqual(qg.item_score(20, {"quant": 4, "qual": 2}), 20 * (0.6 + 0.2))
        self.assertIsNone(qg.item_score(20, {"quant": 4}))

    def test_full_marks_with_evidence_and_gates_is_approved(self):
        self.assertEqual(qg.judge(review())["verdict"], "approved")

    def test_each_group_must_pass_on_its_own(self):
        data = review()
        for item, *_ in qg.RUBRIC["b"]:
            data["ratings"][item] = {"quant": 3, "qual": 2, "evidence": "x"}  # B = 65
        result = qg.judge(data)
        self.assertEqual(result["verdict"], "revise")
        self.assertEqual(result["a"]["score"], 100)

    def test_unchecked_gate_or_missing_rating_is_incomplete_not_passed(self):
        self.assertEqual(qg.judge(review(gate="unchecked"))["verdict"], "incomplete")
        data = review()
        del data["ratings"]["b2"]
        self.assertEqual(qg.judge(data)["verdict"], "incomplete")

    def test_na_is_allowed_only_on_marked_gates(self):
        data = review()
        data["gates"]["state"] = {"status": "na", "evidence": "no network changes"}
        self.assertEqual(qg.judge(data)["verdict"], "approved")
        data["gates"]["tests"] = {"status": "na", "evidence": "none"}
        self.assertEqual(qg.judge(data)["verdict"], "incomplete")

    def test_failed_gate_or_critical_blocks_regardless_of_score(self):
        self.assertEqual(qg.judge(review(gate="fail"))["verdict"], "blocked")
        self.assertEqual(qg.judge(review(critical=1))["verdict"], "blocked")

    def test_other_schema_is_rejected(self):
        with self.assertRaises(ValueError):
            qg.judge(review(schema="v0"))

    def test_critical_review_is_required(self):
        self.assertEqual(qg.judge(review(criticalEvidence=""))["verdict"], "incomplete")
        self.assertEqual(qg.judge(review(critical=None))["verdict"], "incomplete")


def signed(name, sha="abc", **overrides):
    return {**review(**overrides), "reviewer": name, "git_sha": sha}


class JudgeAllTests(unittest.TestCase):
    def test_every_required_reviewer_must_pass_on_the_same_commit(self):
        reviews = [signed(name) for name in qg.REQUIRED_REVIEWERS]
        self.assertEqual(qg.judge_all(reviews, "abc")["verdict"], "approved")

    def test_missing_reviewer_or_other_commit_is_incomplete(self):
        self.assertEqual(qg.judge_all([signed("claude")], "abc")["verdict"], "incomplete")
        reviews = [signed("claude"), signed("codex", sha="old")]
        result = qg.judge_all(reviews, "abc")
        self.assertEqual(result["verdict"], "incomplete")
        self.assertTrue(any("old" in reason for reason in result["reasons"]))

    def test_one_low_reviewer_fails_the_gate_and_marks_disagreement(self):
        low = signed("codex")
        for item, *_ in qg.RUBRIC["b"]:
            low["ratings"][item] = {"quant": 3, "qual": 2, "evidence": "x"}
        result = qg.judge_all([signed("claude"), low], "abc")
        self.assertEqual(result["verdict"], "revise")
        self.assertTrue(result["disagreement"])

    def test_failed_ci_blocks_regardless_of_scores(self):
        reviews = [signed(name) for name in qg.REQUIRED_REVIEWERS]
        self.assertEqual(qg.judge_all(reviews, "abc", "failure")["verdict"], "blocked")

    def test_any_blocked_reviewer_blocks(self):
        result = qg.judge_all([signed("claude"), signed("codex", critical=1)], "abc")
        self.assertEqual(result["verdict"], "blocked")


class RubricTests(unittest.TestCase):
    def test_each_group_weighs_100(self):
        for group, items in qg.RUBRIC.items():
            self.assertEqual(sum(weight for _, _, weight, _ in items), 100, group)

    def test_review_schema_is_strict(self):
        def check(node):
            if node.get("type") == "object":
                self.assertFalse(node["additionalProperties"])
                self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
                for child in node["properties"].values():
                    check(child)
            if "items" in node:
                check(node["items"])
        check(qg.review_schema())
        self.assertIn("b1", qg.review_schema()["properties"]["ratings"]["properties"])
        self.assertIn("gates", qg.review_schema()["properties"])


CRITERIA = ["Do A", "No B"]


def minimal(status="pass", sha="abc", **checks):
    data = {"schema": qg.SCHEMA, "reviewer": "claude", "git_sha": sha,
            "checks": {item: {"status": status, "evidence": "x"} for item in qg.criteria_ids(len(CRITERIA))}}
    for item, value in checks.items():
        data["checks"][item] = {"status": value, "evidence": "x"}
    return data


REVIEWED = {"hard_fails": [], "review": ["another slice depends on it (s2)"], "criteria": CRITERIA}
MACHINE_ONLY = {"hard_fails": [], "review": [], "criteria": CRITERIA}


class JudgeMinimalTests(unittest.TestCase):
    def test_every_acceptance_criterion_passing_passes_without_ci(self):
        self.assertEqual(qg.judge_minimal([minimal()], "abc", REVIEWED)["verdict"], "pass")
        # Slice PRs do not run CI: a failing CI value passed in is not used in the verdict.
        self.assertEqual(qg.judge_minimal([minimal()], "abc", {**REVIEWED, "ci": "failure"})["verdict"], "pass")

    def test_any_failed_criterion_or_machine_fact_fails_and_names_the_criterion(self):
        verdict = qg.judge_minimal([minimal(c2="fail")], "abc", REVIEWED)
        self.assertEqual(verdict["verdict"], "fail")
        self.assertIn("No B", verdict["failed"][0])
        self.assertEqual(qg.judge_minimal([minimal()], "abc", {**REVIEWED, "hard_fails": ["cycle"]})["verdict"], "fail")

    def test_unknown_criterion_missing_reviewer_or_other_commit_is_incomplete(self):
        self.assertEqual(qg.judge_minimal([minimal(c1="unknown")], "abc", REVIEWED)["verdict"], "incomplete")
        self.assertEqual(qg.judge_minimal([], "abc", REVIEWED)["verdict"], "incomplete")
        self.assertEqual(qg.judge_minimal([minimal(sha="old")], "abc", REVIEWED)["verdict"], "incomplete")

    def test_slice_with_no_reason_to_review_merges_on_machine_checks_alone(self):
        self.assertEqual(qg.judge_minimal([], "abc", MACHINE_ONLY)["verdict"], "pass")
        self.assertEqual(qg.judge_minimal([], "abc", {**MACHINE_ONLY, "hard_fails": ["cycle"]})["verdict"], "fail")

    def test_minimal_schema_is_strict_and_asks_one_answer_per_criterion(self):
        schema = qg.minimal_schema(2)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["checks"]["required"], ["c1", "c2"])
        self.assertIn("- c2: No B", qg.minimal_text(CRITERIA))


if __name__ == "__main__":
    unittest.main()
