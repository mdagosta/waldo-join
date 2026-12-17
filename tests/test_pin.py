import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
