#!/usr/bin/env python3
"""The fine-tuning recipe (README.md): trains a base round after round on compose.yaml, and scores each round's model.

    finetune.py train <base> [--rounds 9] [--data v2] [--dir <dir>] [--index <dir>]
    finetune.py table [--dir <dir>]
    finetune.py score <model> [--dir <dir>]

<base> is a model in WALDO_CONFIG's home, or "scratch" for base-20m's shape at random init. Round n's model,
ft-<base>-r<nn>, trains compose.yaml's stage, two epochs, from round n-1's (round 1 from the base) with
`$WALDO model train`; then score.py asks it each prompt set in prompts/ and keeps its answers, rows and tally beside the
round's compose, under <dir>/<base>/. --index is the directory of the index holding the data sets. --data v1 trains
coding-sft-1 to 3's TypeScript, Go and Rust sets in place of v2's, as ft-<base>-v1-r<nn> under <dir>/<base>-v1/. Each
step is done once: a pass cut short goes on with the same command, and --rounds can grow later. table shows every
base's rounds. score scores any one model on both sets, into <dir>/scores/.
"""
import argparse
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
PROMPTS = os.path.join(HERE, "prompts")
SETS = ("held-out", "hello-and-counting")
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")  # waldo's model names
WALDO_JOIN = os.path.join(HERE, "..", "..", "..", "waldo-join")
INDEX = os.path.join(os.path.expanduser("~"), ".waldo", "waldito", "index-local")  # waldito's, in waldo's home
SCORES = "scores"  # score's directory beside the bases'
DATA = ("v2", "v1")  # compose.yaml's generated sets, and the version coding-sft-1 to 3 trained
GENERATED = re.compile(r"(post-train/sft/code-programs-[a-z]+)-v2")


def waldo(*args, **options):
    return subprocess.run([os.environ.get("WALDO", "waldo"), *args], **options)


def compose(previous, index, version="v2"):
    """compose.yaml for one round from previous (None: random init), its paths made absolute, as it's written elsewhere,
    with version's generated sets."""
    with open(os.path.join(HERE, "compose.yaml")) as file:
        data = yaml.safe_load(file)
    tokenizer = data["architecture"]["tokenizer"]
    tokenizer["artifact_path"] = os.path.normpath(os.path.join(HERE, tokenizer["artifact_path"]))
    for corpus in data["stages"][0]["corpora"]:
        corpus["path"] = os.path.join(os.path.abspath(index), GENERATED.sub(rf"\1-{version}", corpus["path"]))
    if previous:
        data = {**{key: data[key] for key in ("kind", "schema")}, "base": {"model": previous}, **data}
    return data


def trained(model):
    """Whether waldo already holds model with one complete run, as `waldo model continue` leaves a round cut short: None if
    it holds no such model, and a stop if it holds it otherwise, as training it again would add a run on top."""
    summary = waldo("--json", "model", "summary", model, capture_output=True, text=True)
    if summary.returncode:
        return None
    if [run["state"] for run in json.loads(summary.stdout)["runs"]] != ["complete"]:
        sys.exit(f"finetune: {model} isn't one complete run: `$WALDO model continue {model}` finishes a run cut short, "
                 f"`$WALDO model rm {model}` starts the round again; then this again")
    return True


def score(model, home):
    """Scores model on each prompt set, its answers, rows and tally in home, skipping a set already scored."""
    for name in SETS:
        tally = os.path.join(home, f"{model}.{name}.json")
        if os.path.exists(tally):
            continue
        with open(os.path.join(home, f"{model}.{name}.txt"), "w") as rows:
            done = subprocess.run([sys.executable, os.path.join(HERE, "score.py"), "--model", model,
                                   os.path.join(home, f"{model}.{name}.answers.jsonl"),
                                   "--prompts", os.path.join(PROMPTS, f"{name}.jsonl"), "--out", tally], stdout=rows)
        if done.returncode:
            sys.exit(f"finetune: {model} wasn't scored on {name}")
        with open(rows.name) as file:
            print(f"{model} {name}: {file.read().splitlines()[-1]}", flush=True)


