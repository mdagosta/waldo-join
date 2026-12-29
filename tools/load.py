#!/usr/bin/env python3
"""A load test of the relay at N identities, without GPUs (plans.md, "relay-at-500").

  load.py N

A local relay on sqlite and a scratch runs repo, as the tests' World sets them up, with N fresh ed25519 keys. The
organizer's own three (j001-j003, the plan's `own`) start the series in load-1; the other N-3 sign up with join requests;
load-1's one round is closed, and the relay rolls load-2 with all N at replicas: 2. Then one round of N/2 units (rounded up): each
identity claims one replica and submits it, and three closers close it, every record posted to the relay as a joiner's
push would. Prints what it measured, as JSON; seconds are wall-clock on this machine.
"""
import contextlib
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import relay  # noqa: E402

joiner = relay.waldo_join()
OWN, BASE, FIRST, SECOND = 3, "e" * 64, "1" * 64, "2" * 64  # the series' base, load-1's merge, load-2's


def git(directory, *args):
    return subprocess.run(["git", "-C", directory, *args], check=True, capture_output=True, text=True).stdout.strip()


def sign(text, key, namespace=relay.NAMESPACE):
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "message")
        with open(path, "w") as file:
            file.write(text)
        subprocess.run(["ssh-keygen", "-Y", "sign", "-f", key, "-n", namespace, path], check=True, capture_output=True)
        with open(path + ".sig") as file:
            return file.read()


def stats(seconds):
    ordered = sorted(seconds)
    return {"mean": round(statistics.mean(ordered), 4), "p50": round(statistics.median(ordered), 4),
            "p95": round(ordered[int(0.95 * (len(ordered) - 1))], 4), "max": round(ordered[-1], 4), "total": round(sum(ordered), 2)}


def timed(function, *args):
    start = time.perf_counter()
    result = function(*args)
    return result, time.perf_counter() - start


def run_file(name, identities, units):
    lines = ["join:", f"  name: {name}", "  replicas: 1", "  closers: 3", "  rounds: {pretrain: 1}", "  units:"]
    lines += [f"    {unit}: [repo-{unit}]" for unit in units]
    lines += [f"  base: {{model: old, url: 'file:///s/x/j001/old', model_sha256: {BASE}, files: {{model.safetensors: {BASE}}}}}", "  identities:"]
    lines += [line for identity, key in identities.items() for line in (f"    {identity}:", f"      key: {key}")]
    return "\n".join(lines) + "\n"


def record(kind, run, identity, **fields):
    return json.dumps({"kind": f"waldo-join-{kind}", "schema": 1, "run": run, "round": 0, "identity": identity,
                       "created_at": "2026-12-21T00:00:00Z", **fields}, indent=2) + "\n"


# A round's closing: three close claims and three agreeing merges, from `base` to `model`, as a list of (path, identity, text).
def closing(run, base, model, accepted):
    rounds, out = f"runs/{run}/rounds/round-0000", []
    for slot, identity in enumerate([f"j{number:03d}" for number in range(1, OWN + 1)], 1):
        out.append((f"{rounds}/claims/close-{slot}.yaml", identity, record("claim", run, identity, stage="pre-training", slot=f"close-{slot}",
                                                                              attempt=1, plan_sha256="")))
        out.append((f"{rounds}/merges/{identity}.yaml", identity, record(
            "merge", run, identity, model=f"m-{run}", url=f"file:///s/{run}/{identity}/m-{run}", model_sha256=model, base_sha256=base,
            files={"model.safetensors": model}, method="diloco-nesterov-f32-v1", accepted=accepted)))
    return out


def kib(repo):
    counted = dict(line.split(": ") for line in git(repo, "count-objects", "-v").splitlines())
    return {"loose": int(counted["size"]), "packed": int(counted["size-pack"])}


