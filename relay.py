#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyjwt[crypto]==2.10.1", "pyyaml==6.0.2"]
# ///
# Takes signed waldo join records over HTTP and commits them to a runs repo in batches; serves segments and packages (ADRs 0001-0003).

import argparse
import base64
import datetime
import hashlib
import importlib.machinery
import importlib.util
import json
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

import yaml

API = "https://api.github.com"
NAMESPACE = "waldo-join"
PACKAGE_NAMESPACE = "waldo-join-package"
RUN_DIR = re.compile(r"runs/[a-z0-9][a-z0-9._-]{0,63}")
SERIES = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
RECORD = re.compile(r"^runs/([a-z0-9][a-z0-9._-]{0,63})/rounds/round-([0-9]{4})/(claims|submissions|merges)/([A-Za-z0-9._-]+)\.yaml$")
KINDS = {"claims": "waldo-join-claim", "submissions": "waldo-join-submission", "merges": "waldo-join-merge"}
MAX_BODY = 1 << 20
NOT_A_RECORD = "not a record path: runs/<run>/rounds/round-NNNN/{claims,submissions,merges}/<name>.yaml"
RUSH = 10  # seconds from one commit to a 409's early one; a 409 sooner waits out the rest
SIGNOFF = re.compile(r"^(.+) <[^<>\s]+>$")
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
            with urllib.request.urlopen(request) as response:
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

    def commit(self, files, message):
        for attempt in range(3):
            status, ref = self.call("GET", f"/repos/{self.repo}/git/ref/heads/{self.branch}")
            if status != 200:
                raise RuntimeError(f"ref: HTTP {status}: {ref}")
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
            subprocess.run(["git", "clone", "-q", "--no-checkout", url, directory], check=True, capture_output=True)
        elif self.git("remote", "get-url", "origin") != url:
            raise SystemExit(f"{directory} is a clone of {self.git('remote', 'get-url', 'origin')}, not {url}")

    def git(self, *args, env=None, text=None):
        command = ["git", "-C", self.directory, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True, input=text, env=env).stdout.strip()

    def fetch(self):
        self.git("fetch", "-q", "origin", f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}")

    def text(self, path):
        command = ["git", "-C", self.directory, "cat-file", "blob", f"origin/{self.branch}:{path}"]
        found = subprocess.run(command, capture_output=True)
        return found.stdout.decode() if found.returncode == 0 else None

    def commit(self, files, message):
        for attempt in range(3):
            self.fetch()
            parent = self.git("rev-parse", f"origin/{self.branch}")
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


# waldo-join, beside this file: `next` writes what its readers read, and pins the merge its rule decides.
def waldo_join():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "waldo-join")
    loader = importlib.machinery.SourceFileLoader("waldo_join", path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
    loader.exec_module(module)
    return module


def run_plan_block(plan_text):
    try:
        plan = yaml.load(plan_text, Loader=Strings) or {}
    except yaml.YAMLError as error:
        raise ValueError(f"the run file doesn't read as YAML: {error}") from None
    block = plan.get("join") if isinstance(plan, dict) else None
    return block if isinstance(block, dict) else {}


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
    if record.get("run") != (plan_name or run) or record.get("round") != int(round_number):
        return "the record's run or round doesn't match its path", None
    identity = record.get("identity")
    if kind == "claims":
        attempt = record.get("attempt")
        expected = f"{record.get('slot')}" + ("" if attempt == 1 else f".{attempt}")
    else:
        expected = identity if kind == "merges" else f"{record.get('unit')}-{identity}"
    if name != expected:
        return f"this {kind[:-1]} by {identity} is named {expected}.yaml", None
    key = keys.get(identity)
    if not key:
        return f"{identity!r} is not an identity in run {run}", None
    if not verify(identity, key, record_text, signature):
        return f"the signature doesn't verify against {identity}'s key", None
    return None, f"{run} round {int(round_number)}: {kind[:-1]} {name} by {identity}"


# A YAML double-quoted scalar with every character that isn't printable escaped, line separators included.
def quoted(text):
    escape = lambda char: {'"': '\\"', "\\": "\\\\"}.get(char) or (f"\\u{ord(char):04x}" if ord(char) < 0x10000 else f"\\U{ord(char):08x}")
    return '"' + "".join(char if char.isprintable() and char not in '"\\' else escape(char) for char in text) + '"'


def plain(value):
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:+-]*", value) and yaml.safe_load(value) == value else json.dumps(value)


