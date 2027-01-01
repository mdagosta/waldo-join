#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyjwt[crypto]==2.10.1", "pyyaml==6.0.2"]
# ///
# Takes signed waldo join records over HTTP and commits them to a runs repo in batches; serves segments and packages, and rolls them
# (ADRs 0001-0004, 0006).

import argparse
import base64
import contextlib
import datetime
import functools
import hashlib
import importlib.machinery
import importlib.util
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

API = "https://api.github.com"
NAMESPACE = "waldo-join"
PACKAGE_NAMESPACE = "waldo-join-package"
RUN_DIR = re.compile(r"runs/[a-z0-9][a-z0-9._-]{0,63}")
SERIES = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
RECORD = re.compile(r"^runs/([a-z0-9][a-z0-9._-]{0,63})/rounds/round-([0-9]{4})/(claims|submissions|merges)/([A-Za-z0-9._-]+)\.yaml$")
KINDS = {"claims": "waldo-join-claim", "submissions": "waldo-join-submission", "merges": "waldo-join-merge"}
KEPT_ROUNDS = 2  # rounds before the last decided one whose packages stay, for hand merges and a look back (docs/pruning.md)
MAX_BODY = 1 << 20
MAX_PACKAGE = 16 << 30  # a carrying unit's optimizer state is 8 bytes a parameter: 2 GiB stopped at about 270M
NOT_A_RECORD = "not a record path: runs/<run>/rounds/round-NNNN/{claims,submissions,merges}/<name>.yaml"
RUSH = 10  # seconds from one commit to a 409's early one; a 409 sooner waits out the rest
SIGNOFF = re.compile(r"^(.+) <[^<>\s]+>$")
# Seconds GitHub may send nothing before one call to it gives up: the batch commit and each record's fetch hold the lock.
# Each call's limit, not a commit's (it retries), and for https remotes: git's own setting doesn't reach an ssh one.
STALLED = 60
UNITS = {"spent": "rounds", "spent_tokens": "tokens"}  # a rung's budget, as its sidecar counts it
WALDO_REPO = "https://github.com/openwaldo/waldo.git"


class GitHub:
    def __init__(self, app_id, installation, key_path, repo, branch):
        self.app_id, self.installation, self.repo, self.branch = app_id, installation, repo, branch
        with open(key_path) as key:
            self.key = key.read()
        self.token, self.expires = None, 0.0

    def call(self, method, path, body=None, token=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API + path, data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("Authorization", f"Bearer {token or self.installation_token()}")
        try:
            with urllib.request.urlopen(request, timeout=STALLED) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        try:
            return status, json.loads(raw or b"null")
        except ValueError:
            return status, raw.decode(errors="replace")

    def installation_token(self):
        if self.token and time.time() < self.expires - 300:
            return self.token
        import jwt
        now = int(time.time())
        app = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.app_id)}, self.key, algorithm="RS256")
        scope = {"repositories": [self.repo.split("/", 1)[1]], "permissions": {"contents": "write"}}
        status, body = self.call("POST", f"/app/installations/{self.installation}/access_tokens", scope, token=app)
        if status != 201:
            raise RuntimeError(f"installation token: HTTP {status}: {body}")
        self.token = body["token"]
        self.expires = datetime.datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00")).timestamp()
        return self.token

    def commit(self, files, message, parent=None):
        expected = parent
        for attempt in range(3):
            status, ref = self.call("GET", f"/repos/{self.repo}/git/ref/heads/{self.branch}")
            if status != 200:
                raise RuntimeError(f"ref: HTTP {status}: {ref}")
            if expected and ref["object"]["sha"] != expected:
                raise RuntimeError("the branch moved since this commit was written")
            parent = ref["object"]["sha"]
            status, head = self.call("GET", f"/repos/{self.repo}/git/commits/{parent}")
            if status != 200:
                raise RuntimeError(f"parent commit: HTTP {status}: {head}")
            entries = [{"path": path, "mode": "100644", "type": "blob", "content": text} for path, text in files.items()]
            status, tree = self.call("POST", f"/repos/{self.repo}/git/trees", {"base_tree": head["tree"]["sha"], "tree": entries})
            if status != 201:
                raise RuntimeError(f"tree: HTTP {status}: {tree}")
            status, made = self.call("POST", f"/repos/{self.repo}/git/commits", {"message": message, "tree": tree["sha"], "parents": [parent]})
            if status != 201:
                raise RuntimeError(f"commit: HTTP {status}: {made}")
            status, moved = self.call("PATCH", f"/repos/{self.repo}/git/refs/heads/{self.branch}", {"sha": made["sha"], "force": False})
            if status == 200:
                return made["sha"]
            if status != 422:  # 422: the branch moved under us; build on the new tip
                raise RuntimeError(f"update ref: HTTP {status}: {moved}")
        raise RuntimeError("the branch kept moving; gave up after 3 tries")


class Clone:
    def __init__(self, url, directory, branch):
        self.url, self.directory, self.branch = url, directory, branch
        if not os.path.exists(os.path.join(directory, ".git")):
            subprocess.run(["git", *self.limits(), "clone", "-q", "--no-checkout", url, directory], check=True, capture_output=True)
        elif self.git("remote", "get-url", "origin") != url:
            raise SystemExit(f"{directory} is a clone of {self.git('remote', 'get-url', 'origin')}, not {url}")

    @staticmethod
    def limits():
        return ["-c", "http.lowSpeedLimit=1", "-c", f"http.lowSpeedTime={STALLED}"]

    def git(self, *args, env=None, text=None):
        command = ["git", *self.limits(), "-C", self.directory, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True, input=text, env=env).stdout.strip()

    def fetch(self):
        self.git("fetch", "-q", "origin", f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}")

    def text(self, path):
        command = ["git", "-C", self.directory, "cat-file", "blob", f"origin/{self.branch}:{path}"]
        found = subprocess.run(command, capture_output=True)
        return found.stdout.decode() if found.returncode == 0 else None

    def commit(self, files, message, parent=None):
        expected = parent
        for attempt in range(3):
            self.fetch()
            parent = self.git("rev-parse", f"origin/{self.branch}")
            if expected and parent != expected:
                raise RuntimeError("the branch moved since this commit was written")
            with tempfile.TemporaryDirectory() as directory:
                env = dict(os.environ, GIT_INDEX_FILE=os.path.join(directory, "index"),
                           GIT_AUTHOR_NAME="waldo-join", GIT_AUTHOR_EMAIL="waldo-join@localhost",
                           GIT_COMMITTER_NAME="waldo-join", GIT_COMMITTER_EMAIL="waldo-join@localhost")
                self.git("read-tree", parent, env=env)
                for path, text in files.items():
                    blob = self.git("hash-object", "-w", "--stdin", text=text)
                    self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
                tree = self.git("write-tree", env=env)
                made = self.git("commit-tree", tree, "-p", parent, "-m", message, env=env)
            try:
                self.git("push", "-q", "origin", f"{made}:refs/heads/{self.branch}")
                return made
            except subprocess.CalledProcessError:
                continue
        raise RuntimeError("the branch kept moving; gave up after 3 tries")


# Every plain scalar is a string, as join's Go decoder reads names: not yes as True, 0123 as 83, or a date.
class Strings(yaml.SafeLoader):
    yaml_implicit_resolvers = {}


