"""self-check of the models.json shape: python -I tests/test_models.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["AGENT_LOOP_ROOT"] = os.path.join(HERE, "fixture")  # fixture .agent-loop
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from loopconfig import MODELS, effort  # noqa: E402

EFFORTS = {"low", "medium", "high", "xhigh", "max"}


class AgentModelsTests(unittest.TestCase):
    def test_every_role_has_a_model_and_a_valid_effort(self):
        self.assertIn(MODELS["default_effort"], EFFORTS)
        sections = [MODELS["design"], MODELS["implement"], *(r for level in MODELS["review"].values() for r in level["reviewers"].values())]
        for section in sections:
            self.assertIn(effort(section), EFFORTS)
        self.assertTrue({"complex", "medium", "simple"} <= set(MODELS["design"]["by_complexity"]))
        self.assertIn("default", MODELS["implement"]["by_complexity"])

    def test_review_levels_name_reviewers_with_models(self):
        for level in ("minimal", "detailed"):
            reviewers = MODELS["review"][level]["reviewers"]
            self.assertTrue(reviewers)
            self.assertTrue(all(r["model"] for r in reviewers.values()), level)

    def test_explicit_effort_overrides_the_default(self):
        self.assertEqual(effort({"effort": "high"}), "high")
        self.assertEqual(effort({}), MODELS["default_effort"])


class RequiredConfigTests(unittest.TestCase):
    def test_a_config_missing_required_keys_stops_and_names_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(os.path.join(HERE, "fixture", ".agent-loop"), os.path.join(tmp, ".agent-loop"))
            path = os.path.join(tmp, ".agent-loop", "config.json")
            with open(path, encoding="utf-8") as file:
                config = json.load(file)
            del config["asset_globs"]
            del config["shape"]["max_depth"]
            with open(path, "w", encoding="utf-8") as file:
                json.dump(config, file)
            scripts = os.path.join(os.path.dirname(HERE), "scripts")
            done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {scripts!r}); import loopconfig"],
                                  env={**os.environ, "AGENT_LOOP_ROOT": tmp}, capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("lacks required keys: asset_globs, shape.max_depth", done.stderr)


if __name__ == "__main__":
    unittest.main()
