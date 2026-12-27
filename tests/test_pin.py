import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from relay import waldo_join  # noqa: E402


def read(path):
    with open(os.path.join(ROOT, path)) as file:
        return file.read()


# The code series' plan as staged here for the organizer to sign: each rung pinned to its files and checking as the relay
# checks it (ADR 0006), the organizer's own keys listed, DiLoCo's merge, and a first rung the series can climb from.
class StagedPlanTest(unittest.TestCase):
    def test_the_staged_code_plan_checks_and_pins_its_rungs(self):
        joiner, plan = waldo_join(), json.loads(read("series/code.yaml"))
        self.assertEqual(plan["version"], 3)
        self.assertEqual(len(plan["own"]), 3)
        self.assertTrue(all(joiner.KEY.fullmatch(key) for key in plan["own"]))
        self.assertNotIn("provider", plan, "until series/code/provider.json is filled in")
        self.assertFalse([prompt for prompt in plan["prompts"] if prompt.endswith("\n")], "mid-line, so the model goes on with code, not a blank line")
        self.assertTrue(joiner.climbable(plan["ladder"], "code"))
        # Four rounds and forty of six units at 11,173,888 tokens each, the schedule and budget at three identities, in tokens.
        self.assertEqual([(step["rung"], step.get("gate_tokens"), step.get("budget_tokens"), "rounds" in step) for step in plan["ladder"]],
                         [("base-20m", 268173312, 2681733120, False), ("base-20m-2", 268173312, 2681733120, False)])
        gates = {}
        for step in plan["ladder"]:
            template, files = joiner.rung_files(step, lambda path: read(path) if os.path.exists(os.path.join(ROOT, path)) else None)
            self.assertEqual(files, {"tokenizer.json": read("series/code/base-20m/tokenizer.json")}, "the same tokenizer, pinned")
            block = yaml.safe_load(template)["join"]
            self.assertEqual(block["merge"], {"method": "diloco-nesterov-f32-v1", "momentum": 0.9, "learning_rate": 0.7, "across_segments": True})
            gates[step["rung"]] = set(block["gates"][0]["heldout_loss_at_most"].values())
        self.assertEqual(gates, {"base-20m": {3.2}, "base-20m-2": {0.5}}, "the first rung reachable, the second out of reach")

    # `make rung0` writes base-20m alone, so base-20m-2 is kept to it by hand: the same run but for its gate.
    def test_the_second_rung_is_the_first_but_for_its_gate(self):
        first, second = (yaml.safe_load(read(f"series/code/{rung}/run.yaml")) for rung in ("base-20m", "base-20m-2"))
        for run in (first, second):
            del run["join"]["gates"]
        self.assertEqual(second, first)

    # Early ends cut base-20m's pretrain stage to what's left of its gate_tokens, its other rounds keys kept, as join reads YAML.
    def test_base_20ms_stage_is_cut_to_whats_left_of_its_gate_tokens(self):
        joiner, template, pace = waldo_join(), read("series/code/base-20m/run.yaml"), 6 * 11173888
        base = {"model": "m", "url": "file:///s/code-7/alice/m", "model_sha256": "a" * 64, "files": {"model.safetensors": "a" * 64}}
        for trained, left in ((0, 4), (2 * pace, 2), (2 * pace + 1, 2), (3 * pace + pace // 2, 1)):
            rounds = joiner.scheduled(template, trained, 268173312)
            written = joiner.roll(template, "code-8", base, {"alice": "ssh-ed25519 AAAA"}, "code-8: test", rounds=rounds)
            self.assertEqual(yaml.safe_load(written)["join"]["rounds"], {"bootstrap_tokens": 16777216, "pretrain": left, "tokens_per_round": 11173888})



class PinTest(unittest.TestCase):
    def test_a_plans_rungs_are_pinned_to_the_files_beside_it(self):
        with tempfile.TemporaryDirectory() as runs:
            os.makedirs(os.path.join(runs, "series", "code", "base"))
            for name, text in (("run.yaml", "kind: waldo-model-compose\n"), ("tokenizer.json", "{}\n")):
                with open(os.path.join(runs, "series", "code", "base", name), "w") as file:
                    file.write(text)
            plan = {"kind": "waldo-join-series", "series": "code", "prompts": ["fn main() {\n"],
                    "ladder": [{"rung": "base", "template": {"path": "series/code/base/run.yaml", "sha256": "0" * 64},
                                "files": {"tokenizer.json": "0" * 64}, "rounds": 4}]}
            path = os.path.join(runs, "series", "code.yaml")
            with open(path, "w") as file:
                json.dump(plan, file)
            subprocess.run([sys.executable, os.path.join(ROOT, "tools", "pin.py"), path], check=True)
            with open(path) as file:
                text = file.read()
        pinned = json.loads(text)["ladder"][0]
        self.assertEqual(pinned["template"]["sha256"], hashlib.sha256(b"kind: waldo-model-compose\n").hexdigest())
        self.assertEqual(pinned["files"], {"tokenizer.json": hashlib.sha256(b"{}\n").hexdigest()})
        self.assertEqual(json.loads(text)["prompts"], ["fn main() {\n"])
        self.assertTrue(text.endswith("}\n"))


if __name__ == "__main__":
    unittest.main()
