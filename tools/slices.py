#!/usr/bin/env python3
"""Many slices (docs/experiments/many-slices.md): two pools of 12 units from one base, merged in subsets of 4, 8 and 12, scored.

  slices.py pools <permissive.yaml> <run.yaml> --tokens repo-tokens.json > data/many-slices/pools.json
  slices.py composes <pools.json> <run.yaml> <sweep compose> <dir>
  slices.py train <dir> [--pool mixed|language]
  slices.py merge <dir>
  slices.py score <dir> [--probes data/merge-baseline]
  slices.py table <dir>

pools deals them. The language pool: each language's repos, largest first, to whichever of its three slices holds
fewest tokens, so every slice is one language and a giant repo can be most of one (as a contributor's own repo would
be). The mixed pool: the run file's six mixed units, reused as a segment trained them, and six more on the same repos
at another seed. A subset of 4 takes one slice of each language, rotated so each language's largest-repo slice is in
a different one (or four mixed units on different repos), 8 two subsets of 4, 12 all.

composes writes, under <dir>, each unit to train as join's unitCompose would (one pre-training stage of a round's
steps on the slice's repos, from the base) and each subset's merge as join's mergeCompose would, by the plain mean and
by the outer step at DiLoCo's first-round scale (lr 0.7 x (1 + mu 0.9) = 1.33, as momentum 0 at lr 1.33). The base and
the reused units are named as the sweep's compose names them (its base.outer.previous, and its base.merge models).

train, merge and score run $WALDO (waldo by default) with WALDO_CONFIG naming the home that holds the models, one at a
time, and mark each done under <dir>/done, so a pass cut short goes on where it stopped. merge merges each subset whose
units are trained; score runs the yardstick on each merge and each unit; table summarizes the scores.
"""
import argparse
import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rung0  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WALDO_JOIN = os.path.join(ROOT, "waldo-join")
SLICES = 3  # each language's
SIZES = ("4", "8", "12")
OUTER = {"method": "diloco-nesterov-f32-v1", "momentum": 0, "learning_rate": 1.33}
NAME = "slices"  # as a run's name, for the units' seeds


# join's pieceSeed: the first three bytes of the sha256 of the parts joined by "-".
def piece_seed(*parts):
    digest = hashlib.sha256("-".join(str(part) for part in parts).encode()).digest()
    return digest[0] << 16 | digest[1] << 8 | digest[2]


def subsets(quads):
    return {"4": quads, "8": [quads[0] + quads[1], quads[0] + quads[2], quads[1] + quads[2]], "12": [quads[0] + quads[1] + quads[2]]}


def pools(manifest, template, tokens):
    language, quads = {}, [[] for _ in range(SLICES)]
    for turn, (name, repos) in enumerate(rung0.units(manifest).items()):
        if len(repos) < SLICES:
            raise SystemExit(f"slices: {name} has {len(repos)} repos for {SLICES} slices")
        missing = [repo for repo in repos if repo not in tokens]
        if missing:
            raise SystemExit(f"slices: no token count for {', '.join(missing)}")
        dealt = {f"{name}-{number}": [] for number in range(1, SLICES + 1)}
        held = dict.fromkeys(dealt, 0)
        for repo in sorted(repos, key=lambda repo: (-tokens[repo], repo.lower())):
            unit = min(dealt, key=lambda unit: (held[unit], unit))
            dealt[unit].append(repo)
            held[unit] += tokens[repo]
        for index, (unit, repos) in enumerate(dealt.items()):
            language[unit] = {"repos": sorted(repos, key=str.lower), "tokens": held[unit],
                              "largest": round(max(tokens[repo] for repo in repos) / held[unit], 2)}
            quads[(index - turn) % SLICES].append(unit)  # rotated: each language's first, largest-repo slice in another quad
    units = (template.get("join") or {}).get("units") or {}
    if sorted(units) != [f"mix-{number}" for number in range(1, 7)]:
        raise SystemExit(f"slices: the run file's units are {', '.join(units)}, not mix-1 to mix-6")
    mixed = {unit: {"repos": units[unit], "reuse": True} for unit in sorted(units)}
    mixed.update({f"{unit}b": {"repos": units[unit], "reuse": False} for unit in sorted(units)})
    order = list(mixed)
    return {"from": "slices.py pools: code/permissive's repos by language, each repo's kept tokens; the run file's mixed units",
            "pools": {"mixed": {"units": mixed, "subsets": subsets([order[0:4], order[4:8], order[8:12]])},
                      "language": {"units": language, "subsets": subsets(quads)}}}


