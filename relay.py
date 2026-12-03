#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyjwt[crypto]==2.10.1", "pyyaml==6.0.2"]
# ///
# Spike: takes one signed waldo join record over HTTP, checks it the way join's readers do,
# and commits it to a runs repo as a GitHub App. Batching, claims and the UI come later.

import argparse
import base64
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import yaml

API = "https://api.github.com"
NAMESPACE = "waldo-join"  # join's SigningNamespace
RECORD = re.compile(r"^runs/([a-z0-9][a-z0-9._-]{0,63})/rounds/round-(\d{4})/(claims|submissions|merges)/([A-Za-z0-9._-]+)\.yaml$")
KINDS = {"submissions": "waldo-join-submission", "merges": "waldo-join-merge"}
MAX_BODY = 1 << 20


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

    # A token for this one repository with contents:write only, renewed 5 minutes before it expires.
    def installation_token(self):
        if self.token and time.time() < self.expires - 300:
            return self.token
        now = int(time.time())
        app = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.app_id)}, self.key, algorithm="RS256")
        scope = {"repositories": [self.repo.split("/", 1)[1]], "permissions": {"contents": "write"}}
        status, body = self.call("POST", f"/app/installations/{self.installation}/access_tokens", scope, token=app)
        if status != 201:
            raise RuntimeError(f"installation token: HTTP {status}: {body}")
        self.token = body["token"]
        self.expires = datetime.datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00")).timestamp()
        return self.token

    def read(self, path):
        quoted = urllib.parse.quote(path)
        status, body = self.call("GET", f"/repos/{self.repo}/contents/{quoted}?ref={self.branch}")
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"read {path}: HTTP {status}: {body}")
        return body

    def text(self, path):
        body = self.read(path)
        if body is None:
            return None
        return base64.b64decode(body["content"]).decode()

    # One commit holding every file, made by the App: GitHub signs it and credits <app>[bot].
    def commit(self, files, message):
        for attempt in range(3):
            status, ref = self.call("GET", f"/repos/{self.repo}/git/ref/heads/{self.branch}")
            if status != 200:
                raise RuntimeError(f"ref: HTTP {status}: {ref}")
            parent = ref["object"]["sha"]
            status, head = self.call("GET", f"/repos/{self.repo}/git/commits/{parent}")
            entries = [{"path": path, "mode": "100644", "type": "blob", "content": text} for path, text in files.items()]
            status, tree = self.call("POST", f"/repos/{self.repo}/git/trees", {"base_tree": head["tree"]["sha"], "tree": entries})
            if status != 201:
                raise RuntimeError(f"tree: HTTP {status}: {tree}")
            status, made = self.call("POST", f"/repos/{self.repo}/git/commits", {"message": message, "tree": tree["sha"], "parents": [parent]})
            if status != 201:
                raise RuntimeError(f"commit: HTTP {status}: {made}")
            status, moved = self.call("PATCH", f"/repos/{self.repo}/git/refs/heads/{self.branch}", {"sha": made["sha"], "force": False})
            if status == 200:
                return made
            if status != 422:  # 422: the branch moved under us; build on the new tip
                raise RuntimeError(f"update ref: HTTP {status}: {moved}")
        raise RuntimeError("the branch kept moving; gave up after 3 tries")


def identity_keys(plan_text):
    plan = yaml.safe_load(plan_text) or {}
    keys = {}
    for name, value in (plan.get("identities") or {}).items():
        keys[str(name)] = value if isinstance(value, str) else (value or {}).get("key")
    return keys


def verify(identity, key, record, signature):
    with tempfile.TemporaryDirectory() as directory:
        signers = os.path.join(directory, "allowed_signers")
        with open(signers, "w") as file:
            file.write(f'{identity} namespaces="{NAMESPACE}" {key}\n')
        sig = os.path.join(directory, "record.sig")
        with open(sig, "w") as file:
            file.write(signature)
        command = ["ssh-keygen", "-Y", "verify", "-f", signers, "-I", identity, "-n", NAMESPACE, "-s", sig]
        return subprocess.run(command, input=record.encode(), capture_output=True).returncode == 0


# What the verifier Action was going to check; returns (refusal, None) or (None, commit message).
def check(read_text, path, record_text, signature):
    match = RECORD.match(path)
    if not match:
        return "not a record path: runs/<run>/rounds/round-NNNN/{submissions,merges}/<name>.yaml", None
    run, round_number, kind, name = match.groups()
    if kind == "claims":
        return "claims go to the relay's database, not the repo", None
    try:
        record = json.loads(record_text)
    except ValueError:
        return "the record is not JSON", None
    if not isinstance(record, dict) or record.get("kind") != KINDS[kind]:
        return f"a record under {kind}/ must be kind {KINDS[kind]}", None
    if record.get("run") != run or record.get("round") != int(round_number):
        return "the record's run or round doesn't match its path", None
    identity = record.get("identity")
    expected = identity if kind == "merges" else f"{record.get('unit')}-{identity}"
    if name != expected:
        return f"a {kind[:-1]} by {identity} is named {expected}.yaml", None
    plan = read_text(f"runs/{run}/run.yaml")
    if plan is None:
        return f"no run {run}", None
    key = identity_keys(plan).get(identity)
    if not key:
        return f"{identity!r} is not an identity in run {run}", None
    if not verify(identity, key, record_text, signature):
        return f"the signature doesn't verify against {identity}'s key", None
    if read_text(path) is not None:
        return "already recorded; records are written once", None
    return None, f"{run} round {int(round_number)}: {kind[:-1]} {name}"


class Relay(BaseHTTPRequestHandler):
    github = None

    def reply(self, status, body):
        data = json.dumps(body).encode() + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200, {"relay": "waldo-join spike", "repo": self.github.repo})

    def do_POST(self):
        if self.path != "/records":
            return self.reply(404, {"error": "POST /records"})
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self.reply(413, {"error": f"a body of 1 to {MAX_BODY} bytes"})
        try:
            body = json.loads(self.rfile.read(length))
            path, record, signature = body["path"], body["record"], body["signature"]
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "send JSON with path, record and signature"})
        refusal, message = check(self.github.text, path, record, signature)
        if refusal:
            return self.reply(422, {"error": refusal})
        made = self.github.commit({path: record, path + ".sig": signature}, message)
        self.reply(201, {"commit": made["sha"], "url": made["html_url"], "verified": made["verification"]["verified"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-id", required=True)
    parser.add_argument("--installation", required=True)
    parser.add_argument("--key", default=os.path.expanduser("~/.waldo/relay/spike.pem"))
    parser.add_argument("--repo", default="mdagosta/waldo-join-runs")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    Relay.github = GitHub(args.app_id, args.installation, args.key, args.repo, args.branch)
    Relay.github.installation_token()
    print(f"relay for {args.repo} on http://127.0.0.1:{args.port}", file=sys.stderr)
    HTTPServer(("127.0.0.1", args.port), Relay).serve_forever()


if __name__ == "__main__":
    main()
