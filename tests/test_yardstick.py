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
print(json.dumps({"heldout_loss": loss, "evaluation_set": {"selection": "lowest-sha256-v1", "sha256": sha256}, "weights_sha256": "9" * 64}))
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

    def run_yardstick(self, answers, model="waldo-code-3-r0001-merge", *options):
        environment = dict(os.environ, WALDO=self.waldo, FAKE_SEEN=self.seen, FAKE_ANSWERS=json.dumps(answers))
        return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "yardstick.py"), model, "--probes", self.probes, *options],
                              capture_output=True, text=True, env=environment)

    # A runs repo clone with the runs named, each a run file.
    def runs(self, *names):
        clone = os.path.join(self.tmp.name, "runs-clone")
        for name in names:
            os.makedirs(os.path.join(clone, "runs", name))
            with open(os.path.join(clone, "runs", name, "run.yaml"), "w") as file:
                file.write(f"join:\n  name: {name}\n")
        return clone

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

    # With --record, the scores go in the runs repo too (docs/results.md), the run and round read from a merge's name:
    # scores/<run>/<model>.json, outside runs/<run>/, where any other file would be an edit to a running segment.
    def test_record_writes_a_score_file_beside_the_runs_records(self):
        clone, model = self.runs("carry-m-1"), "waldo-carry-m-1-r0003-merge-4d3d3341c845"
        done = self.run_yardstick(self.answers(), model, "--record", clone)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(os.path.join(clone, "scores", "carry-m-1", f"{model}.json")) as file:
            score = json.load(file)
        self.assertRegex(score.pop("scored_at"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(score, {"kind": "waldo-join-score", "schema": 1, "model": model, "model_sha256": "9" * 64, "run": "carry-m-1",
                                 "round": 3, "scorer": "yardstick", "records": {unit: f"{seed:x}" * 64 for unit, seed in self.units.items()},
                                 "waldo": "waldo", "losses": {"go": 4.0, "python": 4.5, "rust": 5.0, "typescript": 4.25}, "mean": 4.4375,
                                 "source": "measured"})
        self.assertIn("mean        4.438", done.stdout, "printed as before")

    # A model whose name isn't a run's merge, such as a grown base, needs its run given, and is scored for no round.
    def test_a_model_name_that_names_no_run_needs_one_given(self):
        clone, model = self.runs("grow-16-1"), "waldo-carry-m-1-grown-16"
        done = self.run_yardstick(self.answers(), model, "--record", clone)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"{model} isn't a run's merge (waldo-<run>-r<round>-merge-<hash>); give --run, and --round if it has one", done.stderr)
        self.assertEqual(os.listdir(self.seen), [], "refused before anything is scored")
        done = self.run_yardstick(self.answers(), model, "--record", clone, "--run", "grow-16-1")
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(os.path.join(clone, "scores", "grow-16-1", f"{model}.json")) as file:
            self.assertEqual({key: value for key, value in json.load(file).items() if key in ("run", "round")}, {"run": "grow-16-1", "round": None})

    # A hand model, on no run, is recorded for its experiment: scores/<experiment>/<model>.json, run null.
    def test_a_hand_model_is_recorded_for_its_experiment(self):
        clone, model = self.runs("carry-m-1"), "slices-language-12-1-mean"
        done = self.run_yardstick(self.answers(), model, "--record", clone, "--run", "carry-m-1", "--experiment", "many-slices")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("--experiment is for a hand model, on no run: give one or the other", done.stderr)
        done = self.run_yardstick(self.answers(), model, "--record", clone, "--experiment", "many-slices")
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(os.path.join(clone, "scores", "many-slices", f"{model}.json")) as file:
            self.assertEqual({key: value for key, value in json.load(file).items() if key in ("run", "round", "experiment")},
                             {"run": None, "round": None, "experiment": "many-slices"})

    def test_a_run_not_in_the_clone_is_refused(self):
        clone = self.runs("carry-m-1")
        done = self.run_yardstick(self.answers(), "waldo-code-3-r0001-merge-4d3d3341c845", "--record", clone)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"runs/code-3 isn't in {clone}", done.stderr)
        self.assertEqual(os.listdir(self.seen), [])

    # A score file is named for its model and run: a name that would put it anywhere but scores/<run>/ is refused unscored.
    def test_a_model_or_run_that_isnt_a_plain_name_is_refused(self):
        clone = self.runs("grow-16-1")
        for model, run in ((os.path.join(self.tmp.name, "elsewhere", "waldo-grown"), "grow-16-1"), ("../../../escaped", "grow-16-1"),
                           ("waldo-grown", "../grow-16-1")):
            done = self.run_yardstick(self.answers(), model, "--record", clone, "--run", run)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("isn't a plain name, which a score file is named for", done.stderr)
        self.assertEqual(os.listdir(self.seen), [])

    # With --run naming the run a merge's name gives, its round still comes from the name.
    def test_a_merges_round_comes_from_its_name_with_its_run_given(self):
        clone, model = self.runs("carry-m-1"), "waldo-carry-m-1-r0003-merge-4d3d3341c845"
        done = self.run_yardstick(self.answers(), model, "--record", clone, "--run", "carry-m-1")
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(os.path.join(clone, "scores", "carry-m-1", f"{model}.json")) as file:
            self.assertEqual(json.load(file)["round"], 3)


if __name__ == "__main__":
    unittest.main()