# A key twice in a mapping is refused, as join's Go decoder refuses it.
class Unique(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = [key.value for key, _ in node.value]
        if len(keys) != len(set(keys)):
            raise yaml.constructor.ConstructorError(None, None, "a key is there twice", node.start_mark)
        return super().construct_mapping(node, deep)


# waldo-join, beside this file: the relay writes segments by its rules, the ones every reader re-derives them with.
@functools.cache
def waldo_join():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "waldo-join")
    loader = importlib.machinery.SourceFileLoader("waldo_join", path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
    loader.exec_module(module)
    return module


def main_head(repo=WALDO_REPO):
    try:
        head = subprocess.run(["git", "ls-remote", repo, "refs/heads/main"], capture_output=True, text=True, timeout=60).stdout.split()
    except subprocess.TimeoutExpired:
        return None
    return head[0] if head else None


GO_STRUCT = re.compile(r"^type (\w+) struct \{\n(.*?)^\}", re.M | re.S)
GO_FIELD = re.compile(r"^\t[A-Z]\w*\s+(\S+)(?:\s+`([^`]*)`)?", re.M)


# The keys of a run file's join block that waldo at commit doesn't know, as join reads them by its Plan struct's yaml tags
# (internal/join/plan.go) and the structs its fields hold; join refuses such a run file. None if that file, or its Plan,
# can't be read at commit. The commit is fetched alone into cache, a git directory kept between calls.
def unknown_keys(text, repo, commit, cache):
    if not os.path.isdir(os.path.join(cache, ".git")):
        subprocess.run(["git", "init", "-q", cache], capture_output=True)
    run = lambda *args: subprocess.run(["git", "-C", cache, *args], capture_output=True, text=True, timeout=120)
    try:
        if run("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            run("fetch", "-q", "--depth", "1", repo, commit)
        found = run("show", f"{commit}:internal/join/plan.go")
    except subprocess.TimeoutExpired:
        return None
    if found.returncode:
        return None
    structs = {}
    for name, body in GO_STRUCT.findall(found.stdout):
        fields = [(kind, re.search(r'yaml:"([^",]*)', tag or "")) for kind, tag in GO_FIELD.findall(body)]
        if fields and all(tag and tag[1] for _, tag in fields):  # a struct with untagged fields reads YAML its own way
            structs[name] = {tag[1]: kind for kind, tag in fields if tag[1] != "-"}
    if "Plan" not in structs:
        return None
    unknown = []

    def check(value, kind, where):
        kind = kind.lstrip("*")
        if kind.startswith("[]") and isinstance(value, list):
            for item in value:
                check(item, kind[2:], where)
        elif kind.startswith("map[string]") and isinstance(value, dict):
            for key, item in value.items():
                check(item, kind.removeprefix("map[string]"), f"{where}.{key}")
        elif kind in structs and isinstance(value, dict):
            for key, item in value.items():
                if key in structs[kind]:
                    check(item, structs[kind][key], f"{where}.{key}")
                else:
                    unknown.append(f"{where}.{key}")
    check(run_plan_block(text), "Plan", "join")
    return unknown


def run_plan_block(plan_text):
    try:
        plan = yaml.load(plan_text, Loader=Strings) or {}
    except yaml.YAMLError as error:
        raise ValueError(f"the run file doesn't read as YAML: {error}") from None
    block = plan.get("join") if isinstance(plan, dict) else None
    return block if isinstance(block, dict) else {}


# Parsed once for all its records: a run file can't change once its rounds begin (edited()), and at 500 identities its
# parse was most of a record's time under the lock (docs/experiments/relay-at-500.md). Callers only read what it returns.
@functools.lru_cache(maxsize=256)  # above a series' segments, which a join request reads every one of: 4-6 a day at 500
def run_plan(plan_text):
    plan = yaml.load(plan_text, Loader=Strings) or {}
    block = plan.get("join") or plan
    keys = {}
    for name, value in (block.get("identities") or {}).items():
        keys[str(name)] = value if isinstance(value, str) else (value or {}).get("key")
    return block.get("name"), keys


def verify(identity, key, record, signature, namespace=NAMESPACE):
    with tempfile.TemporaryDirectory() as directory:
        signers = os.path.join(directory, "allowed_signers")
        with open(signers, "w") as file:
            file.write(f'{identity} namespaces="{namespace}" {key}\n')
        sig = os.path.join(directory, "record.sig")
        with open(sig, "w") as file:
            file.write(signature)
        command = ["ssh-keygen", "-Y", "verify", "-f", signers, "-I", identity, "-n", namespace, "-s", sig]
        return subprocess.run(command, input=record.encode(), capture_output=True).returncode == 0


def check(read_text, path, record_text, signature):
    match = RECORD.fullmatch(path)
    if not match:
        return NOT_A_RECORD, None
    run, round_number, kind, name = match.groups()
    try:
        record = json.loads(record_text)
    except ValueError:
        return "the record is not JSON", None
    if not isinstance(record, dict) or record.get("kind") != KINDS[kind]:
        return f"a record under {kind}/ must be kind {KINDS[kind]}", None
    plan = read_text(f"runs/{run}/run.yaml")
    if plan is None:
        return f"no run {run}", None
    plan_name, keys = run_plan(plan)
    refusal = waldo_join().misplaced(path, record, plan_name)
    if refusal:
        return refusal, None
    identity = record.get("identity")
    key = keys.get(identity)
    if not key:
        return f"{identity!r} is not an identity in run {run}", None
    if not verify(identity, key, record_text, signature):
        return f"the signature doesn't verify against {identity}'s key", None
    return None, f"{run} round {int(round_number)}: {kind[:-1]} {name} by {identity}"


# A rolled run file must read back as the last one with only its name, base, identities, merge, rounds and replicas changed,
# and its seed dropped unless kept.
def rebuilt(old, new, name, base, identities=None, merge=None, rounds=None, replicas=None, seed=True, accounts=None):
    try:
        original, written = yaml.load(old, Loader=Unique), yaml.load(new, Loader=Unique)
    except yaml.YAMLError as error:
        raise ValueError(f"the run file doesn't read as YAML: {error}") from None
    if not seed:
        original["join"].pop("seed", None)
    original["join"].update(name=name, base=base, **({} if identities is None else {"identities": {
        identity: {"key": key, **({"hf": accounts[identity]} if identity in (accounts or {}) else {})} for identity, key in identities.items()}}), **({} if merge is None else {"merge": merge}),
        **({} if rounds is None else {"rounds": rounds}), **({} if replicas is None else {"replicas": replicas}))
    if written != original:
        raise ValueError("the new run file doesn't read back as the last one renamed and rebased")


# A batch's subject: who signed up, by series, then how many records came with them.
def subject(paths):
    joining = {}
    for path in paths:
        if match := re.fullmatch(r"series/([^/]+)/requests/([^/]+)\.yaml", path):
            joining.setdefault(match[1], []).append(match[2])
    count = len(paths) - sum(map(len, joining.values()))
    if not joining:
        return f"waldo-join: {count} record(s)"
    return "; ".join(f"{series}: {waldo_join().names(people)} signed up" for series, people in joining.items()) + (f"; {count} record(s)" if count else "")


def sign_off(identity, signoffs):
    for line in signoffs if isinstance(signoffs, list) else []:
        match = isinstance(line, str) and SIGNOFF.fullmatch(line)
        if match and match.group(1) == identity:
            return line
    return None


# The terminal as it was, and each whole line in the relay's log too, with a time, as waldo-join's log has them.
# Each thread's line is its own until it ends: print() writes its text and its "\n" apart.
class Tee:
    def __init__(self, stream, log):
        self.stream, self.log, self.partial, self.lock = stream, log, threading.local(), threading.Lock()

    def write(self, text):
        with self.lock:
            self.stream.write(text)
        *lines, self.partial.text = (getattr(self.partial, "text", "") + text).split("\n")
        for line in lines:
            self.log.write("relay", line.removeprefix("relay: "))
        return len(text)

    def flush(self):
        self.stream.flush()


def decimal_bytes(size):
    value, unit = float(size), 0
    while value >= 1000 and unit < 4:
        value, unit = value / 1000, unit + 1
    return f"{size} B" if unit == 0 else f"{value:.1f} {('kB', 'MB', 'GB', 'TB')[unit - 1]}"


class Directory:
    # serving=False only reads it, as `relay.py branch` does beside a running relay, whose uploads in progress stay.
    def __init__(self, root, serving=True):
        self.root = root
        if serving:
            shutil.rmtree(os.path.join(root, "incoming"), ignore_errors=True)
            os.makedirs(os.path.join(root, "incoming"))

    def open(self, sha256):
        path = os.path.join(self.root, sha256)
        return open(path, "rb") if os.path.exists(path) else None

    def incoming(self):
        return tempfile.NamedTemporaryFile(dir=os.path.join(self.root, "incoming"), delete=False)

    def put(self, sha256, source):
        os.replace(source, os.path.join(self.root, sha256))


class Relay:
    def __init__(self, clone, committer, database, interval=60, now=time.time, public="http://127.0.0.1:8787", packages=None, max_package=MAX_PACKAGE,
                 head=main_head):
        self.clone, self.committer, self.interval, self.now, self.head = clone, committer, interval, now, head
        self.public, self.packages, self.max_package = public.rstrip("/"), packages, max_package
        self.lock, self.pruned = threading.Lock(), {}  # each segment's (tree and state, files pruning may delete, files kept)
        self.database, self.db = database, sqlite3.connect(database, check_same_thread=False, isolation_level=None)
        self.db.execute("CREATE TABLE IF NOT EXISTS queue (path TEXT PRIMARY KEY, record TEXT, signature TEXT, message TEXT, signoff TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS segments (series TEXT, number INTEGER, run TEXT, state TEXT, PRIMARY KEY (series, number))")
        if "ends_after" not in [row[1] for row in self.db.execute("PRAGMA table_info(segments)")]:  # one way: older relays can't insert
            self.db.execute("ALTER TABLE segments ADD COLUMN ends_after INTEGER")
        self.db.execute("CREATE TABLE IF NOT EXISTS series (series TEXT PRIMARY KEY, organizer TEXT, version INTEGER)")
        self.committed, self.rolled, self.rush, self.said, self.checked, self.seen = 0.0, 0.0, RUSH, {}, {}, None
        self.ended, self.edits = set(), {}  # runs marked ended, or found so; each run's (tip, edited at it)

    def segments(self, series, db=None):
        rows = (db or self.db).execute("SELECT run, state, ends_after FROM segments WHERE series = ? ORDER BY number", (series,)).fetchall()
        if not rows:
            return None, None
        index = next((index for index, (_, state, _) in enumerate(rows) if state != "finished"), len(rows) - 1)
        following = rows[index + 1] if index + 1 < len(rows) else None
        return dict(zip(("run", "state", "ends_after"), rows[index])), following and dict(zip(("run", "state"), following[:2]))

    # Read with a connection of its own, not under the lock a roll or prune holds for as long as it takes: joiners ask every
    # minute, and give up after one.
    def page(self, series):
        with contextlib.closing(sqlite3.connect(self.database)) as reading:
            current, following = self.segments(series, reading)
        if not current:
            return None
        repo = re.sub(r"://[^/@]*@", "://", self.clone.url.removesuffix(".git") if "://" in self.clone.url else self.clone.url)
        sidecar = self.clone.text(f"{current['run']}/waldo-join.yaml")
        rung, spent = waldo_join().place(sidecar)
        spent_in = None if rung is None else UNITS["spent_tokens" if "spent_tokens" in waldo_join().tally(sidecar) else "spent"]
        return {"series": series, "repo": repo, "relay": self.public, "packages": f"{self.public}/packages",
                "run": current["run"], "state": current["state"], "next": following, "ends_after": current["ends_after"],
                "requests": f"{self.public}/requests", "protocol": waldo_join().PROTOCOL, "rung": rung, "spent": spent, "spent_in": spent_in}

    def announce(self, series, run):
        if not SERIES.fullmatch(series) or not RUN_DIR.fullmatch(run):
            raise ValueError("a series is a name like a run's, and a segment is a run directory, runs/<run>")
        with self.lock:
            self.clone.fetch()
            text = self.clone.text(f"{run}/run.yaml")
            if text is None:
                raise ValueError(f"no {run}/run.yaml in the runs repo")
            block = waldo_join().join_block(text)  # join needs pins to walk once, so every identity walks the same corpus
            pins = block.get("pins")
            if block.get("walk") == "once" and not (isinstance(pins, str) and waldo_join().FILE.fullmatch(pins) and self.clone.text(f"{run}/{pins}") is not None):
                raise ValueError(f"{run} walks once without {pins if isinstance(pins, str) else 'pins'} beside it; "
                                 f"`waldo model join-pin {run}/run.yaml` writes them, and the run file names them as join.pins")
            if self.db.execute("SELECT 1 FROM segments WHERE series = ? AND run = ?", (series, run)).fetchone():
                raise ValueError(f"{run} is already in {series}")
            number = self.db.execute("SELECT count(*) FROM segments WHERE series = ?", (series,)).fetchone()[0]
            self.db.execute("INSERT INTO segments (series, number, run, state) VALUES (?, ?, ?, 'open')", (series, number + 1, run))

    # run, if given, must be the segment finished: the relay finishes an unplanned one by its rounds once the next is
    # announced, and a finish out of habit would then end that next one.
    def finish(self, series, run=None):
        with self.lock:
            current, _ = self.segments(series)
            if not current or current["state"] == "finished":
                raise ValueError(f"{series} has no segment to finish")
            if run is not None and run != current["run"]:
                raise ValueError(f"{series}'s running segment is {current['run']}, not {run}")
            # By its run, not the lowest open: the serving relay, another process, may have finished it since the read.
            if not self.db.execute("UPDATE segments SET state = 'finished' WHERE series = ? AND run = ? AND state != 'finished'",
                                   (series, current["run"])).rowcount:
                raise ValueError(f"{current['run']} is already finished")

    # The segment after the series' last: its run file, renamed and based on the merge a round decided, and its sidecar.
    def following(self, series, merge_path, waldo, name=None):
        with self.lock:
            row = self.db.execute("SELECT run FROM segments WHERE series = ? ORDER BY number DESC LIMIT 1", (series,)).fetchone()
            if not row:
                raise ValueError(f"no series {series}")
            self.clone.fetch()
            series_plan, why = self.series_plan(series)
            if why and self.clone.text(f"series/{series}.yaml") is not None:
                raise ValueError(f"series/{series}.yaml doesn't check: {why}; next waits for a plan that does, which may have a ladder")
            if series_plan and series_plan.get("ladder"):
                raise ValueError(f"series/{series}.yaml has a ladder, so the relay rolls it; its page says why it hasn't")
        last = row[0]
        match = RECORD.fullmatch(merge_path)
        if not match or f"runs/{match[1]}" != last or match[3] != "merges":
            raise ValueError(f"--from names a merge record of {series}'s last segment, {last}/rounds/round-NNNN/merges/<identity>.yaml")
        return self.written(last, merge_path, int(match[2]), waldo, name or waldo_join().next_name(last.removeprefix("runs/")))

    # An experiment's arm: the first of series' segments, or one more, from a decided merge of any segment, with the plan's
    # merge (join's `merge`, a flow mapping) set if given; arms that differ only in how they merge start from one model.
    def branch(self, series, merge_path, waldo, name, merge=None, rounds=None, grown=None):
        match = RECORD.fullmatch(merge_path)
        if not match or match[3] != "merges":
            raise ValueError("--from names a merge record, runs/<run>/rounds/round-NNNN/merges/<identity>.yaml")
        if rounds is not None:
            try:
                rounds = yaml.load(rounds, Loader=Unique)
            except yaml.YAMLError:
                rounds = None
            if not isinstance(rounds, dict) or not rounds or not set(rounds) <= {"pretrain", "tokens_per_round"} \
                    or any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in rounds.values()):
                raise ValueError("--rounds names {pretrain: <rounds>, tokens_per_round: <tokens>}, either or both, each above 0")
        if merge is not None:
            try:
                merge = yaml.load(merge, Loader=Unique)
            except yaml.YAMLError:
                merge = None
            if not isinstance(merge, dict) or not {"method", "momentum", "learning_rate"} <= set(merge) <= {"method", "momentum", "learning_rate", "across_segments"} \
                    or merge["method"] != "diloco-nesterov-f32-v1" or not isinstance(merge.get("across_segments", False), bool) \
                    or any(isinstance(merge[key], bool) or not isinstance(merge[key], (int, float)) for key in ("momentum", "learning_rate")) \
                    or not (0 <= merge["momentum"] < 1 and 0 < merge["learning_rate"] <= 2):
                raise ValueError("--merge names {method: diloco-nesterov-f32-v1, momentum: <0 to below 1>, learning_rate: <above 0 to 2>}, "
                                 "and across_segments: true to carry momentum into the arm's first round")
        with self.lock:
            self.clone.fetch()
            plan, _ = self.series_plan(series)
            if plan and plan.get("ladder"):
                raise ValueError(f"series/{series}.yaml has a ladder, so the relay rolls it; branch into another series")
            if self.clone.text(f"runs/{name}/run.yaml") is not None:
                raise ValueError(f"runs/{name} is in the runs repo already")
        return self.written(f"runs/{match[1]}", merge_path, int(match[2]), waldo, name, merge, rounds, arm=True, grown=grown)

    # A grown model's package as a base: grown is a copy of it as a store keeps it, <store>/<run>/<identity>/<model>, whose
    # every file must be on the relay, which that identity's waldo-join uploads while <run> runs, for joiners to fetch. Its
    # URL is in the store the decided merge's is (url).
    def grown_base(self, grown, url):
        if not url.startswith("file://"):  # joiners would fetch it from the grower's Hugging Face account: later
            raise ValueError("--grown takes a package in a file:// store; a huggingface store's grown base is written by hand")
        parts = os.path.normpath(os.path.abspath(grown)).split(os.sep)[-3:]
        names = sorted(name for name in os.listdir(grown) if not name.startswith(".")) if os.path.isdir(grown) else []  # not Finder's .DS_Store
        if "model.safetensors" not in names or not all(waldo_join().FILE.fullmatch(part) for part in parts + names) \
                or not all(os.path.isfile(os.path.join(grown, name)) for name in names):
            raise ValueError("--grown names a package directory with model.safetensors, as a store keeps it: <store>/<run>/<identity>/<model>")
        files = {name: waldo_join().sha256_file(os.path.join(grown, name)) for name in names}
        missing = [name for name, digest in files.items() if not (self.packages and os.path.exists(os.path.join(self.packages.root, digest)))]
        if missing:
            raise ValueError(f"{', '.join(missing)} isn't on the relay yet: {parts[1]}'s waldo-join uploads it while {parts[0]} runs")
        return {"model": parts[2], "url": "/".join(url.rstrip("/").split("/")[:-3] + parts), "model_sha256": files["model.safetensors"], "files": files}

    # The segment after last, from its decided merge at merge_path: renamed, rebased, and its merge step and rounds set if
    # given (the rounds over the last segment's).
    def written(self, last, merge_path, round_number, waldo, name, step=None, rounds=None, arm=False, grown=None):
        record, signature = self.clone.text(merge_path), self.clone.text(merge_path + ".sig")
        refusal, _ = check(self.clone.text, merge_path, record or "", signature or "")
        if record is None or refusal:
            raise ValueError(f"{merge_path}: {refusal or 'not in the runs repo'}")
        merge, joiner = json.loads(record), waldo_join()
        plan_text = self.clone.text(f"{last}/run.yaml")
        plan = run_plan_block(plan_text)
        records = self.records(last)
        chosen, voted = joiner.decided(records, plan, round_number), joiner.votes(records, plan, round_number)[0]
        if not chosen or merge not in voted or joiner.decision(chosen) != joiner.decision(merge):
            raise ValueError(f"{merge_path} isn't the merge round {round_number} decided: a quorum of its closers agreeing")
        latest = joiner.last_decided(records, plan)
        if round_number != latest:  # the relay prunes what came before it, and join hasn't decided what comes after
            raise ValueError(f"round {round_number} isn't round {latest}, the last decided; next builds on its merge")
        base = joiner.pinned_base(merge)
        if not base:
            raise ValueError(f"{merge_path} has no model, url, sha256 and files to pin")
        if grown is not None:
            base = self.grown_base(grown, base["url"])
        if not SERIES.fullmatch(name):
            raise ValueError(f"{name} isn't a run name; give one with --name")
        try:
            old_text = self.clone.text(f"{last}/waldo-join.yaml") or "{}"
            old, was = yaml.load(old_text, Loader=Unique) or {}, joiner.sidecar(old_text)["waldo"]
            prompts = old.get("prompts") or []
        except (yaml.YAMLError, AttributeError, ValueError):
            raise ValueError(f"can't read {last}/waldo-join.yaml") from None
        if not isinstance(prompts, list) or not all(isinstance(prompt, str) for prompt in prompts):
            raise ValueError(f"{last}/waldo-join.yaml's prompts aren't a list of text")
        kept = {key: old[key] for key in ("mode", "provider") if isinstance(old.get(key), str)}
        sidecar = joiner.sidecar_text(name, waldo, prompts, kept)
        read = joiner.sidecar(sidecar)
        if read["waldo"] != waldo or read["prompts"] != [prompt for prompt in prompts if prompt] \
                or read["mode"] != kept.get("mode", "chat") or read["provider"] != kept.get("provider"):
            raise ValueError("waldo-join wouldn't read the new waldo-join.yaml as written")
        files = joiner.beside(last, plan_text, self.clone.text)
        if files is None:
            raise ValueError(f"{last}/run.yaml names a file that isn't beside it")
        if rounds is not None:
            rounds = {**(yaml.load(plan_text, Loader=Unique)["join"].get("rounds") or {}), **rounds}
        # An arm keeps the seed it compares by; the series going on takes its own, a fresh order (walk once starts again).
        text = joiner.roll(plan_text, name, base, None, f"{name}: written by relay.py {'branch' if arm else 'next'} from {merge_path}",
                           step, rounds, seed=arm, comments=arm)
        rebuilt(plan_text, text, name, base, merge=step, rounds=rounds, seed=arm)
        return f"runs/{name}", text, sidecar, was, files

    # A laddered series' first segment, from its first rung's template, for the organizer to sign (ADR 0006).
    def start(self, series, name, identities, head):
        joiner = waldo_join()
        with self.lock:
            self.clone.fetch()
            plan, why = self.series_plan(series)
            if not plan:
                raise ValueError(why)
            if not plan.get("ladder"):
                raise ValueError(f"series/{series}.yaml has no ladder; write its first segment by hand")
            if not SERIES.fullmatch(name):
                raise ValueError(f"{name} isn't a run name")
            if self.clone.text(f"runs/{name}/run.yaml") is not None:
                raise ValueError(f"runs/{name} is in the runs repo already")
            step = plan["ladder"][0]
            template, files = joiner.rung_files(step, self.clone.text)
            if joiner.join_block(template).get("store") == "huggingface":
                raise ValueError(f"rung {step['rung']}'s template uses a huggingface store, whose identities need hf:, their Hugging Face "
                                 "accounts, which join requests don't carry yet; write its first segment by hand")
            admitted = {identity: request["key"] for identity, request in self.requests(series).items()
                        if identity not in (plan.get("drop") or []) and joiner.admitted(plan, request["key"])}
        identities = {**identities, **{identity: key for identity, key in admitted.items() if identity not in identities}}
        text = joiner.roll(template, name, None, identities, f"{name}: written by relay.py start from rung {step['rung']} of series/{series}.yaml",
                           rounds=joiner.scheduled(template, 0, step["gate_tokens"]) if "gate_tokens" in step else None,
                           replicas=joiner.outsider_replicas(plan, identities, template))
        kept = {key: plan[key] for key in ("mode", "provider") if plan.get(key) and plan.get(key) != "chat"}
        waldo = head if plan.get("waldo", "main") == "main" else plan["waldo"]
        sidecar = joiner.sidecar_text(name, waldo, plan.get("prompts") or [], kept, (step["rung"], joiner.fresh(step)))
        return f"runs/{name}", text, sidecar, {f"runs/{name}/{file}": content for file, content in files.items()}

    def series_plan(self, series):
        text = self.clone.text(f"series/{series}.yaml")
        if text is None:
            return None, f"{series} has no plan, series/{series}.yaml"
        row = self.db.execute("SELECT organizer, version FROM series WHERE series = ?", (series,)).fetchone()
        plan, why = waldo_join().series_plan(text, self.clone.text(f"series/{series}.yaml.sig"), series, row and row[0])
        if plan and row and plan["version"] < (row[1] or 0):
            return None, f"its plan is version {plan['version']}, put back after version {row[1]}"
        if plan:
            self.db.execute("INSERT OR REPLACE INTO series VALUES (?, ?, ?)", (series, plan["organizer"], plan["version"]))
        return plan, why

    def listing(self, directory):
        return [path for path in self.clone.git("ls-tree", "-r", "--name-only", f"origin/{self.clone.branch}", "--", directory + "/").split("\n") if path]

    def records(self, run):
        listed = self.clone.git("ls-tree", "-r", f"origin/{self.clone.branch}", "--", f"{run}/rounds/").split("\n")
        blobs = dict(reversed(line.split(" ", 2)[2].split("\t", 1)) for line in listed if line)
        records = []
        for path in (path for path in blobs if path.endswith(".yaml")):
            seen = (path, blobs[path], blobs.get(path + ".sig"))
            if seen not in self.checked:
                text = self.clone.text(path)
                good = text is not None and not check(self.clone.text, path, text, self.clone.text(path + ".sig") or "")[0]
                self.checked[seen] = json.loads(text) if good else None
            records += [self.checked[seen]] if self.checked[seen] else []
        return records

    def requests(self, series):
        found, joiner = {}, waldo_join()
        listed = self.clone.git("ls-tree", "-r", f"origin/{self.clone.branch}", "--", f"series/{series}/requests/").split("\n")
        blobs = dict(reversed(line.split(" ", 2)[2].split("\t", 1)) for line in listed if line)
        for path in blobs:
            match = re.fullmatch(rf"series/{re.escape(series)}/requests/([a-z0-9][a-z0-9._-]*)\.yaml", path)
            seen = (path, blobs[path], blobs.get(path + ".sig"))
            if match and seen not in self.checked:
                self.checked[seen] = joiner.join_request(self.clone.text(path), self.clone.text(path + ".sig"), series, match[1])[0]
            if match and self.checked[seen]:
                found[match[1]] = self.checked[seen]
        return found

    def request(self, series, record, signature):
        joiner = waldo_join()
        identity = (joiner.loaded(record) or {}).get("identity")
        if not SERIES.fullmatch(series) or not isinstance(identity, str) or not joiner.IDENTITY.fullmatch(identity):
            return 422, {"error": "send a waldo-join-request for a series, from an identity"}
        found, why = joiner.join_request(record, signature, series, identity)
        if not found:
            return 422, {"error": why}
        path = f"series/{series}/requests/{identity}.yaml"
        with self.lock:
            self.clone.fetch()
            plan, why = self.series_plan(series)
            if not plan:
                return 404, {"error": why}
            if plan.get("paused"):
                return 403, {"error": f"{series} is paused, and admits no one for now"}
            if not joiner.admitted(plan, found["key"]):
                return 403, {"error": f"{series} admits the keys its organizer lists; send them yours: {found['key']}"}
            signoff = sign_off(identity, [f"{identity} <{found['email']}>"])
            if not signoff:
                return 422, {"error": "an email that makes a sign-off line"}
            held = {}  # every name the series has seen, with its key: its segments' identities, then its requests
            for (run,) in self.db.execute("SELECT run FROM segments WHERE series = ? ORDER BY number", (series,)).fetchall():
                held.update(run_plan(self.clone.text(f"{run}/run.yaml") or "")[1])
            held.update((name, request["key"]) for name, request in self.requests(series).items())
            held.update((row[0].rsplit("/", 1)[1].removesuffix(".yaml"), (joiner.loaded(row[1]) or {}).get("key"))
                        for row in self.db.execute("SELECT path, record FROM queue WHERE path LIKE ?", (f"series/{series}/requests/%",)))
            if held.get(identity) not in (None, found["key"]):
                return 409, {"error": f"{identity} is taken in {series}, with another key"}
            if held.get(identity):
                return 201, {"accepted": path}
            if found["key"] in held.values():
                return 409, {"error": f"that key already joined {series} as " + next(name for name, key in held.items() if key == found["key"])}
            self.db.execute("INSERT INTO queue VALUES (?, ?, ?, ?, ?)", (path, record, signature, f"{series}: {identity} signed up", signoff))
            return 201, {"accepted": path}

    def say(self, series, text):
        if self.said.get(series) != text:
            self.said[series] = text
            print(f"{series}: {text}", file=sys.stderr)

    # Each planned series' current segment: marked to end early for a newcomer, or rolled into the next (ADR 0004).
    def rolls(self):
        with self.lock:
            self.clone.fetch()
            self.mark_ended()  # before the tip check: finish changes only the state
            # The tip and the segments: an announce or finish, by `relay.py` in another process too, is looked at at once.
            looked, failed = (self.clone.git("rev-parse", f"origin/{self.clone.branch}"), self.db.execute("SELECT * FROM segments").fetchall()), False
            if looked == self.seen:
                return
            runs = [run for (run,) in self.db.execute("SELECT DISTINCT run FROM segments")]
        head = self.head()  # off the lock, so a slow GitHub holds up no record
        for run in runs:  # and the segments' records checked: after a restart, every signature, 45 s at 500
            try:
                self.records(run)
            except Exception:
                pass  # its own series' roll() reads it again, and says why it didn't roll; the other series roll on
        with self.lock:
            for (series,) in self.db.execute("SELECT DISTINCT series FROM segments").fetchall():
                try:
                    self.roll(series, head)
                except Exception as error:
                    failed = True
                    self.say(series, f"didn't roll: {error}")
            self.prune()
            self.seen = None if failed else looked

    # A segment finished in every series it's in has ended, however many rounds it began: ended.yaml beside its run file
    # says so to join, which then prunes all of it but the merge a later segment starts from.
    def mark_ended(self):
        runs, ended = [run for (run,) in self.db.execute("SELECT run FROM segments GROUP BY run HAVING min(state = 'finished') = 1")], waldo_join().ENDED
        files = {f"{run}/{ended}": json.dumps({"kind": "waldo-join-ended", "run": run.removeprefix("runs/")}) + "\n" for run in runs
                 if run not in self.ended and self.clone.text(f"{run}/run.yaml") is not None and self.clone.text(f"{run}/{ended}") is None}
        if files:
            names = [path.split("/")[1] for path in files]
            self.committer.commit(files, f"waldo-join: {len(names)} segment{'s' * (len(names) != 1)} ended\n\n" + "\n".join(names))
            self.clone.fetch()
        self.ended.update(runs)

    # As join prunes each identity's copies: a package only rounds more than KEPT_ROUNDS before a segment's last decided one
    # name, and once the segment is finished, all but its last two rounds and the merge it ended on. A file no record names,
    # an upload ahead of its record, stays, and so does every segment's base, announced or not: one pushed ahead of its
    # announcement builds on it. A segment is read again only once its directory or its state changes.
    def prune(self):
        if not self.packages:
            return
        joiner, stale, kept = waldo_join(), {}, set()
        segments = {}  # a run's every row: one announced in two series is pruned as each has it, and what either keeps stays
        for series, run, state in self.db.execute("SELECT series, run, state FROM segments").fetchall():
            segments.setdefault(run, []).append((series, state))
        for line in self.clone.git("ls-tree", f"origin/{self.clone.branch}", "--", "runs/").split("\n"):
            listed, _, run = line.partition("\t")
            if not run:
                continue
            rows = tuple(segments.get(run) or [(None, None)])
            key = (listed.split()[-1], rows)
            if self.pruned.get(run, (None,))[0] != key:
                found = [self.package_files(joiner, run, series, state) for series, state in rows]
                self.pruned[run] = (key, {digest: series for gone, _ in found for digest, series in gone.items()}, set().union(*(keep for _, keep in found)))
            stale.update(self.pruned[run][1])
            kept.update(self.pruned[run][2])
        freed = {}
        for digest, series in stale.items():
            path = os.path.join(self.packages.root, digest)
            if digest in kept or not os.path.exists(path):
                continue
            size = os.path.getsize(path)
            os.remove(path)
            count, total = freed.get(series, (0, 0))
            freed[series] = (count + 1, total + size)
        for series, (count, total) in sorted(freed.items()):
            print(f"{series}: pruned {count} package file(s), {decimal_bytes(total)}", file=sys.stderr)

    # A segment's package files: those pruning may delete, each with its series, and those it keeps: its base, and once
    # it's announced, what its rounds still need.
    def package_files(self, joiner, run, series, state):
        text, stale, kept = self.clone.text(f"{run}/run.yaml") or "", {}, set()
        block = joiner.join_block(text)
        base = block.get("base") if isinstance(block.get("base"), dict) else {}
        if isinstance(base.get("files"), dict):
            kept.update(digest for digest in base["files"].values() if isinstance(digest, str))
        if state is None:
            return stale, kept
        records = self.records(run)
        last = joiner.last_decided(records, block)
        end = joiner.segment_end(text, records) if state == "finished" else None
        final = end[1] if end else joiner.decided(records, block, last) if last is not None else None
        # A finished segment keeps the round it ended on and the one before, not a straggler's after it.
        ended = end[0] if end else last
        window = (ended - 1, ended) if state == "finished" and last is not None else (last - KEPT_ROUNDS, math.inf) if last is not None else None
        for record in records:
            digests = [digest for digest in (record.get("files") or {}).values() if isinstance(digest, str) and SHA256.fullmatch(digest)] \
                if isinstance(record.get("files"), dict) else []
            round_number = joiner.number(record.get("round"))
            if record is not final and window is not None and (round_number is None or not window[0] <= round_number <= window[1]):
                stale.update((digest, series) for digest in digests)
            else:
                kept.update(digests)
        return stale, kept

    def roll(self, series, head=None):
        joiner = waldo_join()
        plan, why = self.series_plan(series)
        current, following = self.segments(series)
        if why and self.clone.text(f"series/{series}.yaml") is not None:
            return self.say(series, f"not rolling: series/{series}.yaml doesn't check: {why}")
        # An arm or fine-tuning, with the segment after it announced: it ends by its rounds, so its joiners go on to the next.
        # With nothing after it, it stays open for a plan pushed later to roll; its joiners wait either way.
        if not plan and current and current["state"] != "finished" and following:
            if self.edited(current["run"]):
                return self.say(series, f"not finishing {current['run']} by its rounds: its run.yaml or a file beside it changed "
                                        f"after they began; relay.py finish {series} {current['run']} ends it")
            if joiner.segment_end(self.clone.text(f"{current['run']}/run.yaml") or "", self.records(current["run"])):
                self.db.execute("UPDATE segments SET state = 'finished' WHERE series = ? AND run = ?", (series, current["run"]))
                return self.say(series, f"{current['run']} decided its last round; finished, for {following['run']}")
        if not plan or plan.get("paused") or not current or current["state"] == "finished" or following:
            return None
        last, tip = current["run"], self.clone.git("rev-parse", f"origin/{self.clone.branch}")
        if self.edited(last):
            return self.say(series, f"not rolling: {last}/run.yaml or a file beside it changed after its rounds began; start a new segment instead")
        text, records, requests = self.clone.text(f"{last}/run.yaml") or "", self.records(last), self.requests(series)
        block = joiner.join_block(text)
        end, ladder = joiner.segment_end(text, records), plan.get("ladder")
        if end and end[2] and not ladder:
            return self.say(series, f"{last} stopped: round {end[0]}'s gate didn't pass; not rolling it")
        if current["ends_after"] is None and joiner.newcomers(plan, requests, block):
            flight = max([record["round"] for record in records if joiner.number(record.get("round")) is not None], default=0)
            if flight + 1 >= plan["early"] and (end is None or flight < end[0]):
                self.db.execute("UPDATE segments SET ends_after = ? WHERE series = ? AND run = ?", (flight, series, last))
                current["ends_after"] = flight
        ending = end[0] if end else current["ends_after"]
        if ending is None:
            return None
        old_sidecar = self.clone.text(f"{last}/waldo-join.yaml")
        if ladder and joiner.decided(records, block, ending):
            status, step, counts, why = joiner.ladder_step(plan, old_sidecar, end, ending, *joiner.measured(block, records, ending))
            if status == "done":
                self.db.execute("UPDATE segments SET state = 'finished' WHERE series = ? AND run = ?", (series, last))
                return self.say(series, f"{last} passed rung {step['rung']}, the last; the series is done")
            if status == "spent":
                key, limit = joiner.budget(step)
                return self.say(series, f"{last}: rung {step['rung']} spent {counts[key]} of its {limit} {UNITS[key]} without passing; waiting for a new plan")
            if not why:
                try:
                    missing = joiner.unaccounted(joiner.rung_files(step, self.clone.text)[0], block, plan)
                    if missing:
                        why = f"rung {step['rung']}'s template uses a huggingface store, and {', '.join(missing)} " \
                              f"{'has' if len(missing) == 1 else 'have'} no hf:; write its segment by hand"
                except ValueError as error:
                    why = str(error)
            if why:
                return self.say(series, f"not rolling {last}: {why}")
        waldo = head if plan.get("waldo", "main") == "main" else plan["waldo"]
        if not waldo:
            raise RuntimeError("can't read waldo main's head")
        written = joiner.rolled(last, text, old_sidecar, records, plan, requests, ending, waldo, read=self.clone.text)
        if not written and current["ends_after"] is not None and joiner.decided(records, block, current["ends_after"]):
            self.db.execute("UPDATE segments SET ends_after = NULL WHERE series = ? AND run = ?", (series, last))
            return self.say(series, f"{last} can't end after round {ending} after all; it runs on")
        if not written:
            return None
        run, run_text, sidecar, path, coming, intended, files, source = written
        there = self.clone.text(f"{run}/run.yaml")
        if there is not None and not there.startswith(f"# {intended['name']}: rolled by the relay from {last}/"):
            return self.say(series, f"{run} is in the runs repo already; not rolling over it")
        if there is None:
            rebuilt(source, run_text, **intended)
            self.commit_roll(series, last, run, run_text, sidecar, path, coming, ending, end, tip, files, plan, old_sidecar)
        number = self.db.execute("SELECT count(*) FROM segments WHERE series = ?", (series,)).fetchone()[0]
        self.db.execute("INSERT INTO segments (series, number, run, state) VALUES (?, ?, ?, 'open')", (series, number + 1, run))
        self.db.execute("UPDATE segments SET state = 'finished' WHERE series = ? AND run = ?", (series, last))
        self.say(series, f"rolled {last} into {run}" if there is None else f"{run}, rolled before the relay stopped, is announced")
        return run

    def commit_roll(self, series, last, run, run_text, sidecar, path, coming, ending, end, tip, files=None, plan=None, old_sidecar=None):
        joiner, early = waldo_join(), "" if end and end[0] == ending else f"; ended early, after round {ending}, for " + ", ".join(coming)
        rung, spent = joiner.place(sidecar)
        was = joiner.place(old_sidecar)[0]
        planned = self.clone.git("log", "-1", "--format=%H", tip, "--", f"series/{series}.yaml")
        key, budget = next((joiner.budget(step) for step in (plan or {}).get("ladder") or [] if step["rung"] == rung), ("spent", None))
        climbed = "" if not rung else f"The rung: {rung}, after {was}'s gate passed.\n" if rung != was else \
            f"The rung: {rung} again, {spent} of its {budget} {UNITS[key]} spent.\n"
        message = (f"{run.split('/')[-1]}: rolled from {last.split('/')[-1]}, round {ending}" + (f"; {joiner.names(coming)} joined" if coming else "")
                   + "\n\n" + (f"Ended early, after round {ending}, for {joiner.names(coming)}.\n" if early else "")
                   + f"The plan: series/{series}.yaml at {planned[:12]}.\nThe base: {path}, the merge round {ending} decided.\n" + climbed
                   + "".join(f"Admitted: {identity}, series/{series}/requests/{identity}.yaml\n" for identity in coming))
        self.committer.commit({f"{run}/run.yaml": run_text, f"{run}/waldo-join.yaml": sidecar, **(files or {})}, message, parent=tip)
        print(f"{series}: rolling {last} into {run}{early}", file=sys.stderr)

    def authorize(self, sha256, size, run, identity, signature):
        with self.lock:
            self.clone.fetch()
            series = [row[0] for row in self.db.execute("SELECT DISTINCT series FROM segments WHERE run = ?", (run,))]
            open_runs = [segment["run"] for name in series for segment in self.segments(name) if segment and segment["state"] != "finished"]
            finished = self.db.execute("SELECT 1 FROM segments WHERE run = ? AND state = 'finished'", (run,)).fetchone()
            pinned = finished and (subprocess.run(["git", "-C", self.clone.directory, "grep", "-q", "-F", sha256,
                                                   f"origin/{self.clone.branch}", "--", f"{run}/rounds"]).returncode == 0
                                   or any(path.startswith(f"{run}/rounds/") and sha256 in record
                                          for path, record in self.db.execute("SELECT path, record FROM queue")))
            if run not in open_runs and not pinned:
                return f"{run!r} is no series' current or next unfinished segment, nor a finished one whose records pin {sha256}"
        plan = self.clone.text(f"{run}/run.yaml")
        key = plan and run_plan(plan)[1].get(identity)
        if not key:
            return f"{identity!r} is not an identity in {run}"
        if not verify(identity, key, f"{sha256} {size} {run}\n", signature, PACKAGE_NAMESPACE):
            return f"the signature doesn't verify against {identity}'s key"
        return None

    def submit(self, path, record, signature, signoffs):
        if not RECORD.fullmatch(path):
            return 422, {"error": NOT_A_RECORD}
        run = "/".join(path.split("/")[:2])
        seen = self.clone.text(f"{run}/run.yaml")  # checked off the lock, against the run file as last fetched
        refusal, message = check(lambda _: seen, path, record, signature)
        with self.lock:
            self.clone.fetch()
            if self.clone.text(f"{run}/run.yaml") != seen:  # announced or changed since: checked again, as it is now
                refusal, message = check(self.clone.text, path, record, signature)
            if refusal:
                return 422, {"error": refusal}
            ends = self.db.execute("SELECT max(ends_after) FROM segments WHERE run = ?", (run,)).fetchone()[0]
            if ends is not None and int(RECORD.fullmatch(path)[2]) > ends:  # from a waldo-join too old to read the mark
                return 422, {"error": f"{run} ends after round {ends}, for a newcomer; update waldo-join"}
            if self.edited(run):
                return 422, {"error": f"{run}/run.yaml or a file beside it changed after its rounds began; start a new segment instead"}
            identity = json.loads(record).get("identity")
            signoff = sign_off(identity, signoffs)
            if not signoff:
                return 422, {"error": f"sign off as {identity}: commit with -s"}
            held = self.held(path)
            if held == (record, signature):
                return 201, {"accepted": path}  # the same record again, as a re-push sends it
            if not held:
                twin = self.twin(path)
                if twin:
                    return 422, {"error": f"{path} differs only in case from {twin}"}
                self.db.execute("INSERT INTO queue VALUES (?, ?, ?, ?, ?)", (path, record, signature, message, signoff))
                self.db.execute("UPDATE segments SET state = 'running' WHERE run = ? AND state = 'open'", (run,))
                return 201, {"accepted": path}
            queued = self.queued(path)
            rush = self.rush - (self.now() - self.committed) if queued else 0
            if queued and rush <= 0:
                self.flush()  # so the loser's pull shows the winner
        if rush > 0:
            time.sleep(rush)
            with self.lock:
                if self.queued(path):
                    self.flush()
        return 409, {"error": f"taken: {path}"}

    # Whether a segment's run file or a file beside it changed once its rounds began, at the tip last fetched.
    def edited(self, run):
        tip = self.clone.git("rev-parse", f"origin/{self.clone.branch}")
        if self.edits.get(run, (None,))[0] != tip:
            self.edits[run] = (tip, waldo_join().edited(self.clone.git, run, tip))
        return self.edits[run][1]

    def queued(self, path):
        return self.db.execute("SELECT record, signature FROM queue WHERE path = ?", (path,)).fetchone()

    def held(self, path):
        row = self.queued(path)
        if row:
            return tuple(row)
        record = self.clone.text(path)
        return None if record is None else (record, self.clone.text(path + ".sig"))

    # A record beside it whose name differs only in case: it would jam pulls on case-insensitive disks.
    def twin(self, path):
        listed = self.clone.git("ls-tree", "--name-only", f"origin/{self.clone.branch}", "--", os.path.dirname(path) + "/").split("\n")
        queued = [row[0] for row in self.db.execute("SELECT path FROM queue WHERE lower(path) = lower(?)", (path,))]
        return next((other for other in listed + queued if other.casefold() == path.casefold() and other != path), None)

    def tick(self):
        with self.lock:
            if self.now() - self.committed >= self.interval:
                self.flush()

    def flush(self):
        rows = self.db.execute("SELECT path, record, signature, message, signoff FROM queue ORDER BY rowid").fetchall()
        if not rows:
            return None
        self.clone.fetch()
        files, messages, signoffs, paths = {}, [], [], []
        for path, record, signature, message, signoff in rows:
            landed = self.clone.text(path)
            if landed is None:
                files[path], files[path + ".sig"] = record, signature
                paths.append(path)
                messages.append(message)
                signoffs += [] if signoff in signoffs else [signoff]
            elif landed != record:
                print(f"dropped {path}: the repo holds another record there", file=sys.stderr)
        made = None
        if files:
            trailers = "".join(f"Signed-off-by: {signoff}\n" for signoff in signoffs)
            checked = self.clone.git("rev-parse", "--short=12", f"origin/{self.clone.branch}")
            attest = f"Each record is signed by its identity; the relay checked the signatures against the run files at {checked}.\n"
            made = self.committer.commit(files, subject(paths) + "\n\n" + "\n".join(messages) + "\n\n" + attest + "\n" + trailers)
            self.committed = self.now()
            print(f"committed {len(paths)} record(s): {' '.join(paths)}", file=sys.stderr)
            self.clone.fetch()
        self.db.execute("DELETE FROM queue")
        return made

    def run(self, stop=None):
        stop = stop or threading.Event()
        while not stop.wait(1):
            try:
                self.tick()
            except Exception as error:
                self.committed = self.now()  # wait a full interval before trying again, not a second
                print(f"commit failed: {error}", file=sys.stderr)
            if self.now() - self.rolled >= self.interval:
                self.rolled = self.now()
                try:
                    self.rolls()
                except Exception as error:
                    print(f"rolling failed: {error}", file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    relay = None
    timeout = 30

    def reply(self, status, body):
        self.refusal = body.get("error") if status >= 400 else None
        data = json.dumps(body).encode() + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # The request's status line, and a refusal's reason beside it.
    def log_request(self, code="-", size="-"):
        why, self.refusal = getattr(self, "refusal", None), None
        self.log_message('"%s" %s %s%s', self.requestline, getattr(code, "value", code), size, f": {why}" if why else "")

    # A joiner that gave up on a slow reply: one line, not socketserver's traceback.
    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError) as error:
            print(f"{getattr(self, 'command', None)} {getattr(self, 'path', None)}: the client went away ({type(error).__name__})", file=sys.stderr)

    def unavailable(self, error):
        print(f"503 {self.command} {self.path}: {error}", file=sys.stderr)
        cause = "can't reach the runs repo" if isinstance(error, subprocess.CalledProcessError) else "hit an error"
        return self.reply(503, {"error": f"the relay {cause}; try again later"})

    def do_GET(self):
        if self.path == "/":
            return self.reply(200, {"relay": "waldo-join", "branch": self.relay.clone.branch})
        if self.path.startswith("/runs/"):
            page = self.relay.page(self.path[len("/runs/"):])
            return self.reply(200, page) if page else self.reply(404, {"error": "no such series"})
        sha256 = self.path[len("/packages/"):]
        file = self.path.startswith("/packages/") and SHA256.fullmatch(sha256) and self.relay.packages and self.relay.packages.open(sha256)
        if not file:
            return self.reply(404, {"error": "GET /, /runs/<series> or /packages/<sha256>"})
        with file:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.fstat(file.fileno()).st_size))
            self.end_headers()
            shutil.copyfileobj(file, self.wfile)

    def do_POST(self):
        if self.path.startswith("/packages/") and self.relay.packages:
            return self.upload(self.path[len("/packages/"):])
        if self.path not in ("/records", "/requests"):
            return self.reply(404, {"error": "POST /records, /requests or /packages/<sha256>"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.reply(400, {"error": "a Content-Length in bytes"})
        if not 0 < length <= MAX_BODY:
            return self.reply(413, {"error": f"a body of 1 to {MAX_BODY} bytes"})
        fields = ("series", "record", "signature") if self.path == "/requests" else ("path", "record", "signature")
        try:
            body = json.loads(self.rfile.read(length))
            if not all(isinstance(body.get(field), str) for field in fields):
                raise TypeError
        except (ValueError, AttributeError, TypeError):
            return self.reply(400, {"error": f"send JSON with {', '.join(fields)}" + (" and signoffs" if self.path == "/records" else "")})
        try:
            if self.path == "/requests":
                answer = self.relay.request(body["series"], body["record"], body["signature"])
            else:
                answer = self.relay.submit(body["path"], body["record"], body["signature"], body.get("signoffs"))
        except Exception as error:
            return self.unavailable(error)
        self.reply(*answer)  # a client gone by now is handle()'s: the record is taken, not a 503

    def upload(self, sha256):
        self.close_connection = True  # a refusal leaves the body unread
        try:
            length = int(self.headers.get("Content-Length") or 0)
            signature = base64.b64decode(self.headers.get("X-Waldo-Signature", ""), validate=True).decode()
        except ValueError:
            return self.reply(400, {"error": "a Content-Length, and X-Waldo-Signature in base64"})
        if not SHA256.fullmatch(sha256):
            return self.reply(404, {"error": "POST /packages/<sha256>"})
        if not 0 < length <= self.relay.max_package:
            return self.reply(413, {"error": f"a package of 1 to {self.relay.max_package} bytes"})
        try:
            refusal = self.relay.authorize(sha256, length, self.headers.get("X-Waldo-Run", ""), self.headers.get("X-Waldo-Identity", ""), signature)
        except Exception as error:
            return self.unavailable(error)
        if refusal:
            return self.reply(403, {"error": refusal})
        digest, left = hashlib.sha256(), length
        file = self.relay.packages.incoming()
        try:
            with file:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    digest.update(chunk)
                    file.write(chunk)
                    left -= len(chunk)
            if left or digest.hexdigest() != sha256:
                return self.reply(422, {"error": f"the body's sha256 is {digest.hexdigest()}"})
            self.relay.packages.put(sha256, file.name)
        finally:
            if os.path.exists(file.name):
                os.remove(file.name)
        self.reply(201, {"stored": sha256})


# What the organizer should hear before announcing a segment whose run file uses keys its pinned waldo doesn't know.
def pinned_warning(args, run, text, head):
    unknown = unknown_keys(text, args.waldo_repo, head, os.path.join(args.state, "waldo-source"))
    if unknown is None:
        return f"note: couldn't read waldo {head[:7]}'s internal/join/plan.go, so {run}/run.yaml's keys weren't checked against it\n"
    if not unknown:
        return ""
    return (f"warning: {run}/run.yaml uses {', '.join(unknown)}, which waldo {head[:7]} (main's head, its waldo:) doesn't know, "
            f"so join refuses the run file and no one can join it on that waldo. They are in waldo's join-build, until it merges "
            f"into openwaldo/waldo main; until then only machines run with --waldo <a join-build waldo> can.\n")


def write_next(args, organizer):
    head = main_head(args.waldo_repo)
    if not head:
        sys.exit(f"relay: can't read main's head from {args.waldo_repo}")
    try:
        tail = "/".join(Path(os.path.abspath(args.merge)).parts[-6:])  # in any clone of the runs repo: its runs/<run>/rounds/... part
        merge = tail if RECORD.fullmatch(tail) else args.merge
        run, text, sidecar, was, files = organizer.branch(args.series, merge, head, args.name, args.step, args.rounds, args.grown) if args.command == "branch" \
            else organizer.following(args.series, merge, head, args.name)
    except ValueError as error:
        sys.exit(f"relay: {error}")
    directory = os.path.join(args.to, run)
    if os.path.exists(directory):
        sys.exit(f"relay: {directory} is already there")
    os.makedirs(directory)
    written = {"run.yaml": text, "waldo-join.yaml": sidecar, **files}
    for name, content in written.items():
        with open(os.path.join(directory, name), "w") as file:
            file.write(content)
    moved = "as before" if was and head.startswith(was) else f"was {(was or 'none')[:7]}"
    print(pinned_warning(args, run, text, head), end="", file=sys.stderr)
    planned = organizer.clone.text(f"series/{args.series}.yaml") is not None  # a planned series' readers want it signed (ADR 0004)
    print(f"wrote {directory}/{', '.join(written)} (waldo {head[:7]}, main's head; {moved}); "
          "review them, add the newcomers' keys, then" + (", with any file you add, sign every one" if planned else "") + ":\n"
          + (f"  ssh-keygen -Y sign -f <organizer key> -n waldo-join-series {' '.join(f'{run}/{name}' for name in written)}\n" if planned else "")
          + f"  git add {run} && git commit -s -m '{run}' && git push\n  ./relay.py announce {args.series} {run}")


def write_start(args, organizer):
    head, joiner = main_head(args.waldo_repo), waldo_join()
    if not head:
        sys.exit(f"relay: can't read main's head from {args.waldo_repo}")
    identities = {}
    for given in args.identity:
        name, _, path = given.partition("=")
        try:
            with open(os.path.expanduser(path)) as file:
                identities[name] = " ".join(file.read().split()[:2])
        except OSError as error:
            sys.exit(f"relay: --identity {given}: {error}")
        if not joiner.IDENTITY.fullmatch(name) or not joiner.KEY.fullmatch(identities[name]):
            sys.exit(f"relay: --identity {given}: give a name and its public key file, name=path/key.pub")
    try:
        run, text, sidecar, files = organizer.start(args.series, args.name or f"{args.series}-1", identities, head)
    except ValueError as error:
        sys.exit(f"relay: {error}")
    directory = os.path.join(args.to, run)
    if os.path.exists(directory):
        sys.exit(f"relay: {directory} is already there")
    written = {f"{run}/run.yaml": text, f"{run}/waldo-join.yaml": sidecar, **files}
    for path, content in written.items():
        os.makedirs(os.path.dirname(os.path.join(args.to, path)), exist_ok=True)
        with open(os.path.join(args.to, path), "w") as file:
            file.write(content)
    listed, rung = list(joiner.identity_keys(joiner.join_block(text))), joiner.place(sidecar)[0]
    print(pinned_warning(args, run, text, head), end="", file=sys.stderr)
    print(f"wrote {directory}: {', '.join(os.path.basename(path) for path in written)}; rung {rung}, "
          f"waldo {head[:7]}, identities {', '.join(listed) or 'none'}. Review it, then sign every file and push:\n"
          f"  ssh-keygen -Y sign -f <organizer key> -n waldo-join-series {' '.join(written)}\n"
          f"  git add {run} && git commit -s -m '{run}: the first segment, rung {rung}' && git push\n"
          f"  ./relay.py announce {args.series} {run}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-id", help="commit as this GitHub App; without it, commit by pushing to --url")
    parser.add_argument("--installation")
    parser.add_argument("--key", default=os.path.expanduser("~/.config/waldo-join/relay/spike.pem"))
    parser.add_argument("--repo", default="mdagosta/waldo-join-runs")
    parser.add_argument("--url", help="the runs repo to clone; https://github.com/<repo>.git by default")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--state", default=str(waldo_join().home() / "relay" / "state"),
                        help="the relay's clone and queue (in WALDO_JOIN_HOME, else ~/.waldo-join)")
    parser.add_argument("--interval", type=float, default=60, help="seconds between batch commits")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--public-url", help="where contributors reach this relay; http://127.0.0.1:<port> by default")
    parser.add_argument("--packages", help="the package directory; <state>/packages by default")
    parser.add_argument("--max-package", type=int, default=MAX_PACKAGE, help="the largest package, in bytes")
    commands = parser.add_subparsers(dest="command", help="without one, serve")
    announcing = commands.add_parser("announce", help="add a segment to a series, creating it: a run directory in the runs repo")
    announcing.add_argument("series")
    announcing.add_argument("run", help="runs/<run>")
    finishing = commands.add_parser("finish", help="mark a series' running segment finished, named so a finish out of habit can't end the next")
    finishing.add_argument("series")
    finishing.add_argument("run", help="runs/<run>, the segment running now")
    writing = commands.add_parser("next", help="write the segment after a series' last, based on one of its merges, for review")
    writing.add_argument("series")
    writing.add_argument("--from", dest="merge", required=True, help="the merge record: runs/<run>/rounds/round-NNNN/merges/<identity>.yaml, or its path in any clone")
    writing.add_argument("--name", help="the new segment's run name; the last one's, its number one up, by default")
    writing.add_argument("--to", default=".", help="the organizer's clone of the runs repo; the current directory by default")
    writing.add_argument("--waldo-repo", default=WALDO_REPO, help="stamp this repo's main head as the segment's waldo")
    branching = commands.add_parser("branch", help="write an experiment's arm: a segment of another series from any segment's last decided merge, for review")
    branching.add_argument("series", help="the arm's series, not a laddered one")
    branching.add_argument("--from", dest="merge", required=True, help="the merge record: runs/<run>/rounds/round-NNNN/merges/<identity>.yaml, or its path in any clone")
    branching.add_argument("--name", required=True, help="the arm's run name")
    branching.add_argument("--merge", dest="step", help="join's merge step, '{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}'; "
                           "the plain mean without it")
    branching.add_argument("--rounds", help="the arm's pretraining rounds, over the segment's: '{pretrain: 8, tokens_per_round: 5570560}'")
    branching.add_argument("--grown", help="start from a grown model instead (waldo's base.grow): its package, as a store keeps it, "
                           "<store>/<run>/<identity>/<model>, once that identity's waldo-join has uploaded it")
    branching.add_argument("--to", default=".", help="the organizer's clone of the runs repo; the current directory by default")
    branching.add_argument("--waldo-repo", default=WALDO_REPO, help="stamp this repo's main head as the segment's waldo")
    starting = commands.add_parser("start", help="write a laddered series' first segment from its first rung's template, for the organizer to sign")
    starting.add_argument("series")
    starting.add_argument("--name", help="the segment's run name; <series>-1 by default")
    starting.add_argument("--identity", action="append", default=[], help="name=path/key.pub, an identity beside those whose join requests are in")
    starting.add_argument("--to", default=".", help="the organizer's clone of the runs repo; the current directory by default")
    starting.add_argument("--waldo-repo", default=WALDO_REPO, help="stamp this repo's main head as the segment's waldo")
    args = parser.parse_args()
    old = os.path.join(os.path.expanduser("~"), ".waldo", "relay", "state")  # the state before 2027
    if args.state == parser.get_default("state") and not os.environ.get("WALDO_JOIN_HOME") and os.path.isdir(old) \
            and not os.path.exists(args.state):
        sys.exit(f"relay: its state has moved; move {old} to {args.state}, with the relay stopped, then start it again")
    os.makedirs(args.state, exist_ok=True)
    sys.stderr = Tee(sys.stderr, waldo_join().Log(Path(args.state) / "relay.log"))
    url = os.path.abspath(args.url) if args.url and os.path.exists(args.url) else args.url
    clone = Clone(url or f"https://github.com/{args.repo}.git", os.path.join(args.state, "clone"), args.branch)
    public = args.public_url or f"http://127.0.0.1:{args.port}"
    if args.command in ("next", "branch"):
        packages = Directory(args.packages or os.path.join(args.state, "packages"), serving=False)
        return write_next(args, Relay(clone, clone, os.path.join(args.state, "queue.sqlite"), packages=packages))
    if args.command == "start":
        return write_start(args, Relay(clone, clone, os.path.join(args.state, "queue.sqlite")))
    if args.command:
        organizer = Relay(clone, clone, os.path.join(args.state, "queue.sqlite"), public=public)
        try:
            organizer.announce(args.series, args.run) if args.command == "announce" else organizer.finish(args.series, args.run)
        except ValueError as error:
            sys.exit(f"relay: {error}")
        print(json.dumps(organizer.page(args.series), indent=2))
        return
    committer = clone
    if args.app_id:
        committer = GitHub(args.app_id, args.installation, args.key, args.repo, args.branch)
        committer.installation_token()
    packages = Directory(args.packages or os.path.join(args.state, "packages"))
    Handler.relay = Relay(clone, committer, os.path.join(args.state, "queue.sqlite"), args.interval, public=public,
                          packages=packages, max_package=args.max_package)
    threading.Thread(target=Handler.relay.run, daemon=True).start()
    print(f"relay for {clone.url} on http://127.0.0.1:{args.port}", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
