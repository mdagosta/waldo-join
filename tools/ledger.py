#!/usr/bin/env python3
"""Every run's decided rounds, joined with their scores and the experiments they're in (docs/results.md).

  ledger.py <runs clone> [--best | --against <arm> [--baseline <run>]] [--csv | --json]

Reads a clone of the runs repo: runs/<run>/ (its run file and records), scores/<run>/*.json and experiments/*.yaml.
A round is decided as join decides it (waldo-join's decided()). Its clock is the round's first claim to its decision,
its unit-hours each submission's time from its claim, by identity, and a run's totals follow its base back through
the merges it started from. --best ranks every model with a yardstick score; --against puts an arm beside its
baseline round by round. A run it can't read is a row saying why.
"""
import argparse
import csv
import datetime
import glob
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT_SLOT = re.compile(r"(.+)-([0-9]+)")
NOTHING = {"tokens": 0, "clock_hours": 0.0, "unit_hours": 0.0}
STATED = ("hypothesis", "null", "prediction")
VERDICTS = ("supported", "refuted", "inconclusive")


def waldo_join():
    loader = importlib.machinery.SourceFileLoader("waldo_join", os.path.join(ROOT, "waldo-join"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
    loader.exec_module(module)
    return module


joiner = waldo_join()


# A record's time, or None if it isn't one: with no zone it could be any machine's, so it isn't.
def when(text):
    try:
        moment = datetime.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def stamp(moment):
    return datetime.datetime.fromtimestamp(moment, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment is not None else None


def hours(start, end):
    return round((end - start) / 3600, 3) if start is not None and end is not None else None


def mean(values):
    values = [value for value in values if joiner.number(value) is not None]
    return sum(values) / len(values) if values else None


def listed(value):
    return value if isinstance(value, list) else []


def read_json(path):
    try:
        with open(path) as file:
            return json.load(file)
    except (OSError, ValueError):
        return None


# A round's decided merge and what it took: its tokens, units, losses, clock and each identity's unit-hours.
def round_row(run, records, block, round_number, merge):
    here = [record for record in records if record.get("round") == round_number]
    claims = [record for record in here if record.get("kind") == "waldo-join-claim"]
    _, quorum = joiner.votes(records, block, round_number)
    agreeing = joiner.agreeing(records, block, round_number)
    closed = [when(vote.get("closed_at")) for vote in agreeing]
    closed = sorted(closed) if None not in closed else []  # with one agreeing vote's time unknown, so is the decision's
    times = [when(claim.get("created_at")) for claim in claims]
    first = min(times) if times and None not in times else None  # with one claim's time unknown, so is the first
    decided_at = closed[quorum - 1] if len(closed) >= quorum else None
    unit_hours = {}
    for submission in (record for record in here if record.get("kind") == "waldo-join-submission"):
        submitted = when(submission.get("created_at"))
        starts = [when(claim.get("created_at")) for claim in claims if claim.get("identity") == submission.get("identity")
                  and (UNIT_SLOT.fullmatch(str(claim.get("slot"))) or [None, None])[1] == submission.get("unit")]
        started = max((start for start in starts if start is not None and submitted is not None and start <= submitted), default=None)
        spent = hours(started, submitted)
        if spent is not None:
            identity = str(submission.get("identity"))
            unit_hours[identity] = round(unit_hours.get(identity, 0) + spent, 3)
    accepted = [unit for unit in listed(merge.get("accepted")) if isinstance(unit, dict)]
    # Closers agree on the weights, not the evidence: an older closer's records no merged losses, so the fullest is read.
    evidence = max(([unit for unit in listed(vote.get("evidence")) if isinstance(unit, dict)] for vote in agreeing),
                   key=lambda units: sum(joiner.number(unit.get("merged_loss")) is not None for unit in units))
    model, sha = (merge.get(key) if isinstance(merge.get(key), str) else None for key in ("model", "model_sha256"))
    return {"run": run, "round": round_number, "stage": merge.get("stage"), "method": merge.get("method"), "model": model,
            "model_sha256": sha, "tokens": sum(joiner.number(unit.get("tokens")) or 0 for unit in accepted),
            "accepted": len(accepted), "dropped": len(listed(merge.get("dropped"))),
            "first_claim": stamp(first),
            "clock_hours": hours(first, decided_at), "unit_hours": round(sum(unit_hours.values()), 3), "unit_hours_by_identity": unit_hours,
            "start_loss": mean(unit.get("start_loss") for unit in evidence), "merged_loss": mean(unit.get("merged_loss") for unit in evidence),
            "units": {str(unit.get("unit")): {"start_loss": unit.get("start_loss"), "merged_loss": unit.get("merged_loss")} for unit in evidence}}


# One run: its base, its decided rounds in order as join reads them, and why it couldn't be read, if it couldn't.
def read_run(clone, run):
    records = [record for record in map(read_json, sorted(glob.glob(os.path.join(clone, "runs", run, "rounds", "round-*", "*", "*.yaml"))))
               if isinstance(record, dict)]
    claimed = [when(record.get("created_at")) for record in records if record.get("kind") == "waldo-join-claim"]
    started = {"claimed": bool(claimed), "first_claim": stamp(min(claimed)) if claimed and None not in claimed else None}
    try:
        with open(os.path.join(clone, "runs", run, "run.yaml")) as file:
            block = joiner.join_block(file.read())
    except (OSError, ValueError) as error:
        return {"run": run, "error": f"its run file can't be read: {error}", "rounds": [], **started}
    if not block.get("name"):
        return {"run": run, "error": "its run file has no join block", "rounds": [], **started}
    rounds, round_number = [], 0
    while merge := joiner.decided(records, block, round_number):
        rounds.append(round_row(run, records, block, round_number, merge))
        round_number += 1
    base = block.get("base") if isinstance(block.get("base"), dict) else {}
    return {"run": run, "base": base.get("model"), "base_sha256": base.get("model_sha256"), "rounds": rounds, **started}


# Why a score file can't be read as schema 1's, if it can't.
def unreadable(score):
    if score.get("schema") != 1:
        return f"schema {score.get('schema')}, not 1"
    if not isinstance(score.get("model"), str) or not isinstance(score.get("scorer"), str) or not isinstance(score.get("run"), (str, type(None))):
        return "its model, scorer or run isn't a name"
    if score.get("mean") is not None and joiner.number(score["mean"]) is None:
        return "its mean isn't a number"
    if score.get("losses") is not None and not isinstance(score["losses"], dict):
        return "its losses aren't by language"
    if score.get("run") is None and not isinstance(score.get("experiment"), str):
        return "a hand model's score names no experiment"
    return None


# Each model's scores: its yardstick score, the one compared, and any by other measures; and the files not read, and why.
def read_scores(clone):
    scores, others, unread = {}, {}, {}
    for path in sorted(glob.glob(os.path.join(clone, "scores", "*", "*.json"))):
        score, where = read_json(path), os.path.relpath(path, clone)
        if not isinstance(score, dict) or score.get("kind") != "waldo-join-score":
            continue
        if why := unreadable(score):
            unread[where] = why
        elif score["scorer"] == "yardstick":
            scores.setdefault(score["model"], []).append((where, score))
        else:
            others.setdefault(score["model"], []).append(score)
    for model, given in list(scores.items()):
        measured = [(where, score) for where, score in given if score.get("source") == "measured"]
        if len(given) > 1 and len(measured) == 1:  # a measured score supersedes the prose's
            unread.update({where: f"superseded by {measured[0][0]}, measured" for where, _ in given if (where, _) != measured[0]})
            scores[model] = measured
        elif len(given) > 1:  # which of two is right isn't known, so neither is read
            unread.update({where: f"one of {len(given)} yardstick scores for {model}" for where, _ in given})
            del scores[model]
    return {model: given[0][1] for model, given in scores.items()}, others, dict(sorted(unread.items()))


def shown(score):
    return {key: score.get(key) for key in ("scorer", "mean", "losses", "passes", "total") if key in score}


# YAML reads an unquoted date as a date: the ledger keeps what was written.
def plain(value):
    if isinstance(value, dict):
        return {"null" if key is None else str(key): plain(item) for key, item in value.items()}  # `null:` is YAML's null key
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value.isoformat() if isinstance(value, datetime.date) else value


# A verdict's first word, lowercased, and the note after it: "Refuted, by 0.01" is refuted, by 0.01.
def verdict(text):
    word, _, note = str(text).strip().partition(" ")
    return word.strip(".,;:").lower(), note.strip(" ,;:") or None


# Why an experiment file can't be read as one, if it can't.
def misshapen(experiment):
    if not isinstance(experiment, dict):
        return "isn't a mapping"
    arms = experiment.get("arms") or []
    if not isinstance(arms, list) or not all(isinstance(arm, dict) for arm in arms):
        return "its arms aren't a list of mappings"
    for key in ("baseline", "baseline_model"):
        if not isinstance(experiment.get(key), (str, type(None))):
            return f"its {key} isn't a name"
    for key in ("run", "model", "group"):
        if not all(isinstance(arm.get(key), (str, type(None))) for arm in arms):
            return f"an arm's {key} isn't a name"
    if not all(isinstance(arm.get("differs"), (str, type(None))) or (isinstance(arm["differs"], list) and all(isinstance(change, str) for change in arm["differs"]))
               for arm in arms):
        return "an arm's differs isn't a change or a list of them"
    for key in STATED:
        value = experiment.get(key)
        if not (isinstance(value, (str, type(None))) or (isinstance(value, list) and all(isinstance(item, str) for item in value))):
            return f"its {key} isn't a sentence or a list of them"
    for key in experiment:
        if str(key).startswith(tuple(f"{stated}_" for stated in STATED)):
            return f"its {key} isn't read: an amendment is a line in {str(key).split('_')[0]}, marked (post hoc, <date>)"
    if experiment.get("verdict") is not None and verdict(experiment["verdict"])[0] not in VERDICTS:
        return "its verdict isn't supported, refuted or inconclusive"
    if experiment.get("verdict") is not None and not experiment.get("prediction"):
        return "a verdict needs a prediction"
    return None


def read_experiments(clone):
    experiments = []
    for path in sorted(glob.glob(os.path.join(clone, "experiments", "*.yaml"))):
        try:
            with open(path) as file:
                experiment = plain(yaml.safe_load(file))
        except (OSError, yaml.YAMLError) as error:
            experiments.append({"name": os.path.basename(path), "error": f"can't be read: {error}", "arms": []})
            continue
        if why := misshapen(experiment):
            experiments.append({"name": os.path.basename(path), "error": why, "arms": []})
            continue
        experiment["name"] = str(experiment.get("name") or os.path.basename(path).removesuffix(".yaml"))
        experiment["path"] = os.path.relpath(path, clone)
        if experiment.get("verdict") is not None:
            experiment["verdict"], note = verdict(experiment["verdict"])
            if note:
                experiment["verdict_note"] = note
        experiment["arms"] = [{**arm, **{key: joiner.number(arm.get(key)) for key in NOTHING if key in arm}}
                              for arm in experiment.get("arms") or []]  # a time that isn't a number isn't one
        experiments.append(experiment)
    return experiments


# Each run's rounds with their scores, and totals so far: the run's own, and from scratch, through the merges its
# base came from (`from` names the first base that's no decided round's merge, where the count starts).
def ledger(clone):
    names = sorted(name for name in os.listdir(os.path.join(clone, "runs")) if os.path.isdir(os.path.join(clone, "runs", name)))
    runs, (scores, others, unread) = {name: read_run(clone, name) for name in names}, read_scores(clone)
    made = {}  # each sha's rows, from runs not based on it: the rows that made those weights, not ones that kept them
    for run in runs.values():
        for row in run["rounds"]:
            if row.get("model_sha256") and row["model_sha256"] != run.get("base_sha256"):
                made.setdefault(row["model_sha256"], []).append(row)
    for run in runs.values():
        own = dict(NOTHING)
        for row in run["rounds"]:
            for key in own:
                own[key] = round(own[key] + (row[key] or 0), 3)
            row["run_so_far"] = dict(own)
            row["score"] = shown(scores[row["model"]]) if row["model"] in scores else None
            row["other_scores"] = [shown(score) for score in others.get(row["model"], [])]

    def from_scratch(run, row, seen=()):
        rows = made.get(run.get("base_sha256"), [])
        if len({before["run"] for before in rows}) > 1:
            return dict(row["run_so_far"], **{"from": f"{run.get('base')}, made by {' and '.join(sorted({before['run'] for before in rows}))}"})
        before = min(rows, key=lambda before: before["round"], default=None)
        if before is None or before["run"] in seen:  # seen: records edited by hand could make bases loop
            return dict(row["run_so_far"], **{"from": run.get("base")})
        earlier = from_scratch(runs[before["run"]], before, seen + (run["run"],))
        return {key: round(earlier[key] + row["run_so_far"][key], 3) for key in row["run_so_far"]} | {"from": earlier["from"]}
    for run in runs.values():
        for row in run["rounds"]:
            row["from_scratch"] = from_scratch(run, row)
    experiments = read_experiments(clone)
    for experiment in experiments:
        if not experiment.get("error"):
            experiment["registration"] = registration(clone, experiment, runs)
    for experiment in experiments:
        for arm in experiment["arms"] + ([{"run": experiment["baseline"], "baseline": True}] if experiment.get("baseline") else []):
            if arm.get("run") in runs:
                runs[arm["run"]].setdefault("experiments", []).append(experiment["name"])
    hand = {model: score for model, score in scores.items() if score.get("run") is None}
    hand_others = {model: given for model, given in others.items() if all(score.get("run") is None for score in given)}
    return {"runs": list(runs.values()), "experiments": experiments, "hand_scores": hand, "hand_other_scores": hand_others,
            "unread_scores": unread, "best": best(runs, experiments, scores)}


def git(clone, *args):
    return subprocess.run(["git", "-C", clone, *args], capture_output=True, text=True)


# Each committed version of a file since it was last created, renames followed, oldest first: (commit, its time, what it
# read); or why there's no history to read.
def history(clone, path):
    try:
        top = git(clone, "rev-parse", "--show-toplevel").stdout.strip()
    except FileNotFoundError:
        return "git isn't installed"
    if not top or os.path.realpath(top) != os.path.realpath(clone):
        return "the clone has no git history"
    if git(clone, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        return "the clone is shallow, so its history is cut"
    log = git(clone, "log", "--follow", "--format=%x01%H %ct", "--name-status", "--", path)
    changes = []
    for entry in log.stdout.split("\x01")[1:]:
        lines = [line for line in entry.splitlines() if line]
        commit, at = lines[0].split()
        change = lines[1].split("\t") if len(lines) > 1 else ["M", path]
        changes.append((commit, int(at), change[0][:1], change[-1]))
    found = []
    for commit, at, change, name in reversed(changes):
        if change in ("A", "D"):
            found = []
        if change == "D":
            continue
        try:
            found.append((commit, at, plain(yaml.safe_load(git(clone, "show", f"{commit}:{name}").stdout))))
        except yaml.YAMLError:
            found.append((commit, at, None))
    return found


# The commit that added a run's first claim record, the oldest in the history's order, if one did.
def first_claim_commit(clone, run):
    log = git(clone, "log", "--topo-order", "--reverse", "--diff-filter=A", "--format=%H", "--", f":(glob)runs/{run}/rounds/*/claims/*")
    return (log.stdout.split() or [None])[0]


AMENDED = re.compile(r"\(post hoc, \d{4}-\d{2}-\d{2}\)", re.IGNORECASE)  # the dotfiles' marker, "(post hoc, <date>)"


def amendment(item):
    return bool(AMENDED.search(item))


# A stated field's items: a list's, or a sentence's lines, so a line added to a block reads as an item added to a list.
def items(value):
    return value if isinstance(value, list) else [line.strip() for line in (value or "").splitlines() if line.strip()]


# What registering an experiment fixes: hypothesis, null and prediction without their marked amendments, and its design:
# the baseline, what's kept the same, and each arm and what it changes.
def pinned(version):
    if not isinstance(version, dict):
        return None
    kept = lambda value: [item for item in items(value) if not amendment(item)] or None
    return {**{key: kept(version.get(key)) for key in STATED}, **{key: version.get(key) for key in ("baseline", "baseline_model", "baseline_note", "same")},
            "arms": [{key: arm.get(key) for key in ("run", "model", "group", "differs")} for arm in listed(version.get("arms")) if isinstance(arm, dict)]}


# Whether an experiment's hypothesis came first: registered if what it pins has read as it does now since a commit that's
# an ancestor of each arm's first claim, in the runs repo's history; post hoc if that commit came after one of them, or
# a stated field is all marked as amended. History decides, since the relay commits each claim; commit dates are shown.
def registration(clone, experiment, runs):
    if not any(experiment.get(key) for key in STATED):
        return {"status": "unregistered"}
    now = pinned(experiment)
    for key in STATED:
        if experiment.get(key) and not now[key]:
            return {"status": "post hoc", "why": f"its {key} is all marked post hoc"}
    found = history(clone, experiment["path"])
    if isinstance(found, str):
        return {"status": "can't check", "why": found}
    if not found or pinned(found[-1][2]) != now:
        return {"status": "not committed"}
    since = len(found) - 1
    while since and pinned(found[since - 1][2]) == now:
        since -= 1
    commit, at, _ = found[since]
    arms = [runs[arm["run"]] for arm in experiment["arms"] if arm.get("run") in runs]
    if not arms:
        return {"status": "can't check", "why": "no arm has records to date it against"}
    claims = [claim for claim in (first_claim_commit(clone, run["run"]) for run in arms) if claim]
    after = any(claim == commit or git(clone, "merge-base", "--is-ancestor", commit, claim).returncode for claim in claims)
    known = [run["first_claim"] for run in arms if run.get("claimed")]
    given = {"status": "post hoc" if after else "registered", "committed": stamp(at),
             "first_claim": min(known) if known and all(known) else None}
    if any(amendment(item) for key in STATED for item in items(experiment.get(key))):
        given["amended"] = True
    return given


def registered(given):
    if given["status"] == "unregistered":
        return "unregistered (no hypothesis)"
    if "why" in given:
        return f"{given['status']}: {given['why']}"
    if "committed" not in given:
        return f"{given['status']}: the file as it reads now isn't in the clone's history"
    amended = ", amended post hoc since" if given.get("amended") else ""
    if given.get("first_claim"):
        return (f"{given['status']}, committed {given['committed']}, {'before' if given['status'] == 'registered' else 'after'} its arms' "
                f"first claim, {given['first_claim']}{amended}")
    return f"{given['status']}, committed {given['committed']}" + (", before any claim" if given["status"] == "registered" else "") + amended


def changes(arm):
    differs = arm.get("differs")
    if isinstance(differs, list):
        return "" if not differs else differs[0] if len(differs) == 1 else f"{len(differs)} changes, not one: {'; '.join(differs)}"
    return differs or ""


# Every model with a yardstick score, best first: a round's merge with its totals from scratch, a hand experiment's
# model with its experiment file's times, and any other (a grown base) in its run's experiments, its times unknown.
def best(runs, experiments, scores):
    ranked, on_rounds = [], set()
    for run in runs.values():
        for row in run["rounds"]:
            on_rounds.add(row["model"])
            if (row["score"] or {}).get("mean") is not None:
                ranked.append({"score": row["score"]["mean"], "model": row["model"], "run": row["run"], "round": row["round"],
                               "experiments": run.get("experiments") or [], **row["from_scratch"]})
    arms = {arm.get("model"): arm for experiment in experiments for arm in experiment["arms"] if arm.get("model")}
    for model, score in scores.items():
        if model in on_rounds or joiner.number(score.get("mean")) is None:
            continue
        run = score.get("run")
        named = [str(score.get("experiment"))] if run is None else runs.get(run, {}).get("experiments") or []
        times = {key: arms.get(model, {}).get(key) for key in NOTHING}
        ranked.append({"score": score["mean"], "model": model, "run": run, "round": None, "experiments": named, **times,
                       "from": "hand experiment" if run is None else "no round"})
    return sorted(ranked, key=lambda entry: entry["score"])


# An arm beside its baseline round by round, in the experiment naming it an arm against that baseline, if one does.
# The baseline is that experiment's unless given. ahead is how much lower the arm's score is.
def compared(found, arm, baseline=None):
    runs = {run["run"]: run for run in found["runs"]}
    if arm not in runs:
        raise ValueError(f"runs/{arm} isn't in the clone")
    named = [experiment for experiment in found["experiments"]
             if experiment.get("baseline") and any(given.get("run") == arm for given in experiment["arms"])]
    if baseline is None:
        if len({experiment["baseline"] for experiment in named}) != 1:
            against = " and ".join(sorted({experiment["baseline"] for experiment in named}))
            raise ValueError(f"{arm} is an arm against {against}; name one with --baseline" if named else
                             f"{arm} is no experiment's arm with a baseline; name one with --baseline")
        baseline = named[0]["baseline"]
    if baseline not in runs:
        raise ValueError(f"runs/{baseline} isn't in the clone")
    experiment = next((experiment for experiment in named if experiment["baseline"] == baseline), None)

    def side(rows, number):
        if number >= len(rows):
            return None
        row = rows[number]
        return {"score": (row["score"] or {}).get("mean"), **{key: row[key] for key in ("clock_hours", "unit_hours", "tokens", "merged_loss")}}
    rounds = []
    for number in range(max(len(runs[arm]["rounds"]), len(runs[baseline]["rounds"]))):
        mine, theirs = side(runs[arm]["rounds"], number), side(runs[baseline]["rounds"], number)
        both = mine and theirs and mine["score"] is not None and theirs["score"] is not None
        rounds.append({"round": number, "arm": mine, "baseline": theirs, "ahead": round(theirs["score"] - mine["score"], 3) if both else None})
    totals = {run: dict(runs[run]["rounds"][-1]["run_so_far"], rounds=len(runs[run]["rounds"])) if runs[run]["rounds"] else
              dict(NOTHING, rounds=0) for run in (arm, baseline)}
    return {"experiment": experiment and experiment["name"], "question": experiment and experiment.get("question"),
            "differs": experiment and next(changes(given) for given in experiment["arms"] if given.get("run") == arm),
            "arm": arm, "baseline": baseline, "rounds": rounds, "totals": totals}


def comparison_text(found):
    arm, baseline = found["arm"], found["baseline"]
    lines = [f"{found['experiment']}: {found['question'] or ''}", f"  {arm}: {found['differs'] or ''}", f"  baseline: {baseline}", ""] \
        if found["experiment"] else [f"{arm} against {baseline}", ""]
    lines.append(f"{'rnd':>3} {arm:>12} {baseline:>12} {'ahead':>7}  {'clock h':>7} {'(base)':>7}  {'unit h':>7} {'(base)':>7}")
    for pair in found["rounds"]:
        mine, theirs = pair["arm"] or {}, pair["baseline"] or {}
        lines.append(f"{pair['round']:>3} {figure(mine.get('score')):>12} {figure(theirs.get('score')):>12} {figure(pair['ahead']):>7}  "
                     f"{figure(mine.get('clock_hours'), 1):>7} {figure(theirs.get('clock_hours'), 1):>7}  "
                     f"{figure(mine.get('unit_hours'), 1):>7} {figure(theirs.get('unit_hours'), 1):>7}")
    for run in (arm, baseline):
        total = found["totals"][run]
        lines.append(f"{run}: {plural(total['rounds'], 'round')}, {total['clock_hours']:.1f} h clock, "
                     f"{total['unit_hours']:.1f} unit-h, {tokens(total['tokens'])} tokens")
    return "\n".join(lines)


def flat(row):
    score = row.get("score") or {}
    columns = {key: row[key] for key in ("run", "round", "stage", "method", "model", "tokens", "accepted", "dropped", "first_claim", "clock_hours",
                                         "unit_hours", "start_loss", "merged_loss")}
    columns.update({f"unit_hours_{identity}": spent for identity, spent in sorted(row["unit_hours_by_identity"].items())})
    columns.update({"score": score.get("mean"), **{f"score_{name}": loss for name, loss in sorted((score.get("losses") or {}).items())}})
    columns.update({f"from_scratch_{key}": value for key, value in row["from_scratch"].items()})
    return columns


def figure(value, places=3):
    return "-" if value is None else f"{value:.{places}f}" if isinstance(value, float) else str(value)


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def tokens(count):
    return f"{count / 1e9:.2f}B" if count >= 1e9 else f"{count / 1e6:.1f}M" if count >= 1e6 else str(count) if count else "-"


def text(found, best):
    lines = []
    if best:
        lines.append(f"{'score':<7} {'model':<44} {'tokens':>8} {'clock h':>8} {'unit h':>8}  {'from':<16} experiments  (from scratch: tokens, clock, unit-hours)")
        for entry in found["best"]:
            lines.append(f"{entry['score']:<7.3f} {str(entry['model']):<44} {tokens(entry['tokens'] or 0):>8} {figure(entry['clock_hours'], 1):>8} "
                         f"{figure(entry['unit_hours'], 1):>8}  {entry['from'] or 'init':<16} {', '.join(entry['experiments']) or '-'}")
        return "\n".join(lines + unread_lines(found))
    for experiment in found["experiments"]:
        lines.append(f"{experiment['name']}: {experiment.get('error') or experiment.get('question', '')}")
        for key in STATED:
            if experiment.get(key):
                lines.append(f"  {key}: {'; '.join(experiment[key]) if isinstance(experiment[key], list) else experiment[key]}")
        if experiment.get("registration"):
            lines.append(f"  registration: {registered(experiment['registration'])}")
        for key in ("baseline", "baseline_model", "result", "verdict", "decision"):
            if experiment.get(key):
                lines.append(f"  {key}: {experiment[key]}" + (f" ({experiment['verdict_note']})" if key == "verdict" and experiment.get("verdict_note") else ""))
        for arm in experiment["arms"]:
            lines.append(f"  {arm.get('run') or arm.get('model') or arm.get('group')}: {changes(arm)}")
    lines.append("")
    lines.append(f"{'run':<16} {'rnd':>3} {'stage':<9} {'tokens':>8} {'units':>5} {'drop':>4} {'clock h':>7} {'unit h':>7} {'start':>6} {'merged':>6} {'score':>6}")
    for run in found["runs"]:
        if run.get("error") or not run["rounds"]:
            lines.append(f"{run['run']:<16} {run.get('error') or 'no round decided yet'}")
            continue
        for row in run["rounds"]:
            lines.append(f"{row['run']:<16} {row['round']:>3} {str(row['stage'] or '-'):<9} {tokens(row['tokens']):>8} {row['accepted']:>5} "
                         f"{row['dropped']:>4} {figure(row['clock_hours'], 1):>7} {figure(row['unit_hours'], 1):>7} {figure(row['start_loss']):>6} "
                         f"{figure(row['merged_loss']):>6} {figure((row['score'] or {}).get('mean')):>6}")
        last = run["rounds"][-1]["run_so_far"]
        spent = {}
        for row in run["rounds"]:
            for identity, value in row["unit_hours_by_identity"].items():
                spent[identity] = spent.get(identity, 0) + value
        by = ", ".join(f"{identity} {value:.1f}" for identity, value in sorted(spent.items()))
        lines.append(f"{'':<16} {run['run']}: {plural(len(run['rounds']), 'round')}, {last['clock_hours']:.1f} h clock, "
                     f"{last['unit_hours']:.1f} unit-h ({by or 'no submissions timed'}), {tokens(last['tokens'])} tokens; "
                     f"in {', '.join(run.get('experiments') or ['no experiment'])}")
    return "\n".join(lines + unread_lines(found))


def unread_lines(found):
    return [""] + [f"{path}: not read: {why}" for path, why in found["unread_scores"].items()] if found["unread_scores"] else []


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("clone")
    parser.add_argument("--best", action="store_true", help="every model with a yardstick score, best first")
    parser.add_argument("--against", metavar="ARM", help="this run beside its baseline, round by round")
    parser.add_argument("--baseline", metavar="RUN", help="the baseline for --against, if its experiment doesn't name one")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--csv", action="store_true", help="one row per decided round")
    output.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not os.path.isdir(os.path.join(args.clone, "runs")):
        sys.exit(f"ledger: {args.clone} isn't a clone of the runs repo (no runs/)")
    found = ledger(args.clone)
    if args.against:
        try:
            found = compared(found, args.against, args.baseline)
        except ValueError as error:
            sys.exit(f"ledger: {error}")
        if args.json:
            print(json.dumps(found, indent=2))
        elif args.csv:
            writer = csv.writer(sys.stdout)
            keys = ("score", "clock_hours", "unit_hours", "tokens", "merged_loss")
            writer.writerow(["round", "ahead"] + [f"{side}_{key}" for side in ("arm", "baseline") for key in keys])
            writer.writerows([pair["round"], pair["ahead"]] + [(pair[side] or {}).get(key) for side in ("arm", "baseline") for key in keys]
                             for pair in found["rounds"])
        else:
            print(comparison_text(found))
    elif args.json:
        print(json.dumps({"best": found["best"], "unread_scores": found["unread_scores"]} if args.best else found, indent=2))
    elif args.csv:
        rows = [flat(row) for run in found["runs"] for row in run["rounds"]]
        if args.best:
            rows = [dict(entry, experiments=" ".join(entry["experiments"])) for entry in found["best"]]
        fields = list(dict.fromkeys(key for row in rows for key in row))
        writer = csv.DictWriter(sys.stdout, fields)
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(text(found, args.best))


if __name__ == "__main__":
    main()
