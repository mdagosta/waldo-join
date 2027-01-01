#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml==6.0.2"]
# ///
# Spike client. `send` signs a stand-in submission as an identity, the way join does, and posts it
# to the relay; `check` re-verifies every record in a clone of the runs repo, as every reader does.

import argparse
import datetime
import glob
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

import yaml

NAMESPACE = "waldo-join"


# Every plain scalar is a string, as join's Go decoder reads names.
class Strings(yaml.SafeLoader):
    yaml_implicit_resolvers = {}


def sign(text, key):
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "record.yaml")
        with open(path, "w") as file:
            file.write(text)
        subprocess.run(["ssh-keygen", "-Y", "sign", "-f", key, "-n", NAMESPACE, path], check=True, capture_output=True)
        with open(path + ".sig") as file:
            return file.read()


def send(args):
    record = {
        "kind": "waldo-join-submission", "schema": 1, "run": args.run, "round": args.round,
        "stage": "pre-training", "unit": args.unit, "identity": args.identity,
        "base": None, "base_sha256": None, "model": "relay-spike", "model_sha256": "0" * 64,
        "files": {}, "tokens": 0, "url": "", "plan_sha256": "",
        "created_at": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    text = json.dumps(record, indent=2) + "\n"  # the layout of join's json.MarshalIndent
    signature = sign(text, os.path.expanduser(args.key))
    if args.tamper:
        text = text.replace('"tokens": 0', '"tokens": 999999')
    path = f"runs/{args.run}/rounds/round-{args.round:04d}/submissions/{args.unit}-{args.identity}.yaml"
    signoffs = [f"{args.identity} <{args.identity}@waldo.invalid>"]  # join's default sign-off
    body = json.dumps({"path": path, "record": text, "signature": signature, "signoffs": signoffs}).encode()
    request = urllib.request.Request(args.relay.rstrip("/") + "/records", data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request) as response:
            print(response.status, response.read().decode().strip())
    except urllib.error.HTTPError as error:
        print(error.code, error.read().decode().strip())
        return 1
    return 0


def check(args):
    bad = 0
    for plan_path in sorted(glob.glob(os.path.join(args.clone, "runs", "*", "run.yaml"))):
        run_dir = os.path.dirname(plan_path)
        with open(plan_path) as file:
            plan = yaml.load(file, Loader=Strings) or {}
            identities = (plan.get("join") or plan).get("identities") or {}  # a run file's join block, or the spike's
        with tempfile.NamedTemporaryFile("w", suffix=".signers") as signers:
            for name, value in identities.items():
                key = value if isinstance(value, str) else (value or {}).get("key")
                signers.write(f'{name} namespaces="{NAMESPACE}" {key}\n')
            signers.flush()
            for path in sorted(glob.glob(os.path.join(run_dir, "rounds", "*", "*", "*.yaml"))):
                with open(path, "rb") as file:
                    data = file.read()
                identity = json.loads(data).get("identity", "")
                command = ["ssh-keygen", "-Y", "verify", "-f", signers.name, "-I", identity, "-n", NAMESPACE, "-s", path + ".sig"]
                ok = os.path.exists(path + ".sig") and subprocess.run(command, input=data, capture_output=True).returncode == 0
                bad += not ok
                print("✓" if ok else "✗", os.path.relpath(path, args.clone), identity)
    return 1 if bad else 0


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    sending = commands.add_parser("send", help="sign a stand-in submission and post it to the relay")
    sending.add_argument("--relay", default="http://127.0.0.1:8787")
    sending.add_argument("--run", default="relay-spike-v1")
    sending.add_argument("--round", type=int, default=1)
    sending.add_argument("--unit", default="u00")
    sending.add_argument("--identity", default="alice")
    sending.add_argument("--key", default="~/.config/waldo-join/relay/alice")
    sending.add_argument("--tamper", action="store_true", help="change the record after signing it")
    checking = commands.add_parser("check", help="verify every record in a clone of the runs repo")
    checking.add_argument("clone")
    args = parser.parse_args()
    sys.exit(send(args) if args.command == "send" else check(args))


if __name__ == "__main__":
    main()