def measure(n):
    saved, chatter = dict(os.environ), io.StringIO()
    tmp = tempfile.mkdtemp(prefix="load-")
    try:
        with open(os.path.join(tmp, "gitconfig"), "w") as file:
            file.write("[user]\n\tname = load\n\temail = load@example.com\n[init]\n\tdefaultBranch = main\n")
        os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.path.join(tmp, "gitconfig"))
        with contextlib.redirect_stderr(chatter):
            return run(n, tmp)
    except Exception:
        sys.stderr.write(chatter.getvalue()[-4000:])
        raise
    finally:
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(tmp)


def run(n, tmp):
    report = {"n": n}
    names, keys, public = [f"j{number:03d}" for number in range(1, n + 1)], {}, {}
    start = time.perf_counter()
    for name in ["organizer"] + names:
        keys[name] = os.path.join(tmp, name)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", keys[name]], check=True)
        with open(keys[name] + ".pub") as file:
            public[name] = " ".join(file.read().split()[:2])
    report["keygen_seconds"] = round(time.perf_counter() - start, 2)

    runs, seed = os.path.join(tmp, "runs.git"), os.path.join(tmp, "seed")
    git(tmp, "init", "-q", "--bare", runs)
    git(tmp, "clone", "-q", runs, seed)
    plan = json.dumps({"kind": "waldo-join-series", "schema": 1, "series": "load", "version": 1, "organizer": public["organizer"],
                       "early": 2, "admit": "anyone", "own": [public[name] for name in names[:OWN]], "waldo": "main"}, indent=2) + "\n"
    units = [f"u{number:03d}" for number in range(1, (n + 1) // 2 + 1)]  # an odd N: the last unit has one replica
    files = {"series/load.yaml": plan, "series/load.yaml.sig": sign(plan, keys["organizer"], joiner.SERIES_NAMESPACE),
             "runs/load-1/run.yaml": run_file("load-1", {name: public[name] for name in names[:OWN]}, units)}
    for path, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(seed, path)), exist_ok=True)
        with open(os.path.join(seed, path), "w") as file:
            file.write(text)
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "the series and its first segment")
    git(seed, "push", "-q", "origin", "main")

    state = os.path.join(tmp, "relay")
    os.makedirs(state)
    clone = relay.Clone(runs, os.path.join(state, "clone"), "main")
    relayed = relay.Relay(clone, clone, os.path.join(state, "queue.sqlite"), packages=relay.Directory(os.path.join(state, "packages")),
                          head=lambda: "a" * 40)
    relayed.announce("load", "runs/load-1")
    flushes = []

    def flush(what):
        with relayed.lock:
            queued = relayed.db.execute("SELECT count(*) FROM queue").fetchone()[0]
            made, seconds = timed(relayed.flush)
        flushes.append({"what": what, "records": queued, "committed": made is not None, "seconds": round(seconds, 3)})

    def post(path, identity, text):
        return timed(relayed.submit, path, text, sign(text, keys[identity]), [f"{identity} <{identity}@waldo.invalid>"])

    # N-3 join requests, then load-1 closed and rolled into load-2 with everyone.
    times, accepted = [], 0
    for name in names[OWN:]:
        text = json.dumps({"kind": "waldo-join-request", "schema": 1, "series": "load", "identity": name, "key": public[name],
                           "email": f"{name}@waldo.invalid", "created_at": "2026-12-21T00:00:00Z"}, indent=2) + "\n"
        (status, _), seconds = timed(relayed.request, "load", text, sign(text, keys[name], joiner.REQUEST_NAMESPACE))
        times.append(seconds)
        accepted += status == 201
    report["requests"] = {"count": accepted, "seconds": stats(times) if times else {}}
    flush("requests")
    for path, identity, text in closing("load-1", BASE, FIRST, []):
        post(path, identity, text)
    flush("load-1's closing")
    _, seconds = timed(relayed.rolls)
    written = clone.text("runs/load-2/run.yaml") or ""
    block = joiner.join_block(written)
    report["roll"] = {"seconds": round(seconds, 2), "identities": len(joiner.identity_keys(block)), "replicas": block.get("replicas")}

    # load-2's round 0: a claim and a submission from each identity, a unit's two replicas by two of them, then the closing.
    before, commits, rounds = kib(runs), int(git(runs, "rev-list", "--count", "main")), "runs/load-2/rounds/round-0000"
    claims, submissions = [], []
    for index, name in enumerate(names):
        unit, replica = units[index // 2], index % 2 + 1
        digest = f"{index:064x}"
        claims.append((f"{rounds}/claims/{unit}-{replica}.yaml", name, record("claim", "load-2", name, stage="pre-training",
                                                                                 slot=f"{unit}-{replica}", attempt=1, plan_sha256="")))
        submissions.append((f"{rounds}/submissions/{unit}-{name}.yaml", name, record(
            "submission", "load-2", name, stage="pre-training", unit=unit, model=f"load-2-r0000-{unit}-{name}",
            url=f"file:///s/load-2/{name}/load-2-r0000-{unit}-{name}", model_sha256=digest, files={"model.safetensors": digest},
            tokens=11173888, plan_sha256="")))
    accepted_units = [{"unit": units[index // 2], "identity": names[index], "model_sha256": f"{index:064x}"} for index in range(0, n, 2)]
    by_kind, refused = {}, 0
    for kind, batch in (("claims", claims), ("submissions", submissions), ("closing", closing("load-2", FIRST, SECOND, accepted_units))):
        for path, identity, text in batch:
            (status, _), seconds = post(path, identity, text)
            by_kind.setdefault(kind, []).append(seconds)
            refused += status != 201
        flush(kind)
    every = [seconds for kind in by_kind.values() for seconds in kind]
    report["records"] = {"count": len(every), "refused": refused, "seconds": stats(every),
                         "by_kind": {kind: stats(seconds) for kind, seconds in by_kind.items()}}
    report["flushes"] = flushes
    listed = git(runs, "ls-tree", "-r", "--name-only", "main", "--", rounds + "/").splitlines()
    report["repo"] = {"round_files": len(listed), "kib_before": before, "kib_after": kib(runs),
                      "round_commits": int(git(runs, "rev-list", "--count", "main")) - commits}

    # One reader pass over the round, from nothing cached: every record's signature, the decision, the next segment.
    counted, verify = [0], relay.verify

    def counting(*args, **options):
        counted[0] += 1
        return verify(*args, **options)
    relayed.checked.clear()
    relay.run_plan.cache_clear()
    relay.verify = counting
    try:
        records, seconds = timed(relayed.records, "runs/load-2")
    finally:
        relay.verify = verify
    merge, decided_seconds = timed(joiner.decided, records, block, 0)
    sidecar = clone.text("runs/load-2/waldo-join.yaml")
    following, rolled_seconds = timed(joiner.rolled, "runs/load-2", written, sidecar, records, json.loads(plan), relayed.requests("load"), 0, "a" * 40)
    report["reader"] = {"records_seconds": round(seconds, 2), "signature_checks": counted[0], "decided": merge is not None,
                        "decided_seconds": round(decided_seconds, 4), "rolled_seconds": round(rolled_seconds, 4), "rolls_on": following is not None}

    # What each record pays, one at a time, inside the relay's lock: a fetch; and reading the run file, uncached, which each
    # record paid until run_plan() was cached and now each run file costs once. Loading waldo-join is once a relay process
    # (relay.waldo_join is cached), timed here from its file.
    report["per_record"] = {"fetch_seconds": round(timed(clone.fetch)[1], 4),
                            "run_file_read_seconds": round(timed(relay.run_plan.__wrapped__, written)[1], 4), "run_file_bytes": len(written)}
    report["waldo_join_load_seconds"] = round(timed(relay.waldo_join.__wrapped__)[1], 4)
    return report


def main():
    print(json.dumps(measure(int(sys.argv[1])), indent=2))


if __name__ == "__main__":
    main()
