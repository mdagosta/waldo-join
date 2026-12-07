import json
import os
import sqlite3
import subprocess
import unittest.mock

from test_relay import World, git, relay, setUpModule, sign  # noqa: F401 (setUpModule runs here too)

joiner = relay.waldo_join()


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
        git(seed, "commit", "-q", "-m", message)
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

    def merge(self, run, round_number, **fields):
        rounds = f"runs/{run}/rounds/round-{round_number:04d}"
        claim = {"kind": "waldo-join-claim", "schema": 1, "run": run, "round": round_number, "slot": "close-1", "attempt": 1, "identity": "alice"}
        merge = {"kind": "waldo-join-merge", "schema": 1, "run": run, "round": round_number, "identity": "alice", "model": f"m{round_number}",
                 "url": f"file:///s/{run}/alice/m{round_number}", "model_sha256": f"{round_number:x}" * 64,
                 "files": {"model.safetensors": f"{round_number:x}" * 64}, **fields}
        files = {}
        for path, record in ((f"{rounds}/claims/close-1.yaml", claim), (f"{rounds}/merges/alice.yaml", merge)):
            text = json.dumps(record, indent=2) + "\n"
            files.update({path: text, path + ".sig": sign(text, self.keys["alice"])})
        self.push(files, f"round {round_number}")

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
                             self.relay.requests("live"), round_number, "a" * 40)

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

    def test_a_queue_from_before_series_plans_gains_the_end_mark(self):
        database = os.path.join(self.tmp, "old.sqlite")
        old = sqlite3.connect(database)
        old.execute("CREATE TABLE segments (series TEXT, number INTEGER, run TEXT, state TEXT, PRIMARY KEY (series, number))")
        old.execute("INSERT INTO segments VALUES ('live', 1, 'runs/live-1', 'open')")
        old.commit()
        old.close()
        upgraded = relay.Relay(self.relay.clone, self.relay.committer, database, head=lambda: "a" * 40)
        self.assertIsNone(upgraded.page("live")["ends_after"])


if __name__ == "__main__":
    unittest.main()