# join's unitCompose for a pretraining round: the base's architecture, one stage, a round's steps on the slice's repos.
def unit_compose(template, repos, base, unit, name=NAME, steps=None):
    compose = copy.deepcopy(template)
    for key in ("join", "base", "architecture"):
        compose.pop(key, None)
    stage = next(stage for stage in compose["stages"] if stage.get("type") == "pre-training")
    compose["stages"] = [stage]
    parameters = stage.setdefault("parameters", {})
    for key in ("tokens", "steps", "epochs"):
        parameters.pop(key, None)
    per_step = parameters["batch_size"] * parameters["sequence_length"]
    parameters.update(steps=steps or -(-template["join"]["rounds"]["tokens_per_round"] // per_step), epochs=1000, seed=piece_seed(name, 0, unit),
                      evaluation_seed=piece_seed(name, unit), artifact_selection="final")
    for key in ("warmup_steps", "checkpoint_every", "evaluate_every"):  # waldo takes each in 0..steps
        if key in parameters:
            parameters[key] = min(parameters[key], parameters["steps"])
    stage.setdefault("filter", {}).setdefault("sources", {})["include"] = list(repos)
    compose["base"] = {"model": base}
    return compose


# join's mergeCompose: each unit weighted by its tokens, and the outer step from the base if asked.
def merge_compose(template, models, weight, base, outer):
    compose = {"kind": "waldo-model-compose", "schema": 1}
    if template.get("interaction"):
        compose["interaction"] = template["interaction"]
    compose["base"] = {"merge": [{"model": model, "weight": weight} for model in models]}
    if outer:
        compose["base"]["outer"] = {**OUTER, "previous": base, "carry_momentum": False}
    return compose


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as file:
        file.write(data)


def composes(pools_path, template_path, sweep_path, directory):
    with open(pools_path) as file:
        dealt = json.load(file)["pools"]
    with open(template_path) as file:
        template = yaml.safe_load(file)
    with open(sweep_path) as file:
        sweep = yaml.safe_load(file)["base"]
    base, swept = sweep["outer"]["previous"], [part["model"] for part in sweep["merge"]]
    models, train = {}, {}
    for pool, spec in dealt.items():
        models[pool] = {}
        for unit, slice_ in spec["units"].items():
            if slice_.get("reuse"):
                found = [model for model in swept if re.search(rf"-{re.escape(unit)}-", model)]
                if len(found) != 1:
                    raise SystemExit(f"slices: the sweep's compose names {len(found)} models for {unit}, not one")
                models[pool][unit] = found[0]
                continue
            models[pool][unit] = f"{NAME}-{unit}"
            train[f"{NAME}-{unit}"] = pool
            write(os.path.join(directory, "units", f"{NAME}-{unit}.yaml"),
                  yaml.safe_dump(unit_compose(template, slice_["repos"], base, unit), sort_keys=False))
    merges, weight = {}, template["join"]["rounds"]["tokens_per_round"]
    for pool, spec in dealt.items():
        for size in SIZES:
            for number, subset in enumerate(spec["subsets"][size], 1):
                for method in ("mean", "outer"):
                    name = f"{NAME}-{pool}-{size}-{number}-{method}"
                    chosen = [models[pool][unit] for unit in subset]
                    merges[name] = {"pool": pool, "size": int(size), "subset": number, "method": method, "models": chosen}
                    write(os.path.join(directory, "merges", f"{name}.yaml"),
                          yaml.safe_dump(merge_compose(template, chosen, weight, base, method == "outer"), sort_keys=False))
    write(os.path.join(directory, "plan.json"), json.dumps({"base": base, "models": models, "train": train, "merges": merges}, indent=1) + "\n")


# One of the segment's round-0 units trained again at shorter budgets, by the segment's own seeds, from the same base:
# whether a unit falls below its base from the start (the restart) or slides away with steps (drift). Under the cosine
# schedule a short unit isn't the long one's checkpoint, but 170 steps is exactly a half-length round's unit (arm C).
def drift(template_path, sweep_path, directory, unit, steps):
    with open(template_path) as file:
        template = yaml.safe_load(file)
    with open(sweep_path) as file:
        sweep = yaml.safe_load(file)["base"]
    if unit not in template["join"]["units"]:
        raise SystemExit(f"slices: {unit} isn't one of the template's units")
    found = [match for part in sweep["merge"] if (match := re.fullmatch(rf"waldo-(.+)-r0000-{re.escape(unit)}-[a-z0-9]+-[0-9a-f]{{12}}", part["model"]))]
    if len(found) != 1:
        raise SystemExit(f"slices: the sweep's compose names {len(found)} models for {unit}, not one")
    run, base = found[0][1], sweep["outer"]["previous"]
    full = unit_compose(template, template["join"]["units"][unit], base, unit, run)["stages"][0]["parameters"]["steps"]
    trained = {f"drift-{unit}-{count}": count for count in steps}
    for model, count in trained.items():
        write(os.path.join(directory, "units", f"{model}.yaml"),
              yaml.safe_dump(unit_compose(template, template["join"]["units"][unit], base, unit, run, count), sort_keys=False))
    plan = {"base": base, "models": {"drift": {**{str(count): model for model, count in trained.items()}, str(full): found[0][0]}},
            "train": {model: "drift" for model in trained}, "merges": {}, "steps": {**trained, found[0][0]: full}}
    write(os.path.join(directory, "plan.json"), json.dumps(plan, indent=1) + "\n")


def plan_of(directory):
    with open(os.path.join(directory, "plan.json")) as file:
        return json.load(file)


def done(directory, name):
    return os.path.exists(os.path.join(directory, "done", name))


def mark(directory, name):
    write(os.path.join(directory, "done", name), "")


def waldo(*args):
    return subprocess.run([os.environ.get("WALDO", "waldo"), *args]).returncode


def train(directory, pool):
    plan = plan_of(directory)
    for model, owner in plan["train"].items():
        if (pool and owner != pool) or done(directory, model):
            continue
        print(f"slices: training {model}", flush=True)
        if waldo("model", "train", model, os.path.join(directory, "units", f"{model}.yaml")):
            sys.exit(f"slices: {model} didn't train; `$WALDO model continue {model}` resumes a run cut short, `$WALDO model rm "
                     f"{model}` starts it over, then train again")
        mark(directory, model)


def merge(directory):
    plan, waiting = plan_of(directory), 0
    for name, spec in plan["merges"].items():
        if done(directory, name):
            continue
        if any(model in plan["train"] and not done(directory, model) for model in spec["models"]):
            waiting += 1
            continue
        print(f"slices: merging {name}", flush=True)
        if waldo("model", "train", name, os.path.join(directory, "merges", f"{name}.yaml")):
            sys.exit(f"slices: {name} didn't merge")
        mark(directory, name)
    if waiting:
        print(f"slices: {waiting} merge(s) wait on units still to train")


def score(directory, probes):
    plan = plan_of(directory)
    models = [model for units in plan["models"].values() for model in units.values() if model not in plan["train"] or done(directory, model)]
    for model in [name for name in plan["merges"] if done(directory, name)] + models:
        path = os.path.join(directory, "scores", f"{model}.txt")
        if os.path.exists(path):
            continue
        print(f"slices: scoring {model}", flush=True)
        scored = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "yardstick.py"), model, "--probes", probes], capture_output=True, text=True)
        if scored.returncode:
            sys.exit(f"slices: {model}: {scored.stderr.strip()}")
        write(path, scored.stdout)


