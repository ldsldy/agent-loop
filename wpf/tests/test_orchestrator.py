"""Self-check of the orchestrator decisions: python -I tests/test_orchestrator.py (runs without GitHub)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["AGENT_LOOP_ROOT"] = os.path.join(HERE, "fixture")  # fixture .agent-loop
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import orchestrator as o  # noqa: E402


def issue(number, labels=("ready-for-agent",), body=""):
    return {"number": number, "title": f"Issue {number}", "labels": [{"name": n} for n in labels], "body": body}


class BlockersTests(unittest.TestCase):
    def test_reads_every_number_on_blocked_by_lines(self):
        self.assertEqual(o.blockers("before\nBlocked by: #7\nafter"), [7])
        self.assertEqual(o.blockers("Blocked by #19, #30"), [19, 30])
        self.assertEqual(o.blockers("related #4"), [])


class IssueStateTests(unittest.TestCase):
    def test_human_label_wins(self):
        self.assertEqual(o.issue_state(issue(5, ("human", "ready-for-agent")), set(), set())[0], "human")

    def test_open_blocker_outside_the_milestone_blocks(self):
        self.assertEqual(o.issue_state(issue(18, body="Blocked by: #7"), {7, 18}, {18}), ("blocked", [7]))

    def test_closed_or_same_milestone_blocker_does_not_block(self):
        self.assertEqual(o.issue_state(issue(18, body="Blocked by: #7"), {18}, {18})[0], "ready")
        self.assertEqual(o.issue_state(issue(18, body="Blocked by: #17"), {17, 18}, {17, 18})[0], "ready")

    def test_without_ready_label_it_is_not_ready(self):
        self.assertEqual(o.issue_state(issue(114, ("needs-triage",)), {114}, {114})[0], "not-ready")


class PickTests(unittest.TestCase):
    def test_a_milestone_starts_only_when_every_open_issue_is_ready(self):
        ready = o.milestone_report({"number": 5, "title": "Code cleanup"}, [issue(114)], {114})
        mixed = o.milestone_report({"number": 1, "title": "UI"}, [issue(17), issue(18, body="Blocked by: #7")], {7, 17, 18})
        empty = o.milestone_report({"number": 2, "title": "Empty"}, [], set())
        self.assertTrue(ready["startable"])
        self.assertFalse(mixed["startable"])
        self.assertFalse(empty["startable"])
        self.assertEqual(o.pick([mixed, ready, empty])["number"], 5)

    def test_lowest_numbered_startable_milestone_first_or_none(self):
        a = o.milestone_report({"number": 3, "title": "a"}, [issue(1)], {1})
        b = o.milestone_report({"number": 2, "title": "b"}, [issue(2)], {2})
        self.assertEqual(o.pick([a, b])["number"], 2)
        self.assertIsNone(o.pick([]))


if __name__ == "__main__":
    unittest.main()