# The run file's text with the join block's name and base replaced; the rest, comments included, as it was.
def renamed(text, name, base):
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if re.match(r"join:\s*(#.*)?$", line)), None)
    if start is None:
        raise ValueError("the run file has no join block")
    end = next((index for index in range(start + 1, len(lines)) if lines[index][:1] not in ("", " ", "#")), len(lines))
    indent = min(len(line) - len(line.lstrip()) for line in lines[start + 1:end] if line.strip() and not line.lstrip().startswith("#"))
    pad = " " * indent

    def field(key):
        first = next((index for index in range(start + 1, end) if re.match(rf"{pad}{key}:(\s|$)", lines[index])), None)
        past = first + 1 if first is not None else None
        while past is not None and past < end and lines[past].strip() and len(lines[past]) - len(lines[past].lstrip()) > indent:
            past += 1
        return first, past

    block = [f"{pad}base:"] + [f"{pad}  {key}: {plain(base[key])}" for key in ("model", "url", "model_sha256")]
    block += [f"{pad}  files:"] + [f"{pad}    {plain(file)}: {digest}" for file, digest in sorted(base["files"].items(), key=lambda item: item[0].lower())]
    named, after = field("name")
    if named is None:
        raise ValueError("the run file's join block has no name")
    lines[named:after] = [f"{pad}name: {plain(name)}"]
    first, past = field("base")
    if first is None:
        lines[named + 1:named + 1] = block
    else:
        lines[first:past] = block
    return "\n".join(lines) + "\n"


def sign_off(identity, signoffs):
    for line in signoffs if isinstance(signoffs, list) else []:
        match = isinstance(line, str) and SIGNOFF.fullmatch(line)
        if match and match.group(1) == identity:
            return line
    return None


