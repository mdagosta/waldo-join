#!/usr/bin/env python3
"""How long each identity sat idle in a segment's rounds, from its records (plans/slowest-identity.md).

  idle.py <runs clone>/runs/<run> ...

A round runs from the round before's decision (round 0: its first claim) to its last submission; an
identity is busy from each claim of its own to its submission, and idle the rest of the round. A
round is decided when a majority of its closing slots agree on one merge. Times are UTC.
"""
import datetime
import glob
import json
import os
import sys

import yaml


def records(directory):
    found = []
    for path in sorted(glob.glob(os.path.join(directory, "*.yaml"))):
        with open(path) as file:
            found.append(json.load(file))
    return found


def when(record, key="created_at"):
    return datetime.datetime.fromisoformat(record[key])


def decided(votes, quorum):
    agreeing = {}
    for vote in sorted(votes, key=lambda vote: when(vote, "closed_at")):
        agreeing.setdefault(vote["model_sha256"], []).append(vote)
        if len(agreeing[vote["model_sha256"]]) == quorum:
            return when(vote, "closed_at")
    return None


def hours(span):
    return span.total_seconds() / 3600


def busy(intervals):
    total, reached = datetime.timedelta(), None
    for start, end in sorted(intervals):
        start = max(start, reached or start)
        if end > start:
            total += end - start
            reached = end
    return total


def report(run):
    with open(os.path.join(run, "run.yaml")) as file:
        join = yaml.safe_load(file)["join"]
    identities = sorted(join.get("identities") or {})
    quorum = min(join.get("closers", 1), len(identities) or join.get("closers", 1)) // 2 + 1
    name, rounds, last, day = os.path.basename(os.path.normpath(run)), [], None, None
    for directory in sorted(glob.glob(os.path.join(run, "rounds", "round-*"))):
        number = int(directory.rsplit("-", 1)[1])
        claims, submissions = records(os.path.join(directory, "claims")), records(os.path.join(directory, "submissions"))
        close = decided(records(os.path.join(directory, "merges")), quorum)
        if close is None or not submissions:
            rounds.append((number, None))
            break
        trained = [claim for claim in claims if not claim["slot"].startswith("close-")]
        start, end = last or min(when(claim) for claim in trained), max(when(submission) for submission in submissions)
        each = {}
        for submission in submissions:
            claim = next((claim for claim in trained if claim["identity"] == submission["identity"]
                          and claim["slot"].rsplit("-", 1)[0] == submission["unit"]), None)
            each.setdefault(submission["identity"], []).append((submission["unit"], when(claim) if claim else start, when(submission)))
        rounds.append((number, (start, end, close, each)))
        last = close
    stamp = lambda time: f"{time:%H:%M}" if time.date() == day else f"{time:%m-%d %H:%M}"
    width = max([1] + [len(", ".join(unit for unit, _, _ in units)) for _, data in rounds if data for units in data[3].values()]) + 1
    named = max(len(identity) for identity in identities) + 1
    idle, span = dict.fromkeys(identities, datetime.timedelta()), datetime.timedelta()
    if rounds and rounds[0][1]:
        print(f"{name}: times UTC, from {rounds[0][1][0]:%Y-%m-%d}")
    for number, data in rounds:
        if data is None:
            print(f"round {number}  not decided yet")
            continue
        start, end, close, each = data
        day = day or start.date()
        print(f"round {number}  {stamp(start)} to {stamp(end)}, {hours(end - start):.1f}h; decided {stamp(close)}")
        span += end - start
        for identity in identities:
            units = each.get(identity, [])
            working = busy([(claimed, submitted) for _, claimed, submitted in units])
            idle[identity] += end - start - working
            listed = ", ".join(sorted(unit for unit, _, _ in units)) or "-"
            print(f"  {identity:<{named}} {listed:<{width}} busy {hours(working):.1f}h  idle {hours(end - start - working):.1f}h")
    counted = sum(1 for _, data in rounds if data)
    shares = ", ".join(f"{identity} {hours(idle[identity]):.1f}h ({idle[identity] / span if span else 0:.0%})" for identity in identities)
    print(f"{name}, {counted} round{'s' * (counted != 1)}, {hours(span):.1f}h: idle {shares}")


def main():
    for run in sys.argv[1:]:
        report(run)


if __name__ == "__main__":
    main()
