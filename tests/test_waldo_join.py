import argparse
import hashlib
import shutil
import importlib.machinery
import importlib.util
import json
import os
import pwd
import re
import signal
import subprocess
import sys
import threading
import time
import unittest.mock
import urllib.error
import urllib.request

import yaml
from test_relay import ROOT, RUN, World, git, relay, setUpModule, sign  # noqa: F401 (setUpModule runs here too)
from test_series import public_key, signed_plan  # noqa: E402

SEGMENT = "python-2"
loader = importlib.machinery.SourceFileLoader("waldo_join", os.path.join(ROOT, "waldo-join"))
waldo_join = importlib.util.module_from_spec(importlib.util.spec_from_loader("waldo_join", loader))
loader.exec_module(waldo_join)


# What a test starts must be done before its files go: a relay commit or roll, a request the relay is answering, or a
# machine's waldo still running then writes into a tmp being removed (the Mac, 2026-12-31: "Directory not empty:
# .../relay/clone/.git", and the next test's "rolling failed").
class CleanupTest(unittest.TestCase):
    def case(self):
        """A WaldoJoinTest set up by hand, its cleanups run, as the runner would, when this test's are."""
        case = WaldoJoinTest("test_a_rolled_segment_cant_take_waldo_back")
        self.addCleanup(lambda: self.assertTrue(case.doCleanups(), "a cleanup of the test raised"))
        case.setUp()
        return case

    def test_a_tests_relay_loop_is_done_before_its_files_go(self):
        ticking, done = threading.Event(), threading.Event()

        def slow(relay_self):  # a commit to GitHub that takes its time
            ticking.set()
            time.sleep(1.5)
            done.set()
        with unittest.mock.patch.object(relay.Relay, "tick", slow):
            case = self.case()
            self.assertTrue(ticking.wait(10), "the loop never ticked")
            self.assertTrue(case.doCleanups(), "a cleanup of the test raised")
        self.assertTrue(done.is_set(), "the test's files went while its relay was still committing")

    def test_a_stuck_relay_loop_fails_the_test_rather_than_hanging_it(self):
        ticking, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def stuck(relay_self):
            ticking.set()
            release.wait(30)
        with unittest.mock.patch.object(relay.Relay, "tick", stuck), unittest.mock.patch.object(relay.Relay, "rolls", lambda relay_self: None), \
                unittest.mock.patch.object(WaldoJoinTest, "loop_seconds", 0.5):
            case = WaldoJoinTest("test_a_rolled_segment_cant_take_waldo_back")
            case.setUp()
            self.assertTrue(ticking.wait(10), "the loop never ticked")
            began = time.monotonic()
            self.assertFalse(case.doCleanups(), "the stuck loop said")
            self.assertLess(time.monotonic() - began, 10)
            release.set()
            case.loop.join(10)

    def test_a_request_the_relay_is_answering_is_done_before_the_tests_files_go(self):
        started, done = threading.Event(), threading.Event()

        def slow(relay_self, series, record, signature):  # a signature check that takes its time
            started.set()
            time.sleep(1.5)
            done.set()
            return 201, {}
        with unittest.mock.patch.object(relay.Relay, "request", slow):
            case = self.case()
            body = json.dumps({"series": "python", "record": "x", "signature": "y"}).encode()
            post = urllib.request.Request(f"{case.url}requests", body, {"Content-Type": "application/json"})
            threading.Thread(target=lambda: urllib.request.urlopen(post, timeout=10).read(), daemon=True).start()
            self.assertTrue(started.wait(10), "the request never reached the relay")
            self.assertTrue(case.doCleanups(), "a cleanup of the test raised")
        self.assertTrue(done.is_set(), "the test's files went while its relay was still answering")

    # macOS's killpg on a group of zombies gives EPERM, not ESRCH: a machine that exited early, unwaited, is still waited for.
    def test_a_machine_that_already_exited_is_stopped_without_an_error(self):
        process = subprocess.Popen([sys.executable, "-c", ""], start_new_session=True)
        time.sleep(0.5)
        with unittest.mock.patch.object(os, "killpg", side_effect=PermissionError(1, "Operation not permitted")):
            WaldoJoinTest("test_a_rolled_segment_cant_take_waldo_back").stop(process)
        self.assertEqual(process.returncode, 0)

    def test_a_machines_waldo_is_gone_with_the_test(self):
        case = self.case()
        slow = os.path.join(case.tmp, "slow-waldo")  # a waldo step that takes its time, then writes to the store
        with open(slow, "w") as file:
            file.write(f'#!/bin/sh\ntouch "{case.tmp}/waldo-started"\nsleep 1\nmkdir -p "$FAKE_STORE" && touch "$FAKE_STORE/late"\n'
                       f'exec "{case.waldo}" "$@"\n')
        os.chmod(slow, 0o755)
        case.waldo = slow
        case.relay.announce("python", f"runs/{RUN}")
        case.machine("carol")
        case.until(lambda: os.path.exists(os.path.join(case.tmp, "waldo-started")), "waldo-join to start waldo", seconds=30)
        self.assertTrue(case.doCleanups(), "a cleanup of the test raised")
        time.sleep(1.5)
        self.assertFalse(os.path.exists(case.tmp), "the machine's waldo wrote into the test's files after they went")