def train(base, rounds, directory, index, data="v2"):
    named = base if data == "v2" else f"{base}-{data}"  # v2's rounds keep the names they were trained under
    if not NAME.fullmatch(f"ft-{named}-r{rounds:02d}") or base == SCORES:
        sys.exit(f"finetune: ft-{named}-r{rounds:02d} isn't a name waldo takes (a-z, 0-9, '.', '_' and '-', at most 64)")
    if data == "v2" and base.endswith(tuple(f"-{version}" for version in DATA[1:])):
        sys.exit(f"finetune: {base}'s rounds would be named as {base.rsplit('-', 1)[0]}'s on other data; rename the base")
    home = os.path.join(directory, named)
    os.makedirs(home, exist_ok=True)
    previous = None if base == "scratch" else base
    for number in range(1, rounds + 1):
        model = f"ft-{named}-r{number:02d}"
        marker = os.path.join(home, f"{model}.trained")
        if not os.path.exists(marker) and not trained(model):
            path = os.path.join(home, f"{model}.yaml")
            with open(path, "w") as file:
                yaml.safe_dump(compose(previous, index, data), file, sort_keys=False)
            if waldo("model", "train", model, path).returncode:
                sys.exit(f"finetune: {model} didn't train; `$WALDO model continue {model}` resumes a run cut short, then this "
                         f"again; `$WALDO model rm {model}` starts it over")
        open(marker, "w").close()
        score(model, home)
        previous = model


def own(rows):
    """Of score.py's held-out rows, the TypeScript, Go and Rust answers written in their own language, and how many were
    scored: the rows without "(fence)"."""
    scored = [row.split(None, 2) for row in rows if row.startswith(("pass ", "FAIL ")) and not row.split()[1] == "python"]
    return sum(not rest.startswith("(fence) ") for _, _, rest in scored), len(scored)


def table(directory):
    """Each base's rounds: held-out passes, then hello-and-counting's, then the held-out answers in their own language."""
    def tallies(base, number):
        paths = [os.path.join(directory, base, f"ft-{base}-r{number:02d}.{name}.json") for name in SETS]
        if not all(map(os.path.exists, paths)):
            return None
        found = []
        for path in paths:
            with open(path) as file:
                tally = json.load(file)
            found.append(f"{tally['passed']}/{tally['scored']}")
        rows = os.path.join(directory, base, f"ft-{base}-r{number:02d}.{SETS[0]}.txt")
        if os.path.exists(rows):
            with open(rows) as file:
                found.append("own {}/{}".format(*own(file.read().splitlines())))
        return " ".join(found)

    lines = []
    for base in sorted(os.listdir(directory)):
        if not os.path.exists(os.path.join(directory, base, f"ft-{base}-r01.yaml")):
            continue  # score's, or a base yet to train
        cells, number = [], 1
        while cell := tallies(base, number):
            cells.append(f"r{number:02d} {cell}")
            number += 1
        lines.append(f"{base}  " + "  ".join(cells))
    print(f"each round: {SETS[0]}, then {SETS[1]}, passed/scored; own: {SETS[0]}'s TypeScript, Go and Rust answers "
          f"written in their own language")
    print("\n".join(lines))


def score_model(model, directory):
    home = os.path.join(directory, SCORES)
    os.makedirs(home, exist_ok=True)
    score(model, home)


# waldo-join's home, as waldo-join finds it (WALDO_JOIN_HOME, else ~/.waldo-join), not waldo's ~/.waldo.
def join_home():
    loader = importlib.machinery.SourceFileLoader("waldo_join", WALDO_JOIN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
    loader.exec_module(module)
    return str(module.home())


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    training = commands.add_parser("train")
    training.add_argument("base")
    training.add_argument("--rounds", type=int, default=9)
    training.add_argument("--index", default=INDEX)
    training.add_argument("--data", choices=DATA, default=DATA[0], help="the generated sets' version: v1 is coding-sft-1 to 3's")
    scoring = commands.add_parser("score")
    scoring.add_argument("model")
    tabling = commands.add_parser("table")
    home = join_home()
    for command in (training, scoring, tabling):
        command.add_argument("--dir", default=os.path.join(home, "baseline", "finetune"))
    args = parser.parse_args()
    # waldo trains with the first python3 on PATH, and `uv run` puts its own first: waldo-join's, with MLX, goes ahead, as it does there.
    mlx = os.path.join(home, "python", "bin")
    if os.path.exists(os.path.join(mlx, "python3")):
        os.environ["PATH"] = mlx + os.pathsep + os.environ.get("PATH", "")
    if args.command == "train":
        train(args.base, args.rounds, args.dir, args.index, args.data)
    elif args.command == "score":
        score_model(args.model, args.dir)
    else:
        table(args.dir)


if __name__ == "__main__":
    main()
