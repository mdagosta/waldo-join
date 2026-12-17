import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# A stand-in waldo: answers `--json model train <model> <compose> --evaluate-only` from FAKE_ANSWERS, by the compose's
# file name, and keeps each compose it was given under FAKE_SEEN.
FAKE = """#!/usr/bin/env python3
import json, os, sys
model, compose = sys.argv[4], sys.argv[5]
assert sys.argv[1:4] == ["--json", "model", "train"] and sys.argv[6:] == ["--evaluate-only"], sys.argv
seen = os.environ["FAKE_SEEN"]
with open(compose) as source, open(os.path.join(seen, os.path.basename(compose)), "w") as kept:
    kept.write(source.read())
loss, sha256 = json.loads(os.environ["FAKE_ANSWERS"])[os.path.basename(compose)]
print(json.dumps({"heldout_loss": loss, "evaluation_set": {"selection": "lowest-sha256-v1", "sha256": sha256}}))
"""

PROBE = "kind: waldo-model-compose\nschema: 1\nstages:\n    - name: pretrain\n      parameters:\n        evaluation_seed: {seed}\nbase:\n    model: baseline-code-2-r0000-mixed\n"


class YardstickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.probes, self.seen = os.path.join(self.tmp.name, "probes"), os.path.join(self.tmp.name, "seen")
        os.makedirs(self.probes)
        os.makedirs(self.seen)
        self.units = {"go": 1, "python": 2, "rust": 3, "typescript": 4}
        for unit, seed in self.units.items():
            with open(os.path.join(self.probes, f"probe-{unit}.yaml"), "w") as file:
                file.write(PROBE.format(seed=seed))
        self.yardstick({unit: f"{seed:x}" * 64 for unit, seed in self.units.items()})
        self.waldo = os.path.join(self.tmp.name, "waldo")
        with open(self.waldo, "w") as file:
            file.write(FAKE)
        os.chmod(self.waldo, 0o755)

    def yardstick(self, sha256):
        with open(os.path.join(self.probes, "yardstick.json"), "w") as file:
            json.dump({"from": "code-2 round 0's merge record", "sha256": sha256}, file)

    def run_yardstick(self, answers):
        environment = dict(os.environ, WALDO=self.waldo, FAKE_SEEN=self.seen, FAKE_ANSWERS=json.dumps(answers))
        return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "yardstick.py"), "waldo-code-3-r0001-merge", "--probes", self.probes],
                              capture_output=True, text=True, env=environment)

    def answers(self, **swapped):
        return {f"probe-{unit}.yaml": [loss, swapped.get(unit, f"{seed:x}" * 64)]
                for (unit, seed), loss in zip(self.units.items(), (4.0, 4.5, 5.0, 4.25))}

    def test_each_probe_scores_the_model_as_its_base_and_the_mean_is_the_four(self):
        done = self.run_yardstick(self.answers())
        self.assertEqual(done.returncode, 0, done.stderr)
        for unit, seed in self.units.items():
            with open(os.path.join(self.seen, f"probe-{unit}.yaml")) as file:
                self.assertEqual(file.read(), PROBE.format(seed=seed).replace("baseline-code-2-r0000-mixed", "waldo-code-3-r0001-merge"))
        self.assertEqual(done.stdout.splitlines()[:5], ["go          4.000", "python      4.500", "rust        5.000",
                                                         "typescript  4.250", "mean        4.438"])
        self.assertIn("sync 4.188, serial 3.693", done.stdout)

    def test_a_probe_scoring_other_records_is_refused(self):
        done = self.run_yardstick(self.answers(rust="f" * 64))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"rust scored the records {'f' * 64}, not the yardstick's {'3' * 64}", done.stderr)
        self.assertNotIn("mean", done.stdout)

    def test_a_yardstick_not_filled_in_is_refused(self):
        self.yardstick({unit: None for unit in self.units})
        done = self.run_yardstick(self.answers())
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("yardstick.json has no sha256 for go", done.stderr)
        self.assertEqual(os.listdir(self.seen), [], "nothing scored")

    def test_a_probe_whose_base_isnt_its_last_line_is_refused(self):
        with open(os.path.join(self.probes, "probe-go.yaml"), "a") as file:
            file.write("    revision: x\n")
        done = self.run_yardstick(self.answers())
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("probe-go.yaml doesn't end in base: model: <name>", done.stderr)


if __name__ == "__main__":
    unittest.main()
