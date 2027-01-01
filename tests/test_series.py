import argparse
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest.mock

from test_relay import World, git, relay, setUpModule, sign  # noqa: F401 (setUpModule runs here too)

joiner = relay.waldo_join()


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def public_key(key):
    with open(key + ".pub") as file:
        return " ".join(file.read().split()[:2])


# series/<series>.yaml and its signature, by the organizer's key.
def signed_plan(key, series, **fields):
    plan = {"kind": "waldo-join-series", "schema": 1, "series": series, "version": 1, "organizer": public_key(key), "early": 1,
            "admit": "anyone", "waldo": "main", **fields}
    text = json.dumps(plan, indent=2) + "\n"
    return {f"series/{series}.yaml": text, f"series/{series}.yaml.sig": sign(text, key, joiner.SERIES_NAMESPACE)}


# A series that rolls itself: a signed plan, join requests, the early end mark, and the roll (ADR 0004).
class SeriesTest(World):
    def setUp(self):
        super().setUp()
        for identity in ("organizer", "carol", "mallory"):
            self.keys[identity] = os.path.join(self.tmp, identity + ".key")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.keys[identity]], check=True)
        self.base = {"model": "old", "url": "file:///s/x/alice/old", "model_sha256": "e" * 64, "files": {"model.safetensors": "e" * 64}}

    def public(self, identity):
        return public_key(self.keys[identity])

    def push(self, files, message="organizer"):
        seed = os.path.join(self.tmp, "seed")
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(seed, path)), exist_ok=True)
            with open(os.path.join(seed, path), "w") as file:
                file.write(text)
        git(seed, "add", ".")
        git(seed, "commit", "-q", "--allow-empty", "-m", message)
        git(seed, "pull", "-q", "--rebase", "origin", "main")
        git(seed, "push", "-q", "origin", "main")

    def plan(self, signer="organizer", **fields):
        self.push(signed_plan(self.keys[signer], "live", **fields))

    def request(self, identity, key=None):
        record = {"kind": "waldo-join-request", "schema": 1, "series": "live", "identity": identity, "key": self.public(key or identity),
                  "email": f"{identity}@waldo.invalid", "created_at": "2026-12-05T00:00:00Z"}
        text = json.dumps(record, indent=2) + "\n"
        return self.relay.request("live", text, sign(text, self.keys[key or identity], joiner.REQUEST_NAMESPACE))

    def segment(self, name, rounds="{pretrain: 2}"):
        extra = (f"  closers: 1\n  rounds: {rounds}\n  base: {{model: old, url: 'file:///s/x/alice/old', model_sha256: {'e' * 64}, "
                 f"files: {{model.safetensors: {'e' * 64}}}}}\n")
        self.add_run(name, {identity: self.keys[identity] for identity in ("alice", "bob")}, extra)
        self.relay.announce("live", f"runs/{name}")

    # A round's merge starts from the round before's (its model_sha256 is the round's number), round 0 from the run's base.
    def chained(self, run, round_number):
        if round_number:
            return f"{round_number - 1:x}" * 64
        seed = os.path.join(self.tmp, "seed")
        git(seed, "pull", "-q", "--rebase", "origin", "main")
        with open(os.path.join(seed, "runs", run, "run.yaml")) as file:
            base = joiner.join_block(file.read()).get("base")
        return base.get("model_sha256") if isinstance(base, dict) else None

    def merge(self, run, round_number, **fields):
        rounds = f"runs/{run}/rounds/round-{round_number:04d}"
        claim = {"kind": "waldo-join-claim", "schema": 1, "run": run, "round": round_number, "slot": "close-1", "attempt": 1, "identity": "alice"}
        merge = {"kind": "waldo-join-merge", "schema": 1, "run": run, "round": round_number, "identity": "alice", "model": f"m{round_number}",
                 "base_sha256": self.chained(run, round_number),
                 "url": f"file:///s/{run}/alice/m{round_number}", "model_sha256": f"{round_number:x}" * 64,
                 "files": {"model.safetensors": f"{round_number:x}" * 64}, **fields}
        files = {}
        for path, record in ((f"{rounds}/claims/close-1.yaml", claim), (f"{rounds}/merges/alice.yaml", merge)):
            text = json.dumps(record, indent=2) + "\n"
            files.update({path: text, path + ".sig": sign(text, self.keys["alice"])})
        self.push(files, f"round {round_number}")

    # The last decided round's packages and the two rounds' before it stay, for hand merges and a straggler's look back
    # (plans.md, "Keep the last two rounds"); once the segment is finished, its last two rounds' units and merges. A file
    # no record names yet, an upload ahead of its record, stays.
    def test_the_relay_keeps_the_last_decided_round_and_the_two_before_it(self):
        self.segment("live-1", rounds="{pretrain: 4}")
        rounds = "runs/live-1/rounds/round-{:04d}/submissions/u0-alice.yaml"
        for round_number in range(4):
            digest = f"{round_number + 4:x}" * 64
            record = {"kind": "waldo-join-submission", "schema": 1, "run": "live-1", "round": round_number, "unit": "u0", "identity": "alice",
                      "model": f"u0-{round_number}", "url": f"file:///s/live-1/alice/u0-{round_number}", "model_sha256": digest,
                      "files": {"model.safetensors": digest}}
            text = json.dumps(record, indent=2) + "\n"
            path = rounds.format(round_number)
            self.push({path: text, path + ".sig": sign(text, self.keys["alice"])})
        for round_number in range(4):
            self.merge("live-1", round_number, files={"model.safetensors": f"{round_number:x}" * 64, "config.json": "c" * 64})
        for digest in "01234567cef":
            with open(os.path.join(self.relay.packages.root, digest * 64), "w") as file:
                file.write("x" * 1000)
        left = lambda: "".join(sorted(name[0] for name in os.listdir(self.relay.packages.root) if name != "incoming"))
        with unittest.mock.patch("sys.stderr") as stderr:
            self.relay.rolls()
        self.assertEqual(left(), "123567cef", "round 0's, but the file the rounds after share")
        self.assertIn("live: pruned 2 package file(s), 2.0 kB", "".join(call.args[0] for call in stderr.write.call_args_list))
        self.relay.finish("live")
        with self.relay.lock:
            self.relay.prune()
        self.assertEqual(left(), "2367cef", "the finished segment's last two rounds, its base, and the upload")

    # A round closed by its deadline (round_minutes, waldo's join-build): one identity publishes the membership, claim slot
    # members-1, and the closers merge exactly those units. The relay takes the membership and a left-out unit's late
    # record like any other, and the round is decided by its closers' votes, whatever arrives after.
    def test_a_round_of_six_closed_by_its_deadline_with_four_is_decided(self):
        units = [f"u{index}" for index in range(6)]
        extra = (f"  closers: 1\n  round_minutes: 60\n  round_quorum: 4\n  rounds: {{pretrain: 2}}\n  units: {{{', '.join(f'{unit}: [repo-{unit}]' for unit in units)}}}\n"
                 f"  base: {{model: old, url: 'file:///s/x/alice/old', model_sha256: {'e' * 64}, files: {{model.safetensors: {'e' * 64}}}}}\n")
        self.add_run("live-1", {identity: self.keys[identity] for identity in ("alice", "bob")}, extra)
        self.relay.announce("live", "runs/live-1")
        rounds = "runs/live-1/rounds/round-0000"
        record = lambda kind, identity, **fields: {"kind": f"waldo-join-{kind}", "schema": 1, "run": "live-1", "round": 0, "identity": identity,
                                                   "created_at": "2026-12-26T10:00:00Z", **fields}
        accepted = [{"unit": unit, "identity": "alice", "model_sha256": f"{index + 1:x}" * 64} for index, unit in enumerate(units[:4])]
        posted = [(f"{rounds}/claims/members-1.yaml", record("claim", "alice", slot="members-1", attempt=1, stage="pre-training", units=units[:4])),
                  (f"{rounds}/claims/close-1.yaml", record("claim", "alice", slot="close-1", attempt=1, stage="pre-training")),
                  (f"{rounds}/merges/alice.yaml", record("merge", "alice", model="m0", model_sha256="0" * 64, base_sha256="e" * 64,
                                                         files={"model.safetensors": "0" * 64}, accepted=accepted,
                                                         dropped=[{"unit": unit} for unit in units[4:]])),
                  (f"{rounds}/submissions/u4-bob.yaml", record("submission", "bob", unit="u4", model="late", model_sha256="9" * 64,
                                                               files={"model.safetensors": "9" * 64}))]
        for path, fields in posted:
            text = json.dumps(fields, indent=2) + "\n"
            identity = fields["identity"]
            status, body = self.relay.submit(path, text, sign(text, self.keys[identity]), [f"{identity} <{identity}@waldo.invalid>"])
            self.assertEqual(status, 201, (path, body))
        self.flush()
        with self.relay.lock:
            self.relay.clone.fetch()
            records = self.relay.records("runs/live-1")
        block = joiner.join_block(self.relay.clone.text("runs/live-1/run.yaml"))
        self.assertEqual(joiner.decided(records, block, 0)["model_sha256"], "0" * 64, "the four the membership named, merged")
        self.assertEqual(joiner.last_decided(records, block), 0)

    # Join reads rounds in order and stops at the first undecided one, so a merge for a later round, such as one closer
    # holding two close slots of round 13, moves nothing on.
    def test_the_relay_prunes_only_up_to_the_last_of_the_unbroken_decided_rounds(self):
        self.segment("live-1", rounds="{pretrain: 50}")
        for round_number in (0, 1, 2, 3, 13):
            self.merge("live-1", round_number)
        for digest in ("0" * 64, "1" * 64, "2" * 64, "3" * 64):
            with open(os.path.join(self.relay.packages.root, digest), "w") as file:
                file.write("x")
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(sorted(name for name in os.listdir(self.relay.packages.root) if name != "incoming"), ["1" * 64, "2" * 64, "3" * 64],
                         "round 3's merge, the base round 4 trains on, and the two before it stay")

    # Join gives an identity one close slot of a round (ReadState's holds), so one closer holding close-1 and close-2
    # is one vote: round 1 isn't decided, and round 0's merge, the base it trains on, stays.
    def test_one_identity_holding_two_close_slots_is_one_vote(self):
        extra = (f"  closers: 2\n  rounds: {{pretrain: 50}}\n  base: {{model: old, url: 'file:///s/x/alice/old', model_sha256: {'e' * 64}, "
                 f"files: {{model.safetensors: {'e' * 64}}}}}\n")
        self.add_run("live-1", {identity: self.keys[identity] for identity in ("alice", "bob")}, extra)
        self.relay.announce("live", "runs/live-1")
        files = {}
        for round_number, slot, identity in ((0, "close-1", "alice"), (0, "close-2", "bob"), (1, "close-1", "alice"), (1, "close-2", "alice")):
            rounds = f"runs/live-1/rounds/round-{round_number:04d}"
            claim = {"kind": "waldo-join-claim", "schema": 1, "run": "live-1", "round": round_number, "slot": slot, "attempt": 1, "identity": identity}
            merge = {"kind": "waldo-join-merge", "schema": 1, "run": "live-1", "round": round_number, "identity": identity, "model": f"m{round_number}",
                     "base_sha256": f"{round_number - 1:x}" * 64 if round_number else "e" * 64, "model_sha256": f"{round_number:x}" * 64, "files": {"model.safetensors": f"{round_number:x}" * 64}}
            for path, record in ((f"{rounds}/claims/{slot}.yaml", claim), (f"{rounds}/merges/{identity}.yaml", merge)):
                text = json.dumps(record, indent=2) + "\n"
                files.update({path: text, path + ".sig": sign(text, self.keys[identity])})
        self.push(files)
        for digest in ("0" * 64, "1" * 64):
            with open(os.path.join(self.relay.packages.root, digest), "w") as file:
                file.write("x")
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(sorted(name for name in os.listdir(self.relay.packages.root) if name != "incoming"), ["0" * 64, "1" * 64],
                         "round 0's merge: join hasn't decided round 1, so round 1 still trains from it")

    # Join reads rounds in order, so a merge for the last round ahead of round 0's ends nothing.
    def test_a_merge_for_the_last_round_ahead_of_the_rounds_before_it_doesnt_end_the_segment(self):
        self.ladder([("r0", 10), ("r1", 10)])
        self.first_segment()
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": True})
        with unittest.mock.patch("builtins.print"), unittest.mock.patch("sys.stderr"):
            self.assertEqual(self.climbed()[:2], ("runs/live-1", "open"), "round 0 isn't decided: join is still on it")

    # A segment pushed but not yet announced builds on a round the relay may hold the last copy of.
    def test_the_relay_keeps_the_base_of_a_segment_not_yet_announced(self):
        self.segment("live-1", rounds="{pretrain: 50}")
        for round_number in range(5):
            self.merge("live-1", round_number)
        self.add_run("live-2", {"alice": self.keys["alice"]}, f"  base: {{model: m1, url: 'file:///s/live-1/alice/m1', model_sha256: {'1' * 64}, "
                                                              f"files: {{model.safetensors: {'1' * 64}}}}}\n")
        for digest in ("0" * 64, "1" * 64):
            with open(os.path.join(self.relay.packages.root, digest), "w") as file:
                file.write("x")
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(sorted(name for name in os.listdir(self.relay.packages.root) if name != "incoming"), ["1" * 64],
                         "round 1's merge, live-2's base, stays until live-2 is announced")

    # A segment finished in one series and running in another keeps what the running one needs.
    def test_a_segment_in_two_series_prunes_as_the_one_still_running(self):
        self.segment("live-1", rounds="{pretrain: 50}")
        self.relay.announce("other", "runs/live-1")
        for round_number in (0, 1, 2):
            self.merge("live-1", round_number)
        record = {"kind": "waldo-join-submission", "schema": 1, "run": "live-1", "round": 3, "unit": "u0", "identity": "alice",
                  "model": "u0-3", "url": "file:///s/live-1/alice/u0-3", "model_sha256": "5" * 64, "files": {"model.safetensors": "5" * 64}}
        text = json.dumps(record, indent=2) + "\n"
        path = "runs/live-1/rounds/round-0003/submissions/u0-alice.yaml"
        self.push({path: text, path + ".sig": sign(text, self.keys["alice"])})
        self.relay.finish("other")
        with open(os.path.join(self.relay.packages.root, "5" * 64), "w") as file:
            file.write("x")
        with unittest.mock.patch("sys.stderr"), unittest.mock.patch("builtins.print"):
            self.relay.rolls()
        self.assertIn("5" * 64, os.listdir(self.relay.packages.root), "round 3's submission: series live still runs live-1's round 3")

    # Pruning reads a segment's records again only once they, or its state, change.
    def test_prune_reads_a_segment_again_only_when_it_changes(self):
        self.segment("live-1", rounds="{pretrain: 50}")
        self.merge("live-1", 0)
        read = []
        records = self.relay.records
        with unittest.mock.patch.object(self.relay, "records", lambda run: read.append(run) or records(run)), unittest.mock.patch("sys.stderr"):
            for _ in range(2):
                with self.relay.lock:
                    self.relay.prune()
            self.merge("live-1", 1)
            with self.relay.lock:
                self.relay.clone.fetch()
                self.relay.prune()
        self.assertEqual(read, ["runs/live-1", "runs/live-1"], "once, then again after round 1's merge")

    # A finished segment keeps the merge it ended on, on the last rung the series' result, even when a straggler's merge
    # decides a round after it.
    def test_a_finished_segment_keeps_the_merge_it_ended_on(self):
        self.ladder([("r0", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": True})
        with unittest.mock.patch("builtins.print"):
            self.assertEqual(self.climbed(), ("runs/live-1", "finished", ("r0", 0)))
        self.merge("live-1", 2)
        for digest in ("1" * 64, "2" * 64):
            with open(os.path.join(self.relay.packages.root, digest), "w") as file:
                file.write("x")
        with self.relay.lock, unittest.mock.patch("sys.stderr"):
            self.relay.clone.fetch()
            self.relay.prune()
        self.assertEqual(sorted(name for name in os.listdir(self.relay.packages.root) if name != "incoming"), ["1" * 64],
                         "round 1's merge passed the last rung's gate: the series' result")

    def flush(self):
        with self.relay.lock:
            self.relay.flush()

    def test_a_join_request_is_checked_and_committed_with_its_sign_off(self):
        self.segment("live-1")
        self.assertEqual(self.request("carol")[0], 404, "no plan, no requests")
        self.plan()
        self.assertEqual(self.request("carol"), (201, {"accepted": "series/live/requests/carol.yaml"}))
        self.assertEqual(self.request("carol")[0], 201, "the same request again")
        self.assertEqual(self.request("carol", key="mallory")[0], 409, "queued under another key")
        self.assertEqual(self.request("alice", key="mallory")[0], 409, "the segment lists alice with another key")
        self.assertEqual(self.request("alice")[0], 201, "already in")
        record = json.dumps({"kind": "waldo-join-request", "series": "live", "identity": "dave", "key": self.public("carol"),
                             "email": "d@x", "created_at": "now"})
        self.assertEqual(self.relay.request("live", record, sign(record, self.keys["mallory"], joiner.REQUEST_NAMESPACE))[0], 422)
        self.flush()
        self.assertIsNotNone(self.relay.clone.text("series/live/requests/carol.yaml.sig"))
        self.assertIn("Signed-off-by: carol <carol@waldo.invalid>", self.relay.clone.git("log", "-1", "--format=%B", "origin/main"))
        self.assertEqual(self.relay.clone.git("log", "-1", "--format=%s", "origin/main").strip(), "live: carol signed up")
        self.assertEqual(self.request("carol", key="mallory")[0], 409, "committed under another key")
        self.plan(admit=[self.public("bob")])
        status, body = self.request("mallory")
        self.assertEqual((status, self.public("mallory") in body["error"]), (403, True), "the allowlist says which key to send")
        self.plan(signer="mallory")
        self.assertEqual(self.request("mallory")[0], 404, "a plan by another organizer key is refused")

    def test_a_newcomer_ends_the_segment_after_the_round_in_flight(self):
        self.segment("live-1")
        self.plan(prompts=["def hello():"], mode="raw")
        planned = git(os.path.join(self.tmp, "seed"), "rev-parse", "HEAD").stdout.strip()
        self.merge("live-1", 0)
        with self.relay.lock:
            self.relay.clone.fetch()
            self.assertIsNone(self.relay.roll("live"), "round 1 is still to come")
        self.request("carol")
        self.flush()
        self.relay.rolls()
        page = self.relay.page("live")
        self.assertEqual(page["run"], "runs/live-2")
        text = self.relay.clone.text("runs/live-2/run.yaml")
        block = joiner.join_block(text)
        self.assertEqual(list(joiner.identity_keys(block)), ["alice", "bob", "carol"])
        self.assertEqual(block["base"]["model"], "m0")
        self.assertTrue(text.startswith("# live-2: rolled by the relay from runs/live-1/rounds/round-0000/merges/alice.yaml\n"))
        self.assertEqual(joiner.sidecar(self.relay.clone.text("runs/live-2/waldo-join.yaml")),
                         {"waldo": "a" * 40, "prompts": ["def hello():"], "mode": "raw", "provider": None})
        message = self.relay.clone.git("log", "-1", "--format=%B", "origin/main")
        self.assertTrue(message.startswith("live-2: rolled from live-1, round 0; carol joined\n"), message)
        self.assertIn("Ended early, after round 0, for carol.", message)
        self.assertIn("Admitted: carol, series/live/requests/carol.yaml", message)
        self.assertIn(f"The plan: series/live.yaml at {planned[:12]}.", message, "the plan's own commit, not the branch's tip")

    def test_a_segment_rolls_on_its_last_round_and_not_when_paused(self):
        self.segment("live-1", rounds="{pretrain: 1}")
        self.plan(paused=True)
        self.merge("live-1", 0)
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1", "paused")
        self.plan(drop=["bob"])
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")
        self.assertEqual(list(joiner.identity_keys(joiner.join_block(self.relay.clone.text("runs/live-2/run.yaml")))), ["alice"])
        self.assertEqual(self.relay.clone.git("log", "-1", "--format=%B", "origin/main").split("\n")[0], "live-2: rolled from live-1, round 0")

    # An arm or a fine-tuning run has no plan to roll it, so once the segment after it is announced it ends by its rounds:
    # finished, as `relay.py finish` would, and ended.yaml follows, once its last round is decided and not before.
    def test_a_segment_without_a_plan_finishes_by_its_rounds_for_the_next(self):
        self.segment("live-1")
        self.segment("live-2")
        self.merge("live-1", 0)
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1", "round 1 of 2 is still to come")
        self.merge("live-1", 1)
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")
        self.assertIsNotNone(self.relay.clone.text(f"runs/live-1/{joiner.ENDED}"))

    # A finish from the command line, with the serving relay finishing the same segment by its rounds between the
    # finish's read and its write (two processes, one database): the next segment stays open.
    def test_a_finish_racing_the_relays_own_finish_leaves_the_next_open(self):
        self.segment("live-1")
        self.segment("live-2")
        self.merge("live-1", 0)
        self.merge("live-1", 1)
        command_line, read = relay.Relay(self.relay.clone, self.relay.committer, self.relay.database, head=lambda: "a" * 40), relay.Relay.segments

        def racing(self_, series, db=None):
            answer = read(self_, series, db)
            if self_ is command_line:
                with unittest.mock.patch("sys.stderr"):
                    self.relay.rolls()
            return answer
        with unittest.mock.patch.object(relay.Relay, "segments", racing), self.assertRaisesRegex(ValueError, "runs/live-1 is already finished"):
            command_line.finish("live", "runs/live-1")
        self.assertEqual(dict(self.relay.db.execute("SELECT run, state FROM segments WHERE series = 'live'").fetchall()),
                         {"runs/live-1": "finished", "runs/live-2": "open"})

    # With nothing after it, it stays open: a plan pushed later rolls it ("A series can roll itself instead").
    def test_a_segment_without_a_plan_or_a_next_stays_for_a_plan_to_roll(self):
        self.segment("live-1")
        self.merge("live-1", 0)
        self.merge("live-1", 1)
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["state"], "open")
        self.plan()
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")

    # Its rounds shortened after they began (the README says start a new segment instead): not finished by the edited file,
    # which would have prune take the newest merge.
    def test_an_edited_segment_isnt_finished_by_its_edited_rounds(self):
        self.segment("live-1", rounds="{pretrain: 4}")
        self.segment("live-2")
        for round_number in range(3):
            self.merge("live-1", round_number)
        with self.relay.lock:
            self.relay.clone.fetch()
        text = self.relay.clone.text("runs/live-1/run.yaml")
        self.push({"runs/live-1/run.yaml": text.replace("pretrain: 4", "pretrain: 2")}, "shorten")
        with unittest.mock.patch("sys.stderr", io.StringIO()) as errors:
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1")
        self.assertIn("live: not finishing runs/live-1 by its rounds: its run.yaml or a file beside it changed after they began; "
                      "relay.py finish live runs/live-1 ends it", errors.getvalue())

    # A segment announced with its last round already decided rolls on the next pass, not after some later commit.
    def test_a_segment_announced_after_the_relay_looked_rolls_at_once(self):
        self.plan()
        self.push({"runs/live-1/run.yaml": self.body()})
        self.merge("live-1", 0)
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.relay.announce("live", "runs/live-1")
        with unittest.mock.patch("sys.stderr"):
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")

    def test_a_batchs_subject_names_who_signed_up(self):
        requests = [f"series/live/requests/{name}.yaml" for name in ("carol", "danny", "erin", "fay", "gus", "hal")]
        record = "runs/live-1/rounds/round-0000/claims/py-a-1.yaml"
        self.assertEqual(relay.subject([requests[0]]), "live: carol signed up")
        self.assertEqual(relay.subject([requests[0], record, requests[1], record]), "live: carol and danny signed up; 2 record(s)")
        self.assertEqual(relay.subject(requests + [record]), "live: carol, danny, erin and 3 others signed up; 1 record(s)")
        self.assertEqual(relay.subject([record] * 4), "waldo-join: 4 record(s)")

    def raw_segment(self, name, body):
        self.push({f"runs/{name}/run.yaml": body})
        self.relay.announce("live", f"runs/{name}")

    def body(self, extra=""):
        return (f"join:\n  name: live-1\n  closers: 1\n  rounds: {{pretrain: 1}}\n{extra}  base: {{model: old, url: 'file:///s/x/alice/old', "
                f"model_sha256: {'e' * 64}, files: {{model.safetensors: {'e' * 64}}}}}\n  identities:\n"
                f"    alice:\n      key: {self.public('alice')}\n\n    # bob, from the second segment\n    bob:\n      key: {self.public('bob')}\n")

    def rolled(self, round_number, **fields):
        with self.relay.lock:
            self.relay.clone.fetch()
        plan = json.loads(signed_plan(self.keys["organizer"], "live", **fields)["series/live.yaml"])
        return joiner.rolled("runs/live-1", self.relay.clone.text("runs/live-1/run.yaml"), None, self.relay.records("runs/live-1"), plan,
                             self.relay.requests("live"), round_number, "a" * 40, read=self.relay.clone.text)

    # Walk once (waldo's join-build): each pretraining unit walks its data once, in one order, by its pins.yaml. A new segment
    # is a new run, whose walk starts again, so the segment after takes its own seed, a fresh order (the user, 2026-12-26):
    # `walk` and its pins go on, and `seed:` naming another run, which suits an experiment arm, doesn't. A reader derives the same.
    def test_a_walk_once_segment_rolls_with_its_pins_and_its_own_seed(self):
        pins = "pretrain: {u0: " + "b" * 64 + "}\n"
        self.push({"runs/live-1/pins.yaml": pins})
        self.raw_segment("live-1", self.body("  walk: once\n  pins: pins.yaml\n  seed: arm-0\n"))
        self.plan()
        self.merge("live-1", 0)
        self.relay.rolls()
        written = self.relay.clone.text("runs/live-2/run.yaml") or ""
        block = joiner.join_block(written)
        self.assertEqual((block.get("walk"), block.get("pins"), block.get("seed")), ("once", "pins.yaml", None), written)
        self.assertEqual(self.relay.clone.text("runs/live-2/pins.yaml"), pins, "the same units, so the same pins")
        derived = self.rolled(0)
        self.assertEqual((derived[1], derived[6]), (written, {"runs/live-2/pins.yaml": pins}), "a reader's re-derivation")

    def test_next_and_branch_carry_a_walk_once_segments_pins_and_only_branch_its_seed(self):
        pins = "pretrain: {u0: " + "b" * 64 + "}\n"
        self.push({"runs/live-1/pins.yaml": pins})
        self.raw_segment("live-1", self.body("  walk: once\n  pins: pins.yaml\n  seed: arm-0\n"))
        self.merge("live-1", 0)
        path = "runs/live-1/rounds/round-0000/merges/alice.yaml"
        _, text, _, _, files = self.relay.following("live", path, "a" * 40)
        self.assertEqual((joiner.join_block(text).get("seed"), files), (None, {"pins.yaml": pins}), "the series going on")
        _, text, _, _, files = self.relay.branch("arms", path, "a" * 40, "arm-b1")
        self.assertEqual((joiner.join_block(text).get("seed"), files), ("arm-0", {"pins.yaml": pins}), "an arm keeps what it compares by")

    # An arm keeps its source's seed and settings, so comments naming the source still say true things; only the header an
    # earlier next or branch wrote goes. The series going on drops both: they described the segment before.
    def test_branch_keeps_the_comments_next_drops(self):
        header = "# live-1: written by relay.py next from runs/live-0/rounds/round-0001/merges/alice.yaml\n"
        kept = "  # seed: live-1's, so each arm sees live-1's records in its order\n"
        self.raw_segment("live-1", header + self.body(kept + "  seed: arm-0\n"))
        self.merge("live-1", 0)
        path = "runs/live-1/rounds/round-0000/merges/alice.yaml"
        _, text, _, _, _ = self.relay.branch("arms", path, "a" * 40, "arm-b1")
        self.assertIn(kept, text)
        self.assertNotIn(header, text)
        _, text, _, _, _ = self.relay.following("live", path, "a" * 40)
        self.assertNotIn(kept, text)
        self.assertNotIn(header, text)

    # Join needs pins to walk once, so every identity walks the same corpus: a segment without them can't start.
    def test_a_walk_once_segment_without_its_pins_isnt_announced(self):
        self.push({"runs/live-1/run.yaml": self.body("  walk: once\n  pins: pins.yaml\n")})
        with self.assertRaisesRegex(ValueError, "walks once without pins.yaml beside it"):
            self.relay.announce("live", "runs/live-1")
        self.push({"runs/live-2/run.yaml": self.body("  walk: once\n").replace("live-1", "live-2")})
        with self.assertRaisesRegex(ValueError, "walks once without pins"):
            self.relay.announce("live", "runs/live-2")

    # With `store: huggingface` (waldo's join-build), every identity names its Hugging Face account, `hf:`, which join
    # requires; a roll keeps each. A join request carries no account yet, so a newcomer waits rather than end a segment
    # into one join refuses.
    def test_a_hugging_face_segment_rolls_with_its_identities_accounts_and_leaves_newcomers_waiting(self):
        body = self.body("  store: huggingface\n").replace(f"key: {self.public('alice')}\n", f"key: {self.public('alice')}\n      hf: alice-hf\n")
        body = body.replace(f"key: {self.public('bob')}\n", f"key: {self.public('bob')}\n      hf: bob-hf\n")
        self.raw_segment("live-1", body)
        self.plan()
        self.request("carol")
        self.flush()
        self.merge("live-1", 0)
        self.relay.rolls()
        written = self.relay.clone.text("runs/live-2/run.yaml") or ""
        identities = relay.yaml.load(written, Loader=relay.Unique)["join"]["identities"]
        self.assertEqual(identities, {"alice": {"key": self.public("alice"), "hf": "alice-hf"}, "bob": {"key": self.public("bob"), "hf": "bob-hf"}},
                         written)
        derived = self.rolled(0)
        self.assertEqual(derived[1], written, "a reader's re-derivation")

    # The newcomer who waits doesn't mark the segment to end early either, or every round would stop for it.
    def test_a_newcomer_waiting_on_a_hugging_face_segment_doesnt_mark_it_to_end_early(self):
        self.raw_segment("live-1", self.body("  store: huggingface\n").replace("{pretrain: 1}", "{pretrain: 3}"))
        self.plan()
        self.request("carol")
        self.flush()
        self.relay.rolls()
        self.assertIsNone(self.relay.page("live")["ends_after"])

    # A ladder climbing into a rung whose template uses a huggingface store: its newcomers wait, and an identity without
    # an account can't be listed, so the relay says why and the organizer writes that segment.
    def test_a_ladder_climbing_into_a_hugging_face_rung_without_accounts_doesnt_roll(self):
        self.TEMPLATE = self.TEMPLATE.replace("  closers: 1\n", "  closers: 1\n  store: {rung}\n")  # rungs named for their stores
        self.ladder([("file", 10), ("huggingface", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": True})
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1")
        self.assertEqual(self.relay.said["live"], "not rolling runs/live-1: rung huggingface's template uses a huggingface store, "
                                                  "and alice has no hf:; write its segment by hand")
        clone = self.relay.clone
        self.assertIsNone(joiner.rolled("runs/live-1", clone.text("runs/live-1/run.yaml"), clone.text("runs/live-1/waldo-join.yaml"),
                                        self.relay.records("runs/live-1"), json.loads(clone.text("series/live.yaml")), self.relay.requests("live"),
                                        1, "a" * 40, read=clone.text), "a reader doesn't roll it either")

    # A rung's template names the files beside it that join reads, and the plan pins each: a walk-once rung without its
    # pins would roll into a segment join refuses.
    def test_a_rung_naming_a_file_its_plan_doesnt_pin_is_refused(self):
        template = self.TEMPLATE.format(rung="r1").replace("  closers: 1\n", "  closers: 1\n  walk: once\n  pins: pins.yaml\n")
        read = {"series/live/r1/run.yaml": template, "series/live/r1/pins.yaml": "pins\n"}.get
        step = {"rung": "r1", "template": {"path": "series/live/r1/run.yaml", "sha256": sha(template)}, "files": {}}
        with self.assertRaisesRegex(ValueError, "series/live/r1/run.yaml names a file beside it that the plan doesn't pin with it"):
            joiner.rung_files(step, read)
        step["files"] = {"pins.yaml": sha("pins\n")}
        self.assertEqual(joiner.rung_files(step, read), (template, {"pins.yaml": "pins\n"}))

    # A rung whose template uses a huggingface store can't get its identities' accounts from join requests: start refuses it.
    def test_a_hugging_face_rungs_first_segment_is_written_by_hand(self):
        self.TEMPLATE = self.TEMPLATE.replace("  closers: 1\n", "  closers: 1\n  store: huggingface\n")
        self.ladder([("r0", 10)])
        with self.assertRaisesRegex(ValueError, "rung r0's template uses a huggingface store, whose identities need hf:"):
            self.first_segment()

    def test_a_request_names_one_new_identity_with_an_email_fit_for_a_sign_off(self):
        self.segment("live-1")
        self.plan()
        record = {"kind": "waldo-join-request", "schema": 1, "series": "live", "identity": "carol", "key": self.public("carol"),
                  "email": "c\u0000@x", "created_at": "now"}
        text = json.dumps(record) + "\n"
        self.assertEqual(self.relay.request("live", text, sign(text, self.keys["carol"], joiner.REQUEST_NAMESPACE))[0], 422)
        self.assertEqual(self.request("carol")[0], 201)
        self.assertEqual(self.request("dave", key="carol")[0], 409, "one identity a key")
        self.flush()
        self.plan(drop=["bob"])
        self.assertEqual(self.request("bob", key="mallory")[0], 409, "a dropped name stays its key's")

    def test_an_older_plan_put_back_is_refused(self):
        self.segment("live-1")
        old = signed_plan(self.keys["organizer"], "live")
        self.push(old)
        self.plan(version=2, admit=[self.public("bob")])
        self.assertEqual(self.request("mallory")[0], 403)
        self.push(old, "put back")
        self.assertEqual(self.request("mallory")[0], 404)

    def test_a_blank_line_or_comment_inside_identities_still_drops_and_rolls(self):
        self.raw_segment("live-1", self.body())
        self.plan(drop=["bob"])
        self.merge("live-1", 0)
        self.relay.rolls()
        written = self.relay.clone.text("runs/live-2/run.yaml")
        self.assertEqual(list(joiner.identity_keys(joiner.join_block(written))), ["alice"], written)

    # A plan's `own` lists the organizer's own identities' keys; a segment with anyone else in it runs two replicas a unit,
    # so an outsider's units have one to agree with (ADR 0004). The relay writes it and a reader re-derives the same.
    def test_an_outsiders_arrival_writes_two_replicas_and_a_reader_derives_the_same(self):
        self.segment("live-1")
        own = [self.public("alice"), self.public("bob")]
        self.plan(own=own)
        self.merge("live-1", 0)
        self.request("carol")
        self.flush()
        self.relay.rolls()
        written = self.relay.clone.text("runs/live-2/run.yaml")
        self.assertEqual(joiner.join_block(written).get("replicas"), "2", written)
        self.assertEqual(self.rolled(0, own=own)[1], written, "a reader's re-derivation")

    # The run file is YAML, so `replicas` spelled any way YAML reads is the one replaced, not a second one beside it.
    def test_replicas_spelled_any_way_is_replaced(self):
        for spelling in ("replicas : 1", '"replicas": 1', "'replicas': 1"):
            with self.subTest(spelling):
                self.tearDown()
                self.setUp()
                self.raw_segment("live-1", self.body(f"  {spelling}\n"))
                own = [self.public("alice"), self.public("bob")]
                self.plan(own=own)
                self.merge("live-1", 0)
                self.request("carol")
                self.flush()
                with unittest.mock.patch("builtins.print"):
                    self.relay.rolls()
                written = self.relay.clone.text("runs/live-2/run.yaml") or ""
                self.assertEqual(joiner.join_block(written).get("replicas"), "2", written)
                self.assertEqual(self.rolled(0, own=own)[1], written, "a reader's re-derivation")

    def test_an_own_newcomer_leaves_replicas_as_they_were(self):
        self.assertNotIn("replicas", self.rolled_for_carol(own=[self.public(name) for name in ("alice", "bob", "carol")]))

    def test_a_plan_without_own_leaves_replicas_as_they_were(self):
        self.assertNotIn("replicas", self.rolled_for_carol())

    def rolled_for_carol(self, **fields):
        self.segment("live-1")
        self.plan(**fields)
        self.merge("live-1", 0)
        self.request("carol")
        self.flush()
        self.relay.rolls()
        return joiner.join_block(self.relay.clone.text("runs/live-2/run.yaml"))

    def test_an_outsider_leaves_more_replicas_than_two_as_they_were(self):
        self.raw_segment("live-1", self.body("  replicas: 3\n"))
        own = [self.public("alice"), self.public("bob")]
        self.plan(own=own)
        self.merge("live-1", 0)
        self.request("carol")
        self.flush()
        self.relay.rolls()
        written = self.relay.clone.text("runs/live-2/run.yaml")
        self.assertEqual(joiner.join_block(written).get("replicas"), "3", written)
        self.assertEqual(self.rolled(0, own=own)[1], written, "a reader's re-derivation")

    def test_a_plan_whose_own_isnt_a_list_of_keys_is_refused(self):
        for own in ("anyone", [self.public("alice"), "not a key"], self.public("alice")):
            files = signed_plan(self.keys["organizer"], "live", own=own)
            plan, why = joiner.series_plan(files["series/live.yaml"], files["series/live.yaml.sig"], "live")
            self.assertIsNone(plan, own)
            self.assertIn("own", why)

    def test_an_early_end_keeps_every_decided_round_and_every_gate(self):
        self.segment("live-1", rounds="{pretrain: 3}")
        self.plan()
        for round_number in range(3):
            self.merge("live-1", round_number)
        self.request("carol")
        self.flush()
        self.assertIsNone(self.rolled(0), "round 2 is decided too")
        self.assertIsNone(self.rolled(2, paused=True), "paused")
        self.assertEqual(self.rolled(2)[0], "runs/live-2")

    def test_an_early_end_never_takes_a_merge_its_gate_refused(self):
        self.raw_segment("live-1", self.body("  gates:\n    - after: pretrain\n      extra_rounds: 2\n"))
        self.plan()
        self.merge("live-1", 0)
        path = "runs/live-1/rounds/round-0000/merges/alice.yaml"
        with open(os.path.join(self.tmp, "seed", path)) as file:
            record = {**json.loads(file.read()), "gate": {"passed": False}}
        text = json.dumps(record, indent=2) + "\n"
        self.push({path: text, path + ".sig": sign(text, self.keys["alice"])})
        self.request("carol")
        self.flush()
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1")

    def test_an_end_mark_whose_newcomer_is_dropped_clears_and_the_segment_runs_on(self):
        self.segment("live-1", rounds="{pretrain: 3}")
        self.plan()
        self.request("carol")
        self.flush()
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["ends_after"], 0, "marked while round 0 trains")
        self.plan(drop=["carol"])
        self.merge("live-1", 0)
        self.relay.rolls()
        self.assertEqual((self.relay.page("live")["run"], self.relay.page("live")["ends_after"]), ("runs/live-1", None))

    def test_a_roll_that_landed_before_the_relay_stopped_is_announced(self):
        self.segment("live-1", rounds="{pretrain: 1}")
        self.plan()
        self.merge("live-1", 0)
        run, text, sidecar = self.rolled(0)[:3]
        self.relay.committer.commit({f"{run}/run.yaml": text, f"{run}/waldo-join.yaml": sidecar}, "the relay stopped here")
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")

    def test_a_record_is_counted_only_at_its_own_path(self):
        self.segment("live-1", rounds="{pretrain: 1}")
        self.plan()
        self.merge("live-1", 0)
        path = "runs/live-1/rounds/round-0000/merges/zz.yaml"
        with open(os.path.join(self.tmp, "seed", "runs/live-1/rounds/round-0000/merges/alice.yaml")) as file:
            record = {**json.loads(file.read()), "run": "elsewhere", "model": "replayed"}
        text = json.dumps(record, indent=2) + "\n"
        self.push({path: text, path + ".sig": sign(text, self.keys["alice"])})
        reader = object.__new__(joiner.Joiner)
        reader.verified = set()
        with self.relay.lock:
            self.relay.clone.fetch()
        block = joiner.join_block(self.relay.clone.text("runs/live-1/run.yaml"))
        counted = reader.records(self.relay.clone.directory, "runs/live-1", block, "origin/main")[0]
        self.assertEqual([record.get("model") for record in counted if record["kind"] == "waldo-join-merge"], ["m0"])

    def test_a_segment_its_gate_stopped_doesnt_roll(self):
        self.raw_segment("live-1", self.body("  gates:\n    - after: pretrain\n      heldout_loss_at_most: 0.5\n"))
        self.plan()
        self.merge("live-1", 0, gate={"passed": False})
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1")

    def test_a_roll_waits_when_the_branch_moves_under_it_and_looks_again_only_when_it_moves(self):
        self.segment("live-1", rounds="{pretrain: 1}")
        self.plan()
        self.merge("live-1", 0)
        commit, calls = self.relay.committer.commit, []
        self.relay.committer.commit = lambda *args, **kwargs: (calls.append(1), len(calls) == 1 and self.push({"x": "moved"}), commit(*args, **kwargs))[2]
        with unittest.mock.patch("builtins.print"):
            self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1", "the branch moved")
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")
        self.relay.rolls()  # its own roll moved the tip
        looked = []
        self.relay.roll = lambda *args: looked.append(args)
        self.relay.rolls()
        self.assertEqual(looked, [], "nothing landed since")

    def test_a_record_past_the_end_mark_is_refused(self):
        self.segment("live-1", rounds="{pretrain: 3}")
        self.plan()
        with self.relay.lock:
            self.relay.db.execute("UPDATE segments SET ends_after = 0")
        claim = {"kind": "waldo-join-claim", "schema": 1, "run": "live-1", "round": 1, "slot": "close-1", "attempt": 1, "identity": "alice"}
        text = json.dumps(claim, indent=2) + "\n"
        status, answer = self.relay.submit("runs/live-1/rounds/round-0001/claims/close-1.yaml", text, sign(text, self.keys["alice"]),
                                           ("alice <alice@waldo.invalid>",))
        self.assertEqual((status, answer["error"]), (422, "runs/live-1 ends after round 0, for a newcomer; update waldo-join"))

    # An edit to a segment's run file once its rounds began would start join afresh under another pin, while the relay and
    # waldo-join still count the old rounds: the relay takes no more of its records and won't roll it. Its sidecar may change.
    def test_a_segment_edited_after_its_rounds_began_is_refused(self):
        self.segment("live-1", rounds="{pretrain: 3}")
        self.plan()
        self.merge("live-1", 0)
        self.push({"runs/live-1/waldo-join.yaml": "prompts: [hi]\n"})

        def claim(round_number):
            text = json.dumps({"kind": "waldo-join-claim", "schema": 1, "run": "live-1", "round": round_number, "slot": "close-1",
                               "attempt": 1, "identity": "alice"}, indent=2) + "\n"
            return self.relay.submit(f"runs/live-1/rounds/round-{round_number:04d}/claims/close-1.yaml", text, sign(text, self.keys["alice"]),
                                     ["alice <alice@waldo.invalid>"])

        status, answer = claim(1)
        self.assertEqual(status, 201, answer)
        self.flush()
        self.push({"runs/live-1/run.yaml": self.relay.clone.text("runs/live-1/run.yaml").replace("pretrain: 3", "pretrain: 2")})
        self.assertEqual(claim(2), (422, {"error": "runs/live-1/run.yaml or a file beside it changed after its rounds began; "
                                                    "start a new segment instead"}))
        self.merge("live-1", 1)
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-1", "not rolled")

    def test_a_queue_from_before_series_plans_gains_the_end_mark(self):
        database = os.path.join(self.tmp, "old.sqlite")
        old = sqlite3.connect(database)
        old.execute("CREATE TABLE segments (series TEXT, number INTEGER, run TEXT, state TEXT, PRIMARY KEY (series, number))")
        old.execute("INSERT INTO segments VALUES ('live', 1, 'runs/live-1', 'open')")
        old.commit()
        old.close()
        upgraded = relay.Relay(self.relay.clone, self.relay.committer, database, head=lambda: "a" * 40)
        self.assertIsNone(upgraded.page("live")["ends_after"])


    # A ladder of rungs (ADR 0006): each a template and its files under series/live/<rung>/, pinned by sha256 in the plan.
    TEMPLATE = ("kind: waldo-model-compose\n# rung {rung}\njoin:\n  closers: 1\n  rounds: {{pretrain: 1}}\n"
                "  gates:\n    - after: pretrain\n      heldout_loss_at_most:\n        u0: 1.5\n      extra_rounds: 0\n")

    # Two units of 100 tokens a round, its gate after a pretrain stage of 4: 800 tokens, as gate_tokens names it.
    TOKENS = ("kind: waldo-model-compose\n# rung {rung}\njoin:\n  closers: 1\n  rounds: {{pretrain: 4, tokens_per_round: 100}}\n"
              "  units:\n    u0: {{sources: [a]}}\n    u1: {{sources: [b]}}\n"
              "  gates:\n    - after: pretrain\n      heldout_loss_at_most:\n        u0: 1.5\n      extra_rounds: 0\n")
    ACCEPTED = [{"unit": "u0", "identity": "alice", "model_sha256": "a" * 64}, {"unit": "u1", "identity": "alice", "model_sha256": "b" * 64}]

    def ladder(self, rungs, version=1, files=None, each=None, **fields):
        pushed, ladder = {}, []
        for rung, rounds in rungs:
            template = self.TEMPLATE.format(rung=rung)
            kept = {"tokenizer.json": json.dumps({"rung": rung}) + "\n"} if files is None else files.get(rung, {})
            pushed[f"series/live/{rung}/run.yaml"] = template
            pushed.update((f"series/live/{rung}/{name}", text) for name, text in kept.items())
            step = {"rung": rung, "template": {"path": f"series/live/{rung}/run.yaml", "sha256": sha(template)},
                    "files": {name: sha(text) for name, text in kept.items()}, **({} if "budget_tokens" in (each or {}) else {"rounds": rounds}), **(each or {})}
            ladder.append(step)
        self.push(pushed, "templates")
        self.plan(ladder=ladder, version=version, **fields)

    def first_segment(self, name="live-1"):
        with self.relay.lock:
            self.relay.clone.fetch()
        run, text, sidecar, files = self.relay.start("live", name, {"alice": self.public("alice")}, "a" * 40)
        self.push({f"{run}/run.yaml": text, f"{run}/waldo-join.yaml": sidecar, **files})
        self.relay.announce("live", run)
        return text, sidecar

    def climbed(self, run="live-1"):
        self.relay.rolls()
        page = self.relay.page("live")
        return page["run"], page["state"], joiner.place(self.relay.clone.text(f"{page['run']}/waldo-join.yaml"))

    def test_the_first_segment_is_written_from_the_first_rungs_template(self):
        self.ladder([("r0", 10), ("r1", 10)])
        self.request("carol")
        self.flush()
        text, sidecar = self.first_segment()
        block = joiner.join_block(text)
        self.assertEqual((block["name"], block.get("base"), list(joiner.identity_keys(block))), ("live-1", None, ["alice", "carol"]))
        self.assertTrue(text.startswith("# live-1: written by relay.py start from rung r0 of series/live.yaml\n"), text)
        self.assertEqual(joiner.place(sidecar), ("r0", 0))
        self.assertEqual(self.relay.clone.text("runs/live-1/tokenizer.json"), '{"rung": "r0"}\n')
        self.assertEqual(self.relay.page("live")["rung"], "r0")

    def test_a_first_segment_with_an_outsider_in_it_runs_two_replicas(self):
        self.ladder([("r0", 10)], own=[self.public("alice")])
        self.request("carol")
        self.flush()
        text, _ = self.first_segment()
        self.assertEqual(joiner.join_block(text).get("replicas"), "2", text)

    def test_a_rung_whose_gate_passes_climbs_to_the_next_from_the_passing_merge(self):
        self.ladder([("r0", 10), ("r1", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": True})
        self.assertEqual(self.climbed(), ("runs/live-2", "open", ("r1", 0)))
        text = self.relay.clone.text("runs/live-2/run.yaml")
        self.assertTrue(text.startswith("# live-2: rolled by the relay from runs/live-1/rounds/round-0001/merges/alice.yaml\nkind: waldo-model-compose\n"
                                        "# rung r1\njoin:\n  name: live-2\n  base:\n"), text)
        self.assertEqual(joiner.join_block(text)["base"]["model"], "m1")
        self.assertEqual(self.relay.clone.text("runs/live-2/tokenizer.json"), '{"rung": "r1"}\n')
        message = self.relay.clone.git("log", "-1", "--format=%B", "origin/main")
        self.assertIn("The rung: r1, after r0's gate passed.", message)

    def test_a_rung_whose_gate_fails_rolls_again_and_counts_its_rounds(self):
        self.ladder([("r0", 10), ("r1", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": False})
        self.assertEqual(self.climbed(), ("runs/live-2", "open", ("r0", 2)))
        self.assertEqual(self.relay.clone.text("runs/live-2/tokenizer.json"), '{"rung": "r0"}\n')
        self.assertIn("The rung: r0 again, 2 of its 10 rounds spent.", self.relay.clone.git("log", "-1", "--format=%B", "origin/main"))
        self.merge("live-2", 0, gate={"after": "pretrain", "passed": True})
        self.assertEqual(self.climbed(), ("runs/live-3", "open", ("r1", 0)))

    def test_a_rung_that_spends_its_budget_waits_for_a_new_plan(self):
        self.ladder([("r0", 2), ("r1", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": False})
        with unittest.mock.patch("builtins.print") as printed:
            self.assertEqual(self.climbed(), ("runs/live-1", "open", ("r0", 0)))
        self.assertIn("rung r0 spent 2 of its 2 rounds without passing; waiting for a new plan", str(printed.call_args_list))
        self.ladder([("r0", 4), ("r1", 10)], version=2)
        self.assertEqual(self.climbed(), ("runs/live-2", "open", ("r0", 2)))

    def test_passing_the_last_rung_finishes_the_series(self):
        self.ladder([("r0", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": True})
        with unittest.mock.patch("builtins.print") as printed:
            self.assertEqual(self.climbed(), ("runs/live-1", "finished", ("r0", 0)))
        self.assertIn("passed rung r0, the last; the series is done", str(printed.call_args_list))

    def test_a_newcomer_ends_a_rungs_segment_early_and_it_rolls_the_same_rung(self):
        self.ladder([("r0", 10), ("r1", 10)], early=1)
        self.first_segment()
        self.merge("live-1", 0)
        self.request("carol")
        self.flush()
        self.assertEqual(self.climbed(), ("runs/live-2", "open", ("r0", 1)))
        self.assertIn("carol", joiner.identity_keys(joiner.join_block(self.relay.clone.text("runs/live-2/run.yaml"))))

    # A rung's template names no replicas; an outsider's arrival writes two into the segment rolled from it.
    def test_an_outsider_ending_a_rungs_segment_early_rolls_it_with_two_replicas(self):
        self.ladder([("r0", 10), ("r1", 10)], early=1, own=[self.public("alice")])
        self.first_segment()
        self.merge("live-1", 0)
        self.request("carol")
        self.flush()
        self.assertEqual(self.climbed(), ("runs/live-2", "open", ("r0", 1)))
        self.assertEqual(joiner.join_block(self.relay.clone.text("runs/live-2/run.yaml")).get("replicas"), "2")

    # Steady arrivals end every segment early, after `early` rounds; with gate_tokens, each next segment's pretrain stage is
    # what's left of the rung's 800 tokens, so the gate still comes once the rung has trained them (live-1's bootstrap round
    # counts nothing: it's outside the gated stage).
    def test_early_ends_carry_a_rungs_tokens_so_its_gate_comes_after_gate_tokens_in_all(self):
        self.TEMPLATE = self.TOKENS
        self.ladder([("r0", 10), ("r1", 10)], early=2, each={"gate_tokens": 800})
        self.first_segment()
        for run, newcomer, left in (("live-1", "carol", 3), ("live-2", "mallory", 1)):
            self.merge(run, 0, accepted=self.ACCEPTED)
            self.merge(run, 1, accepted=self.ACCEPTED)
            self.request(newcomer)
            self.flush()
            following = self.climbed()[0]
            text, sidecar = (self.relay.clone.text(f"{following}/{file}") for file in ("run.yaml", "waldo-join.yaml"))
            self.assertEqual(joiner.stage_rounds(joiner.join_block(text))["pretrain"], left, following)
            again = joiner.rolled(f"runs/{run}", self.relay.clone.text(f"runs/{run}/run.yaml"), self.relay.clone.text(f"runs/{run}/waldo-join.yaml"),
                                  self.relay.records(f"runs/{run}"), json.loads(self.relay.clone.text("series/live.yaml")), self.relay.requests("live"),
                                  1, "a" * 40, read=self.relay.clone.text)
            self.assertEqual(again[1:3], (text, sidecar), "a reader's re-derivation")
        self.merge("live-3", 0, accepted=self.ACCEPTED, gate={"after": "pretrain", "passed": True})
        self.assertEqual(self.climbed(), ("runs/live-4", "open", ("r1", 0)))

    # A round trains what its merge accepted: a unit once, however many replicas it lists, and a unit left out nothing.
    def test_a_rungs_tokens_count_each_accepted_unit_once(self):
        self.TEMPLATE = self.TOKENS
        self.ladder([("r0", 10), ("r1", 10)], early=2, each={"gate_tokens": 800})
        self.first_segment()
        self.merge("live-1", 0, accepted=self.ACCEPTED)
        self.merge("live-1", 1, accepted=[self.ACCEPTED[0], {**self.ACCEPTED[0], "identity": "bob"}])
        self.request("carol")
        self.flush()
        self.assertEqual(self.climbed()[0], "runs/live-2")
        self.assertEqual(joiner.tally(self.relay.clone.text("runs/live-2/waldo-join.yaml")), {"spent": 2, "trained": 100})
        self.assertEqual(joiner.stage_rounds(joiner.join_block(self.relay.clone.text("runs/live-2/run.yaml")))["pretrain"], 4, "700 left")

    # Only units the run file lists count: not a name it doesn't list, one differing in case, an entry without a unit, or
    # a unit that isn't a name at all, which a round budget's roll mustn't trip over either.
    def test_a_merges_accepted_counts_only_the_run_files_units(self):
        self.TEMPLATE = self.TOKENS
        self.ladder([("r0", 10), ("r1", 10)], early=2, each={"gate_tokens": 800})
        self.first_segment()
        self.merge("live-1", 0, accepted=self.ACCEPTED)
        noise = [{"unit": f"x{index}", "identity": "alice"} for index in range(50)] + [{"unit": "U0"}, {"identity": "alice"}, {"unit": ["u1"]}, "u1"]
        self.merge("live-1", 1, accepted=[self.ACCEPTED[0]] + noise)
        self.request("carol")
        self.flush()
        self.assertEqual(self.climbed()[0], "runs/live-2")
        self.assertEqual(joiner.tally(self.relay.clone.text("runs/live-2/waldo-join.yaml")), {"spent": 2, "trained": 100})

    # A budget changing kind converts at the ending segment's pace; with none to convert at, the relay says so, not 0.
    def test_a_budget_changing_kind_without_a_pace_is_refused(self):
        tokens, rounds = {"ladder": [{"rung": "r0", "budget_tokens": 10 ** 9}]}, {"ladder": [{"rung": "r0", "rounds": 100}]}
        for plan, sidecar in ((tokens, "rung: r0\nspent: 25\n"), (rounds, "rung: r0\nspent_tokens: 16200\n")):
            status, _, _, why = joiner.ladder_step(plan, sidecar, None, 1, 0, 0)
            self.assertEqual(status, "refused", plan)
            self.assertIn("no units and tokens_per_round to convert at", why)
        self.assertEqual(joiner.ladder_step(tokens, "rung: r0\nspent_tokens: 5\n", None, 1, 0, 0)[0], "again", "nothing to convert")

    # A token rung's rounds are written back whole, so each must be a whole number YAML and waldo-join read the same.
    def test_a_token_rungs_rounds_are_plain_whole_numbers(self):
        self.TEMPLATE = self.TOKENS.replace("pretrain: 4,", "pretrain: 4, bootstrap_tokens: 16_777_216,")
        self.ladder([("r0", 10)], each={"gate_tokens": 800})
        with self.assertRaisesRegex(ValueError, "series/live/r0/run.yaml's rounds aren't all plain whole numbers"):
            self.first_segment()

    def test_the_first_segments_stage_is_cut_to_gate_tokens(self):
        self.TEMPLATE = self.TOKENS
        self.ladder([("r0", 10)], each={"gate_tokens": 600})
        text, sidecar = self.first_segment()
        self.assertEqual(joiner.stage_rounds(joiner.join_block(text))["pretrain"], 3)
        self.assertEqual(joiner.tally(sidecar), {"spent": 0, "trained": 0})
        self.assertEqual((self.relay.page("live")["spent"], self.relay.page("live")["spent_in"]), (0, "rounds"))

    def test_a_sidecars_counts_are_ascii_digits(self):
        self.assertEqual(joiner.tally("rung: r0\nspent: ²\ntrained: 12\n"), {"trained": 12})
        self.assertEqual(joiner.place("rung: r0\nspent: ²\n"), (None, None))

    # A gate checked and failed counts the rung's tokens from nothing again, so the next segment runs the whole stage.
    def test_a_failed_gate_starts_the_rungs_tokens_again(self):
        self.TEMPLATE = self.TOKENS
        self.ladder([("r0", 10), ("r1", 10)], each={"gate_tokens": 800})
        self.first_segment()
        for round_number in range(4):
            self.merge("live-1", round_number, accepted=self.ACCEPTED)
        self.merge("live-1", 4, accepted=self.ACCEPTED, gate={"after": "pretrain", "passed": False})
        self.assertEqual(self.climbed(), ("runs/live-2", "open", ("r0", 5)))
        self.assertEqual(joiner.tally(self.relay.clone.text("runs/live-2/waldo-join.yaml")), {"spent": 5, "trained": 0})
        self.assertEqual(joiner.stage_rounds(joiner.join_block(self.relay.clone.text("runs/live-2/run.yaml")))["pretrain"], 4)

    # A token budget runs out at the same sum of tokens trained whatever a round trains: three identities' six units of 100
    # tokens, or 500's 250 units, each segment ending early after two rounds.
    def test_a_token_budget_runs_out_at_the_same_sum_at_any_pace(self):
        plan, found = {"ladder": [{"rung": "r0", "budget_tokens": 100000}]}, {}
        for pace in (6 * 100, 250 * 100):
            sidecar, rounds = "rung: r0\nspent_tokens: 0\n", 0
            while True:
                status, _, counts, _ = joiner.ladder_step(plan, sidecar, None, 1, pace, 2 * pace)
                rounds += 2
                if status == "spent":
                    break
                sidecar = f"rung: r0\nspent_tokens: {counts['spent_tokens']}\n"
            self.assertTrue(100000 <= counts["spent_tokens"] < 100000 + 2 * pace, counts)
            found[pace] = rounds
        self.assertEqual(found, {600: 168, 25000: 4})

    # A sidecar from before a budget moved to tokens counts its rounds at the ending segment's pace, and the other way.
    def test_a_rungs_spent_carries_across_a_change_of_budget(self):
        tokens, rounds = {"ladder": [{"rung": "r0", "budget_tokens": 10 ** 9}]}, {"ladder": [{"rung": "r0", "rounds": 100}]}
        self.assertEqual(joiner.ladder_step(tokens, "rung: r0\nspent: 25\n", None, 1, 600, 1200)[2], {"spent_tokens": 25 * 600 + 1200})
        self.assertEqual(joiner.ladder_step(rounds, "rung: r0\nspent_tokens: 16200\n", None, 1, 600, 1200)[2], {"spent": 27 + 2})

    def test_a_rung_that_spends_its_token_budget_says_so_in_tokens(self):
        self.TEMPLATE = self.TOKENS
        self.ladder([("r0", None), ("r1", None)], each={"budget_tokens": 400})
        self.first_segment()
        for round_number in range(4):
            self.merge("live-1", round_number, accepted=self.ACCEPTED)
        self.merge("live-1", 4, accepted=self.ACCEPTED, gate={"after": "pretrain", "passed": False})
        with unittest.mock.patch("builtins.print") as printed:
            self.assertEqual(self.climbed()[0], "runs/live-1")
        self.assertIn("rung r0 spent 800 of its 400 tokens without passing; waiting for a new plan", str(printed.call_args_list))

    def test_a_rung_whose_files_dont_match_the_plan_doesnt_roll(self):
        self.ladder([("r0", 10), ("r1", 10)])
        self.first_segment()
        self.push({"series/live/r1/tokenizer.json": "changed\n"})
        self.merge("live-1", 0)
        self.merge("live-1", 1, gate={"after": "pretrain", "passed": True})
        with unittest.mock.patch("builtins.print") as printed:
            self.assertEqual(self.climbed()[0], "runs/live-1")
        self.assertIn("series/live/r1/tokenizer.json isn't the file the plan pins", str(printed.call_args_list))

    def test_a_rung_without_a_gate_is_refused(self):
        self.TEMPLATE = "join:\n  closers: 1\n  rounds: {{pretrain: 1}}\n# {rung}\n"
        self.ladder([("r0", 10)])
        with self.assertRaisesRegex(ValueError, "series/live/r0/run.yaml gates no stage it has rounds for"):
            self.first_segment()

    # `next` would have to guess the rung and its budget; the relay rolls a laddered series, or says why it can't.
    def test_next_refuses_a_laddered_series(self):
        self.ladder([("r0", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        with self.assertRaisesRegex(ValueError, "series/live.yaml has a ladder"):
            self.relay.following("live", "runs/live-1/rounds/round-0000/merges/alice.yaml", "a" * 40)

    # An experiment's arm: another series' segment from a decided merge of any series, laddered too, with the plan's merge
    # set, so arms that differ only in how they merge start from one model.
    # A grown model (waldo's `base.grow`, model-growth) starts an arm: the organizer puts it in an identity's store, whose
    # waldo-join uploads it, and branch pins its every file as the arm's base, at the store's URL joiners fetch it by. join
    # takes a base's architecture from its package, so the run file's architecture block stays as it was.
    def test_branch_starts_an_arm_from_a_grown_package_on_the_relay(self):
        self.ladder([("r0", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        path = "runs/live-1/rounds/round-0000/merges/alice.yaml"
        grown = os.path.join(self.tmp, "store", "live-1", "alice", "m0-grown")
        os.makedirs(grown)
        files = {}
        for name, content in (("model.safetensors", "weights"), ("config.json", "{}"), ("LINEAGE.json", "growth")):
            with open(os.path.join(grown, name), "w") as file:
                file.write(content)
            files[name] = hashlib.sha256(content.encode()).hexdigest()
        open(os.path.join(grown, ".DS_Store"), "w").close()  # Finder's, not a package file
        with self.assertRaisesRegex(ValueError, "isn't on the relay yet: alice's waldo-join uploads it while live-1 runs"):
            self.relay.branch("arms", path, "a" * 40, "arm-g1", grown=grown)
        for digest in files.values():
            with open(os.path.join(self.relay.packages.root, digest), "w") as file:
                file.write("uploaded")
        _, text, _, _, _ = self.relay.branch("arms", path, "a" * 40, "arm-g1", grown=grown)
        written, before = (relay.yaml.load(document, Loader=relay.Unique) for document in (text, self.relay.clone.text("runs/live-1/run.yaml")))
        self.assertEqual(written["join"]["base"], {"model": "m0-grown", "url": "file:///s/live-1/alice/m0-grown",
                                                   "model_sha256": files["model.safetensors"], "files": files})
        self.assertEqual(written.get("architecture"), before.get("architecture"))
        os.remove(os.path.join(grown, "model.safetensors"))
        with self.assertRaisesRegex(ValueError, "--grown names a package directory with model.safetensors"):
            self.relay.branch("arms", path, "a" * 40, "arm-g1", grown=grown)
        with self.assertRaisesRegex(ValueError, "--grown takes a package in a file:// store"):
            self.relay.grown_base(grown, "huggingface://alice-hf/m0@" + "a" * 40)
        # `relay.py branch` reads the package directory beside the running relay, whose uploads in progress stay.
        upload = os.path.join(self.relay.packages.root, "incoming", "upload")
        open(upload, "w").close()
        relay.Directory(self.relay.packages.root, serving=False)
        self.assertTrue(os.path.exists(upload))

    # A segment runs the waldo its waldo-join.yaml pins, a commit on openwaldo/waldo main, and join refuses a run file
    # key that waldo doesn't know. So the organizer hears, when next, branch or start writes a segment, which keys the
    # pinned waldo lacks: join-build's, until they merge upstream. The keys are join's Plan struct's, nested ones too.
    def test_the_keys_a_pinned_waldo_doesnt_know_are_named(self):
        plan_go = ("package join\n\ntype Plan struct {\n\tName string `yaml:\"name\"`\n\tIdentities map[string]Identity `yaml:\"identities\"`\n"
                   "\tRounds RoundsPlan `yaml:\"rounds\"`\n\tGates []Gate `yaml:\"gates\"`\n\tUnits []string `yaml:\"-\"`\n}\n\n"
                   "type Identity struct {\n\tKey string `yaml:\"key\"`\n}\n\n"
                   "type RoundsPlan struct {\n\tPretrain int `yaml:\"pretrain\"` // rounds\n}\n\n"
                   "type Gate struct {\n\tAfter string `yaml:\"after\"`\n\tHeldoutLossAtMost *LossLimit `yaml:\"heldout_loss_at_most\"`\n}\n\n"
                   "// custom YAML, so no keys to check\ntype LossLimit struct {\n\tMean *float64\n}\n")
        waldo = os.path.join(self.tmp, "waldo")
        os.makedirs(os.path.join(waldo, "internal", "join"))
        with open(os.path.join(waldo, "internal", "join", "plan.go"), "w") as file:
            file.write(plan_go)
        git(waldo, "init", "-q", "-b", "main")
        git(waldo, "add", ".")
        git(waldo, "commit", "-q", "-m", "older waldo")
        commit = git(waldo, "rev-parse", "HEAD").stdout.strip()
        text = ("join:\n  name: arm-1\n  walk: once\n  pins: pins.yaml\n  rounds: {pretrain: 2, tokens_per_round: 5}\n"
                "  identities:\n    alice: {key: k, hf: alice-hf}\n    bob: k\n  gates:\n    - {after: pretrain, heldout_loss_at_most: {u0: 1.5}}\n")
        cache = os.path.join(self.tmp, "waldo-cache")
        self.assertEqual(relay.unknown_keys(text, waldo, commit, cache),
                         ["join.walk", "join.pins", "join.rounds.tokens_per_round", "join.identities.alice.hf"])
        self.assertEqual(relay.unknown_keys(text.replace("  walk: once\n  pins: pins.yaml\n", ""), waldo, commit, cache),
                         ["join.rounds.tokens_per_round", "join.identities.alice.hf"], "fetched once, read again")
        self.assertIsNone(relay.unknown_keys(text, waldo, "f" * 40, cache), "a commit it can't fetch: not checked")
        with open(os.path.join(waldo, "internal", "join", "plan.go"), "w") as file:
            file.write(plan_go.replace("type Plan struct {\n", "type Plan struct {\n\tExtra string\n"))
        git(waldo, "commit", "-q", "-am", "a Plan read its own way")
        self.assertIsNone(relay.unknown_keys(text, waldo, git(waldo, "rev-parse", "HEAD").stdout.strip(), cache), "a Plan it can't read: not checked")
        args = unittest.mock.Mock(waldo_repo=waldo, state=self.tmp)
        self.assertIn("warning: runs/arm-1/run.yaml uses join.walk, join.pins, join.rounds.tokens_per_round, join.identities.alice.hf, "
                      f"which waldo {commit[:7]} (main's head, its waldo:) doesn't know", relay.pinned_warning(args, "runs/arm-1", text, commit))
        self.assertEqual(relay.pinned_warning(args, "runs/arm-1", "join:\n  name: arm-1\n", commit), "")
        self.assertIn("weren't checked", relay.pinned_warning(args, "runs/arm-1", text, "f" * 40))

    def test_branch_writes_an_arm_from_a_decided_merge(self):
        self.ladder([("r0", 10)])
        self.first_segment()
        self.merge("live-1", 0)
        path, step = "runs/live-1/rounds/round-0000/merges/alice.yaml", "{method: diloco-nesterov-f32-v1, momentum: 0.9, learning_rate: 0.7}"
        run, text, sidecar, _, _ = self.relay.branch("arms", path, "a" * 40, "arm-b1", step)
        block = relay.yaml.load(text, Loader=relay.Unique)["join"]
        self.assertEqual((run, block["name"], block["base"]["model"], block["merge"]),
                         ("runs/arm-b1", "arm-b1", "m0", {"method": "diloco-nesterov-f32-v1", "momentum": 0.9, "learning_rate": 0.7}))
        self.assertEqual(joiner.sidecar(sidecar)["waldo"], "a" * 40)
        self.assertNotIn("merge", relay.run_plan_block(self.relay.branch("arms", path, "a" * 40, "arm-a1")[1]), "the plain mean, as before")
        # An arm that continues a DiLoCo arm carries its momentum into its first round.
        carried = self.relay.branch("arms", path, "a" * 40, "arm-d1", step.replace("}", ", across_segments: true}"))[1]
        self.assertIs(relay.yaml.load(carried, Loader=relay.Unique)["join"]["merge"]["across_segments"], True)
        self.assertIn("across_segments: true}", carried)
        with self.assertRaisesRegex(ValueError, "--merge names"):
            self.relay.branch("arms", path, "a" * 40, "arm-d1", step.replace("}", ", across_segments: yes please}"))
        # Half-length rounds: twice the rounds at half the tokens; the rounds' other fields stay.
        halved = self.relay.branch("arms", path, "a" * 40, "arm-c1", rounds="{pretrain: 8, tokens_per_round: 500}")[1]
        self.assertEqual(relay.yaml.load(halved, Loader=relay.Unique)["join"]["rounds"], {"pretrain": 8, "tokens_per_round": 500})
        for given in ("{pretrain: 0}", "{pretrain: 8, posttrain: 1}", "{pretrain: eight}", "[8]"):
            with self.assertRaisesRegex(ValueError, "--rounds", msg=given):
                self.relay.branch("arms", path, "a" * 40, "arm-c1", rounds=given)
        for series, name, given, why in (("live", "arm-b1", step, "series/live.yaml has a ladder"),
                                         ("arms", "live-1", step, "runs/live-1 is in the runs repo already"),
                                         ("arms", "arm-b1", "{method: diloco-nesterov-f32-v1, momentum: 1, learning_rate: 0.7}", "--merge names"),
                                         ("arms", "arm-b1", "{method: adam, momentum: 0.9, learning_rate: 0.7}", "--merge names"),
                                         ("arms", "arm-b1", "{method: diloco-nesterov-f32-v1, momentum: 0.9}", "--merge names")):
            with self.assertRaisesRegex(ValueError, why):
                self.relay.branch(series, path, "a" * 40, name, given)
        self.merge("live-1", 1)
        with self.assertRaisesRegex(ValueError, "round 0 isn't round 1, the last decided"):
            self.relay.branch("arms", path, "a" * 40, "arm-b1")

    # The relay prunes what rounds before the last decided one left, so next builds on that round's merge.
    def test_next_builds_only_on_the_last_decided_round(self):
        self.segment("live-1", rounds="{pretrain: 50}")
        for round_number in (0, 1, 2):
            self.merge("live-1", round_number)
        with self.assertRaisesRegex(ValueError, "round 1 isn't round 2, the last decided"):
            self.relay.following("live", "runs/live-1/rounds/round-0001/merges/alice.yaml", "a" * 40)
        self.assertEqual(self.relay.following("live", "runs/live-1/rounds/round-0002/merges/alice.yaml", "a" * 40)[0], "runs/live-2")

    # --from names the merge record in any clone of the runs repo, or relative to --to: its runs/<run>/... is what's read.
    def test_next_takes_the_merge_record_from_any_clone(self):
        self.segment("live-1")
        self.merge("live-1", 0)
        record = "runs/live-1/rounds/round-0000/merges/alice.yaml"
        self.addCleanup(os.chdir, os.getcwd())
        for where, given in ((None, os.path.join(self.tmp, "seed", record)), (None, record),
                             ("seed/runs", "live-1/rounds/round-0000/merges/alice.yaml"), ("seed/" + os.path.dirname(record), "alice.yaml")):
            with self.subTest(given):
                os.chdir(os.path.join(self.tmp, where) if where else self.tmp)
                to = tempfile.mkdtemp(dir=self.tmp)
                args = argparse.Namespace(command="next", series="live", merge=given, name=None, to=to, waldo_repo="unused", state=to)
                with unittest.mock.patch.object(relay, "main_head", return_value="a" * 40), unittest.mock.patch("builtins.print"):
                    relay.write_next(args, self.relay)
                self.assertTrue(os.path.exists(os.path.join(to, "runs/live-2/run.yaml")))

    # join prunes the run a segment starts from, all of it once that run has ended: a segment finished in every series it's
    # in, by a roll or by finish, gets ended.yaml beside its run file.
    def test_a_segment_finished_in_every_series_its_in_is_marked_ended(self):
        self.segment("live-1", rounds="{pretrain: 1}")
        self.relay.announce("other", "runs/live-1")
        self.plan()
        self.merge("live-1", 0)
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")
        self.assertIsNone(self.relay.clone.text("runs/live-1/ended.yaml"), "still running in other")
        self.relay.finish("other")
        self.relay.rolls()
        with self.relay.lock:
            self.relay.clone.fetch()
        self.assertEqual(json.loads(self.relay.clone.text("runs/live-1/ended.yaml")), {"kind": "waldo-join-ended", "run": "live-1"})
        self.assertIsNone(self.relay.clone.text("runs/live-2/ended.yaml"))
        # A first pass can end dozens at once: the subject counts them, the body names them.
        self.assertEqual(self.relay.clone.git("log", "-1", "--format=%B", "origin/main").strip(), "waldo-join: 1 segment ended\n\nlive-1")

    # join reads and pins the tokenizer file a run file names beside it, so the next segment carries it, rolled or by next.
    def test_the_next_segment_carries_the_tokenizer_file_its_run_file_names(self):
        tokenized = "architecture:\n  tokenizer: {artifact_path: tokenizer.json}\n" + self.body()
        self.push({"runs/live-1/run.yaml": tokenized, "runs/live-1/tokenizer.json": '{"vocabulary": 1}\n'})
        self.relay.announce("live", "runs/live-1")
        self.merge("live-1", 0)
        self.assertEqual(self.relay.following("live", "runs/live-1/rounds/round-0000/merges/alice.yaml", "a" * 40)[4],
                         {"tokenizer.json": '{"vocabulary": 1}\n'})
        self.plan()
        self.relay.rolls()
        self.assertEqual(self.relay.page("live")["run"], "runs/live-2")
        self.assertEqual(self.relay.clone.text("runs/live-2/tokenizer.json"), '{"vocabulary": 1}\n')

    # A plan that doesn't check may still have a ladder; next can't tell, so it waits for one that checks.
    def test_next_refuses_a_series_whose_plan_doesnt_check(self):
        self.segment("live-1")
        self.merge("live-1", 0)
        texts = signed_plan(self.keys["organizer"], "live", ladder=[])
        self.push({**texts, "series/live.yaml.sig": signed_plan(self.keys["mallory"], "live")["series/live.yaml.sig"]})
        with self.assertRaisesRegex(ValueError, "series/live.yaml doesn't check"):
            self.relay.following("live", "runs/live-1/rounds/round-0000/merges/alice.yaml", "a" * 40)

    # A stage with no rounds is never gated, so its gate is no gate.
    def test_a_rung_gated_only_after_a_stage_with_no_rounds_is_refused(self):
        self.TEMPLATE = "join:\n  closers: 1\n  rounds: {{pretrain: 2}}\n  gates:\n    - after: posttrain\n      extra_rounds: 0\n# {rung}\n"
        self.ladder([("r0", 10)])
        with self.assertRaisesRegex(ValueError, "series/live/r0/run.yaml gates no stage it has rounds for"):
            self.first_segment()

    def test_a_ladder_names_its_rungs_templates_files_and_budgets(self):
        good = {"rung": "r0", "template": {"path": "series/live/r0/run.yaml", "sha256": "a" * 64}, "files": {"tokenizer.json": "b" * 64}, "rounds": 1}
        for name, ladder in {"empty": [], "no budget": [{**good, "rounds": 0}], "elsewhere": [{**good, "template": {"path": "runs/x/run.yaml", "sha256": "a" * 64}}],
                             "twice": [good, good], "bad file": [{**good, "files": {"../x": "b" * 64}}], "a run file": [{**good, "files": {"run.yaml": "b" * 64}}],
                             "bad sha": [{**good, "template": {"path": "series/live/r0/run.yaml", "sha256": "x"}}]}.items():
            texts = signed_plan(self.keys["organizer"], "live", ladder=ladder)
            self.assertIsNone(joiner.series_plan(texts["series/live.yaml"], texts["series/live.yaml.sig"], "live")[0], name)
        texts = signed_plan(self.keys["organizer"], "live", ladder=[good])
        self.assertIsNotNone(joiner.series_plan(texts["series/live.yaml"], texts["series/live.yaml.sig"], "live")[0])

    # gate_tokens and budget_tokens are whole numbers of tokens above 0; a step's budget is rounds or tokens, not both.
    def test_a_ladders_tokens_are_whole_numbers_and_one_budget(self):
        good = {"rung": "r0", "template": {"path": "series/live/r0/run.yaml", "sha256": "a" * 64}, "files": {}, "rounds": 1}
        tokens = {key: value for key, value in good.items() if key != "rounds"}
        for name, step in {"gate 0": {**good, "gate_tokens": 0}, "gate true": {**good, "gate_tokens": True}, "gate text": {**good, "gate_tokens": "800"},
                           "budget 0": {**tokens, "budget_tokens": 0}, "both budgets": {**good, "budget_tokens": 800}, "no budget": tokens}.items():
            texts = signed_plan(self.keys["organizer"], "live", ladder=[step])
            self.assertIsNone(joiner.series_plan(texts["series/live.yaml"], texts["series/live.yaml.sig"], "live")[0], name)
        for step in ({**good, "gate_tokens": 800}, {**tokens, "budget_tokens": 8000, "gate_tokens": 800}):
            texts = signed_plan(self.keys["organizer"], "live", ladder=[step])
            self.assertIsNotNone(joiner.series_plan(texts["series/live.yaml"], texts["series/live.yaml.sig"], "live")[0], step)

    # Counting a rung's tokens needs its units and each unit's tokens a round; placing its gate needs one stage to cut.
    def test_a_token_rungs_template_names_units_a_pace_and_one_gated_stage(self):
        for name, template in {"no pace": self.TOKENS.replace(", tokens_per_round: 100", ""),
                               "no units": self.TOKENS.replace("  units:\n    u0: {{sources: [a]}}\n    u1: {{sources: [b]}}\n", ""),
                               "two stages": self.TOKENS.replace("pretrain: 4,", "pretrain: 4, posttrain: 1,")}.items():
            self.setUp()
            self.TEMPLATE = template
            self.ladder([("r0", 10)], each={"gate_tokens": 800})
            with self.assertRaisesRegex(ValueError, "series/live/r0/run.yaml can't count tokens", msg=name):
                self.first_segment()

if __name__ == "__main__":
    unittest.main()
