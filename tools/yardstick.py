#!/usr/bin/env python3
"""Scores a model on the yardstick: code-2 round 0's held-out records, a probe for each unit (docs/experiments/mixed-units.md).

  yardstick.py <model> [--probes data/merge-baseline]

For each probe-<unit>.yaml, a copy naming <model> as its base, scored as join's closers score: waldo --json model
train <model> <copy> --evaluate-only, with $WALDO as waldo and WALDO_CONFIG naming the home that holds the model.
Each answer's evaluation_set.sha256 must be yardstick.json's for its unit: a probe that scores other records
isn't the yardstick, so nothing is printed for it.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINES = "sync 4.188, serial 3.693; code-2 round 0's merge was 4.968"  # docs/experiments/merge-keeps-a-quarter.md
BASE = re.compile(r"\nbase:\n    model: [^\n]+\n\Z")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("model")
    parser.add_argument("--probes", default=os.path.join(ROOT, "data", "merge-baseline"))
    args = parser.parse_args()
    with open(os.path.join(args.probes, "yardstick.json")) as file:
        expected = json.load(file)["sha256"]
    probes = {}
    for path in sorted(glob.glob(os.path.join(args.probes, "probe-*.yaml"))):
        unit = os.path.basename(path).removeprefix("probe-").removesuffix(".yaml")
        with open(path) as file:
            text = file.read()
        if not isinstance(expected.get(unit), str):
            sys.exit(f"yardstick: yardstick.json has no sha256 for {unit}; fill it in from code-2 round 0's merge record")
        if not BASE.search(text):
            sys.exit(f"yardstick: {os.path.basename(path)} doesn't end in base: model: <name>, which the yardstick swaps")
        probes[unit] = BASE.sub(f"\nbase:\n    model: {args.model}\n", text)
    losses = {}
    with tempfile.TemporaryDirectory() as directory:
        for unit, text in probes.items():
            copy = os.path.join(directory, f"probe-{unit}.yaml")
            with open(copy, "w") as file:
                file.write(text)
            done = subprocess.run([os.environ.get("WALDO", "waldo"), "--json", "model", "train", args.model, copy, "--evaluate-only"],
                                  capture_output=True, text=True)
            if done.returncode:
                sys.exit(f"yardstick: {unit}: waldo failed: {done.stderr.strip()[-400:]}")
            answer = json.loads(done.stdout)
            scored = answer["evaluation_set"]["sha256"]
            if scored != expected[unit]:
                sys.exit(f"yardstick: {unit} scored the records {scored}, not the yardstick's {expected[unit]}")
            losses[unit] = answer["heldout_loss"]
    for unit, loss in losses.items():
        print(f"{unit:<12}{loss:.3f}")
    print(f"{'mean':<12}{sum(losses.values()) / len(losses):.3f}")
    print(f"({BASELINES})")


if __name__ == "__main__":
    main()
