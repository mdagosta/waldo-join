import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "slices.py")

LANGUAGES = {"Go": ["golang/go", "spf13/cobra", "gin-gonic/gin", "junegunn/fzf"], "Python": ["psf/requests", "pallets/flask", "django/django"],
             "Rust": ["rust-lang/rust", "sharkdp/bat", "sharkdp/fd"], "TypeScript": ["microsoft/vscode", "vuejs/core", "nestjs/nest"]}
TOKENS = {"golang/go": 100, "spf13/cobra": 5, "gin-gonic/gin": 20, "junegunn/fzf": 30, "psf/requests": 30, "pallets/flask": 25,
          "django/django": 60, "rust-lang/rust": 80, "sharkdp/bat": 10, "sharkdp/fd": 12, "microsoft/vscode": 70, "vuejs/core": 20,
          "nestjs/nest": 15}
MANIFEST = "kind: manifest\nsources:\n" + "".join(f"  - name: {repo}\n    content: {{programming_languages: [{language}]}}\n"
                                                  for language, repos in LANGUAGES.items() for repo in repos)
MIXED = {f"mix-{number}": [f"some/repo-{number}"] for number in range(1, 7)}
TEMPLATE = yaml.safe_dump({
    "kind": "waldo-model-compose", "schema": 1, "interaction": {"template": "user-assistant-v1"},
    "architecture": {"family": "decoder-transformer", "tokenizer": {"artifact_path": "tokenizer.json"}},
    "stages": [{"name": "pretrain", "type": "pre-training", "filter": {"main_content": True, "metadata": {"source_path": {"include": ["*/*.py"]}}},
                "corpora": [{"path": "code/permissive"}],
                "parameters": {"steps": 512, "batch_size": 32, "sequence_length": 1024, "learning_rate": 0.0006, "warmup_steps": 32,
                               "checkpoint_every": 64}}],
    "join": {"name": None, "units": MIXED, "rounds": {"pretrain": 4, "tokens_per_round": 11173888}}}, sort_keys=False)
SWEEP = ("kind: waldo-model-compose\nschema: 1\nbase:\n  merge:\n"
         + "".join(f"    - model: waldo-code-5-r0000-mix-{number}-alice-{number}{'0' * 11}\n      weight: 11173888\n" for number in range(1, 7))
         + "  outer:\n    method: diloco-nesterov-f32-v1\n    momentum: 0\n    learning_rate: 1.5\n    previous: code-4-final\n    carry_momentum: false\n")
# Records its calls; a model named "*fail*" fails to train; scoring answers each model's loss from its name's length.
# Like waldo, it takes the first python3 on PATH, and only waldo-join's has MLX.
FAKE = """import json, os, shutil, sys
if os.path.dirname(shutil.which("python3")) != os.environ["FAKE_MLX"]:
    sys.exit("fake waldo: model.backend=auto selected MLX, but it is not installed")
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
name = sys.argv[sys.argv.index("train") + 1]
if "--evaluate-only" in sys.argv:
    print(json.dumps({"evaluation_set": {"sha256": "a" * 64}, "heldout_loss": 3 + len(name) / 1000}))
elif "fail" in name:
    sys.exit("fake waldo: no")
"""


class SlicesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = {}
        for name, text in (("permissive.yaml", MANIFEST), ("run.yaml", TEMPLATE), ("tokens.json", json.dumps({"tokens": TOKENS})),
                           ("sweep.yaml", SWEEP), ("waldo.py", FAKE), ("probes/probe-go.yaml", "kind: x\nbase:\n    model: placeholder\n"),
                           ("probes/yardstick.json", json.dumps({"sha256": {"go": "a" * 64}}))):
            path = os.path.join(self.tmp, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as file:
                file.write(text)
            self.paths[name] = path
        waldo = os.path.join(self.tmp, "waldo")
        with open(waldo, "w") as file:
            file.write(f"#!/bin/sh\nexec {sys.executable} {self.paths['waldo.py']} \"$@\"\n")
        os.chmod(waldo, 0o755)
        # waldo-join's MLX python in its home, and a venv's python3 ahead of it on PATH, as `uv run` puts it.
        mlx, venv = os.path.join(self.tmp, ".waldo-join", "python", "bin"), os.path.join(self.tmp, "venv", "bin")
        for directory in (mlx, venv):
            os.makedirs(directory)
            os.symlink(sys.executable, os.path.join(directory, "python3"))
        self.env = {**{name: value for name, value in os.environ.items() if name != "WALDO_JOIN_HOME"}, "WALDO": waldo, "FAKE_LOG": os.path.join(self.tmp, "calls.log"), "HOME": self.tmp, "FAKE_MLX": mlx,
                    "PATH": venv + os.pathsep + os.environ["PATH"]}
        self.dir = os.path.join(self.tmp, "slices")

    def tearDown(self):
        subprocess.run(["rm", "-rf", self.tmp])

    def slices(self, *args, check=True):
        done = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, env=self.env)
        if check and done.returncode:
            raise ValueError(done.stderr)
        return done

    def pools(self):
        return json.loads(self.slices("pools", self.paths["permissive.yaml"], self.paths["run.yaml"], "--tokens", self.paths["tokens.json"]).stdout)

    def calls(self):
        with open(self.env["FAKE_LOG"]) as file:
            return file.read().splitlines()

    # Language slices: each language's repos, largest first, to whichever of its three slices holds least; a subset of
    # 4 takes one slice of each language, so every subset is all four languages, as the yardstick is.
    def test_language_slices_deal_each_language_three_ways_and_every_subset_has_every_language(self):
        language = self.pools()["pools"]["language"]
        self.assertEqual({name: unit["repos"] for name, unit in language["units"].items() if name.startswith("go-")},
                         {"go-1": ["golang/go"], "go-2": ["junegunn/fzf"], "go-3": ["gin-gonic/gin", "spf13/cobra"]})
        self.assertEqual(language["units"]["go-1"]["largest"], 1.0, "a slice that's one repo says so")
        # Rotated, so each language's largest-first slice (most like one repo) is in a different subset of 4, and their
        # spread is the noise, not one subset of giants.
        self.assertEqual(language["subsets"]["4"], [["go-1", "python-2", "rust-3", "typescript-1"], ["go-2", "python-3", "rust-1", "typescript-2"],
                                                   ["go-3", "python-1", "rust-2", "typescript-3"]])
        self.assertEqual([len(subset) for size in ("4", "8", "12") for subset in language["subsets"][size]], [4, 4, 4, 8, 8, 8, 12])
        for subset in language["subsets"]["8"] + language["subsets"]["12"]:
            self.assertEqual(sorted({name.split("-")[0] for name in subset}), ["go", "python", "rust", "typescript"])

    # The mixed pool: the segment's six units, reused, and six more on the same repos at another seed; no subset of 4 has
    # two on the same repos.
    def test_the_mixed_pool_reuses_the_segments_units_and_trains_six_more_on_their_repos(self):
        mixed = self.pools()["pools"]["mixed"]
        self.assertEqual(mixed["units"]["mix-1"], {"repos": ["some/repo-1"], "reuse": True})
        self.assertEqual(mixed["units"]["mix-1b"], {"repos": ["some/repo-1"], "reuse": False})
        for subset in mixed["subsets"]["4"]:
            self.assertEqual(len({name.rstrip("b") for name in subset}), 4, subset)
        self.assertEqual(len(mixed["subsets"]["12"][0]), 12)

    def test_a_language_with_fewer_repos_than_slices_is_refused(self):
        with open(self.paths["permissive.yaml"], "w") as file:
            file.write(MANIFEST.replace("  - name: sharkdp/fd\n    content: {programming_languages: [Rust]}\n", ""))
        with self.assertRaisesRegex(ValueError, "rust has 2 repos for 3 slices"):
            self.pools()

    def composed(self):
        pools = os.path.join(self.tmp, "pools.json")
        with open(pools, "w") as file:
            json.dump(self.pools(), file)
        self.slices("composes", pools, self.paths["run.yaml"], self.paths["sweep.yaml"], self.dir)
        with open(os.path.join(self.dir, "plan.json")) as file:
            return json.load(file)

    # A unit's compose is join's (unitCompose): from the base, one pre-training stage of a round's steps on its slice's
    # repos, its seeds, its last weights. The reused units and the base are named as the sweep's compose names them.
    def test_a_units_compose_is_joins_from_the_sweeps_base(self):
        plan = self.composed()
        self.assertEqual(plan["models"]["mixed"]["mix-1"], "waldo-code-5-r0000-mix-1-alice-100000000000")
        self.assertEqual(sorted(plan["train"]), sorted([f"slices-mix-{number}b" for number in range(1, 7)]
                                                        + [f"slices-{language}-{number}" for language in ("go", "python", "rust", "typescript")
                                                           for number in (1, 2, 3)]))
        with open(os.path.join(self.dir, "units", "slices-go-1.yaml")) as file:
            unit = yaml.safe_load(file)
        stage = unit["stages"][0]
        self.assertEqual((unit["base"], "join" in unit, "architecture" in unit), ({"model": "code-4-final"}, False, False))
        self.assertEqual(stage["filter"]["sources"]["include"], ["golang/go"])
        self.assertEqual(stage["filter"]["metadata"], {"source_path": {"include": ["*/*.py"]}}, "the template's file filter stays")
        parameters = stage["parameters"]
        self.assertEqual((parameters["steps"], parameters["epochs"], parameters["artifact_selection"], parameters["learning_rate"]),
                         (341, 1000, "final", 0.0006))
        self.assertNotEqual(parameters["seed"], parameters["evaluation_seed"])

    # A subset's merges: the plain mean, and the outer step at DiLoCo's fresh scale, lr x (1 + mu) = 0.7 x 1.9 = 1.33.
    def test_each_subset_merges_by_the_plain_mean_and_the_outer_step(self):
        plan = self.composed()
        self.assertEqual(len(plan["merges"]), 2 * 2 * 7)
        merge = plan["merges"]["slices-language-4-1-outer"]
        self.assertEqual((merge["pool"], merge["size"], merge["method"]), ("language", 4, "outer"))
        with open(os.path.join(self.dir, "merges", "slices-language-4-1-outer.yaml")) as file:
            compose = yaml.safe_load(file)
        self.assertEqual(compose["interaction"], {"template": "user-assistant-v1"})
        self.assertEqual(compose["base"]["merge"], [{"model": f"slices-{unit}", "weight": 11173888}
                                                    for unit in ("go-1", "python-2", "rust-3", "typescript-1")])
        self.assertEqual(compose["base"]["outer"], {"method": "diloco-nesterov-f32-v1", "momentum": 0, "learning_rate": 1.33,
                                                    "previous": "code-4-final", "carry_momentum": False})
        with open(os.path.join(self.dir, "merges", "slices-mixed-4-1-mean.yaml")) as file:
            compose = yaml.safe_load(file)
        self.assertNotIn("outer", compose["base"])
        self.assertEqual(compose["base"]["merge"][0]["model"], "waldo-code-5-r0000-mix-1-alice-100000000000")

    # train, merge and score each skip what's done, so a pass cut short goes on where it stopped; table reads the scores.
    def test_train_merge_score_and_table_go_on_where_they_stopped(self):
        self.composed()
        self.slices("train", self.dir, "--pool", "language")
        trained = [call.split()[2] for call in self.calls()]
        self.assertEqual(len(trained), 12)
        self.assertTrue(all(name.startswith("slices-") and "mix" not in name for name in trained))
        self.slices("train", self.dir)
        self.assertEqual(len(self.calls()), 18, "only the mixed pool's six are left")
        self.slices("merge", self.dir)
        self.slices("merge", self.dir)
        self.assertEqual(len(self.calls()), 18 + 28, "each merge once")
        self.slices("score", self.dir, "--probes", os.path.join(self.tmp, "probes"))
        scored = len(self.calls())
        self.assertEqual(scored, 18 + 28 + 28 + 24, "each merge and each unit, one probe each")
        self.slices("score", self.dir, "--probes", os.path.join(self.tmp, "probes"))
        self.assertEqual(len(self.calls()), scored)
        table = self.slices("table", self.dir).stdout
        self.assertIn("| language | 4 | mean |", table)
        self.assertIn("| mixed | 1 | unit |", table)

    # waldo-join's MLX python is in its home, wherever WALDO_JOIN_HOME puts it.
    def test_units_train_with_the_mlx_python_in_waldo_join_home_wherever_it_is(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.rename(os.path.join(self.tmp, ".waldo-join", "python"), os.path.join(elsewhere, "python"))
        self.env.update(WALDO_JOIN_HOME=elsewhere, FAKE_MLX=os.path.join(elsewhere, "python", "bin"))
        self.composed()
        self.slices("train", self.dir, "--pool", "language")
        self.assertEqual(len(self.calls()), 12)

    # Drift: one of the segment's units again at shorter budgets, by the segment's own seeds, beside the unit itself at its
    # full budget; train and score as the pools do, and the table goes by steps.
    def test_drift_retrains_a_unit_at_shorter_budgets_by_its_segments_seeds(self):
        directory = os.path.join(self.tmp, "drift")
        self.slices("drift", self.paths["run.yaml"], self.paths["sweep.yaml"], directory, "--unit", "mix-2", "--steps", "32", "170")
        with open(os.path.join(directory, "plan.json")) as file:
            plan = json.load(file)
        reused = "waldo-code-5-r0000-mix-2-alice-200000000000"
        self.assertEqual(plan["steps"], {"drift-mix-2-32": 32, "drift-mix-2-170": 170, reused: 341})
        self.assertEqual(sorted(plan["train"]), ["drift-mix-2-170", "drift-mix-2-32"])
        with open(os.path.join(directory, "units", "drift-mix-2-32.yaml")) as file:
            unit = yaml.safe_load(file)
        parameters = unit["stages"][0]["parameters"]
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import slices
        self.assertEqual((parameters["steps"], parameters["seed"], parameters["evaluation_seed"]),
                         (32, slices.piece_seed("code-5", 0, "mix-2"), slices.piece_seed("code-5", "mix-2")))
        self.assertEqual((parameters["warmup_steps"], parameters["checkpoint_every"]), (32, 32), "waldo takes each in 0..steps")
        self.assertEqual((unit["base"], unit["stages"][0]["filter"]["sources"]["include"]), ({"model": "code-4-final"}, ["some/repo-2"]))
        self.slices("train", directory)
        self.slices("score", directory, "--probes", os.path.join(self.tmp, "probes"))
        self.assertEqual(len(self.calls()), 2 + 3)
        table = self.slices("table", directory).stdout
        self.assertIn("| steps | mean |", table)
        self.assertIn("| 341 | 3.043 |", table)
        with self.assertRaises(ValueError):
            self.slices("drift", self.paths["run.yaml"], self.paths["sweep.yaml"], directory, "--unit", "mix-9")

    def test_a_unit_that_fails_to_train_stops_the_pass_and_isnt_marked_done(self):
        self.composed()
        os.rename(os.path.join(self.dir, "units", "slices-go-1.yaml"), os.path.join(self.dir, "units", "slices-go-1-fail.yaml"))
        plan_path = os.path.join(self.dir, "plan.json")
        with open(plan_path) as file:
            plan = json.load(file)
        plan["train"] = {("slices-go-1-fail" if name == "slices-go-1" else name): pool for name, pool in plan["train"].items()}
        with open(plan_path, "w") as file:
            json.dump(plan, file)
        failed = self.slices("train", self.dir, "--pool", "language", check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("slices-go-1-fail", failed.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "done", "slices-go-1-fail")))


if __name__ == "__main__":
    unittest.main()
