import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MANIFEST = """kind: manifest
name: permissive
sources:
  - name: psf/requests
    content: {programming_languages: [Python]}
  - name: golang/go
    content: {programming_languages: [Go]}
  - name: vuejs/core
    content: {programming_languages: [Vue]}
  - name: expressjs/express
    content: {programming_languages: [JavaScript]}
  - name: nodejs/node
    content: {programming_languages: [C++]}
  - name: microsoft/TypeScript
    content: {programming_languages: [TypeScript]}
  - name: kgretzky/evilginx2
    content: {programming_languages: [Go]}
shards: []
"""

TEMPLATE = """kind: waldo-model-compose
stages:
  - name: pretrain
    type: pre-training
    filter:
      metadata:
        source_path:
          include:  # make rung0: globs
            [old]
          # make rung0: end
join:
  units:  # make rung0: units
    stale: [old/repo]
  # make rung0: end
  rounds: {pretrain: 1}
"""


TOKENS = {"psf/requests": 30, "golang/go": 100, "vuejs/core": 20, "expressjs/express": 10, "microsoft/TypeScript": 50,
          "pallets/flask": 25, "django/django": 60, "spf13/cobra": 5, "rust-lang/rust": 80}
MIXED = MANIFEST.replace("shards: []\n", "".join(f"  - name: {name}\n    content: {{programming_languages: [{language}]}}\n" for name, language in
                                                (("pallets/flask", "Python"), ("django/django", "Python"), ("spf13/cobra", "Go"),
                                                 ("rust-lang/rust", "Rust"))) + "shards: []\n")


class Rung0Test(unittest.TestCase):
    def written(self, *extensions, mixed=None, manifest_text=MANIFEST, tokens=None):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, template, counts = os.path.join(tmp, "permissive.yaml"), os.path.join(tmp, "run.yaml"), os.path.join(tmp, "tokens.json")
            for path, text in ((manifest, manifest_text), (template, TEMPLATE), (counts, json.dumps({"from": "a test", "tokens": tokens or TOKENS}))):
                with open(path, "w") as file:
                    file.write(text)
            mixing = ["--mixed", str(mixed), "--tokens", counts] if mixed else []
            done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "rung0.py"), manifest, template, "--depth", "3", *mixing,
                                   *(f"--extension={extension}" for extension in extensions)], capture_output=True, text=True)
            if done.returncode:
                raise ValueError(done.stderr)
            with open(template) as file:
                return file.read()

    # Mixed units: each language's repos, largest first, each to the unit holding the fewest tokens of that language,
    # ties to the unit with the fewest tokens in all, so every unit has some of every language and no unit the giants.
    def test_mixed_units_deal_each_languages_repos_to_the_unit_holding_least_of_it(self):
        compose = yaml.safe_load(self.written(".py", mixed=3, manifest_text=MIXED))
        # go: golang/go 100 to mix-1, cobra to mix-2; python: django 60 to mix-3 (fewest in all), requests to mix-2, flask
        # to mix-1; rust: rust 80 to mix-2 (35 against 125 and 60); typescript: TypeScript to mix-3, vue to mix-2, express to mix-1.
        self.assertEqual(compose["join"]["units"], {
            "mix-1": ["expressjs/express", "golang/go", "pallets/flask"],
            "mix-2": ["psf/requests", "rust-lang/rust", "spf13/cobra", "vuejs/core"],
            "mix-3": ["django/django", "microsoft/TypeScript"]})
        self.assertEqual(self.written(".py", mixed=3, manifest_text=MIXED), self.written(".py", mixed=3, manifest_text=MIXED), "the same twice")

    def test_a_repo_without_a_token_count_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no token count for golang/go"):
            self.written(".py", mixed=3, tokens={name: count for name, count in TOKENS.items() if name != "golang/go"})

    def test_units_are_repos_by_language_and_the_rest_and_the_left_out_are_left_out(self):
        compose = yaml.safe_load(self.written(".py"))
        self.assertEqual(compose["join"]["units"], {"go": ["golang/go"], "python": ["psf/requests"],
                                                    "typescript": ["expressjs/express", "microsoft/TypeScript", "vuejs/core"]})
        self.assertEqual(compose["join"]["rounds"], {"pretrain": 1}, "the rest of the template stays")

    def test_each_extension_has_a_glob_per_depth_since_a_star_stops_at_a_slash(self):
        compose = yaml.safe_load(self.written(".py", ".go"))
        self.assertEqual(compose["stages"][0]["filter"]["metadata"]["source_path"]["include"],
                         ["*/*.py", "*/*/*.py", "*/*/*/*.py", "*/*.go", "*/*/*.go", "*/*/*/*.go"])

    def test_writing_twice_writes_the_same(self):
        once = self.written(".py")
        with tempfile.TemporaryDirectory() as tmp:
            manifest, template = os.path.join(tmp, "permissive.yaml"), os.path.join(tmp, "run.yaml")
            for path, text in ((manifest, MANIFEST), (template, once)):
                with open(path, "w") as file:
                    file.write(text)
            subprocess.run([sys.executable, os.path.join(ROOT, "tools", "rung0.py"), manifest, template, "--depth", "3",
                            "--extension=.py"], check=True)
            with open(template) as file:
                self.assertEqual(file.read(), once)


if __name__ == "__main__":
    unittest.main()