# Two machines, each with its own home and store, join a series through `waldo-join` and a fake waldo.
class WaldoJoinTest(World):
    loop_seconds = 60  # the relay loop's pass, at the longest, before a test fails for it rather than hanging the suite

    def setUp(self):
        super().setUp()
        environment = unittest.mock.patch.dict(os.environ)  # each machine's home is its HOME's, not the user's WALDO_JOIN_HOME
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("WALDO_JOIN_HOME", None)
        self.relay.now, self.relay.interval = time.time, 0.2
        stop = threading.Event()
        self.loop = threading.Thread(target=self.relay.run, args=(stop,), daemon=True)
        # Cleanups run last first: stopped, then done, then World's removal of tmp.
        self.addCleanup(lambda: self.loop.join(self.loop_seconds) or self.assertFalse(self.loop.is_alive(), "the relay loop is stuck"))
        self.addCleanup(stop.set)
        self.loop.start()
        self.waldo = os.path.join(self.tmp, "waldo")
        with open(self.waldo, "w") as file:
            file.write(f'#!/bin/sh\nexec "{sys.executable}" "{os.path.join(ROOT, "tests", "fake_waldo.py")}" "$@"\n')
        os.chmod(self.waldo, 0o755)

    def add_file(self, path, text):
        seed = os.path.join(self.tmp, "seed")
        with open(os.path.join(seed, path), "w") as file:
            file.write(text)
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", f"add {path}")
        git(seed, "pull", "-q", "--rebase", "origin", "main")
        git(seed, "push", "-q", "origin", "main")

    def machine(self, identity, provider=True, update=None):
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
        if update:
            env.update(WALDO_JOIN_UPDATE_REPO=update[1], WALDO_JOIN_UPDATE_EVERY="0", WALDO_JOIN_LEVEL="0.3")
        script = os.path.join(update[0] if update else ROOT, "waldo-join")
        command = [sys.executable, script, f"{self.url}runs/python", "--store", env["FAKE_STORE"], "--wait", "0.3"]
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.addCleanup(self.stop, process)
        return root, process

    def stop(self, process):
        """Kills a machine's waldo-join with what it started (waldo, git), and waits for it."""
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:  # macOS, for a group of zombies: the machine has exited, and what it started with it
            if process.poll() is None:
                raise
        process.wait()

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
        keys = {identity: os.path.join(root, "home", ".waldo-join", identity, "signing-key") for identity, (root, _) in machines.items()}
        self.until(lambda: all("send the organizer" in self.output(root) for root, _ in machines.values()), "both to ask to enroll")
        for root, _ in machines.values():
            self.assertIn("    key: ssh-ed25519 ", self.output(root))
        self.add_run(SEGMENT, keys, "  store: file:///var/tmp/waldo-join\n  units:\n    u0: [TheAlgorithms/Python]\n  replicas: 2\n  closers: 1\n")
        self.add_file(f"runs/{SEGMENT}/waldo-join.yaml", 'prompts:\n  - "say hi"  # the first\n')
        self.relay.announce("python", f"runs/{SEGMENT}")
        self.until(lambda: all("record(s) verified" in self.output(root) for root, _ in machines.values()), "both to get ready")
        self.relay.finish("python")
        self.until(lambda: all(f"waiting for the organizer to announce the segment after runs/{SEGMENT}" in self.output(root) for root, _ in machines.values()),
                   "both to finish the round and wait for the next segment")
        self.relay.finish("python")
        finished = f"runs/{SEGMENT} is finished; waiting for the organizer to announce the segment after it"
        self.until(lambda: all(finished in self.output(root) for root, _ in machines.values()), "both to wait past the finished segment")
        for identity, (root, process) in machines.items():
            self.assertIsNone(process.poll(), "waiting for the next, not exited")
            with open(os.path.join(root, "home", ".waldo-join", identity, "waldo-config.json")) as file:
                settings = json.load(file)
            self.assertEqual(settings["gpu.throttle"], "0.2500", "the thermostat's start: half the throttle")
            self.assertEqual(settings["training.checkpoint-minutes"], "15", "a save every 15 minutes, however slow the steps")
            self.assertEqual(settings["lookaside.cache.retain-completed"], "true", "a unit's shards stay for its next pass")
            self.assertEqual(settings["lookaside.cache"], os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".waldo", "lookaside"),
                             "one cache for the account's identities, whatever HOME each runs with, where macOS doesn't clear it")
            self.assertEqual(settings["disclosure.provider"], os.path.join(root, "provider.json"), "join's exports need the user's provider")
            self.assertEqual(os.stat(file.name).st_mode & 0o777, 0o600, "it can hold an API key")
            output = self.output(root)
            self.assertIn(f"{SEGMENT} round 1/1 merged: 1 unit(s), 0 dropped; loss 2 -> 1.5 (-25.0%); yours u0 1.500", output)
            self.assertNotIn("\x1b", output)
            with open(os.path.join(root, "home", ".waldo-join", "logs", f"{identity}.log")) as file:
                log = file.read()
            self.assertFalse(os.path.exists(os.path.join(root, "home", ".waldo")), "nothing of waldo-join's in waldo's home")
            if "> say hi\n" in output:  # the closer holds the merged model; the other waits to fetch it
                self.assertIn("> say hi\n" + " " * 19 + "waldo-python-2-r0000-merge-", output)
                self.assertIn("answers\\x1b[2J", output, "a model's escape sequences are shown, not run")
            else:
                self.assertIn("isn't on this machine yet; answering them once a pass fetches it", log)
            for line in (" waldo-join: for the organizer", " join: == Round 0", " relay: 201 runs/python-2/rounds/round-0000/"):
                self.assertIn(line, log, "one log: waldo-join's lines, join's, and the relay's answers")
        rounds = f"main:runs/{SEGMENT}/rounds/round-0000"
        self.assertEqual(git(self.runs, "ls-tree", "--name-only", f"{rounds}/claims/").stdout.split()[::2],
                         ["close-1.yaml", "u0-1.yaml", "u0-2.yaml"])
        self.assertEqual(len(git(self.runs, "ls-tree", "--name-only", f"{rounds}/merges/").stdout.split()), 2)
        self.assertEqual(sum("  > say hi\n" in self.output(root) for root, _ in machines.values()), 1)
        for identity, (root, _) in machines.items():  # each store holds the other's package, downloaded and checked
            other = "bob" if identity == "alice" else "alice"
            self.assertTrue(os.path.exists(os.path.join(root, "store", SEGMENT, other, f"waldo-{SEGMENT}-r0000-u0-{other}", "model.safetensors")))
        check = os.path.join(self.tmp, "check")
        git(self.tmp, "clone", "-q", self.runs, check)
        checked = subprocess.run([sys.executable, os.path.join(ROOT, "client.py"), "check", check], capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stdout)

    def test_a_newcomer_asks_and_trains_in_the_segment_the_relay_rolls(self):
        organizer = os.path.join(self.tmp, "organizer.key")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", organizer], check=True)
        for path, text in signed_plan(organizer, "python").items():
            os.makedirs(os.path.join(self.tmp, "seed", "series"), exist_ok=True)
            self.add_file(path, text)
        keys = {}
        for identity in ("alice", "bob"):
            keys[identity] = os.path.join(self.tmp, "machines", identity, "home", ".waldo-join", identity, "signing-key")
            os.makedirs(os.path.dirname(keys[identity]))
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", keys[identity]], check=True)
        self.add_run(SEGMENT, keys, "  store: file:///var/tmp/waldo-join\n  units:\n    u0: [TheAlgorithms/Python]\n  replicas: 2\n  closers: 1\n")
        with open(os.path.join(self.tmp, "seed", "runs", SEGMENT, "run.yaml")) as file:  # the first segment is the organizer's, signed
            self.add_file(f"runs/{SEGMENT}/run.yaml.sig", sign(file.read(), organizer, waldo_join.SERIES_NAMESPACE))
        self.relay.announce("python", f"runs/{SEGMENT}")
        machines = {identity: self.machine(identity) for identity in ("alice", "bob", "carol")}
        following = waldo_join.next_name(SEGMENT)
        self.until(lambda: "signed up for python; its next segment lists carol" in self.output(machines["carol"][0]), "carol to sign up")
        self.until(lambda: all(f"{following} round 1 merged" in self.output(root) for root, _ in machines.values()), "the rolled segment's round, of no total: its run file names no rounds")
        listed = waldo_join.identity_keys(waldo_join.join_block(self.relay.clone.git("show", f"origin/main:runs/{following}/run.yaml")))
        self.assertEqual(list(listed), ["alice", "bob", "carol"])
        self.assertIn("python's plan is signed by", self.output(machines["alice"][0]), "a reader re-derived it")
        for identity, line in (("alice", f"carol joined {following}"), ("bob", f"carol joined {following}"), ("carol", f"you joined {following}")):
            self.assertIn(line, self.output(machines[identity][0]))
        self.relay.finish("python")
        self.until(lambda: all(f"{following} is finished; waiting for the organizer" in self.output(root) for root, _ in machines.values()),
                   "the three to wait past the finished segment")
        self.until(lambda: subprocess.run(["git", "-C", self.runs, "cat-file", "-e", f"main:runs/{following}/{waldo_join.ENDED}"]).returncode == 0,
                   "the relay's ended.yaml, pushed before the seed's push below, not during it")
        dave = self.joiner("dave", None)
        clone = dave.clone(self.relay.page("python"))
        self.assertIsNone(dave.rederive({"series": "python"}, clone, f"runs/{following}"))
        dave.answers.saved["rederived"].clear()
        git(os.path.join(self.tmp, "seed"), "pull", "-q", "origin", "main")
        self.add_file(f"runs/{following}/run.yaml", self.relay.clone.text(f"runs/{following}/run.yaml").replace("    bob:\n", "    mallory:\n"))
        subprocess.run(["git", "-C", str(clone), "fetch", "-q"], check=True)
        self.assertRegex(dave.rederive({"series": "python"}, clone, f"runs/{following}") or "", "doesn't re-derive", "an identity no request signed")

    def test_a_segment_marked_to_end_early_starts_nothing_past_its_round_and_newer_rules_mean_update_first(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n  rounds: {pretrain: 2}\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice = self.joiner("alice", None)
        public = public_key(self.keys["alice"])
        alice.run_pass = lambda *args: self.fail("no step in a segment that ended")
        self.signed(f"runs/{SEGMENT}/rounds/round-0000/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": SEGMENT,
                                                                             "round": 0, "slot": "close-1", "attempt": 1, "identity": "alice"}, "alice")
        self.signed(f"runs/{SEGMENT}/rounds/round-0000/merges/alice.yaml", {"kind": "waldo-join-merge", "schema": 1, "run": SEGMENT,
                                                                           "round": 0, "identity": "alice", "model_sha256": "a" * 64}, "alice")
        os.makedirs(os.path.join(self.tmp, "seed", "series", "python", "requests"))
        self.add_file("series/python/requests/carol.yaml", "{}\n")
        with self.relay.lock:
            self.relay.db.execute("UPDATE segments SET ends_after = 0")
        with unittest.mock.patch("builtins.print"):
            self.assertFalse(alice.turn(public))
            self.assertIn("ends after round 1/3, for carol", alice.noted)
            updates = []
            alice.update = lambda: updates.append(1)
            with unittest.mock.patch.object(waldo_join, "PROTOCOL", 0):
                alice.turn(public)
                alice.turn(public)
        self.assertEqual(updates, [1], "an update at once, then every 5 minutes")
        self.assertIn("follows rules newer than this waldo-join's", alice.noted)

    # A newcomer waiting as the segment's last round is decided doesn't end it early: it ended there anyway (live-31).
    def test_a_segment_marked_to_end_after_its_last_round_is_shown_as_ended(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice = self.joiner("alice", None)
        alice.run_pass = lambda *args: self.fail("no step in a segment that ended")
        self.signed(f"runs/{SEGMENT}/rounds/round-0000/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": SEGMENT,
                                                                             "round": 0, "slot": "close-1", "attempt": 1, "identity": "alice"}, "alice")
        self.signed(f"runs/{SEGMENT}/rounds/round-0000/merges/alice.yaml", {"kind": "waldo-join-merge", "schema": 1, "run": SEGMENT,
                                                                           "round": 0, "identity": "alice", "model_sha256": "a" * 64}, "alice")
        os.makedirs(os.path.join(self.tmp, "seed", "series", "python", "requests"))
        self.add_file("series/python/requests/dave.yaml", "{}\n")
        with self.relay.lock:
            self.relay.db.execute("UPDATE segments SET ends_after = 0")
        with unittest.mock.patch("builtins.print"):
            self.assertFalse(alice.turn(public_key(self.keys["alice"])))
        self.assertIn(f"{SEGMENT} ended after round 1/1; waiting for the segment after it", alice.noted)
        self.assertNotIn("for dave", alice.noted)

    # join would take an edited run file as a new run from round 0, and the relay takes none of its records: no pass starts.
    def test_a_segment_edited_after_its_rounds_began_starts_nothing(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice = self.joiner("alice", None)
        public = public_key(self.keys["alice"])
        alice.run_pass = lambda *args: self.fail("no step in an edited segment")
        self.signed(f"runs/{SEGMENT}/rounds/round-0000/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": SEGMENT,
                                                                             "round": 0, "slot": "close-1", "attempt": 1, "identity": "alice"}, "alice")
        git(os.path.join(self.tmp, "seed"), "pull", "-q", "origin", "main")
        self.add_file(f"runs/{SEGMENT}/run.yaml", self.relay.clone.text(f"runs/{SEGMENT}/run.yaml").replace("  closers: 1\n", "  closers: 2\n"))
        with unittest.mock.patch("builtins.print"):
            self.assertFalse(alice.turn(public))
        self.assertIn(f"runs/{SEGMENT}/run.yaml or a file beside it changed after its rounds began", alice.noted)

    def planned_series(self, **fields):
        organizer = os.path.join(self.tmp, "organizer.key")
        if not os.path.exists(organizer):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", organizer], check=True)
        os.makedirs(os.path.join(self.tmp, "seed", "series"), exist_ok=True)
        for path, text in signed_plan(organizer, "python", **fields).items():
            self.add_file(path, text)
        return organizer

    def test_in_a_planned_series_a_segment_the_relay_didnt_roll_needs_the_organizers_signature(self):
        organizer = self.planned_series()
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        dave = self.joiner("dave", None)
        clone = dave.clone(self.relay.page("python"))
        with unittest.mock.patch("builtins.print"):
            self.assertRegex(dave.rederive({"series": "python"}, clone, f"runs/{SEGMENT}") or "", "organizer didn't sign it")
            with open(os.path.join(self.tmp, "seed", "runs", SEGMENT, "run.yaml")) as file:
                self.add_file(f"runs/{SEGMENT}/run.yaml.sig", sign(file.read(), organizer, waldo_join.SERIES_NAMESPACE))
            subprocess.run(["git", "-C", str(clone), "fetch", "-q"], check=True)
            self.assertIsNone(dave.rederive({"series": "python"}, clone, f"runs/{SEGMENT}"))

    def test_an_older_plan_put_back_is_refused(self):
        self.planned_series(version=2)
        self.planned_series(version=1)
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        dave = self.joiner("dave", None)
        clone = dave.clone(self.relay.page("python"))
        self.assertEqual(dave.planned(clone, "python", "origin/HEAD"), (None, "it's version 1, put back after version 2"))

    def test_a_refused_newcomer_sees_the_key_line_once_and_asks_again_only_after_10_minutes(self):
        self.planned_series(admit=[public_key(self.keys["alice"])])
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        carol = self.joiner("carol", None)
        carol.update = lambda: None
        urlopen = waldo_join.urllib.request.urlopen
        with unittest.mock.patch("builtins.print") as printed, unittest.mock.patch.object(waldo_join.urllib.request, "urlopen", wraps=urlopen) as opened:
            public = carol.enroll()
            for _ in range(3):
                self.assertFalse(carol.turn(public))
        self.assertEqual(sum(f"key: {public}" in str(call) for call in printed.call_args_list), 1, "the key line, once")
        self.assertEqual(sum(getattr(call.args[0], "method", None) == "POST" for call in opened.call_args_list), 1, "one request")
        self.assertRegex(carol.refused[1], "python refused the request")

    # 409: the name or key is someone else's in the series, so no key line to send, only the relay's error; 422: the
    # request itself won't do, and the key line shows with why. Either way it asks again only after 10 minutes.
    def test_a_join_request_the_relay_answers_409_or_422_waits_or_shows_why(self):
        self.planned_series()
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice, carol = self.joiner("alice", None), self.joiner("carol", None)
        carol.email = "carol"
        with unittest.mock.patch("builtins.print") as printed:
            replies = [(joiner, joiner.ask_to_join(joiner.page(), joiner.enroll())) for joiner in (alice, carol)]
            self.assertEqual([joiner.ask_to_join(joiner.page(), "") for joiner, _ in replies], [reply for _, reply in replies], "not asked again")
        self.assertIsNone(replies[0][1], "alice, with a key the segment doesn't list for her: waits")
        self.assertIn("alice is taken in python, with another key", str(printed.call_args_list))
        self.assertEqual(replies[1][1], "python refused the request: it needs an identity, an ssh key, an email and a time")

    def test_a_rolled_segment_cant_take_waldo_back(self):
        self.planned_series()
        self.add_run(SEGMENT, self.keys, f"  closers: 1\n  rounds: {{pretrain: 1}}\n  base: {{model: old, url: 'file:///s/old', model_sha256: {'e' * 64}, "
                                         f"files: {{model.safetensors: {'e' * 64}}}}}\n")
        self.add_file(f"runs/{SEGMENT}/waldo-join.yaml", f"waldo: {'b' * 40}\nprompts:\n")
        # Announced before its records: announced after, the relay loop may roll past them first, nothing to roll yet, and
        # count the tip as seen, so the rolls() below rolls nothing either.
        self.relay.announce("python", f"runs/{SEGMENT}")
        rounds = f"runs/{SEGMENT}/rounds/round-0000"
        self.signed(f"{rounds}/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": SEGMENT, "round": 0, "slot": "close-1",
                                                      "attempt": 1, "identity": "alice"}, "alice")
        self.signed(f"{rounds}/merges/alice.yaml", {"kind": "waldo-join-merge", "schema": 1, "run": SEGMENT, "round": 0, "identity": "alice",
                                                    "model": "m0", "url": "file:///s/m0", "base_sha256": "e" * 64, "model_sha256": "a" * 64,
                                                    "files": {"model.safetensors": "a" * 64}}, "alice")
        following = f"runs/{waldo_join.next_name(SEGMENT)}"
        with unittest.mock.patch("builtins.print"):
            self.relay.rolls()
        self.assertEqual(self.relay.page("python")["run"], following)
        dave = self.joiner("dave", None)
        clone = dave.clone(self.relay.page("python"))
        dave.builds.descends = lambda old, new: False
        with unittest.mock.patch("builtins.print"):
            self.assertRegex(dave.rederive({"series": "python"}, clone, following) or "", "takes waldo back from bbbbbbb to aaaaaaa")
            dave.builds.descends = lambda old, new: (old, new) == ("b" * 40, "a" * 40)
            self.assertIsNone(dave.rederive({"series": "python"}, clone, following))

    # A two-rung ladder for the python series, its first segment written by relay.py start and signed by the organizer.
    def laddered(self, sign_files=True):
        template = ("kind: waldo-model-compose\njoin:\n  closers: 1\n  rounds: {pretrain: 1}\n"
                    "  gates:\n    - {after: pretrain, heldout_loss_at_most: {u0: 1.5}, extra_rounds: 0}\n")
        ladder = []
        for rung in ("r0", "r1"):
            os.makedirs(os.path.join(self.tmp, "seed", "series", "python", rung), exist_ok=True)
            self.add_file(f"series/python/{rung}/run.yaml", template)
            self.add_file(f"series/python/{rung}/tokenizer.json", f'{{"rung": "{rung}"}}\n')
            ladder.append({"rung": rung, "template": {"path": f"series/python/{rung}/run.yaml", "sha256": hashlib.sha256(template.encode()).hexdigest()},
                           "files": {"tokenizer.json": hashlib.sha256(f'{{"rung": "{rung}"}}\n'.encode()).hexdigest()}, "rounds": 10})
        organizer = self.planned_series(ladder=ladder)
        with self.relay.lock:
            self.relay.clone.fetch()
        run, text, sidecar, files = self.relay.start("python", SEGMENT, {name: public_key(key) for name, key in self.keys.items()}, "a" * 40)
        os.makedirs(os.path.join(self.tmp, "seed", run), exist_ok=True)
        for path, content in {f"{run}/run.yaml": text, f"{run}/waldo-join.yaml": sidecar, **files}.items():
            if sign_files or not path.endswith(".json"):
                with open(os.path.join(self.tmp, "seed", path + ".sig"), "w") as file:
                    file.write(sign(content, organizer, waldo_join.SERIES_NAMESPACE))
            self.add_file(path, content)
        self.relay.announce("python", run)
        return run

    def test_a_laddered_roll_re_derives_with_its_rungs_files_and_nothing_else(self):
        run = self.laddered()
        rounds = f"{run}/rounds/round-000"
        with open(os.path.join(self.tmp, "seed", run, "run.yaml")) as file:
            start = waldo_join.join_block(file.read()).get("base")
        for number, gate in ((0, None), (1, {"after": "pretrain", "passed": True})):
            self.signed(f"{rounds}{number}/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": SEGMENT, "round": number,
                                                                  "slot": "close-1", "attempt": 1, "identity": "alice"}, "alice")
            self.signed(f"{rounds}{number}/merges/alice.yaml", {"kind": "waldo-join-merge", "schema": 1, "run": SEGMENT, "round": number,
                                                                "identity": "alice", "model": f"m{number}", "url": f"file:///s/m{number}",
                                                                "model_sha256": f"{number}" * 64, "files": {"model.safetensors": f"{number}" * 64},
                                                                "base_sha256": "0" * 64 if number else start.get("model_sha256") if isinstance(start, dict) else None,
                                                                **({"gate": gate} if gate else {})}, "alice")
        with unittest.mock.patch("builtins.print"):
            self.relay.rolls()
        following = f"runs/{waldo_join.next_name(SEGMENT)}"
        self.assertEqual((self.relay.page("python")["run"], self.relay.page("python")["rung"]), (following, "r1"))
        dave = self.joiner("dave", None)
        clone = dave.clone(self.relay.page("python"))
        dave.builds.descends = lambda old, new: True  # the same fake commit each segment
        with unittest.mock.patch("builtins.print"):
            self.assertIsNone(dave.rederive({"series": "python"}, clone, run), "the organizer signed the first segment and its files")
            self.assertIsNone(dave.rederive({"series": "python"}, clone, following))
            # The relay marks both ended once the series finishes: its ended.yaml is the relay's, not the segment's.
            self.relay.finish("python")
            self.relay.rolls()
            subprocess.run(["git", "-C", str(clone), "fetch", "-q"], check=True)
            self.assertIsNotNone(dave.show(clone, f"{following}/{waldo_join.ENDED}"))
            dave.answers.saved["rederived"].clear()
            self.assertIsNone(dave.rederive({"series": "python"}, clone, run), "the first segment, ended")
            self.assertIsNone(dave.rederive({"series": "python"}, clone, following), "the rolled one, ended")
            git(os.path.join(self.tmp, "seed"), "pull", "-q", "origin", "main")
            for path, text in ((f"{following}/tokenizer.json", "{}\n"), (f"{following}/evaluate.py", "import os\n")):
                self.add_file(path, text)
                subprocess.run(["git", "-C", str(clone), "fetch", "-q"], check=True)
                self.assertRegex(dave.rederive({"series": "python"}, clone, following) or "", "doesn't re-derive", path)
                git(os.path.join(self.tmp, "seed"), "rm", "-q", path)
                git(os.path.join(self.tmp, "seed"), "commit", "-q", "-m", "put back")
                git(os.path.join(self.tmp, "seed"), "push", "-q", "origin", "main")

    def test_the_organizers_first_segment_needs_its_files_signed_too(self):
        run = self.laddered(sign_files=False)
        dave = self.joiner("dave", None)
        clone = dave.clone(self.relay.page("python"))
        with unittest.mock.patch("builtins.print"):
            self.assertRegex(dave.rederive({"series": "python"}, clone, run) or "", "organizer didn't sign it")

    def test_a_machine_without_a_disclosure_provider_stops_before_joining(self):
        self.relay.announce("python", f"runs/{RUN}")
        for identity, provider in (("carol", None), ("dave", False)):
            root, process = self.machine(identity, provider)
            self.assertEqual(process.wait(timeout=60), 1, self.output(root))
            self.assertIn("give --provider or WALDO_JOIN_PROVIDER", self.output(root))
        example = os.path.join(self.tmp, "machines", "erin", "home", ".waldo-join", "waldo", "src", "docs", "examples")
        os.makedirs(example)
        with open(os.path.join(example, "eu-gpai-provider.json"), "w") as file:
            file.write("{}\n")
        root, _ = self.machine("erin", False)
        self.until(lambda: "provider details for model exports: waldo's example" in self.output(root), "waldo's example, not a question")

    def test_a_machine_without_a_provider_isnt_asked_when_the_segment_names_one(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        os.makedirs(os.path.join(self.tmp, "seed", "providers"))
        self.add_file("providers/org.json", '{"kind": "waldo-disclosure-provider"}\n')
        self.add_file(f"runs/{SEGMENT}/waldo-join.yaml", "provider: providers/org.json\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        root, process = self.machine("carol", None)
        self.until(lambda: "send the organizer" in self.output(root) or process.poll() is not None, "carol to start")
        self.assertIsNone(process.poll(), self.output(root))
        self.assertNotIn("provider details", self.output(root), "the segment's provider is joined with, so nothing to ask")

    def test_a_segment_names_the_organizers_provider_details(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        os.makedirs(os.path.join(self.tmp, "seed", "providers"))
        self.add_file("providers/org.json", '{"kind": "waldo-disclosure-provider"}\n')
        self.add_file(f"runs/{SEGMENT}/waldo-join.yaml", "provider: providers/org.json\n")
        alice = self.joiner("alice", None)
        alice.waldo = [self.waldo]
        clone = alice.clone({"repo": self.runs})
        with unittest.mock.patch("builtins.print") as printed:
            alice.provide(clone, f"runs/{SEGMENT}")
            alice.provide(clone, f"runs/{SEGMENT}")
        self.assertEqual(printed.call_count, 1, "said once")
        with open(alice.config) as file:
            self.assertEqual(json.load(file)["disclosure.provider"], str(alice.home / "provider.json"))
        self.assertEqual((alice.home / "provider.json").read_text(), '{"kind": "waldo-disclosure-provider"}\n')

    def test_a_submission_the_relay_queued_is_no_failure(self):
        alice = self.joiner("alice", None)
        clone = alice.clone({"repo": self.runs})
        alice.waldo = [sys.executable, "-c", "print('Error: round 0 unit u0: the runs repo did not accept this submission'); raise SystemExit(1)"]
        with unittest.mock.patch("builtins.print") as printed:
            self.assertEqual(alice.run_pass({"repo": self.runs, "relay": "http://127.0.0.1:1"}, clone, f"runs/{RUN}"), "round 1's u0 submission")
        self.assertEqual(printed.call_count, 0, "no error on screen")

    def test_a_network_outage_is_one_line_then_back_online(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice = self.joiner("alice", None)
        alice.sync = lambda page, clone, run, plan, quiet=False: 0
        down = ("print(\"Error: git pull -q --rebase: exit status 1: fatal: unable to access 'https://github.com/x/runs/': "
                "Could not resolve host: github.com\"); raise SystemExit(1)")
        printed = []
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))), \
                unittest.mock.patch.object(waldo_join.time, "sleep"):
            public = public_key(self.keys["alice"])
            alice.waldo = [sys.executable, "-c", down]
            for _ in range(8):
                self.assertFalse(alice.turn(public))
            alice.waldo = [sys.executable, "-c", "print('round 0: nothing for alice until others finish')"]
            alice.turn(public)
            page, alice.page = alice.page, unittest.mock.Mock(side_effect=urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")))
            alice.turn(public)
            alice.turn(public)
            alice.page = page
            alice.turn(public)
        said = [line for line in printed if "status" not in line and "lost" in line or "online" in line or "Error" in line or "failed" in line]
        self.assertEqual(len(said), 4, printed)
        self.assertIn("lost the network to GitHub or the relay; trying again in 0s", said[0])
        self.assertRegex(said[1], r"back online after \d+s$")
        self.assertRegex(said[2] + said[3], r"lost the network to GitHub or the relay.*back online after", "the relay down: the same two")
        log = waldo_join.screen.log.path.read_text()
        self.assertEqual(log.count("Could not resolve host"), 8, "join's line, once a pass")

    def test_a_sleep_is_noticed(self):
        alice = self.joiner("alice", None)
        printed, wall, clock = [], [1_000_000.0], [50.0]
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))), \
                unittest.mock.patch.object(waldo_join.time, "time", lambda: wall[0]), \
                unittest.mock.patch.object(waldo_join.time, "monotonic", lambda: clock[0]):
            alice.awake()
            wall[0], clock[0] = wall[0] + 60, clock[0] + 60
            alice.awake()
            self.assertEqual(printed, [], "a minute awake")
            wall[0], clock[0] = wall[0] + 3 * 3600 + 40 * 60 + 30, clock[0] + 30
            alice.awake()
            alice.awake()
        self.assertEqual(len(printed), 1, printed)
        start, end = (time.strftime("%H:%M", time.localtime(stamp)) for stamp in (1_000_060.0 + 30, 1_000_060.0 + 3 * 3600 + 40 * 60 + 30))
        self.assertIn(f"slept {start}-{end} (3h40m); carrying on", printed[0])

    # On battery nothing builds a model: training holds at throttle 0 and no pass starts, to claim or to close; on AC it carries on.
    def test_on_battery_power_model_building_pauses_and_on_ac_carries_on(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice = self.joiner("alice", None)
        alice.waldo, alice.level = [self.waldo], 0.3
        alice.sync = lambda page, clone, run, plan, quiet=False: 0
        alice.run_pass = unittest.mock.Mock(return_value="idle")
        run, source, printed, shown = subprocess.run, [""], [], []
        pmset = lambda command, **options: (subprocess.CompletedProcess(command, 0, source[0], "") if command[0] == "pmset"
                                            else run(command, **options))
        throttle = lambda: json.loads(alice.config.read_text())["gpu.throttle"]
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))), \
                unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                unittest.mock.patch.object(waldo_join.subprocess, "run", pmset), \
                unittest.mock.patch.object(waldo_join.time, "sleep"), \
                unittest.mock.patch.object(waldo_join.screen, "status", lambda symbol, action, fields, logged: shown.append(fields)):
            public = public_key(self.keys["alice"])
            source[0] = "Now drawing from 'Battery Power'\n"
            alice.power()
            alice.power()
            self.assertEqual(throttle(), "0.0000", "training holds")
            alice.training.set()
            self.assertIsNone(alice.step((30.0, None)), "the thermostat doesn't step while paused")
            alice.training.clear()
            alice.turn(public)
            alice.run_pass.assert_not_called()
            alice.reported = None
            alice.display("training u0")
            self.assertIn((2, "on battery", waldo_join.YELLOW), shown[-1], "in place of the ETA")
            source[0] = "Now drawing from 'AC Power'\n"
            alice.turn(public)
            alice.run_pass.assert_called_once()
            self.assertEqual(throttle(), "0.3000", "the level it had")
        said = [line for line in printed if " power: " in line]
        self.assertEqual(len(said), 2, printed)
        self.assertTrue(said[0].endswith("on battery power: training paused"), said[0])
        self.assertTrue(said[1].endswith("on AC power: training resumed"), said[1])

    # pmset's answer, from a list one call at a time, and everything else run as it is.
    def power_source(self, *sources):
        run, sources = subprocess.run, list(sources)
        return unittest.mock.patch.object(waldo_join.subprocess, "run", lambda command, **options: subprocess.CompletedProcess(
            command, 0, f"Now drawing from '{sources.pop(0)} Power'\n", "") if command[0] == "pmset" else run(command, **options))

    def test_a_throttle_write_that_fails_is_tried_again_next_minute(self):
        alice = self.joiner("alice", None)
        alice.level, written, answers = 0.5, [], [None, "waldo: config locked", None]
        alice.configure = lambda key, value: written.append(value) or answers.pop(0)
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                self.power_source("Battery", "AC", "AC", "AC"):
            for _ in range(4):
                alice.power()
        self.assertEqual(written, ["0.0000", "0.5000", "0.5000"], "held at 0 until a write takes, then left alone")

    # With no heat reading the thermostat doesn't step, but each minute still reads the power, so a pass running pauses.
    def test_without_a_heat_reading_a_pass_still_pauses_on_battery(self):
        alice = self.joiner("alice", None)
        alice.level, written = 0.5, []
        alice.configure = lambda key, value: written.append(value)
        alice.training.set()
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, True]))
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                self.power_source("Battery"), unittest.mock.patch.object(waldo_join, "heat", return_value=None) as heat:
            alice.thermostat(stop, steps=False)
        self.assertEqual((written, heat.called), (["0.0000"], False))

    # Paused, waldo runs at 0, so the status line and the thermostat's log say 0: a minute logged at the old level would
    # read as calibration data for a throttle that made no heat (ADR 0005). On AC, the level it had.
    def test_while_paused_the_throttle_shown_and_logged_is_0(self):
        alice = self.joiner("alice", None)
        alice.level, alice.doing, alice.configure, shown, noted = 0.3, "training u0", lambda key, value: None, [], []
        alice.training.set()
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, False, True]))
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                self.power_source("Battery", "AC"), unittest.mock.patch.object(waldo_join, "heat", return_value=(10.0, None)), \
                unittest.mock.patch.object(waldo_join, "REPORT", 0), \
                unittest.mock.patch.object(waldo_join.screen, "note", lambda text, *rest: noted.append(text)), \
                unittest.mock.patch.object(waldo_join.screen, "status", lambda symbol, action, fields, logged: shown.append(fields)):
            alice.thermostat(stop)
        throttles = [field[1] for fields in shown for field in fields if field[0] == 5]
        self.assertEqual((throttles[0], throttles[-1]), ("throttle 0.00", "throttle 0.30"), throttles)
        logged = [text for text in noted if text.startswith("thermostat: ")]
        self.assertEqual(len(logged), 2, noted)
        self.assertTrue(logged[0].endswith("throttle 0.00") and logged[1].endswith("throttle 0.30"), logged)

    # pmset hung, gone or failing: the last state it read holds, said once till it answers again, and on AC a pass still
    # starts. A failing pmset prints nothing, which isn't AC.
    def test_a_pmset_that_hangs_is_missing_or_fails_keeps_the_last_state(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        alice = self.joiner("alice", None)
        alice.waldo, alice.configure = [self.waldo], lambda key, value: None
        alice.sync = lambda page, clone, run, plan, quiet=False: 0
        alice.run_pass = unittest.mock.Mock(return_value="idle")
        run, answers, printed = subprocess.run, ["Battery", "hang", "missing", "fails", "AC"], []

        def pmset(command, **options):
            if command[0] != "pmset":
                return run(command, **options)
            answer = answers.pop(0) if answers else "hang"
            if answer == "hang":
                self.assertIn("timeout", options, "with no timeout, a hung pmset hangs the joiner")
                raise subprocess.TimeoutExpired(command, options["timeout"])
            if answer == "missing":
                raise FileNotFoundError(2, "No such file or directory", "pmset")
            if answer == "fails":
                return run(["sh", "-c", "exit 1"], **options)
            return subprocess.CompletedProcess(command, 0, f"Now drawing from '{answer} Power'\n", "")
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))), \
                unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                unittest.mock.patch.object(waldo_join.subprocess, "run", pmset), \
                unittest.mock.patch.object(waldo_join.time, "sleep"):
            self.assertEqual([alice.power() for _ in range(5)], [True, True, True, True, False], "the last state, till it answers")
            alice.turn(public_key(self.keys["alice"]))
            alice.run_pass.assert_called_once()
        said = [line for line in printed if "pmset" in line]
        self.assertEqual(len(said), 2, printed)

    # A terminal that can't be written to: the throttle is written before the change is said, and the thermostat goes on.
    def test_a_broken_terminal_on_a_power_change_still_pauses_and_the_thermostat_goes_on(self):
        alice = self.joiner("alice", None)
        alice.level, written, noted = 0.5, [], []
        alice.configure = lambda key, value: written.append(value)
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, False, True]))
        with unittest.mock.patch("builtins.print", side_effect=OSError(5, "Input/output error")), \
                unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), self.power_source("Battery", "AC"), \
                unittest.mock.patch.object(waldo_join.screen, "note", lambda text, *rest: noted.append(text)):
            alice.thermostat(stop, steps=False)
        self.assertEqual(written, ["0.0000", "0.5000"], "both minutes ran, each writing its throttle at once")
        self.assertTrue(any("Input/output error" in text for text in noted), noted)

    # A write that raises (waldo gone mid-rebuild) is tried again the next minute, the thermostat still running.
    def test_a_throttle_write_that_raises_is_tried_again_next_minute(self):
        alice = self.joiner("alice", None)
        alice.level, tried = 0.5, []

        def configure(key, value):
            tried.append(value)
            if len(tried) == 1:
                raise FileNotFoundError(2, "No such file or directory", "waldo")
        alice.configure = configure
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, False, True]))
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                self.power_source("Battery", "Battery"), unittest.mock.patch.object(waldo_join.screen, "note"):
            alice.thermostat(stop, steps=False)
        self.assertEqual(tried, ["0.0000", "0.0000"])

    def test_the_eta_after_a_pause_counts_only_the_steps_since(self):
        alice = self.joiner("alice", None)
        alice.configure, alice.doing, clock = lambda key, value: None, "training u0", [0.0]
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                unittest.mock.patch.object(waldo_join.time, "monotonic", lambda: clock[0]), self.power_source("Battery", "AC"):
            for at, step in ((0.0, 10), (600.0, 40)):
                clock[0] = at
                alice.milestone(f"training/u0 running step {step}/100")
            alice.power()
            clock[0] = 4200.0
            alice.power()
            for at, step in ((4220.0, 41), (4240.0, 42)):
                clock[0] = at
                alice.milestone(f"training/u0 running step {step}/100")
        self.assertEqual(alice.along, "42% ETA 19m 20s", "58 steps at 20s, not an hour on battery as training time")

    # A merge's prompts run waldo too: on battery they wait for AC, as they wait for a merge not fetched yet.
    def test_prompts_wait_for_ac_power(self):
        alice = self.joiner("alice", None)
        merge, prompts = {"model": "waldo-x-r0000-merge", "model_sha256": "a" * 64}, [{"prompt": "def add("}]
        (alice.home / "models" / merge["model"]).mkdir(parents=True)
        alice.run_waldo = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        alice.power = lambda: True
        alice.chat(merge, prompts)
        self.assertEqual((alice.run_waldo.called, alice.unanswered), (False, [(merge, prompts, "chat")]))
        alice.power = lambda: False
        alice.answer()
        alice.run_waldo.assert_called_once()

    # Prompts waiting for a merge no pass will fetch, as after a finished segment: noted once, not at every turn's answer().
    def test_prompts_waiting_are_noted_once_not_every_turn(self):
        alice = self.joiner("alice", None)
        merge, prompts = {"model": "waldo-x-r0000-merge", "model_sha256": "a" * 64}, [{"prompt": "def add("}]
        alice.power = lambda: False
        with unittest.mock.patch.object(waldo_join.screen, "note") as noted:
            alice.chat(merge, prompts)
            for _ in range(3):
                alice.answer()
            self.assertEqual(noted.call_count, 1)
            (alice.home / "models" / merge["model"]).mkdir(parents=True)
            alice.power = lambda: True
            alice.answer()
        self.assertEqual([call.args[0] for call in noted.call_args_list],
                         [f"prompts: {merge['model']} isn't on this machine yet; answering them once a pass fetches it",
                          f"prompts: {merge['model']} waits for AC power"], "a new reason is noted")

    # The series' last merge, seen on battery: its prompts are answered back on AC, before waldo-join is done.
    def test_prompts_queued_on_battery_are_answered_on_ac_without_a_pass(self):
        alice = self.joiner("alice", None)
        merge, prompts = {"model": "waldo-x-r0000-merge", "model_sha256": "a" * 64}, [{"prompt": "def add("}]
        (alice.home / "models" / merge["model"]).mkdir(parents=True)
        page = {"run": "runs/x", "state": "finished", "series": "python"}
        alice.page, alice.clone, alice.segment = lambda: page, lambda page: None, lambda page, clone, public: None
        alice.listed, alice.rederive = lambda clone, run, public: True, lambda page, clone, run: None
        alice.plan, alice.records = lambda clone, run: {}, lambda clone, run, plan, at="origin/HEAD": ([], [])
        alice.merges = lambda clone, run, plan, records: None
        alice.run_waldo = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        power = [True]
        alice.power = lambda: power[0]
        alice.chat(merge, prompts)
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.time, "sleep"), \
                unittest.mock.patch.object(alice, "display", wraps=alice.display) as shown:
            alice.turn(None)
            self.assertFalse(alice.run_waldo.called, "the prompts wait for AC")
            shown.assert_called_with("waiting for AC power to answer the last prompts", "→")
            power[0] = False
            alice.turn(None)
        alice.run_waldo.assert_called_once()

    # Unplugged while the prompts run, waldo waits at throttle 0 till the timeout: they wait for AC again, not skipped.
    def test_prompts_cut_off_by_battery_wait_for_ac_again(self):
        alice = self.joiner("alice", None)
        merge, prompts = {"model": "waldo-x-r0000-merge", "model_sha256": "a" * 64}, [{"prompt": "def add("}]
        (alice.home / "models" / merge["model"]).mkdir(parents=True)
        alice.run_waldo = unittest.mock.Mock(side_effect=subprocess.TimeoutExpired("waldo", 1800))
        powers = iter([False, True])
        alice.power = lambda: next(powers)
        with unittest.mock.patch("builtins.print") as printed:
            alice.chat(merge, prompts)
        self.assertEqual((alice.unanswered, printed.called), ([(merge, prompts, "chat")], False))

    def test_the_next_segments_forecast_waits_for_ac_power(self):
        alice = self.joiner("alice", None)
        alice.show = lambda clone, path, at="origin/HEAD": "join:\n  name: x\n" if path == "runs/x/run.yaml" else None
        alice.pinned, alice.sidecar = "waldo", lambda clone, run: None
        alice.records = lambda clone, run, plan, at="origin/HEAD": ([], [])
        alice.run_waldo = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        page = {"run": "runs/w", "next": {"run": "runs/x"}}
        with unittest.mock.patch("builtins.print"):
            alice.power = lambda: True
            alice.prepare(page, None)
            self.assertEqual((alice.run_waldo.called, alice.prepared), (False, None), "tried again next turn")
            alice.power = lambda: False
            alice.prepare(page, None)
        self.assertEqual((alice.run_waldo.call_count, alice.prepared), (1, "runs/x"))

    def test_a_mac_stays_awake_on_ac_for_as_long_as_waldo_join_runs(self):
        alice, started = self.joiner("alice", None), []
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("WALDO_JOIN_AWAKE", None)
            for system in ("Darwin", "Darwin", "Linux"):  # the second as after a self-update, the same process
                with unittest.mock.patch.object(waldo_join.platform, "system", lambda: system), \
                        unittest.mock.patch.object(waldo_join.subprocess, "Popen", lambda command, **options: started.append(command)):
                    alice.stay_awake()
        self.assertEqual(started, [["caffeinate", "-s", "-w", str(os.getpid())]], "one caffeinate for the process")

    def test_waiting_for_others_names_the_oldest_unit_still_out(self):
        claim = lambda slot, identity, at, attempt=1: {"kind": "waldo-join-claim", "round": 1, "slot": slot, "attempt": attempt,
                                                       "identity": identity, "created_at": f"2026-12-06T{at}:00+00:00"}
        now = time.mktime(time.strptime("2026-12-06T12:53", "%Y-%m-%dT%H:%M")) - time.timezone
        records = [claim("py-a-1", "carol", "09:00"), {"kind": "waldo-join-submission", "round": 1, "unit": "py-a", "identity": "carol"},
                   claim("py-b-1", "bob", "09:05"), claim("py-b-1", "alice", "09:12", attempt=2), claim("py-c-1", "dave", "12:40"),
                   claim("py-a-1", "alice", "08:00") | {"round": 0}, claim("py-c-2", "erin", "08:30")]
        self.assertEqual(waldo_join.waiting_on(records, 1, "erin", now), "waiting for alice's py-b, claimed 3h41m ago")
        self.assertIsNone(waldo_join.waiting_on(records[:2], 1, "erin", now))

    # A round closed by its deadline (round_minutes): the published membership, claim slot members-1, is no work owed, and
    # a unit it leaves out trains afresh next round, so neither is waited for.
    def test_waiting_for_others_leaves_out_the_membership_and_the_units_it_drops(self):
        claim = lambda slot, identity, at, **fields: {"kind": "waldo-join-claim", "round": 1, "slot": slot, "attempt": 1,
                                                      "identity": identity, "created_at": f"2026-12-06T{at}:00+00:00", **fields}
        now = time.mktime(time.strptime("2026-12-06T12:53", "%Y-%m-%dT%H:%M")) - time.timezone
        records = [claim("py-c-1", "dave", "08:00"), claim("members-1", "alice", "09:00", units=["py-a", "py-b"]),
                   claim("py-b-1", "bob", "09:05"), claim("py-a-1", "carol", "09:10"),
                   {"kind": "waldo-join-submission", "round": 1, "unit": "py-a", "identity": "carol"}]
        self.assertEqual(waldo_join.waiting_on(records, 1, "erin", now), "waiting for bob's py-b, claimed 3h48m ago")
        self.assertEqual(waldo_join.waiting_on(records[:2], 1, "erin", now), None, "dave's py-c is out of the round")

    def test_a_line_colors_its_action_and_grays_the_rest_but_a_warning_or_error_is_colored_whole(self):
        screen, printed = waldo_join.Screen(), []
        screen.tty = screen.color = True
        paint = lambda text, rgb: f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{text}\033[0m"
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))):
            screen.say("round 0: claimed py-b", "round")
            screen.say("lost the network to GitHub or the relay", "warning")
            screen.say("join: boom", "error")
            screen.status("▶", "training", [(1, "py-b 4%"), (0, "live-28 round 0"), (4, "throttle 0.11")])
        self.assertTrue(printed[0].endswith(paint("round   ", waldo_join.BLUE) + " " + paint("round 0: claimed py-b", waldo_join.GRAY)), printed[0])
        self.assertTrue(printed[1].endswith(paint("warning ", waldo_join.YELLOW) + " " + paint("lost the network to GitHub or the relay", waldo_join.YELLOW)))
        self.assertTrue(printed[2].endswith(paint("join: boom", waldo_join.RED)))
        self.assertTrue(printed[3].endswith(paint("training", waldo_join.LAVENDER) + " " + paint("py-b 4%  live-28 round 0  throttle 0.11", waldo_join.GRAY)),
                        printed[3])

    def joiner(self, identity, store):
        patch = unittest.mock.patch.dict(os.environ, HOME=os.path.join(self.tmp, "machines", identity, "home"))
        patch.start()
        self.addCleanup(patch.stop)
        args = argparse.Namespace(url=f"{self.url}runs/python", store=store, identity=identity, email=f"{identity}@waldo.invalid",
                                  throttle="0.5", waldo=None, wait=0)
        with unittest.mock.patch("builtins.print"):
            return waldo_join.Joiner(args)

    def test_waldo_join_keeps_its_files_in_a_home_of_its_own(self):
        for named in (False, True):  # $HOME/.waldo-join, or WALDO_JOIN_HOME
            with self.subTest(named=named):
                home, elsewhere = os.path.join(self.tmp, f"home-{named}"), os.path.join(self.tmp, f"elsewhere-{named}")
                os.makedirs(home)
                environment = {"HOME": home, **({"WALDO_JOIN_HOME": elsewhere} if named else {})}
                with unittest.mock.patch.dict(os.environ, environment), unittest.mock.patch("builtins.print"):
                    args = argparse.Namespace(url=f"{self.url}runs/python", store=None, identity="erin", email="erin@waldo.invalid",
                                              throttle="0.5", waldo=None, wait=0)
                    erin = waldo_join.Joiner(args)
                    waldo_join.screen.log.write("waldo-join", "a line")
                where = elsewhere if named else os.path.join(home, ".waldo-join")
                self.assertEqual((str(erin.home), str(erin.answers.path)), (os.path.join(where, "erin"), os.path.join(where, "waldo-join.json")))
                self.assertTrue(os.path.exists(os.path.join(where, "logs", "erin.log")))
                self.assertEqual(os.listdir(home), [] if named else [".waldo-join"], "nothing else in HOME, waldo's home included")

    # A launch file or launchd passes WALDO_JOIN_HOME as written: ~ unexpanded, or relative, where git -C would misread it.
    def test_the_home_is_absolute_however_its_named(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        for value, where in (("~/wj", os.path.join(self.tmp, "h", "wj")), ("rel", os.path.join(os.path.realpath(self.tmp), "rel"))):
            with self.subTest(value=value), unittest.mock.patch.dict(os.environ, HOME=os.path.join(self.tmp, "h"), WALDO_JOIN_HOME=value):
                self.assertEqual(str(waldo_join.home()), where)
        with unittest.mock.patch.dict(os.environ, HOME=""):
            self.assertTrue(waldo_join.home().is_absolute(), "not . for an empty HOME")
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("HOME")
            self.assertEqual(str(waldo_join.home()), os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".waldo-join"), "the account's, with HOME unset")

    # The home holds the baseline's runs, the relay's state and the other identities' homes beside each identity's own.
    def test_an_identity_cant_be_named_for_the_homes_other_folders(self):
        for name in ("baseline", "relay", "homes"):
            args = argparse.Namespace(identity=name, email=None, throttle="0.5")
            with self.subTest(name=name), unittest.mock.patch.object(sys.stdin, "isatty", return_value=False), \
                    unittest.mock.patch("builtins.print"), unittest.mock.patch.dict(os.environ, HOME=os.path.join(self.tmp, "h")), \
                    self.assertRaises(SystemExit):
                waldo_join.Answers(args).ask()

    # A waldo-join that updated itself into this version before its folders moved: not a new identity, with a new key the
    # relay refuses, but a stop that says what to move.
    # The relay's state or a baseline's runs may have made the new home first.
    def test_it_stops_while_its_old_home_is_still_there(self):
        args = argparse.Namespace(url=f"{self.url}runs/python", store=None, identity="erin", email="erin@waldo.invalid",
                                  throttle="0.5", waldo=None, wait=0)
        for first in (None, "relay/state", "baseline/finetune"):
            with self.subTest(first=first):
                home = os.path.join(self.tmp, f"h-{first}".replace("/", "-"))
                os.makedirs(os.path.join(home, ".waldo", "join"))
                with open(os.path.join(home, ".waldo", "join", "waldo-join.json"), "w") as file:
                    file.write('{"identity": "erin"}\n')
                if first:
                    os.makedirs(os.path.join(home, ".waldo-join", first))
                with unittest.mock.patch.dict(os.environ, HOME=home), unittest.mock.patch("builtins.print"), self.assertRaises(SystemExit) as stopped:
                    waldo_join.Joiner(args)
                self.assertIn(f"move {home}/.waldo/join to {home}/.waldo-join", str(stopped.exception))
                self.assertFalse(os.path.exists(os.path.join(home, ".waldo-join", "waldo-join.json")), "no new identity")
                self.assertFalse(os.path.exists(os.path.join(home, ".waldo-join", "erin")), "no new key")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        with unittest.mock.patch.dict(os.environ, HOME=home, WALDO_JOIN_HOME=elsewhere), unittest.mock.patch("builtins.print"):
            waldo_join.Joiner(args)  # a home named on purpose starts

    # waldo reads the tokenizer file a run file names beside it, so the forecast's copy of the run has it too.
    def test_the_preflight_forecast_has_the_files_beside_the_run_file(self):
        alice = self.joiner("alice", None)
        texts = {"runs/x/run.yaml": "architecture:\n  tokenizer: {artifact_path: tokenizer.json}\njoin:\n  name: x\n",
                 "runs/x/tokenizer.json": '{"vocabulary": 1}\n'}
        alice.show = lambda clone, path, at="origin/HEAD": texts.get(path)
        alice.pinned, alice.sidecar = "waldo", lambda clone, run: None
        alice.records = lambda clone, run, plan, at="origin/HEAD": ([], [])
        seen = {}
        alice.run_waldo = lambda *args, **options: seen.update(tokenizer=open(os.path.join(os.path.dirname(args[2]), "tokenizer.json")).read()) \
            or subprocess.CompletedProcess([], 0, "", "")
        with unittest.mock.patch("builtins.print"):
            alice.prepare({"run": "runs/w", "next": {"run": "runs/x"}}, None)
        self.assertEqual(seen, {"tokenizer": '{"vocabulary": 1}\n'})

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

    # Join prunes what rounds before the last decided one left, so a pass fetches only what's still read: that
    # round's packages and later ones'. Fetching the rest would put back what join pruned. Join reads rounds in order, so
    # round 5's merge, ahead of rounds 2 to 4, moves nothing on.
    def test_sync_fetches_nothing_from_before_the_last_decided_round(self):
        self.add_run(SEGMENT, self.keys, "  closers: 1\n  store: file:///var/tmp/waldo-join\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        records, chain = [], None
        for round_number, kind, name in ((0, "submission", "u0-r0"), (0, "merge", "m0"), (1, "merge", "m1"), (2, "submission", "u0-r2"),
                                         (5, "merge", "m5")):
            payload = name.encode()
            digest = hashlib.sha256(payload).hexdigest()
            incoming = self.relay.packages.incoming()
            incoming.write(payload)
            incoming.close()
            self.relay.packages.put(digest, incoming.name)
            rounds = f"runs/{SEGMENT}/rounds/round-{round_number:04d}"
            package = {"run": SEGMENT, "round": round_number, "identity": "alice", "model": name, "model_sha256": digest,
                       "url": f"file:///var/tmp/waldo-join/{SEGMENT}/alice/{name}", "files": {"model.safetensors": digest}}
            if kind == "merge":
                package["base_sha256"], chain = chain, digest
                records.append((f"{rounds}/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": SEGMENT, "round": round_number,
                                                                 "slot": "close-1", "attempt": 1, "identity": "alice"}))
                records.append((f"{rounds}/merges/alice.yaml", {"kind": "waldo-join-merge", "schema": 1, **package}))
            else:
                records.append((f"{rounds}/submissions/u0-alice.yaml", {"kind": "waldo-join-submission", "schema": 1, "unit": "u0", **package}))
        for path, record in records:
            text = json.dumps(record) + "\n"
            self.assertEqual(self.relay.submit(path, text, sign(text, self.keys["alice"]), ["alice <a@b>"])[0], 201, path)
        with self.relay.lock:
            self.relay.flush()
        store = os.path.join(self.tmp, "bob-store")
        bob = self.joiner("bob", store)
        page = json.loads(waldo_join.get(f"{self.url}runs/python"))
        clone = bob.clone(page)
        bob.sync(page, clone, f"runs/{SEGMENT}", bob.plan(clone, f"runs/{SEGMENT}"), quiet=True)
        self.assertEqual(sorted(path.parent.name for path in waldo_join.Path(store).rglob("model.safetensors")), ["m1", "m5", "u0-r2"])

    # A file the same in many packages, the tokenizer, goes up once a run, not once ever: the relay prunes it with
    # the rounds that named it, and the next segment's packages need it there again.
    def test_a_file_in_many_packages_goes_up_again_for_a_new_run(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        self.add_run("python-3", self.keys, "  store: file:///var/tmp/waldo-join\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        self.relay.announce("python", "runs/python-3")
        store = os.path.join(self.tmp, "alice-store")
        tokenizer = b'{"vocabulary": 1}\n'
        digest = hashlib.sha256(tokenizer).hexdigest()
        alice = self.joiner("alice", store)
        alice.key = self.keys["alice"]
        page = json.loads(waldo_join.get(f"{self.url}runs/python"))
        clone = alice.clone(page)
        on_relay = os.path.join(self.relay.packages.root, digest)
        for run in (SEGMENT, "python-3"):
            os.makedirs(os.path.join(store, run, "alice", "pkg"))
            with open(os.path.join(store, run, "alice", "pkg", "tokenizer.json"), "wb") as file:
                file.write(tokenizer)
            with unittest.mock.patch("builtins.print"):
                alice.sync(page, clone, f"runs/{run}", alice.plan(clone, f"runs/{run}"), quiet=True)
            self.assertTrue(os.path.exists(on_relay), run)
            os.remove(on_relay)  # pruned with the rounds that named it

    # A file the relay refuses (403: a finished run no record pins it in, a key not the run's) is said once, not every
    # pass; the old uploaded.json's bare digests, from before a file went up once a run, are dropped as it's read.
    def test_a_refused_upload_is_said_once_and_old_entries_are_dropped(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        self.relay.finish("python")
        store = os.path.join(self.tmp, "alice-store")
        os.makedirs(os.path.join(store, SEGMENT, "alice", "pkg"))
        with open(os.path.join(store, SEGMENT, "alice", "pkg", "model.safetensors"), "wb") as file:
            file.write(b"weights")
        alice = self.joiner("alice", store)
        alice.key = self.keys["alice"]
        alice.home.mkdir(parents=True, exist_ok=True)
        (alice.home / "uploaded.json").write_text(json.dumps(["0" * 64]))
        page = json.loads(waldo_join.get(f"{self.url}runs/python"))
        clone = alice.clone(page)
        said = []
        with unittest.mock.patch.object(waldo_join, "say", lambda text, *args, **options: said.append(text)):
            for _ in range(2):
                self.assertEqual(alice.sync(page, clone, f"runs/{SEGMENT}", alice.plan(clone, f"runs/{SEGMENT}"), quiet=True), 0)
        self.assertEqual(len(said), 1, said)
        self.assertIn("upload of pkg/model.safetensors refused: 403", said[0])
        self.assertEqual([entry.split()[0] for entry in json.loads((alice.home / "uploaded.json").read_text())], [f"runs/{SEGMENT}"])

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
        alice.training.set()
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, True]))
        with unittest.mock.patch.object(waldo_join, "heat", return_value=(40.0, None)):
            alice.thermostat(stop)
        self.assertEqual(written, ["0.0100"], "from a pause, the least waldo takes, not 0.0075")

    # The main thread's power() can pause for battery between the thermostat's step and its write: the write is what's
    # asked of waldo now, 0, not the level stepped on AC.
    def test_a_pause_between_the_thermostats_step_and_its_write_holds(self):
        alice = self.joiner("alice", None)
        alice.budget, alice.level, written = 0.4, 0.2, []
        alice.configure = lambda key, value: written.append(value)
        alice.training.set()
        stepped = alice.step
        alice.step = lambda reading: (stepped(reading), alice.power())[0]  # on AC when it steps, on battery by the write
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, True]))
        with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                self.power_source("AC", "Battery"), unittest.mock.patch.object(waldo_join, "heat", return_value=(40.0, None)):
            alice.thermostat(stop)
        self.assertEqual(written, ["0.0000", "0.0000"], "paused on battery, whatever the thermostat stepped to")
        self.assertAlmostEqual(alice.level, 0.21, msg="the level stepped to, for AC")

    # A stepped write waldo refuses is tried again each minute by power(), as a paused one is; one that raises (waldo gone
    # mid-rebuild) is logged, and the thermostat goes on to check the power the next minute.
    def test_a_stepped_write_that_fails_or_raises_is_tried_again_next_minute(self):
        for failure in ("waldo: config locked", FileNotFoundError(2, "No such file or directory", "waldo")):
            with self.subTest(failure):
                alice = self.joiner("alice", None)
                alice.budget, alice.level, written, answers = 0.4, 0.2, [], [failure, None]

                def configure(key, value):
                    written.append(value)
                    answer = answers.pop(0)
                    if isinstance(answer, Exception):
                        raise answer
                    return answer
                alice.configure = configure
                alice.training.set()
                stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, False, True]))
                with unittest.mock.patch("builtins.print"), unittest.mock.patch.object(waldo_join.platform, "system", lambda: "Darwin"), \
                        self.power_source("AC", "AC"), unittest.mock.patch.object(waldo_join, "heat", side_effect=[(40.0, None), None]):
                    alice.thermostat(stop)
                self.assertEqual(written, ["0.2100", "0.2100"], "the refused level written again the next minute")

    def test_the_thermostat_holds_on_a_cold_reading_or_with_nothing_training(self):
        alice = self.joiner("alice", None)
        alice.level, written = 0.25, []
        alice.configure = lambda key, value: written.append(value)
        for reading, training in (((6.0, None), True), ((45.0, None), False)):
            alice.training.set() if training else alice.training.clear()
            stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, True]))
            with unittest.mock.patch.object(waldo_join, "heat", return_value=reading):
                alice.thermostat(stop)
        self.assertEqual((written, alice.level), ([], 0.25), "a power-gated part's 6C isn't cool, and an idle wait isn't hot")
        alice.level, alice.budget = 0.0, 0.5
        alice.training.set()
        for reading in ((6.0, None), None):
            stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, True]))
            with unittest.mock.patch.object(waldo_join, "heat", return_value=reading):
                alice.thermostat(stop)
        self.assertEqual(written, ["0.0100"], "paused, a GPU reads cold or not at all: it steps up to train and warm")

    def test_the_thermostat_logs_each_minutes_reading_while_training(self):
        alice = self.joiner("alice", None)
        alice.budget, alice.level = 0.4, 0.2
        alice.configure = lambda key, value: None
        alice.training.set()
        stop = unittest.mock.Mock(wait=unittest.mock.Mock(side_effect=[False, False, True]))
        with unittest.mock.patch.object(waldo_join, "heat", return_value=(40.0, 0, "cpu 30.0C, gpu 40.0C, gpu 6.0W, chip 9.0W")):
            alice.thermostat(stop)
        with open(waldo_join.screen.log.path) as file:
            log = file.read()
        self.assertIn("thermostat: 40C fan 0 rpm (cpu 30.0C, gpu 40.0C, gpu 6.0W, chip 9.0W), throttle 0.20 -> 0.21\n", log)
        self.assertIn("thermostat: 40C fan 0 rpm (cpu 30.0C, gpu 40.0C, gpu 6.0W, chip 9.0W), throttle 0.21 -> 0.22\n", log)

    # How far the unit is, and an ETA from the steps since it started or resumed over the time they took, in waldo's form.
    def test_the_status_line_shows_how_far_the_unit_has_trained_and_when_it_ends(self):
        alice = self.joiner("alice", None)
        lines, clock = [], [1000.0]
        header = "== Round 1 (posttrain), unit py-b: alice trains waldo-py-r0001-py-b-alice =="
        step = lambda at, done: (clock.__setitem__(0, at), alice.milestone(f"training/sft  running  step {done}/512, loss 0.1, 300 tokens/s, ETA 9m"))
        with unittest.mock.patch.object(waldo_join.screen, "status", lambda symbol, action, fields, note=None: lines.append(fields)), \
                unittest.mock.patch.object(waldo_join.time, "monotonic", lambda: clock[0]):
            alice.milestone(header)
            alice.reported = None
            self.assertIsNone(step(1000.0, 400)[1])
            alice.reported = None
            step(1600.0, 430)
            alice.reported = None
            alice.milestone(header)  # a resume: its steps so far aren't this run's
            alice.reported = None
            step(1700.0, 430)
            self.assertEqual(alice.doing, "training py-b")
            alice.display("closing the round")
            step(1800.0, 440)
        along = [text for fields in lines for _, text, *_ in fields if "%" in text]
        self.assertEqual(along, ["78%", "83% ETA 27m 20s", "83%"])
        self.assertEqual(alice.doing, "closing the round", "a step line moves only a unit's training")

    def test_waldos_duration_form(self):
        self.assertEqual([waldo_join.compact_duration(seconds) for seconds in (9, 125, 5520, 90061)], ["9s", "2m 5s", "1h 32m", "1d 1h"])

    # Rounds as the user reads them: from 1, of the segment's schedule, join's Schedule (a bootstrap round when there's no base).
    def test_a_round_is_counted_from_one_of_the_segments_total(self):
        name, schedule = waldo_join.round_name, waldo_join.schedule
        code_1 = schedule({"rounds": {"pretrain": 4}}, {}, [])
        self.assertEqual([name(0, code_1), name(4, code_1), name(5, code_1), name(2, [])], ["round 1/5", "round 5/5", "round 6", "round 3"],
                         "code-1: the bootstrap and 4")
        based = {"rounds": {"pretrain": 4}, "base": {"model": "m"}, "closers": 1}
        self.assertEqual([name(3, schedule(based, {"pretrain": 2}, [])), name(3, schedule(based, {"pretrain": 2}, []), gate=True),
                          name(3, schedule(based, {"posttrain": 2}, []), gate=True)],
                         ["round 4/4", "round 4/4 (+2 if the gate fails)", "round 4/4"], "no posttrain rounds, no gate")

    # Join puts a failing gate's extra rounds right after its stage, before the next stage's.
    def test_a_failing_gates_extra_rounds_come_before_the_next_stages(self):
        def merge(round_number, passed):
            return [{"kind": "waldo-join-claim", "round": round_number, "slot": "close-1", "attempt": 1, "identity": "a"},
                    {"kind": "waldo-join-merge", "round": round_number, "identity": "a", "gate": {"after": "pretrain", "passed": passed}}]
        block, gates = {"rounds": {"pretrain": 2, "posttrain": 2}, "base": {"model": "m"}, "closers": 1}, {"pretrain": 2}
        names = lambda records: [waldo_join.round_name(number, waldo_join.schedule(block, gates, records), gate=True) for number in range(6)]
        self.assertEqual(names([]), ["round 1/4", "round 2/4 (+2 if the gate fails)", "round 3/4", "round 4/4", "round 5", "round 6"])
        self.assertEqual(names(merge(1, False) + merge(2, True)),
                         ["round 1/5", "round 2/5", "round 3 (the gate's extra 1/2)", "round 4/5", "round 5/5", "round 6"])
        self.assertEqual(names(merge(1, False) + merge(2, False) + merge(3, False))[:4],
                         ["round 1/4", "round 2/4", "round 3 (the gate's extra 1/2)", "round 4 (the gate's extra 2/2)"], "its last extra failed: it ends")
        alice, printed = self.joiner("alice", None), []
        alice.sidecar = lambda clone, run: None
        alice.schedules["x"], alice.merged["runs/x"] = (block, gates, []), set()  # watching x: no pass of its own read its records
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))):
            alice.merges(None, "runs/x", block, merge(1, False) + merge(2, True))
        self.assertEqual([re.search(r"x (round .*) merged", line)[1] for line in printed], ["round 2/5", "round 3 (the gate's extra 1/2)"])

    def test_the_status_line_counts_the_rounds_own_units_and_the_bootstrap_has_one(self):
        alice = self.joiner("alice", None)
        plan = {"units": {"go": ["golang/go"], "python": ["psf/requests"]}, "replicas": "2", "rounds": {"pretrain": 4}}
        alice.schedules["code-1"] = (plan, {}, [])
        trained = [{"kind": "waldo-join-submission", "round": 0}]
        self.assertEqual(alice.progress("runs/code-1", plan, trained), "code-1 round 1/5: 1/2 trained", "without a base, round 0 trains all")
        self.assertEqual(alice.progress("runs/code-1", plan, [{"kind": "waldo-join-merge", "round": 1}]), "code-1 round 2/5: 0/4 trained")
        plan["base"] = {"url": "file:///merge"}
        alice.schedules["code-2"] = (plan, {"pretrain": 2}, [])
        self.assertEqual(alice.progress("runs/code-2", plan, [{"kind": "waldo-join-claim", "round": 3}]),
                         "code-2 round 4/4 (+2 if the gate fails): 0/4 trained", "with a base, round 0 trains every unit")
        closed = [{"kind": "waldo-join-claim", "round": 3, "slot": "members-1", "attempt": 1, "units": ["go"]},
                  {"kind": "waldo-join-submission", "round": 3, "unit": "go"}, {"kind": "waldo-join-submission", "round": 3, "unit": "python"}]
        self.assertEqual(alice.progress("runs/code-2", plan, closed), "code-2 round 4/4 (+2 if the gate fails): 1/2 trained",
                         "closed by its deadline: the membership's units, a late one's record not counted")
        malformed = [{**closed[0], "units": [{"go": 1}]}] + closed[1:]
        self.assertEqual(alice.progress("runs/code-2", plan, malformed), "code-2 round 4/4 (+2 if the gate fails): 2/4 trained",
                         "a membership that isn't unit names is no membership")

    # The heat in the thermostat's own band's color, so it says what the thermostat does next; "---" plain.
    def test_the_heat_is_colored_by_the_thermostats_band(self):
        colors = [waldo_join.heat_color((temperature, 0)) for temperature in (6.0, 30.0, 45.0, 52.0, 60.0)]
        self.assertEqual(colors, [None, waldo_join.CYAN, waldo_join.GREEN, waldo_join.YELLOW, waldo_join.RED])
        self.assertIsNone(waldo_join.heat_color(None))
        screen, printed = waldo_join.Screen(), []
        paint = lambda text, rgb: f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{text}\033[0m"
        fields = [(1, "python"), (4, "throttle 0.03"), (3, "52C fan 0 rpm", waldo_join.YELLOW), (2, "saved")]
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))):
            screen.tty = screen.color = True
            screen.status("▶", "training", fields)
            screen.color = False
            screen.status("▶", "training", fields)
        self.assertTrue(printed[0].endswith(paint("python  throttle 0.03", waldo_join.GRAY) + "  " + paint("52C fan 0 rpm", waldo_join.YELLOW)
                                            + "  " + paint("saved", waldo_join.GRAY)), printed[0])
        self.assertNotIn("\033", printed[1])

    def test_join_saying_what_it_pruned_is_shown(self):
        alice = self.joiner("alice", None)
        self.assertEqual(alice.milestone("pruned rounds 0-3 and code-1: 4.2 GB"), ("round", "pruned rounds 0-3 and code-1: 4.2 GB"))

    # A segment its gate ends is done, not failed: a ladder rolls on from its last merge, as the rung plans.
    def test_a_segment_its_gate_ends_reads_as_done(self):
        alice = self.joiner("alice", None)
        alice.schedules["code-1"] = ({"rounds": {"pretrain": 4}}, {}, [])
        line = ("run code-1 stopped: round 4's gate after pretrain did not pass in its extra rounds; the last merge is "
                "waldo-code-1-r0004-merge-be3cc33fb133 (2f1e0c3a9b7d), file:///var/tmp/waldo-join/code-1/bob/waldo-code-1-r0004-merge-be3cc33fb133")
        alice.laddered = True
        self.assertEqual(alice.milestone(line), ("done", "segment code-1 done after round 5/5, its gate after pretrain not met; "
                                                         "the last merge is waldo-code-1-r0004-merge-be3cc33fb133 (2f1e0c3a9b7d)"))
        alice.laddered = False
        self.assertEqual(alice.milestone(line), ("round", "segment code-1 stopped after round 5/5, its gate after pretrain not met; "
                                                          "the last merge is waldo-code-1-r0004-merge-be3cc33fb133 (2f1e0c3a9b7d)"),
                         "without a ladder, nothing rolls on: the organizer decides")

    # What, then where, then when: the unit, the segment's round, how far and the ETA; no time spent so far.
    def test_the_status_lines_columns_line_up_and_saved_ends_a_line_only_after_a_save(self):
        alice = self.joiner("alice", None)
        plan = {"units": {"go": [], "python": [], "rust": [], "typescript": []}, "rounds": {"pretrain": 4}}
        alice.schedules["code-1"] = (plan, {}, [])
        alice.progress("runs/code-1", plan, [{"kind": "waldo-join-merge", "round": 1}])
        alice.passing, alice.level, clock = time.monotonic() - 3840, 0.02, [1000.0]
        alice.milestone("== Round 1 (pretrain), unit go: alice trains waldo-code-r0001-go-alice ==")
        lines = []
        with unittest.mock.patch.object(waldo_join.screen, "status", lambda symbol, action, fields, note=None:
                                        lines.append("  ".join(text for _, text, *_ in fields if text))), \
                unittest.mock.patch.object(waldo_join.time, "monotonic", lambda: clock[0]):
            alice.reading, alice.reported = (6.0, 0), None
            alice.milestone("training/pretrain      running     step 30/512, loss 3.1, 600 tokens/s, ETA 50m")
            alice.milestone("training/pretrain      running     checkpoint step 64 persisted")
            alice.reported, clock[0] = None, 1320.0
            alice.milestone("training/pretrain      running     step 62/512, loss 2.9, 600 tokens/s, ETA 48m")
            alice.reading, alice.reported, clock[0] = (47.0, 0), None, 1400.0
            alice.milestone("training/pretrain      running     step 70/512, loss 2.8, 600 tokens/s, ETA 47m")
        self.assertEqual(lines, ["go  code-1 round 2/5   5%  throttle 0.02  --- fan 0 rpm",
                                 "go  code-1 round 2/5  12% ETA 1h 15m  throttle 0.02  --- fan 0 rpm  saved",
                                 "go  code-1 round 2/5  13% ETA 1h 13m  throttle 0.02  47C fan 0 rpm"])

    def test_a_retry_says_it_resubmits_and_the_status_line_follows_the_round_and_saves(self):
        alice = self.joiner("alice", None)
        plan = {"units": {"py-a": [], "py-b": [], "py-c": [], "py-d": []}, "rounds": {"posttrain": 2}, "base": {"model": "m"}}
        alice.schedules["live-6"] = (plan, {}, [])
        alice.progress("runs/live-6", plan, [{"kind": "waldo-join-submission", "round": 0}] * 4)
        alice.passing = 1.0
        header = "== Round 1 (posttrain), unit py-c: alice trains waldo-r0001-py-c-alice =="
        self.assertEqual(alice.milestone(header), ("round", "round 2/2: claimed py-c for waldo-r0001-py-c-alice"))
        self.assertEqual(alice.position(), "live-6 round 2/2", "a round's count from before the pass is gone")
        alice.progress("runs/live-6", plan, [{"kind": "waldo-join-submission", "round": 1}])
        self.assertEqual(alice.position(), "live-6 round 2/2: 1/4 trained")
        alice.milestone(header)
        self.assertEqual(alice.position(), "live-6 round 2/2", "and the round's own: others finish while it trains, unseen")
        self.assertIsNone(alice.milestone("training/sft           running     checkpoint step 120 persisted"))
        alice.reported = None
        alice.display()
        with open(waldo_join.screen.log.path) as file:
            self.assertRegex(file.read(), r"status: live-6 round 2/2 \| training py-c \| .* \| saved\n")
        self.assertEqual(alice.milestone("waldo-r0001-py-c-alice already trained"), ("round", "py-c is already trained; submitting it again"))
        self.assertEqual(alice.doing, "sending py-c")

    def test_a_series_not_announced_yet_is_checked_less_often(self):
        alice = self.joiner("alice", None)
        alice.args.url, alice.wait, slept = f"{self.url}runs/nothing-yet", 60, []
        with unittest.mock.patch.object(waldo_join.time, "sleep", slept.append), unittest.mock.patch("builtins.print"):
            public = alice.enroll()
            for _ in range(5):
                self.assertFalse(alice.turn(public))
            self.relay.announce("nothing-yet", f"runs/{RUN}")
            alice.turn(public)
        self.assertEqual(slept, [60, 120, 240, 300, 300, 60], "60s, about 5 minutes, then 60s once it's there")

    def test_the_log_rotates(self):
        log = waldo_join.Log(waldo_join.Path(self.tmp, "logs", "alice.log"))
        log.header = "waldo-join 4e29d04 (soak fixes)"
        with unittest.mock.patch.object(waldo_join, "LOG_BYTES", 100):
            for number in range(40):
                log.write("join", f"line {number:02d} " + "x" * 40)
        names = sorted(path.name for path in log.path.parent.iterdir())
        self.assertEqual(names, ["alice.log", "alice.log.1", "alice.log.2", "alice.log.3", "alice.log.4"])
        self.assertIn(" join: line 39 ", log.path.read_text())
        self.assertIn(" waldo-join: waldo-join 4e29d04 (soak fixes)\n", log.path.read_text().splitlines(keepends=True)[0], "each file says what wrote it")

    def test_a_segments_waldo_must_be_on_main(self):
        upstream = os.path.join(self.tmp, "waldo-src")
        git(self.tmp, "init", "-q", "-b", "main", upstream)
        git(upstream, "commit", "-q", "--allow-empty", "-m", "on main")
        good = git(upstream, "rev-parse", "HEAD").stdout.strip()
        git(upstream, "checkout", "-q", "-b", "elsewhere")
        git(upstream, "commit", "-q", "--allow-empty", "-m", "not on main")
        bad = git(upstream, "rev-parse", "HEAD").stdout.strip()
        git(upstream, "checkout", "-q", "main")
        alice = self.joiner("alice", None)
        alice.pinned = None
        with unittest.mock.patch.object(waldo_join, "WALDO_REPO", upstream), unittest.mock.patch("builtins.print"):
            self.assertEqual((alice.builds.resolve(good[:7]), alice.builds.resolve(bad), alice.builds.resolve("--help")), (good, None, None))
            self.add_file(f"runs/{RUN}/waldo-join.yaml", f"waldo: {bad}\n")
            clone = alice.clone({"repo": self.runs})
            self.assertFalse(alice.segment_waldo(clone, f"runs/{RUN}"))
            self.assertIn("isn't a commit on openwaldo/waldo main", alice.noted)
            self.add_file(f"runs/{RUN}/waldo-join.yaml", 'waldo: "abc\n')
            alice.clone({"repo": self.runs})
            self.assertFalse(alice.segment_waldo(clone, f"runs/{RUN}"))
            self.assertIn(f"can't read runs/{RUN}/waldo-join.yaml", alice.noted)
        with unittest.mock.patch.object(waldo_join, "WALDO_REPO", os.path.join(self.tmp, "nowhere")), unittest.mock.patch("builtins.print"):
            offline = self.joiner("bob", None)
            offline.pinned = None
            with self.assertRaisesRegex(SystemExit, "can't clone waldo .*; check the network, or set WALDO="):
                offline.check()

    def updatable(self, place="", object_format="sha1"):
        """A waldo-join checkout on main, its upstream, its first commit, and a clone of the upstream to push from."""
        upstream, checkout, work = (os.path.join(self.tmp, place, name) for name in ("waldo-join.git", "waldo-join", "work"))
        git(self.tmp, "init", "-q", "-b", "main", f"--object-format={object_format}", checkout)
        for name in ("waldo-join", "git-remote-relay"):
            shutil.copy2(os.path.join(ROOT, name), checkout)
        git(checkout, "add", ".")
        git(checkout, "commit", "-q", "-m", "first")
        git(self.tmp, "clone", "-q", "--bare", checkout, upstream)
        git(self.tmp, "clone", "-q", upstream, work)
        return upstream, checkout, git(checkout, "rev-parse", "HEAD").stdout.strip(), work

    def push(self, work, subject, branch="main"):
        git(work, "commit", "-q", "--allow-empty", "-m", subject)
        git(work, "push", "-q", "origin", f"HEAD:{branch}")
        return git(work, "rev-parse", "HEAD").stdout.strip()

    def update(self, checkout, upstream, started, between=None):
        """alice's update() of checkout from upstream, between(command) run after each git command it runs; what it noted,
        said and restarted."""
        alice = self.joiner("alice", None)
        alice.started, noted, said, restarted, inside = started, [], [], [], []
        run = subprocess.run

        def watched(command, *rest, **options):
            done = run(command, *rest, **options)
            if between and not inside:  # not for the git commands between runs itself
                inside.append(True)
                try:
                    between(command)
                finally:
                    inside.pop()
            return done
        with unittest.mock.patch.object(waldo_join, "__file__", os.path.join(checkout, "waldo-join")), \
                unittest.mock.patch.object(waldo_join, "UPDATE_REPO", upstream), \
                unittest.mock.patch.object(waldo_join.subprocess, "run", watched), \
                unittest.mock.patch.object(waldo_join.screen, "note", lambda text, *rest: noted.append(text)), \
                unittest.mock.patch.object(waldo_join, "say", lambda text, *rest: said.append(text)), \
                unittest.mock.patch.object(waldo_join.os, "execv", lambda *args: restarted.append(args)):
            alice.update()
        return noted, said, restarted

    def test_it_updates_itself_and_keeps_running_past_a_bad_version(self):
        self.relay.announce("python", f"runs/{RUN}")
        upstream, checkout, _, work = self.updatable()
        os.chmod(os.path.join(work, "git-remote-relay"), 0o644)  # its --check fails without the helper
        git(work, "commit", "-q", "-am", "broken")
        git(work, "push", "-q", "origin", "main")
        root, process = self.machine("alice", update=(checkout, upstream))
        self.until(lambda: "failed its check; " in self.output(root), "the broken version refused")
        first = git(checkout, "rev-parse", "HEAD").stdout.strip()
        os.chmod(os.path.join(work, "git-remote-relay"), 0o755)
        git(work, "commit", "-q", "-am", "fixed")
        git(work, "push", "-q", "origin", "main")
        fixed = git(work, "rev-parse", "HEAD").stdout.strip()
        self.until(lambda: self.output(root).count("waldo-join trains with others") == 2, "the restart")
        self.assertIn(f"waldo-join updated {first[:7]} -> {fixed[:7]} (fixed); restarting", self.output(root))
        self.assertIn(f"waldo-join {fixed[:7]} (fixed)\n", self.output(root), "the restarted process says what it runs")
        self.assertEqual(git(checkout, "rev-parse", "HEAD").stdout.strip(), fixed)
        config = os.path.join(root, "home", ".waldo-join", "alice", "waldo-config.json")
        self.until(lambda: self.output(root).count("its log, for you") == 2, "the restarted process to set its throttle")
        with open(config) as file:
            self.assertEqual(json.load(file)["gpu.throttle"], "0.3000", "the level carried over, not reset to half the throttle")
        process.kill()
        process.wait()

    def test_two_processes_on_one_checkout_both_restart_on_an_update(self):
        self.relay.announce("python", f"runs/{RUN}")
        upstream, checkout, first, work = self.updatable()
        machines = {identity: self.machine(identity, update=(checkout, upstream)) for identity in ("alice", "bob")}
        self.until(lambda: all("its log, for you" in self.output(root) for root, _ in machines.values()), "both to start")
        second = self.push(work, "second")
        for root, process in machines.values():
            self.until(lambda: f"waldo-join updated {first[:7]} -> {second[:7]} (second); restarting" in self.output(root), "each to restart, not only the first")
            self.until(lambda: self.output(root).count("its log, for you") == 2, "the restarted process to run")
            process.kill()
            process.wait()

    def test_an_update_goes_to_upstream_main_whatever_else_is_fetched_in_the_checkout(self):
        # FETCH_HEAD is every fetch's in a checkout: another branch fetched just after, or a fetch still writing it (emptied).
        def experiment(checkout, upstream):
            return lambda command: git(checkout, "fetch", "-q", upstream, "experiment")

        def writing(checkout, upstream):
            return lambda command: open(os.path.join(checkout, ".git", "FETCH_HEAD"), "w").close()
        for name, between in (("experiment", experiment), ("writing", writing)):
            with self.subTest(name):
                upstream, checkout, first, work = self.updatable(name)
                second = self.push(work, "second")
                self.push(work, "experiment, not on main", "experiment")
                fetched = lambda command, other=between(checkout, upstream): "fetch" in command and other(command)
                noted, said, restarted = self.update(checkout, upstream, first, fetched)
                self.assertEqual(said, [f"waldo-join updated {first[:7]} -> {second[:7]} (second); restarting"], noted)
                self.assertEqual(len(restarted), 1)
                self.assertEqual(git(checkout, "rev-parse", "HEAD").stdout.strip(), second)

    def test_an_update_says_the_commit_that_runs(self):
        # Another waldo-join on the checkout checks and fast-forwards to a newer commit while this one checks its own.
        upstream, checkout, first, work = self.updatable()
        self.push(work, "second")
        third = []

        def overtaken(command):  # once this one's check of second is done, the other fast-forwards to third
            if "worktree" in command and "remove" in command:
                third.append(self.push(work, "third"))
                git(checkout, "fetch", "-q", upstream, "main")
                git(checkout, "merge", "-q", "--ff-only", "FETCH_HEAD")
        noted, said, restarted = self.update(checkout, upstream, first, overtaken)
        self.assertEqual(said, [f"waldo-join updated {first[:7]} -> {third[0][:7]} (third); restarting"], noted)

    def test_a_sha256_checkout_updates(self):
        upstream, checkout, first, work = self.updatable(object_format="sha256")
        second = self.push(work, "second")
        noted, said, restarted = self.update(checkout, upstream, first)
        self.assertEqual(said, [f"waldo-join updated {first[:7]} -> {second[:7]} (second); restarting"], noted)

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
        block = waldo_join.join_block("join:\n  units:  # a third each\n    py-a:\n      [ray-project/ray,\n       psf/requests]\n"
                                      "    py-b:\n      [pallets/flask]\n  replicas: 2\n")
        self.assertEqual(block["units"], {"py-a": ["ray-project/ray", "psf/requests"], "py-b": ["pallets/flask"]}, "a flow list on the line after its key")
        self.assertEqual(block["replicas"], "2")
        nasty = ['say "hi" #now', "tab\there", "emoji \U0001f600 and \x1b", "it's: a", "- dash"]
        self.assertEqual(waldo_join.sidecar(yaml.safe_dump({"waldo": "4504189", "prompts": nasty})), {"waldo": "4504189", "prompts": nasty, "mode": "chat", "provider": None},
                         "PyYAML's own style: the list at column 0, its escapes")
        self.assertEqual(waldo_join.sidecar('prompts: [\n  "What is 2+2?",\n  "Name a color"\n]\n')["prompts"], ["What is 2+2?", "Name a color"])
        self.assertEqual(waldo_join.sidecar('prompts:\n  ["What is 2+2?",\n   "Name a color"]\nmode: raw\n'),
                         {"waldo": None, "prompts": ["What is 2+2?", "Name a color"], "mode": "raw", "provider": None}, "a flow list on the line after its key")
        self.assertEqual(waldo_join.sidecar('prompts:\n  # two\n\n  ["a", "b"]\n')["prompts"], ["a", "b"], "past blank lines and comments, as YAML reads it")
        self.assertEqual(waldo_join.join_block("join:\n  rounds:\n    # five\n\n    {pretrain: 5}\n  replicas: 2\n"),
                         {"rounds": {"pretrain": "5"}, "replicas": "2"}, "past blank lines and comments, as YAML reads it")
        for bad in ('waldo: "abc\n', 'prompts:\n  - "\\x4"\n', 'prompts:\n  - "\\q"\n'):
            with self.assertRaises(ValueError):
                waldo_join.sidecar(bad)
        self.assertEqual(waldo_join.sidecar('waldo: 4504189  # main\nprompts:\n  - "def add(a, b):\\n"\n' "  - 'it''s'\n  - plain # c\n"),
                         {"waldo": "4504189", "prompts": ["def add(a, b):\n", "it's", "plain"], "mode": "chat", "provider": None})
        self.assertEqual(waldo_join.sidecar("mode: raw\nprovider: ../x.json\n"), {"waldo": None, "prompts": [], "mode": "raw", "provider": None})

    def test_a_clone_of_another_repo_with_the_same_name_is_refused(self):
        other = os.path.join(self.tmp, "elsewhere", "runs.git")
        git(self.tmp, "clone", "-q", "--bare", self.runs, other)
        alice = self.joiner("alice", None)
        alice.args.url = "http://other-relay/runs/x"
        alice.clone({"repo": other})
        alice.args.url = f"{self.url}runs/python"
        with self.assertRaisesRegex(SystemExit, "move it aside"):
            alice.clone({"repo": self.runs})

    def test_a_failed_upload_is_retried_after_its_segment_is_finished(self):
        self.add_run(SEGMENT, self.keys, "  store: file:///var/tmp/waldo-join\n")
        self.relay.announce("python", f"runs/{SEGMENT}")
        self.relay.finish("python")
        alice = self.joiner("alice", None)
        alice.completed = alice.unsent = f"runs/{SEGMENT}"
        pending = [1, 0]
        alice.sync = lambda page, clone, run, plan, quiet=False: pending.pop(0)
        with unittest.mock.patch("builtins.print"):
            alice.turn("ssh-ed25519 AAAA")
            self.assertNotIn("is finished; waiting", alice.noted, "an upload is still to go")
            alice.turn("ssh-ed25519 AAAA")
        self.assertEqual(pending, [], "sent the second time")
        self.assertIn(f"runs/{SEGMENT} is finished; waiting for the organizer to announce the segment after it", alice.noted)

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
                         ("4", "user.name", "url.relay::http://relay/.pushInsteadOf"))

    def test_join_replays_a_record_onto_a_moved_branch_with_no_git_identity_of_the_users(self):
        alice = self.joiner("alice", None)
        clone = alice.clone({"repo": self.runs})
        self.add_file("other.yaml", "{}\n")
        with open(os.path.join(clone, "mine.yaml"), "w") as file:
            file.write("{}\n")
        git(clone, "add", "mine.yaml")
        git(clone, "-c", "user.name=alice", "-c", "user.email=alice@waldo.invalid", "commit", "-q", "-m", "a record")
        bare = os.path.join(self.tmp, "bare-gitconfig")
        with open(bare, "w") as file:
            file.write("[user]\n\tuseConfigOnly = true\n")
        with unittest.mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=bare):
            env = alice.environment({"relay": "http://relay"}, clone)
        pulled = subprocess.run(["git", "-C", clone, "pull", "-q", "--rebase"], env=env, capture_output=True, text=True)
        self.assertEqual(pulled.returncode, 0, pulled.stderr)

    def signed(self, path, record, identity):
        os.makedirs(os.path.join(self.tmp, "seed", os.path.dirname(path)), exist_ok=True)
        text = json.dumps(record, indent=2) + "\n"
        with open(os.path.join(self.tmp, "seed", path + ".sig"), "w") as file:
            file.write(sign(text, self.keys[identity]))
        self.add_file(path, text)
        return text

    def test_next_writes_the_following_segment_from_the_decided_merge(self):
        compose = "kind: waldo-model-compose\nschema: 1\n"
        self.add_run("py-live-0009", self.keys, "  store: file:///var/tmp/waldo-join  # every machine's\n  units:  # a unit each\n"
                     "    u0:\n      [a/b,\n       c/d]\n  replicas: 2\n  closers: 1\n  base: {model: old, url: file:///var/tmp/waldo-join/x/alice/old,\n"
                     "         model_sha256: aa, files: {model.safetensors: aa}}\n  rounds: {pretrain: 1}\n")
        seed, run = os.path.join(self.tmp, "seed"), "runs/py-live-0009"
        with open(os.path.join(seed, run, "run.yaml")) as file:
            self.add_file(f"{run}/run.yaml", compose + "# py-live-0009: the ninth segment\n" + file.read())
        nasty = ['say "hi" #now', "tab\there", "emoji \U0001f600", "it's: a", "line\u2028separator", "del\x7f"]
        kept = {"mode": "raw", "provider": "providers/earth.json"}
        self.add_file(f"{run}/waldo-join.yaml", yaml.safe_dump({"waldo": "4504189", "prompts": nasty, **kept}))
        rounds = f"{run}/rounds/round-0000"
        self.signed(f"{rounds}/claims/close-1.yaml", {"kind": "waldo-join-claim", "schema": 1, "run": "py-live-0009", "round": 0,
                                                       "slot": "close-1", "attempt": 1, "identity": "alice"}, "alice")
        with open(os.path.join(seed, run, "run.yaml")) as file:
            start = waldo_join.join_block(file.read()).get("base")
        merge = {"kind": "waldo-join-merge", "schema": 1, "run": "py-live-0009", "round": 0, "model": "merged",
                 "url": "file:///var/tmp/waldo-join/py-live-0009/alice/merged", "model_sha256": "b" * 64,
                 "base_sha256": start.get("model_sha256") if isinstance(start, dict) else None,
                 "files": {"model.safetensors": "b" * 64, "config.json": "c" * 64}}
        self.signed(f"{rounds}/merges/alice.yaml", {**merge, "identity": "alice"}, "alice")
        self.signed(f"{rounds}/merges/bob.yaml", {**merge, "identity": "bob"}, "bob")
        self.relay.announce("live", run)
        with self.assertRaisesRegex(ValueError, "isn't the merge round 0 decided"):
            self.relay.following("live", f"{rounds}/merges/bob.yaml", "a" * 40)
        path = f"{rounds}/merges/alice.yaml"
        new, written, sidecar, was, _ = self.relay.following("live", path, "a" * 40)
        self.assertEqual((new, was), ("runs/py-live-0010", "4504189"))
        self.assertIn("  units:  # a unit each\n    u0:\n      [a/b,\n       c/d]\n  replicas: 2\n", written, "the rest as it was")
        self.assertTrue(written.startswith(f"# py-live-0010: written by relay.py next from {path}\n" + compose), "the old header dropped")
        self.assertIn("  rounds: {pretrain: 1}\n  identities:\n", written)
        block = waldo_join.join_block(written)
        self.assertEqual((block["name"], block["units"], block["store"]), ("py-live-0010", {"u0": ["a/b", "c/d"]}, "file:///var/tmp/waldo-join"))
        self.assertEqual(block["base"], {key: merge[key] for key in ("model", "url", "model_sha256", "files")})
        self.assertEqual(waldo_join.sidecar(sidecar), {"waldo": "a" * 40, "prompts": nasty, **kept})
        with self.assertRaisesRegex(ValueError, "isn't a run name"):
            self.relay.following("live", path, "a" * 40, name="Not A Name")
        self.add_file(f"{run}/waldo-join.yaml", "prompts: just one\n")
        with self.assertRaisesRegex(ValueError, "aren't a list of text"):
            self.relay.following("live", path, "a" * 40)
        with open(os.path.join(seed, path), "w") as file:
            file.write(json.dumps({**merge, "identity": "alice", "model": "swapped"}, indent=2) + "\n")
        git(seed, "commit", "-q", "-am", "a forged merge")
        git(seed, "push", "-q", "origin", "main")
        with self.assertRaisesRegex(ValueError, "signature doesn't verify"):
            self.relay.following("live", path, "a" * 40)
        with self.assertRaisesRegex(ValueError, "last segment"):
            self.relay.following("live", f"runs/{RUN}/rounds/round-0000/merges/alice.yaml", "a" * 40)

    def test_next_rebases_a_run_file_whose_base_comes_before_its_name(self):
        text = ("join:\n  base:\n    model: old\n    url: file:///s/old\n    model_sha256: aa\n    files:\n      a.bin: aa\n      b.bin: bb\n"
                "  name: seg-1\n  replicas: 2\n  store: file:///s\n")
        base = {"model": "new", "url": "file:///s/new", "model_sha256": "b" * 64, "files": {"model.safetensors": "b" * 64}}
        written = yaml.load(waldo_join.rebased(text, "seg-2", base), Loader=relay.Unique)
        self.assertEqual(written, {"join": {"base": base, "name": "seg-2", "replicas": 2, "store": "file:///s"}})
        with self.assertRaises(yaml.YAMLError):
            yaml.load("join:\n  name: a\n  name: b\n", Loader=relay.Unique)

    # A round's decision as join's MergeRecord.decision() reads it: the files closers pin (config, tokenizer, closure, round
    # record, outer momentum, provenance) and the gate's stage are in it; losses, urls and release times aren't.
    def test_a_decision_is_join_s_with_the_files_closers_pin(self):
        files = {"model.safetensors": "a" * 64, "JOIN-ROUND.json": "b" * 64, "momentum.safetensors": "c" * 64, "provenance-1.json": "d" * 64}
        merge = {"base_sha256": "e" * 64, "method": "diloco-nesterov-f32-v1", "model_sha256": "a" * 64, "files": files,
                 "accepted": [{"unit": "u0", "identity": "alice", "model_sha256": "f" * 64}], "gate": {"after": "pretrain", "passed": True}}
        same = [{**merge, "url": "file:///s/x/bob/m", "closed_at": "later", "evidence": [{"merged_loss": 2}]},
                {**merge, "files": {**files, "README.md": "0" * 64}}]
        other = [{**merge, "files": {**files, "momentum.safetensors": "0" * 64}}, {**merge, "files": {**files, "JOIN-ROUND.json": "0" * 64}},
                 {**merge, "files": {**files, "provenance-1.json": "0" * 64}}, {**merge, "gate": {"after": "posttrain", "passed": True}}]
        for record in same:
            self.assertEqual(waldo_join.decision(record), waldo_join.decision(merge), record)
        for record in other:
            self.assertNotEqual(waldo_join.decision(record), waldo_join.decision(merge), record)

    # As join's validMerge: a vote counts only if it's this run's and its base is the round before's decided merge (the
    # plan's base, or none, for round 0).
    def test_a_vote_counts_only_on_the_chain_from_the_round_before(self):
        def round_of(number, base, run="seg"):
            return [{"kind": "waldo-join-claim", "slot": "close-1", "attempt": 1, "round": number, "identity": "alice"},
                    {"kind": "waldo-join-merge", "round": number, "identity": "alice", "run": run, "base_sha256": base,
                     "model_sha256": str(number) * 64}]
        plan = {"name": "seg", "closers": 1, "identities": {"alice": {"key": "k"}}}
        chained = round_of(0, None) + round_of(1, "0" * 64)
        self.assertEqual(waldo_join.last_decided(chained, plan), 1)
        for records in (round_of(0, None) + round_of(1, "9" * 64), round_of(0, "9" * 64), round_of(0, None, "other")):
            self.assertIsNone(waldo_join.decided(records, plan, records[-1]["round"]), records[-1])
        based = {**plan, "base": {"model": "m", "model_sha256": "8" * 64}}
        self.assertIsNone(waldo_join.decided(round_of(0, None), based, 0))
        self.assertEqual(waldo_join.decided(round_of(0, "8" * 64), based, 0)["model_sha256"], "0" * 64)

    # With carry_optimizer (waldo's join-build), closers agree on the AdamW state as on the weights: join's decision pins the
    # merged state's file (`merged`) and each accepted unit's optimizer_sha256 (`unit`). Two closers apart on either haven't
    # agreed.
    def test_closers_apart_on_the_carried_optimizer_state_havent_agreed(self):
        plan = {"name": "seg", "closers": 2, "identities": {"alice": {"key": "k"}, "bob": {"key": "k"}}}

        def round_of(alice, bob):
            claims = [{"kind": "waldo-join-claim", "slot": f"close-{slot}", "attempt": 1, "round": 0, "identity": identity}
                      for slot, identity in ((1, "alice"), (2, "bob"))]
            merge = {"kind": "waldo-join-merge", "round": 0, "run": "seg", "base_sha256": None, "model_sha256": "0" * 64,
                     "files": {"model.safetensors": "0" * 64}, "accepted": [{"unit": "u0", "identity": "carol", "model_sha256": "1" * 64}]}
            return claims + [{**merge, "identity": "alice", **alice}, {**merge, "identity": "bob", **bob}]
        self.assertIsNotNone(waldo_join.decided(round_of({}, {}), plan, 0), "agreeing")
        state = lambda digest: {"files": {"model.safetensors": "0" * 64, "optimizer-state.safetensors": digest * 64}}
        self.assertIsNone(waldo_join.decided(round_of(state("a"), state("b")), plan, 0), "merged: the state merged two ways")
        unit = lambda digest: {"accepted": [{"unit": "u0", "identity": "carol", "model_sha256": "1" * 64, "optimizer_sha256": digest * 64}]}
        self.assertIsNone(waldo_join.decided(round_of(unit("a"), unit("b")), plan, 0), "unit: the unit's state pinned two ways")
        self.assertIsNotNone(waldo_join.decided(round_of(unit("a"), unit("a")), plan, 0))
        for malformed in (0, False, [], {}, ""):
            unit = {"accepted": [{"unit": "u0", "identity": "carol", "model_sha256": "1" * 64, "optimizer_sha256": malformed}]}
            self.assertIsNone(waldo_join.decided(round_of({}, unit), plan, 0), f"a unit's state pinned as {malformed!r}")

    def test_only_the_decided_merge_is_shown_and_a_malformed_one_is_survived(self):
        alice = self.joiner("alice", None)
        alice.sidecar = lambda clone, run: {"waldo": None, "prompts": []}
        plan = {"closers": "1", "identities": {"alice": "k", "bob": "k"}}
        claim = {"kind": "waldo-join-claim", "round": 0, "slot": "close-1", "attempt": 1, "identity": "alice"}
        forged = {"kind": "waldo-join-merge", "round": 0, "identity": "bob", "model": "x", "model_sha256": "a" * 64,
                  "evidence": [{"unit": "u0", "start_loss": 9.9, "replicas": [{"identity": "alice", "heldout_loss": 0.001}]}]}
        real = {"kind": "waldo-join-merge", "round": 0, "identity": "alice", "dropped": 5, "accepted": "u0",
                "evidence": [{"unit": "u\x1b]0;pwned\x07", "start_loss": 2.0, "replicas": 3}, "junk"]}
        printed = []
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))):
            alice.merged, alice.schedules["x"] = {"runs/x": set()}, (plan, {}, [])
            alice.merges(None, "runs/x", plan, [claim, forged])
            self.assertEqual(printed, [], "a merge by someone not holding a close slot decides nothing")
            alice.merges(None, "runs/x", plan, [claim, forged, real])
        self.assertEqual(len(printed), 1)
        self.assertRegex(printed[0], r"x round 1/1 merged: 0 unit\(s\), 0 dropped$", "no base and no rounds: the bootstrap alone")
        self.assertNotIn("\x1b", "".join(printed))

    # The merge's own held-out loss, as join scores it on each unit's records when the round closes; a record from
    # before join did shows the accepted replicas' instead.
    def test_the_merged_lines_loss_is_the_merges_own(self):
        alice = self.joiner("alice", None)
        alice.sidecar = lambda clone, run: None
        replicas = [{"identity": "alice", "heldout_loss": 1.5}]
        merge = {"accepted": [{"unit": "u0", "identity": "alice"}, {"unit": "u1", "identity": "alice"}],
                 "evidence": [{"unit": "u0", "start_loss": 2.0, "merged_loss": 1.0, "replicas": replicas},
                              {"unit": "u1", "start_loss": 2.0, "merged_loss": 1.4, "replicas": replicas}]}
        printed = []
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))):
            alice.schedules["x"] = ({"rounds": {"pretrain": 4}, "base": {"model": "m"}}, {}, [])
            alice.announce(None, "runs/x", 3, merge)
        self.assertRegex(printed[0], r"x round 4/4 merged: 2 unit\(s\), 0 dropped; loss 2 -> 1.2 \(-40.0%\); yours u0 1.500, u1 1.500$")

    # The losses aren't part of what closers agree on, so one closer's numbers aren't the round's: the line shows
    # the median of the agreeing votes'.
    def test_the_merged_lines_loss_is_the_agreeing_votes_median(self):
        alice = self.joiner("alice", None)
        alice.sidecar = lambda clone, run: None
        plan = {"closers": "3", "identities": {"mallory": "k", "bob": "k", "carol": "k"}}
        claims = [{"kind": "waldo-join-claim", "round": 0, "slot": f"close-{slot}", "attempt": 1, "identity": identity}
                  for slot, identity in enumerate(("mallory", "bob", "carol"), 1)]
        merge = lambda identity, start, end: {"kind": "waldo-join-merge", "round": 0, "identity": identity, "model_sha256": "a" * 64,
                                              "evidence": [{"unit": "u0", "start_loss": start, "merged_loss": end}]}
        printed = []
        with unittest.mock.patch("builtins.print", lambda *args, **options: printed.append(" ".join(map(str, args)))):
            alice.merged, alice.schedules["x"] = {"runs/x": set()}, (plan, {}, [])
            alice.merges(None, "runs/x", plan, claims + [merge("mallory", 9.0, 0.01), merge("bob", 2.0, 1.9), merge("carol", 2.0, 1.8)])
        self.assertRegex(printed[0], r"merged: 0 unit\(s\), 0 dropped; loss 2 -> 1.8 \(-10.0%\)$")

    def test_the_prompts_run_on_the_merge_as_this_machine_holds_it(self):
        alice = self.joiner("alice", None)
        merge = {"model": "waldo-x-r0000-merge-abc", "model_sha256": "d" * 64}
        alice.run_waldo = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps({"prompt": "hi", "result": {"text": "yo"}}) + "\n", ""))
        with unittest.mock.patch("builtins.print"):
            alice.chat(merge, ["hi"])
            alice.answer()
            self.assertFalse(alice.run_waldo.called, "neither name is here yet")
            (alice.home / "models" / f"{merge['model']}-{'d' * 12}").mkdir(parents=True)
            alice.answer()
            alice.answer()
        self.assertEqual(alice.run_waldo.call_count, 1, "answered once the next pass fetched it, and only once")
        self.assertEqual(alice.run_waldo.call_args.args[3], f"{merge['model']}-{'d' * 12}", "fetched, a merge is kept under its name and hash")

    # An answer of blank lines or indentation is shown as what it is, not as nothing; a real answer keeps its indentation.
    def test_a_prompts_answer_shows_whitespace_as_what_it_is(self):
        self.assertEqual(waldo_join.shown(""), ["(nothing)"])
        self.assertEqual(waldo_join.shown("\n\n\n"), ["(3 blank lines)"])
        self.assertEqual(waldo_join.shown("\n"), ["(1 blank line)"])
        self.assertEqual(waldo_join.shown(" \t\n"), ["(only whitespace: ' \\t\\n')"])
        self.assertEqual(waldo_join.shown("\n    if n < 2:\n        return n\n\n"), ["    if n < 2:", "        return n"])
        alice = self.joiner("alice", None)
        (alice.home / "models" / "m").mkdir(parents=True)
        alice.run_waldo = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps({"prompt": "fn main() {\n", "result": {"text": "\n\n"}}) + "\n", ""))
        with unittest.mock.patch("builtins.print") as printed:
            alice.chat({"model": "m", "model_sha256": "d" * 64}, ["fn main() {\n"])
        self.assertIn("(2 blank lines)", str(printed.call_args_list))

    def test_the_segment_just_left_is_looked_at_once_more_for_its_last_merge(self):
        alice = self.joiner("alice", None)
        alice.merged = {"runs/py-7": {0, 1}}
        self.assertEqual(alice.watched({"run": "runs/py-8"}, "runs/py-8"), {"runs/py-7", "runs/py-8"}, "the relay rolled before alice looked")
        alice.merged["runs/py-8"] = set()
        self.assertEqual(alice.watched({"run": "runs/py-8"}, "runs/py-8"), {"runs/py-8"}, "once")

    def test_an_unforeseen_error_is_logged_and_retried_not_fatal(self):
        alice = self.joiner("alice", None)
        alice.turn = unittest.mock.Mock(side_effect=RuntimeError("boom"))
        with unittest.mock.patch.object(waldo_join.time, "sleep") as slept, unittest.mock.patch("builtins.print"):
            self.assertFalse(alice.guarded("ssh-ed25519 AAAA"))
            self.assertFalse(alice.guarded("ssh-ed25519 AAAA"))
        self.assertEqual([call.args[0] for call in slept.call_args_list], [0, 0])
        self.assertIn("RuntimeError: boom", waldo_join.screen.log.path.read_text())
        self.assertEqual(alice.errors, 2)

    def test_it_doesnt_update_itself_with_an_upload_still_to_go(self):
        alice = self.joiner("alice", None)
        alice.update, alice.page = unittest.mock.Mock(), unittest.mock.Mock(side_effect=OSError("offline"))
        alice.unsent = "runs/x"
        with unittest.mock.patch.object(waldo_join, "UPDATE_EVERY", 0), unittest.mock.patch.object(waldo_join.time, "sleep"), \
                unittest.mock.patch("builtins.print"):
            alice.turn("ssh-ed25519 AAAA")
            self.assertFalse(alice.update.called, "an exec would forget the upload")
            alice.unsent = None
            alice.turn("ssh-ed25519 AAAA")
        self.assertTrue(alice.update.called)

    def test_an_identity_cant_take_waldo_joins_own_directories(self):
        args = argparse.Namespace(identity="python", email=None, throttle="0.5")
        with unittest.mock.patch.dict(os.environ, HOME=os.path.join(self.tmp, "reserved")), \
                unittest.mock.patch.object(waldo_join.sys.stdin, "isatty", return_value=False), unittest.mock.patch("builtins.print"):
            with self.assertRaisesRegex(SystemExit, "give --identity"):
                waldo_join.Answers(args).ask()