class Directory:
    def __init__(self, root):
        self.root = root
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
    def __init__(self, clone, committer, database, interval=60, now=time.time, public="http://127.0.0.1:8787", packages=None, max_package=2 << 30):
        self.clone, self.committer, self.interval, self.now = clone, committer, interval, now
        self.public, self.packages, self.max_package = public.rstrip("/"), packages, max_package
        self.lock = threading.Lock()
        self.db = sqlite3.connect(database, check_same_thread=False, isolation_level=None)
        self.db.execute("CREATE TABLE IF NOT EXISTS queue (path TEXT PRIMARY KEY, record TEXT, signature TEXT, message TEXT, signoff TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS segments (series TEXT, number INTEGER, run TEXT, state TEXT, PRIMARY KEY (series, number))")
        self.committed, self.rush = 0.0, RUSH

    def segments(self, series):
        rows = self.db.execute("SELECT run, state FROM segments WHERE series = ? ORDER BY number", (series,)).fetchall()
        if not rows:
            return None, None
        index = next((index for index, (_, state) in enumerate(rows) if state != "finished"), len(rows) - 1)
        following = rows[index + 1] if index + 1 < len(rows) else None
        return dict(zip(("run", "state"), rows[index])), following and dict(zip(("run", "state"), following))

    def page(self, series):
        with self.lock:
            current, following = self.segments(series)
        if not current:
            return None
        repo = re.sub(r"://[^/@]*@", "://", self.clone.url.removesuffix(".git") if "://" in self.clone.url else self.clone.url)
        return {"series": series, "repo": repo, "relay": self.public, "packages": f"{self.public}/packages",
                "run": current["run"], "state": current["state"], "next": following}

    def announce(self, series, run):
        if not SERIES.fullmatch(series) or not RUN_DIR.fullmatch(run):
            raise ValueError("a series is a name like a run's, and a segment is a run directory, runs/<run>")
        with self.lock:
            self.clone.fetch()
            if self.clone.text(f"{run}/run.yaml") is None:
                raise ValueError(f"no {run}/run.yaml in the runs repo")
            if self.db.execute("SELECT 1 FROM segments WHERE series = ? AND run = ?", (series, run)).fetchone():
                raise ValueError(f"{run} is already in {series}")
            number = self.db.execute("SELECT count(*) FROM segments WHERE series = ?", (series,)).fetchone()[0]
            self.db.execute("INSERT INTO segments VALUES (?, ?, ?, 'open')", (series, number + 1, run))

    def finish(self, series):
        with self.lock:
            current, _ = self.segments(series)
            if not current or current["state"] == "finished":
                raise ValueError(f"{series} has no segment to finish")
            self.db.execute("UPDATE segments SET state = 'finished' WHERE series = ? AND number = "
                            "(SELECT min(number) FROM segments WHERE series = ? AND state != 'finished')", (series, series))

    # The segment after the series' last: its run file, renamed and based on the merge a round decided, and its sidecar.
    def following(self, series, merge_path, waldo, name=None):
        with self.lock:
            row = self.db.execute("SELECT run FROM segments WHERE series = ? ORDER BY number DESC LIMIT 1", (series,)).fetchone()
            segments = [run.removeprefix("runs/") for (run,) in self.db.execute("SELECT run FROM segments WHERE series = ?", (series,))]
            if not row:
                raise ValueError(f"no series {series}")
            self.clone.fetch()
        last = row[0]
        match = RECORD.fullmatch(merge_path)
        if not match or f"runs/{match[1]}" != last or match[3] != "merges":
            raise ValueError(f"--from names a merge record of {series}'s last segment, {last}/rounds/round-NNNN/merges/<identity>.yaml")
        record, signature = self.clone.text(merge_path), self.clone.text(merge_path + ".sig")
        refusal, _ = check(self.clone.text, merge_path, record or "", signature or "")
        if record is None or refusal:
            raise ValueError(f"{merge_path}: {refusal or 'not in the runs repo'}")
        merge, joiner = json.loads(record), waldo_join()
        plan_text = self.clone.text(f"{last}/run.yaml")
        plan = run_plan_block(plan_text)
        round_dir = os.path.dirname(os.path.dirname(merge_path))
        records = []
        for path in self.clone.git("ls-tree", "-r", "--name-only", f"origin/{self.clone.branch}", "--", round_dir + "/").split("\n"):
            text = self.clone.text(path) if path.endswith(".yaml") else None
            if text is not None and not check(self.clone.text, path, text, self.clone.text(path + ".sig") or "")[0]:
                records.append(json.loads(text))
        chosen, voted = joiner.decided(records, plan, int(match[2])), joiner.votes(records, plan, int(match[2]))[0]
        if not chosen or merge not in voted or joiner.decision(chosen) != joiner.decision(merge):
            raise ValueError(f"{merge_path} isn't the merge round {int(match[2])} decided: a quorum of its closers agreeing")
        base = {key: merge.get(key) for key in ("model", "url", "model_sha256", "files")}
        files = base["files"] if isinstance(base["files"], dict) else {}
        if not all(isinstance(base[key], str) for key in ("model", "url")) or not SHA256.fullmatch(str(base["model_sha256"])) or not files \
                or not all(FILE.fullmatch(str(file)) and SHA256.fullmatch(str(digest)) for file, digest in files.items()):
            raise ValueError(f"{merge_path} has no model, url, sha256 and files to pin")
        if name is None:
            number = re.fullmatch(r"(.*?)([0-9]+)", last.removeprefix("runs/"))
            name = f"{number[1]}{int(number[2]) + 1:0{len(number[2])}d}" if number else f"{last.removeprefix('runs/')}-2"
        if not SERIES.fullmatch(name):
            raise ValueError(f"{name} isn't a run name; give one with --name")
        try:
            original = yaml.load(plan_text, Loader=Unique)
            text = renamed(plan_text, name, base)
            written = yaml.load(text, Loader=Unique)
        except yaml.YAMLError as error:
            raise ValueError(f"the run file doesn't read as YAML: {error}") from None
        original["join"].update(name=name, base=base)
        if written != original:
            raise ValueError("the new run file doesn't read back as the last one renamed and rebased")
        try:
            old_text = self.clone.text(f"{last}/waldo-join.yaml") or "{}"
            old, was = yaml.load(old_text, Loader=Unique) or {}, joiner.sidecar(old_text)["waldo"]
            prompts = old.get("prompts") or []
        except (yaml.YAMLError, AttributeError, ValueError):
            raise ValueError(f"can't read {last}/waldo-join.yaml") from None
        if not isinstance(prompts, list) or not all(isinstance(prompt, str) for prompt in prompts):
            raise ValueError(f"{last}/waldo-join.yaml's prompts aren't a list of text")
        kept = {key: old[key] for key in ("mode", "provider") if isinstance(old.get(key), str)}
        sidecar = (f"# waldo-join's, beside run.yaml: everyone in {name} runs this waldo, and sees these prompts answered after each merge.\n"
                   f"waldo: {waldo}\n" + "".join(f"{key}: {quoted(value)}\n" for key, value in kept.items())
                   + "prompts:\n" + "".join(f"  - {quoted(prompt)}\n" for prompt in prompts))
        read = joiner.sidecar(sidecar)
        if read["waldo"] != waldo or read["prompts"] != [prompt for prompt in prompts if prompt] \
                or read["mode"] != kept.get("mode", "chat") or read["provider"] != kept.get("provider"):
            raise ValueError("waldo-join wouldn't read the new waldo-join.yaml as written")
        # Comments naming the series' segments described the old one; the read-back above holds the rest.
        text = f"# {name}: written by relay.py next from {merge_path}\n" + "".join(
            line for line in text.splitlines(keepends=True) if not (line.lstrip().startswith("#") and any(run in line for run in segments)))
        if yaml.load(text, Loader=Unique) != original:
            raise ValueError("the new run file doesn't read back as the last one renamed and rebased")
        return f"runs/{name}", text, sidecar, was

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
        with self.lock:
            self.clone.fetch()
            refusal, message = check(self.clone.text, path, record, signature)
            if refusal:
                return 422, {"error": refusal}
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
                self.db.execute("UPDATE segments SET state = 'running' WHERE run = ? AND state = 'open'", ("/".join(path.split("/")[:2]),))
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
        files, messages, signoffs = {}, [], []
        for path, record, signature, message, signoff in rows:
            landed = self.clone.text(path)
            if landed is None:
                files[path], files[path + ".sig"] = record, signature
                messages.append(message)
                signoffs += [] if signoff in signoffs else [signoff]
            elif landed != record:
                print(f"dropped {path}: the repo holds another record there", file=sys.stderr)
        made = None
        if files:
            trailers = "".join(f"Signed-off-by: {signoff}\n" for signoff in signoffs)
            checked = self.clone.git("rev-parse", "--short=12", f"origin/{self.clone.branch}")
            attest = f"Each record is signed by its identity; the relay checked the signatures against the run files at {checked}.\n"
            made = self.committer.commit(files, f"waldo-join: {len(messages)} record(s)\n\n" + "\n".join(messages) + "\n\n" + attest + "\n" + trailers)
            self.committed = self.now()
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


