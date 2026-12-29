#!/usr/bin/env python3
"""Scores a model on the yardstick: code-2 round 0's held-out records, a probe for each unit (docs/experiments/mixed-units.md).

  yardstick.py <model> [--probes data/merge-baseline] [--record <runs clone> [--run <run>] [--round <n>] [--experiment <name>]]

For each probe-<unit>.yaml, a copy naming <model> as its base, scored as join's closers score: waldo --json model
train <model> <copy> --evaluate-only, with $WALDO as waldo and WALDO_CONFIG naming the home that holds the model.
Each answer's evaluation_set.sha256 must be yardstick.json's for its unit: a probe that scores other records
isn't the yardstick, so nothing is printed for it.

--record also writes the scores as a score file in a clone of the runs repo, scores/<run>/<model>.json (both plain names)
(docs/results.md), the run and round read from a merge's name, waldo-<run>-r<round>-merge-<hash>, or given. A hand model,
on no run, is recorded for its experiment instead: --experiment <name>, scores/<experiment>/<model>.json.
"""
import argparse
import datetime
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
MERGE = re.compile(r"waldo-(.+)-r([0-9]{4})-merge-[0-9a-f]+")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("model")
    parser.add_argument("--probes", default=os.path.join(ROOT, "data", "merge-baseline"))
    parser.add_argument("--record", metavar="CLONE", help="write a score file in this clone of the runs repo")
    parser.add_argument("--run", help="the run the model is scored for, if its name doesn't say")
    parser.add_argument("--round", type=int, help="its round, with --run")
    parser.add_argument("--experiment", help="the experiment a hand model, on no run, is scored for")
    args = parser.parse_args()
    if args.record and args.experiment:
        if args.run or args.round is not None:
            sys.exit("yardstick: --experiment is for a hand model, on no run: give one or the other")
        run, round_number = None, None
        for name in (args.model, args.experiment):
            if name in ("", ".", "..") or "/" in name or "\\" in name:
                sys.exit(f"yardstick: {name} isn't a plain name, which a score file is named for (scores/<experiment>/<model>.json)")
    elif args.record:
        merge = MERGE.fullmatch(args.model)
        if not (args.run or merge):
            sys.exit(f"yardstick: {args.model} isn't a run's merge (waldo-<run>-r<round>-merge-<hash>); give --run, and --round if it has "
                     "one, or a hand model's --experiment")
        run = args.run or merge[1]
        round_number = args.round if args.round is not None else int(merge[2]) if merge and merge[1] == run else None
        for name in (args.model, run):
            if name in ("", ".", "..") or "/" in name or "\\" in name:
                sys.exit(f"yardstick: {name} isn't a plain name, which a score file is named for (scores/<run>/<model>.json)")
        if not os.path.isfile(os.path.join(args.record, "runs", run, "run.yaml")):
            sys.exit(f"yardstick: runs/{run} isn't in {args.record}")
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
    losses, weights = {}, set()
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
            weights.add(answer.get("weights_sha256"))
    for unit, loss in losses.items():
        print(f"{unit:<12}{loss:.3f}")
    print(f"{'mean':<12}{sum(losses.values()) / len(losses):.3f}")
    print(f"({BASELINES})")
    if args.record:
        score = {"kind": "waldo-join-score", "schema": 1, "model": args.model, "model_sha256": weights.pop() if len(weights) == 1 else None,
                 "run": run, "round": round_number, **({"experiment": args.experiment} if args.experiment else {}), "scorer": "yardstick", "records": expected,
                 "waldo": os.path.basename(os.environ.get("WALDO", "waldo")), "losses": losses, "mean": sum(losses.values()) / len(losses),
                 "scored_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "source": "measured"}
        path = os.path.join(args.record, "scores", args.experiment or run, f"{args.model}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(json.dumps(score, indent=2) + "\n")
        print(f"recorded {os.path.relpath(path, args.record)}")


if __name__ == "__main__":
    main()