def mean_of(directory, model):
    path = os.path.join(directory, "scores", f"{model}.txt")
    if not os.path.exists(path):
        return None
    with open(path) as file:
        found = re.search(r"^mean\s+([0-9.]+)$", file.read(), re.MULTILINE)
    return float(found[1]) if found else None


def table(directory):
    plan, rows = plan_of(directory), []
    if "steps" in plan:
        print("| steps | mean |\n|---:|---:|")
        for model, count in sorted(plan["steps"].items(), key=lambda item: item[1]):
            score = mean_of(directory, model)
            print(f"| {count} | {'' if score is None else f'{score:.3f}'} |")
        return
    for pool, units in plan["models"].items():
        rows.append((pool, 1, "unit", [mean_of(directory, model) for model in units.values()]))
        for size in SIZES:
            for method in ("mean", "outer"):
                rows.append((pool, int(size), method, [mean_of(directory, name) for name, spec in plan["merges"].items()
                                                       if (spec["pool"], spec["size"], spec["method"]) == (pool, int(size), method)]))
    print("| pool | size | method | mean | min | max | scored |\n|---|---:|---|---:|---:|---:|---:|")
    for pool, size, method, scores in rows:
        scored = [value for value in scores if value is not None]
        figures = f"{sum(scored) / len(scored):.3f} | {min(scored):.3f} | {max(scored):.3f}" if scored else "| |"
        print(f"| {pool} | {size} | {method} | {figures} | {len(scored)} of {len(scores)} |")