# Round round_number's decided merge in RuleTest.RUN (py-live-3, from base aa), each round from the one before.
def merged(round_number, passed=None, identity="alice", run="py-live-3", base="aa"):
    gate = {} if passed is None else {"gate": {"passed": passed}}
    return [{"kind": "waldo-join-claim", "round": round_number, "slot": "close-1", "attempt": 1, "identity": identity},
            {"kind": "waldo-join-merge", "run": run, "round": round_number, "identity": identity, "model_sha256": f"{round_number}" * 64,
             "base_sha256": f"{round_number - 1}" * 64 if round_number else base, **gate}]


# The rule the relay writes a segment by and every reader re-derives it with (ADR 0004).
class RuleTest(unittest.TestCase):
    RUN = ("kind: waldo-model-compose\n# py-live-3: the third segment\njoin:\n  name: py-live-3  # live-3\n  closers: 1\n"
           "  base: {model: old, url: file:///s/old, model_sha256: aa, files: {model.safetensors: aa}}\n"
           "  rounds: {pretrain: 1, posttrain: 2}\n  gates:\n  - after: posttrain\n    heldout_loss_at_most: 0.5\n    extra_rounds: 1\n"
           "  identities:\n    alice:\n      key: ssh-ed25519 AAAA\n      hf: alice\n")

    def test_gates_read_in_block_and_flow_style(self):
        self.assertEqual(waldo_join.gate_rounds(self.RUN), {"posttrain": 1})
        self.assertEqual(waldo_join.gate_rounds("join:\n  name: a\n  gates:\n    - after: pretrain\n      extra_rounds: 2\n"
                                                "    - extra_rounds: 4\n      after: posttrain\n  units: {u: [a]}\n"), {"pretrain": 2, "posttrain": 4})
        self.assertEqual(waldo_join.gate_rounds("join:\n  gates: [{after: pretrain, extra_rounds: 3}]\n"), {"pretrain": 3})
        self.assertEqual(waldo_join.gate_rounds("other:\n  gates:\n  - after: pretrain\njoin:\n  name: a\n"), {})
        # A block list of flow mappings, as py-hello-waldo wrote them, and a per-unit loss in either style.
        self.assertEqual(waldo_join.gate_rounds("join:\n  name: a\n  gates:\n    - {after: pretrain, heldout_loss_at_most: 1.5, extra_rounds: 3}\n"
                                                "    - {after: posttrain, evaluation: e.json, evaluator: [python3, e.py], extra_rounds: 4}\n"),
                         {"pretrain": 3, "posttrain": 4})
        self.assertEqual(waldo_join.gate_rounds("join:\n  name: a\n  gates:\n    - {after: pretrain, heldout_loss_at_most: {python: 1.5, go: 1.2}, extra_rounds: 2}\n"),
                         {"pretrain": 2})
        self.assertEqual(waldo_join.gate_rounds("join:\n  name: a\n  gates:\n    - after: pretrain\n      heldout_loss_at_most:\n        python: 1.5\n"
                                                "        go: 1.2\n      extra_rounds: 2\n  units: {u: [a]}\n"), {"pretrain": 2})

    def test_a_segment_ends_on_its_last_round_with_a_gates_extra_rounds(self):
        end = lambda records: (lambda found: found and found[0])(waldo_join.segment_end(self.RUN, records))
        self.assertIsNone(end(merged(0) + merged(1)), "round 2 is the gate's, undecided")
        self.assertEqual(end(merged(0) + merged(1) + merged(2, passed=True)), 2)
        self.assertIsNone(end(merged(0) + merged(1) + merged(2, passed=False)), "the gate failed: one more round")
        self.assertEqual(waldo_join.segment_end(self.RUN, merged(0) + merged(1) + merged(2, passed=False) + merged(3, passed=False))[::2],
                         (3, True), "the extra round failed too: the run stops there")
        unbased = "join:\n  name: a\n  rounds: {pretrain: 2}\n  closers: 1\n"
        self.assertEqual(waldo_join.segment_end(unbased, merged(0, run="a", base=None) + merged(1, run="a") + merged(2, run="a"))[0], 2,
                         "a bootstrap round first")

    def test_the_next_run_file_is_renamed_rebased_and_lists_its_identities(self):
        base = {"model": "true", "url": "file:///s/new", "model_sha256": "1e5" * 21 + "0", "files": {"model.safetensors": "b" * 64}}
        identities = {"alice": "ssh-ed25519 AAAA", "bob": "ssh-ed25519 BBBB"}
        text = waldo_join.roll(self.RUN, "py-live-4", base, identities, "py-live-4: rolled from round 2")
        relay.rebuilt(self.RUN, text, "py-live-4", base, identities)
        self.assertTrue(text.startswith("# py-live-4: rolled from round 2\nkind: waldo-model-compose\njoin:\n  name: py-live-4\n"))
        self.assertIn("  gates:\n  - after: posttrain\n", text, "the rest as it was")
        kept = waldo_join.roll("# my-py-live-3 data\n# py-live-3.\n" + self.RUN, "py-live-4", base, identities, "py-live-4")
        self.assertIn("# my-py-live-3 data\n", kept, "only whole names")
        self.assertNotIn("# py-live-3.", kept)
        self.assertEqual(waldo_join.identity_keys(waldo_join.join_block(text)), identities)
        with self.assertRaisesRegex(ValueError, "renamed and rebased"):
            relay.rebuilt(self.RUN, text.replace("BBBB", "CCCC"), "py-live-4", base, identities)
        unlisted = waldo_join.roll("join:\n  name: seg\n  closers: 1\n", "seg2", base, {"alice": "k"}, "seg2")
        relay.rebuilt("join:\n  name: seg\n  closers: 1\n", unlisted, "seg2", base, {"alice": "k"})

    def test_a_plain_scalar_reads_back_as_the_same_string(self):
        for value in ["yes", "No", "~", "null", "1e5", "0x1f", "0o17", "0b101", "-0x1", "1:30", "2026-12-05", "2026-12-05T01:00:00Z", "0123", "+1", "a:", "a: b",
                      "file:///s/x", "py-live-4", "a" * 64, "1" * 64, "ssh-ed25519 AAAA", "#x", "x #y", " ", ".inf"]:
            self.assertEqual(yaml.safe_load(f"key: {waldo_join.plain(value)}\n"), {"key": value}, value)
