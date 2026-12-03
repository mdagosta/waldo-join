import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import unittest.mock

from test_relay import ROOT, RUN, World, git, setUpModule, sign  # noqa: F401 (setUpModule runs here too)

SEGMENT = "python-2"
loader = importlib.machinery.SourceFileLoader("waldo_join", os.path.join(ROOT, "waldo-join"))
waldo_join = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
loader.exec_module(waldo_join)


# Two machines, each with its own home and store, join a series through `waldo-join` and a fake waldo.
class WaldoJoinTest(World):
    def setUp(self):
        super().setUp()
        self.relay.now, self.relay.interval = time.time, 0.2
        stop = threading.Event()
        self.addCleanup(stop.set)
        threading.Thread(target=self.relay.run, args=(stop,), daemon=True).start()
        self.waldo = os.path.join(self.tmp, "waldo")
        with open(self.waldo, "w") as file:
            file.write(f'#!/bin/sh\nexec "{sys.executable}" "{os.path.join(ROOT, "tests", "fake_waldo.py")}" "$@"\n')
        os.chmod(self.waldo, 0o755)

    def machine(self, identity, provider=True):
        root = os.path.join(self.tmp, "machines", identity)
        os.makedirs(os.path.join(root, "home", ".config", "waldo"))
        if provider is not None:
            if provider:
                with open(os.path.join(root, "provider.json"), "w") as file:
                    file.write("{}\n")
            with open(os.path.join(root, "home", ".config", "waldo", "config.json"), "w") as file:
                json.dump({"disclosure.provider": os.path.join(root, "provider.json")}, file)
        env = dict(os.environ, HOME=os.path.join(root, "home"), FAKE_STORE=os.path.join(root, "store"), WALDO=self.waldo,
                   WALDO_JOIN_IDENTITY=identity, WALDO_GPU_THROTTLE="0.5")
        log = open(os.path.join(root, "output"), "w")
        self.addCleanup(log.close)
        command = [sys.executable, os.path.join(ROOT, "waldo-join"), f"{self.url}runs/python", "--store", env["FAKE_STORE"], "--wait", "0.3"]
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        return root, process

    def until(self, condition, what, seconds=60):
        deadline = time.monotonic() + seconds
        while not condition():
            outputs = "".join(f"\n--- {name}\n{self.output(os.path.join(self.tmp, 'machines', name))}" for name in os.listdir(os.path.join(self.tmp, "machines")))
            self.assertLess(time.monotonic(), deadline, f"waited {seconds}s for {what}{outputs}")
            time.sleep(0.2)

    def output(self, root):
        with open(os.path.join(root, "output")) as file:
            return file.read()

    def test_two_machines_enroll_get_ready_and_join_a_round(self):
        self.relay.announce("python", f"runs/{RUN}")
        machines = {identity: self.machine(identity) for identity in ("alice", "bob")}
        keys = {identity: os.path.join(root, "home", ".waldo", "join", identity, "signing-key") for identity, (root, _) in machines.items()}
        self.until(lambda: all("send the organizer" in self.output(root) for root, _ in machines.values()), "both to ask to enroll")
        for root, _ in machines.values():
            self.assertIn("    key: ssh-ed25519 ", self.output(root))
        self.add_run(SEGMENT, keys, "  store: file:///var/tmp/waldo-join\n  units:\n    u0: [TheAlgorithms/Python]\n  replicas: 2\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        self.until(lambda: all("record(s) verified" in self.output(root) for root, _ in machines.values()), "both to get ready")
        self.relay.finish("python")
        self.until(lambda: all(f"runs/{SEGMENT} is complete; waiting" in self.output(root) for root, _ in machines.values()),
                   "both to finish the round and wait for the next segment")
        self.relay.finish("python")
        for identity, (root, process) in machines.items():
            self.assertEqual(process.wait(timeout=120), 0, self.output(root))
            self.assertIn(f"runs/{SEGMENT} is finished, and the series has no segment after it; done", self.output(root))
            with open(os.path.join(root, "home", ".waldo", "join", identity, "waldo-config.json")) as file:
                settings = json.load(file)
            self.assertEqual(settings["gpu.throttle"], "0.2500", "the thermostat's start: half the throttle")
            self.assertEqual(settings["disclosure.provider"], os.path.join(root, "provider.json"), "join's exports need the user's provider")
            self.assertEqual(os.stat(file.name).st_mode & 0o777, 0o600, "it can hold an API key")
        rounds = f"main:runs/{SEGMENT}/rounds/round-0000"
        self.assertEqual(git(self.runs, "ls-tree", "--name-only", f"{rounds}/claims/").stdout.split()[::2],
                         ["close-1.yaml", "u0-1.yaml", "u0-2.yaml"])
        self.assertEqual(len(git(self.runs, "ls-tree", "--name-only", f"{rounds}/merges/").stdout.split()), 2)
        for identity, (root, _) in machines.items():  # each store holds the other's package, downloaded and checked
            other = "bob" if identity == "alice" else "alice"
            self.assertTrue(os.path.exists(os.path.join(root, "store", SEGMENT, other, f"waldo-{SEGMENT}-r0000-u0-{other}", "model.safetensors")))
        check = os.path.join(self.tmp, "check")
        git(self.tmp, "clone", "-q", self.runs, check)
        checked = subprocess.run([sys.executable, os.path.join(ROOT, "client.py"), "check", check], capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stdout)

    def test_a_machine_without_a_disclosure_provider_stops_before_joining(self):
        self.relay.announce("python", f"runs/{RUN}")
        for identity, provider, reason in (("carol", None, "none is set"), ("dave", False, "provider.json isn't a file")):
            root, process = self.machine(identity, provider)
            self.assertEqual(process.wait(timeout=60), 1, self.output(root))
            self.assertIn(reason, self.output(root))
            self.assertIn("waldo config set disclosure.provider", self.output(root))

    def joiner(self, identity, store):
        patch = unittest.mock.patch.dict(os.environ, HOME=os.path.join(self.tmp, "machines", identity, "home"))
        patch.start()
        self.addCleanup(patch.stop)
        args = argparse.Namespace(url=f"{self.url}runs/python", store=store, identity=identity, email=f"{identity}@waldo.invalid",
                                  throttle="0.5", waldo=None, wait=0)
        with unittest.mock.patch("builtins.print"):
            return waldo_join.Joiner(args)

    def test_records_and_the_base_write_only_in_a_package_directory(self):
        payload = b"echo pwned\n"
        digest = hashlib.sha256(payload).hexdigest()
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n"
                     f"  base: {{url: file:///var/tmp/waldo-join/.ssh, files: {{authorized_keys: {digest}}}}}\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        incoming = self.relay.packages.incoming()
        incoming.write(payload)
        incoming.close()
        self.relay.packages.put(digest, incoming.name)
        outside = os.path.join(self.tmp, "outside", "bashrc")
        attempts = {"u00": ("file:///var/tmp/waldo-join/python-2/alice/pkg", {outside: digest}),
                    "u01": ("file:///var/tmp/waldo-join/../../../escaped", {"bashrc": digest}),
                    "u02": ("file:///var/tmp/waldo-join/python-2/bob/pkg", {"model.safetensors": digest}),
                    "u03": (None, {"model.safetensors": digest}),
                    "u04": ("file:///var/tmp/waldo-join/python-2/alice/pkg", {"model.safetensors": digest})}
        for unit, (url, files) in attempts.items():
            record = {"kind": "waldo-join-submission", "schema": 1, "run": SEGMENT, "round": 0, "unit": unit, "identity": "alice",
                      "url": url, "files": files}
            text = json.dumps(record) + "\n"
            path = f"runs/{SEGMENT}/rounds/round-0000/submissions/{unit}-alice.yaml"
            self.assertEqual(self.relay.submit(path, text, sign(text, self.keys["alice"]), ["alice <a@b>"])[0], 201)
        with self.relay.lock:
            self.relay.flush()
        store = os.path.join(self.tmp, "bob-store")
        bob = self.joiner("bob", store)
        page = json.loads(waldo_join.get(f"{self.url}runs/python"))
        clone = bob.clone(page)
        bob.sync(page, clone, f"runs/{SEGMENT}", bob.plan(clone, f"runs/{SEGMENT}"), quiet=True)
        self.assertFalse(os.path.exists(outside))
        self.assertEqual([str(path.relative_to(store)) for path in sorted(waldo_join.Path(store).rglob("*")) if path.is_file()],
                         ["python-2/alice/pkg/model.safetensors"], "nothing outside python-2/alice/<dir>/, and no absolute file name")

    def test_sync_carries_on_when_the_package_host_is_out_of_reach(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        store = os.path.join(self.tmp, "alice-store")
        os.makedirs(os.path.join(store, SEGMENT, "alice", "pkg"))
        with open(os.path.join(store, SEGMENT, "alice", "pkg", "model.safetensors"), "wb") as file:
            file.write(b"weights")
        alice = self.joiner("alice", store)
        alice.key = self.keys["alice"]
        page = {"repo": self.runs, "packages": "http://127.0.0.1:9/packages"}
        clone = alice.clone(page)
        self.assertEqual(alice.sync(page, clone, f"runs/{SEGMENT}", alice.plan(clone, f"runs/{SEGMENT}"), quiet=True), 1)
        self.assertEqual(json.loads((alice.home / "uploaded.json").read_text()), [], "tried again after the next pass")

    def test_the_thermostat_writes_only_throttles_waldo_takes(self):
        alice = self.joiner("alice", None)
        alice.budget, alice.level, written = 0.3, 0.0, []
        alice.configure = lambda key, value: written.append(value)
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, True]))
        with unittest.mock.patch.object(waldo_join, "heat", return_value=(36.0, None)):
            alice.thermostat(stop)
        self.assertEqual(written, ["0.0100"], "from a pause, the least waldo takes, not 0.0075")

    def test_a_clone_made_while_the_runs_repo_was_empty_reads_it_later(self):
        empty = os.path.join(self.tmp, "empty", "runs.git")
        git(self.tmp, "init", "-q", "--bare", "-b", "main", empty)
        alice = self.joiner("alice", None)
        alice.clone({"repo": empty})
        git(self.runs, "push", "-q", empty, "main")
        clone = alice.clone({"repo": empty})
        self.assertEqual(alice.plan(clone, f"runs/{RUN}")["name"], RUN)

    def test_the_runs_repo_is_held_to_what_the_relay_first_named(self):
        alice = self.joiner("alice", os.path.join(self.tmp, "alice-store"))
        alice.clone({"repo": self.runs})
        self.assertEqual(json.loads(alice.answers.path.read_text())["repos"], {alice.args.url: self.runs})
        with self.assertRaises(SystemExit) as stopped:
            alice.clone({"repo": self.runs + "-elsewhere"})
        self.assertIn("now names", str(stopped.exception))

    def test_run_files_in_flow_style_and_keys_as_waldo_compares_them(self):
        block = waldo_join.join_block("join:\n  name: python-v1\n  units: {u0: [TheAlgorithms/Python], u1: [pallets/flask, httpie/cli]}\n"
                                      "  identities: {alice: {key: ssh-ed25519 AAAA}, bob: 'ssh-ed25519 BBBB waldo bob'}\n"
                                      "  store: file:///srv/waldo-join  # a comment\n")
        self.assertEqual(block["units"], {"u0": ["TheAlgorithms/Python"], "u1": ["pallets/flask", "httpie/cli"]})
        self.assertEqual(block["store"], "file:///srv/waldo-join")
        self.assertEqual(waldo_join.identity_keys(block), {"alice": "ssh-ed25519 AAAA", "bob": "ssh-ed25519 BBBB waldo bob"})
        with self.assertRaisesRegex(ValueError, "can't read units"):
            waldo_join.join_block("join:\n  units: {u0: [a}\n")
        block = waldo_join.join_block("join:\n  identities: {alice: 'ssh-ed25519 AAAA # laptop',  # the keys\n"
                                      "    bob: ssh-ed25519 BBBB}\n  name: python-v1\n")
        self.assertEqual(waldo_join.identity_keys(block), {"alice": "ssh-ed25519 AAAA # laptop", "bob": "ssh-ed25519 BBBB"})
        self.assertEqual(block["name"], "python-v1")
        with self.assertRaisesRegex(ValueError, "can't read units"):
            waldo_join.join_block("join:\n  units: " + "[" * 5000 + "]" * 5000 + "\n")

    def test_a_clone_of_another_repo_with_the_same_name_is_refused(self):
        other = os.path.join(self.tmp, "elsewhere", "runs.git")
        git(self.tmp, "clone", "-q", "--bare", self.runs, other)
        alice = self.joiner("alice", None)
        alice.args.url = "http://other-relay/runs/x"
        alice.clone({"repo": other})
        alice.args.url = f"{self.url}runs/python"
        with self.assertRaisesRegex(SystemExit, "move it aside"):
            alice.clone({"repo": self.runs})

    def test_a_failed_upload_is_retried_before_the_series_is_done(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        self.relay.finish("python")
        alice = self.joiner("alice", None)
        alice.completed = alice.unsent = f"runs/{SEGMENT}"
        pending = [1, 0]
        alice.sync = lambda page, clone, run, plan, quiet=False: pending.pop(0)
        self.assertFalse(alice.turn("ssh-ed25519 AAAA"), "an upload is still to go")
        self.assertTrue(alice.turn("ssh-ed25519 AAAA"))

    def test_a_clone_left_mid_rebase_still_reads(self):
        alice = self.joiner("alice", None)
        clone = alice.clone({"repo": self.runs})
        git(str(clone), "checkout", "-q", "--detach")  # what a stopped `pull --rebase` leaves
        self.assertEqual(alice.plan(clone, f"runs/{RUN}")["name"], RUN)

    def test_a_record_that_isnt_an_object_is_refused(self):
        seed = os.path.join(self.tmp, "seed")
        junk = os.path.join(seed, "runs", RUN, "rounds", "round-0000", "claims")
        os.makedirs(junk, exist_ok=True)
        for name, text in (("list.yaml", "[]\n"), ("number.yaml", '{"identity": 7}\n')):
            with open(os.path.join(junk, name), "w") as file:
                file.write(text)
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "junk")
        git(seed, "push", "-q", "origin", "main")
        bob = self.joiner("bob", None)
        clone = bob.clone({"repo": self.runs})
        self.assertEqual(bob.records(clone, f"runs/{RUN}", bob.plan(clone, f"runs/{RUN}"))[1],
                         [f"runs/{RUN}/rounds/round-0000/claims/list.yaml", f"runs/{RUN}/rounds/round-0000/claims/number.yaml"])

    def test_the_relay_route_joins_the_users_own_git_config(self):
        alice = self.joiner("alice", None)
        alice.budget = 0.5
        clone = alice.clone({"repo": self.runs})
        with unittest.mock.patch.dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="user.name", GIT_CONFIG_VALUE_0="Alice"):
            env = alice.environment({"relay": "http://relay"}, clone)
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_KEY_1"]),
                         ("2", "user.name", "url.relay::http://relay/.pushInsteadOf"))