class Handler(BaseHTTPRequestHandler):
    relay = None
    timeout = 30

    def reply(self, status, body):
        data = json.dumps(body).encode() + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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
        if self.path != "/records":
            return self.reply(404, {"error": "POST /records or /packages/<sha256>"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.reply(400, {"error": "a Content-Length in bytes"})
        if not 0 < length <= MAX_BODY:
            return self.reply(413, {"error": f"a body of 1 to {MAX_BODY} bytes"})
        try:
            body = json.loads(self.rfile.read(length))
            path, record, signature, signoffs = body["path"], body["record"], body["signature"], body.get("signoffs")
            if not all(isinstance(field, str) for field in (path, record, signature)):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "send JSON with path, record, signature and signoffs"})
        try:
            self.reply(*self.relay.submit(path, record, signature, signoffs))
        except Exception as error:
            self.reply(503, {"error": f"try again later: {error}"})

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
            return self.reply(503, {"error": f"try again later: {error}"})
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


def write_next(args, organizer):
    head = subprocess.run(["git", "ls-remote", args.waldo_repo, "refs/heads/main"], capture_output=True, text=True).stdout.split()
    if not head:
        sys.exit(f"relay: can't read main's head from {args.waldo_repo}")
    try:
        merge = os.path.relpath(os.path.abspath(args.merge), os.path.abspath(args.to)) if os.path.exists(args.merge) else args.merge
        run, text, sidecar, was = organizer.following(args.series, merge, head[0], args.name)
    except ValueError as error:
        sys.exit(f"relay: {error}")
    directory = os.path.join(args.to, run)
    if os.path.exists(directory):
        sys.exit(f"relay: {directory} is already there")
    os.makedirs(directory)
    for name, content in (("run.yaml", text), ("waldo-join.yaml", sidecar)):
        with open(os.path.join(directory, name), "w") as file:
            file.write(content)
    moved = "as before" if was and head[0].startswith(was) else f"was {(was or 'none')[:7]}"
    print(f"wrote {directory}/run.yaml and waldo-join.yaml (waldo {head[0][:7]}, main's head; {moved}); "
          "review them, add the newcomers' keys, then:\n"
          f"  git add {run} && git commit -s -m '{run}' && git push\n  ./relay.py announce {args.series} {run}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-id", help="commit as this GitHub App; without it, commit by pushing to --url")
    parser.add_argument("--installation")
    parser.add_argument("--key", default=os.path.expanduser("~/.waldo/relay/spike.pem"))
    parser.add_argument("--repo", default="mdagosta/waldo-join-runs")
    parser.add_argument("--url", help="the runs repo to clone; https://github.com/<repo>.git by default")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--state", default=os.path.expanduser("~/.waldo/relay/state"), help="the relay's clone and queue")
    parser.add_argument("--interval", type=float, default=60, help="seconds between batch commits")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--public-url", help="where contributors reach this relay; http://127.0.0.1:<port> by default")
    parser.add_argument("--packages", help="the package directory; <state>/packages by default")
    parser.add_argument("--max-package", type=int, default=2 << 30, help="the largest package, in bytes")
    commands = parser.add_subparsers(dest="command", help="without one, serve")
    announcing = commands.add_parser("announce", help="add a segment to a series, creating it: a run directory in the runs repo")
    announcing.add_argument("series")
    announcing.add_argument("run", help="runs/<run>")
    commands.add_parser("finish", help="mark a series' current segment finished").add_argument("series")
    writing = commands.add_parser("next", help="write the segment after a series' last, based on one of its merges, for review")
    writing.add_argument("series")
    writing.add_argument("--from", dest="merge", required=True, help="the merge record: runs/<run>/rounds/round-NNNN/merges/<identity>.yaml")
    writing.add_argument("--name", help="the new segment's run name; the last one's, its number one up, by default")
    writing.add_argument("--to", default=".", help="the organizer's clone of the runs repo; the current directory by default")
    writing.add_argument("--waldo-repo", default=WALDO_REPO, help="stamp this repo's main head as the segment's waldo")
    args = parser.parse_args()
    os.makedirs(args.state, exist_ok=True)
    url = os.path.abspath(args.url) if args.url and os.path.exists(args.url) else args.url
    clone = Clone(url or f"https://github.com/{args.repo}.git", os.path.join(args.state, "clone"), args.branch)
    public = args.public_url or f"http://127.0.0.1:{args.port}"
    if args.command == "next":
        return write_next(args, Relay(clone, clone, os.path.join(args.state, "queue.sqlite")))
    if args.command:
        organizer = Relay(clone, clone, os.path.join(args.state, "queue.sqlite"), public=public)
        try:
            organizer.announce(args.series, args.run) if args.command == "announce" else organizer.finish(args.series)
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