# waldo-join's home, as waldo-join finds it (WALDO_JOIN_HOME, else ~/.waldo-join), not waldo's ~/.waldo.
def join_home():
    loader = importlib.machinery.SourceFileLoader("waldo_join", WALDO_JOIN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
    loader.exec_module(module)
    return str(module.home())


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    dealing = commands.add_parser("pools")
    dealing.add_argument("manifest")
    dealing.add_argument("template")
    dealing.add_argument("--tokens", required=True)
    composing = commands.add_parser("composes")
    for name in ("pools", "template", "sweep", "directory"):
        composing.add_argument(name)
    training = commands.add_parser("train")
    training.add_argument("directory")
    training.add_argument("--pool", choices=("mixed", "language"))
    commands.add_parser("merge").add_argument("directory")
    scoring = commands.add_parser("score")
    scoring.add_argument("directory")
    scoring.add_argument("--probes", default=os.path.join(ROOT, "data", "merge-baseline"))
    commands.add_parser("table").add_argument("directory")
    drifting = commands.add_parser("drift")
    for name in ("template", "sweep", "directory"):
        drifting.add_argument(name)
    drifting.add_argument("--unit", default="mix-1")
    drifting.add_argument("--steps", type=int, nargs="+", default=[32, 85, 170])
    args = parser.parse_args()
    # waldo trains with the first python3 on PATH, and `uv run` puts its own first: waldo-join's, with MLX, goes ahead, as it does there.
    mlx = os.path.join(join_home(), "python", "bin")
    if os.path.exists(os.path.join(mlx, "python3")):
        os.environ["PATH"] = mlx + os.pathsep + os.environ.get("PATH", "")
    if args.command == "pools":
        with open(args.manifest) as file:
            manifest = yaml.safe_load(file)
        with open(args.template) as file:
            template = yaml.safe_load(file)
        with open(args.tokens) as file:
            tokens = json.load(file)["tokens"]
        print(json.dumps(pools(manifest, template, tokens), indent=1))
    elif args.command == "composes":
        composes(args.pools, args.template, args.sweep, args.directory)
    elif args.command == "train":
        train(args.directory, args.pool)
    elif args.command == "merge":
        merge(args.directory)
    elif args.command == "score":
        score(args.directory, args.probes)
    elif args.command == "drift":
        drift(args.template, args.sweep, args.directory, args.unit, args.steps)
    else:
        table(args.directory)


if __name__ == "__main__":
    main()
