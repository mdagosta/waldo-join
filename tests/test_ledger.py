import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = "2026-12-26T"


def run_file(name, base=None):
    based = f"  base: {{model: {base[0]}, url: 'file:///s/x/alice/{base[0]}', model_sha256: {base[1]}}}\n" if base else ""
    return f"join:\n  name: {name}\n  closers: 1\n  rounds: {{pretrain: 2}}\n{based}  identities:\n    alice:\n      key: k\n    bob:\n      key: k\n"


# A clone of the runs repo: base-1, two rounds from nothing, the first closed by its deadline (mix-2 left out of its
# membership, bob's work on it still spent); arm-1, one round from base-1's last merge; broken, a run without its run
# file; a score for each round of both, and an experiment naming them.
class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clone = os.path.join(self.tmp.name, "runs-clone")
        self.write("runs/base-1/run.yaml", run_file("base-1"))
        self.round("base-1", 0, None, [("alice", "mix-1", "10:00", "11:00", 100), ("bob", "mix-2", "10:00", "10:30", 200)], "11:30",
                   accepted=["mix-1"], members=["mix-1"])
        self.round("base-1", 1, "a" * 64, [("alice", "mix-1", "12:00", "13:00", 100), ("bob", "mix-2", "12:00", "12:45", 200)], "13:30")
        self.write("runs/arm-1/run.yaml", run_file("arm-1", ("waldo-base-1-r0001-merge", "b" * 64)))
        self.round("arm-1", 0, "b" * 64, [("alice", "mix-1", "14:00", "15:00", 50)], "15:12", model="c")
        self.write("runs/broken/rounds/round-0000/claims/close-1.yaml", "{}")
        for run, round_number, model, loss in (("base-1", 0, "a", 3.4), ("base-1", 1, "b", 3.2), ("arm-1", 0, "c", 3.0)):
            name = f"waldo-{run}-r{round_number:04d}-merge-{model * 12}"
            self.write(f"scores/{run}/{name}.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": name, "run": run,
                                                                "round": round_number, "scorer": "yardstick", "mean": loss,
                                                                "losses": {"go": loss - 0.1, "rust": loss + 0.1}, "source": "measured"}))
        self.write("experiments/growth.yaml", "kind: waldo-join-experiment\nschema: 1\nname: growth\nquestion: Does growing help?\n"
                                              "baseline: base-1\narms:\n  - run: arm-1\n    differs: grown to 16 layers\ndecision: open\n")

    def write(self, path, text):
        path = os.path.join(self.clone, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(text)

    # A round's records: each unit's claim and submission (identity, unit, claimed, submitted, tokens), alice's close
    # claim at the last submission, and her merge, decided at closed; members, a deadline's membership.
    def round(self, run, round_number, base, units, closed, accepted=None, members=None, model=None):
        model = model or "ab"[round_number]
        rounds = f"runs/{run}/rounds/round-{round_number:04d}"
        record = lambda kind, **fields: json.dumps({"kind": f"waldo-join-{kind}", "schema": 1, "run": run, "round": round_number, **fields})
        for identity, unit, claimed, submitted, tokens in units:
            self.write(f"{rounds}/claims/{unit}-1.yaml", record("claim", slot=f"{unit}-1", attempt=1, identity=identity, created_at=f"{DAY}{claimed}:00Z"))
            self.write(f"{rounds}/submissions/{unit}-{identity}.yaml", record("submission", unit=unit, identity=identity, tokens=tokens,
                                                                              created_at=f"{DAY}{submitted}:00Z"))
        last = max(submitted for *_, submitted, _ in units)
        self.write(f"{rounds}/claims/close-1.yaml", record("claim", slot="close-1", attempt=1, identity="alice", created_at=f"{DAY}{last}:00Z"))
        if members:
            self.write(f"{rounds}/claims/members-1.yaml", record("claim", slot="members-1", attempt=1, identity="bob", units=members,
                                                                 created_at=f"{DAY}{last}:00Z"))
        taken = [unit for unit in units if accepted is None or unit[1] in accepted]
        self.write(f"{rounds}/merges/alice.yaml", record(
            "merge", identity="alice", stage="pretrain", method="mean", base_sha256=base, model=f"waldo-{run}-r{round_number:04d}-merge-{model * 12}",
            model_sha256=model * 64, closed_at=f"{DAY}{closed}:00Z",
            accepted=[{"unit": unit, "identity": identity, "tokens": tokens} for identity, unit, *_, tokens in taken],
            dropped=[{"unit": unit[1], "reason": "wasn't in by the round's deadline"} for unit in units if unit not in taken],
            evidence=[{"unit": unit, "start_loss": 3.5 - round_number / 10, "merged_loss": 3.3 - round_number / 10} for _, unit, *_ in taken]))

    def ledger(self, *options):
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ledger.py"), self.clone, *options], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_each_decided_round_has_its_tokens_units_times_losses_and_score(self):
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        first, second = runs["base-1"]["rounds"]
        self.assertEqual({key: first[key] for key in ("round", "tokens", "accepted", "dropped", "first_claim", "clock_hours", "unit_hours",
                                                       "unit_hours_by_identity", "start_loss", "merged_loss")},
                         {"round": 0, "tokens": 100, "accepted": 1, "dropped": 1, "first_claim": f"{DAY}10:00:00Z", "clock_hours": 1.5,
                          "unit_hours": 1.5, "unit_hours_by_identity": {"alice": 1.0, "bob": 0.5}, "start_loss": 3.5, "merged_loss": 3.3},
                         "the membership's left-out unit isn't accepted, but its hours were spent")
        self.assertEqual(first["score"], {"scorer": "yardstick", "mean": 3.4, "losses": {"go": 3.3, "rust": 3.5}})
        self.assertEqual(second["run_so_far"], {"tokens": 400, "clock_hours": 3.0, "unit_hours": 3.25})
        self.assertEqual(runs["base-1"]["experiments"], ["growth"])

    # A run's totals from scratch follow its base back through the merges it started from.
    def test_totals_from_scratch_follow_the_base_through_earlier_runs(self):
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual(runs["arm-1"]["rounds"][0]["from_scratch"], {"tokens": 450, "clock_hours": 4.2, "unit_hours": 4.25, "from": None})
        self.assertEqual(runs["arm-1"]["base"], "waldo-base-1-r0001-merge")

    # Closers agree on the weights, but an older one's merge may not record the merged losses: they come from one that does.
    def test_the_losses_come_from_an_agreeing_merge_that_records_them(self):
        self.write("runs/pair-1/run.yaml", run_file("pair-1").replace("closers: 1", "closers: 2"))
        rounds = "runs/pair-1/rounds/round-0000"
        for slot, identity, merged in (("close-1", "bob", None), ("close-2", "alice", 3.2)):
            self.write(f"{rounds}/claims/{slot}.yaml", json.dumps({"kind": "waldo-join-claim", "run": "pair-1", "round": 0, "slot": slot, "attempt": 1,
                                                                   "identity": identity, "created_at": f"{DAY}10:00:00Z"}))
            self.write(f"{rounds}/merges/{identity}.yaml", json.dumps({
                "kind": "waldo-join-merge", "run": "pair-1", "round": 0, "identity": identity, "base_sha256": None, "model": "m", "model_sha256": "d" * 64,
                "closed_at": f"{DAY}11:00:00Z", "accepted": [], "evidence": [{"unit": "u0", "start_loss": 3.5, "merged_loss": merged}]}))
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual(runs["pair-1"]["rounds"][0]["merged_loss"], 3.2)

    # A round is decided when the quorum-th agreeing merge closes: of three closers at 11, 12 and 13:00, the second if all
    # agree, the third if the first dissents; unknown if an agreeing vote's time is.
    def test_the_clock_ends_at_the_quorum_th_agreeing_close(self):
        for case, (dissent, untimed, clock) in enumerate(((None, None, 2.0), ("alice", None, 3.0), (None, "bob", None))):
            run = f"trio-{case}"
            self.write(f"runs/{run}/run.yaml", run_file(run).replace("closers: 1", "closers: 3") + "    carol:\n      key: k\n")
            rounds = f"runs/{run}/rounds/round-0000"
            for number, identity in enumerate(("alice", "bob", "carol"), 1):
                self.write(f"{rounds}/claims/close-{number}.yaml", json.dumps({"kind": "waldo-join-claim", "run": run, "round": 0, "slot": f"close-{number}",
                                                                               "attempt": 1, "identity": identity, "created_at": f"{DAY}10:00:00Z"}))
                self.write(f"{rounds}/merges/{identity}.yaml", json.dumps({
                    "kind": "waldo-join-merge", "run": run, "round": 0, "identity": identity, "base_sha256": None, "model": "m",
                    "model_sha256": ("e" if identity == dissent else "d") * 64, "accepted": [], "evidence": [],
                    **({} if identity == untimed else {"closed_at": f"{DAY}{10 + number}:00:00Z"})}))
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual([runs[f"trio-{case}"]["rounds"][0]["clock_hours"] for case in range(3)], [2.0, 3.0, None])

    # A merge that kept its base's weights shares their sha: a run based on that sha counts from the run that made the weights,
    # not one that only kept them, nor itself.
    def test_from_scratch_counts_from_the_run_that_made_its_bases_weights(self):
        self.write("runs/zz-1/run.yaml", run_file("zz-1", ("waldo-base-1-r0001-merge", "b" * 64)))
        self.round("zz-1", 0, "b" * 64, [("alice", "mix-1", "16:00", "17:00", 70)], "17:30", model="b")
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual(runs["arm-1"]["rounds"][0]["from_scratch"]["tokens"], 450)
        self.assertEqual(runs["zz-1"]["rounds"][0]["from_scratch"]["tokens"], 470)
        self.write("runs/zz-2/run.yaml", run_file("zz-2"))  # made the same weights from nothing: which arm-1 began from isn't known
        self.round("zz-2", 0, None, [("alice", "mix-1", "16:00", "17:00", 70)], "17:30", model="b")
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual(runs["arm-1"]["rounds"][0]["from_scratch"], {"tokens": 50, "clock_hours": 1.2, "unit_hours": 1.0,
                                                                      "from": "waldo-base-1-r0001-merge, made by base-1 and zz-2"})

    # Each identity's hours over a run are summed, then rounded: three rounds of 4 minutes are 0.2 h, not 0.1 + 0.1 + 0.1.
    def test_a_runs_hours_by_identity_are_summed_then_rounded(self):
        self.write("runs/tick-1/run.yaml", run_file("tick-1").replace("pretrain: 2", "pretrain: 3"))
        for number, model in enumerate("def"):
            self.round("tick-1", number, "def"[number - 1] * 64 if number else None, [("bob", "mix-1", f"1{number}:00", f"1{number}:04", 10)],
                       f"1{number}:30", model=model)
        self.assertIn("tick-1: 3 rounds", self.ledger())
        self.assertIn("(bob 0.2)", self.ledger())

    # Commits the paths given (everything, by default) at the time given.
    def commit(self, at, *paths):
        git = lambda *args: subprocess.run(["git", "-C", self.clone, *args], check=True, capture_output=True,
                                           env=dict(os.environ, GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at, GIT_AUTHOR_NAME="t",
                                                    GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))
        if not os.path.isdir(os.path.join(self.clone, ".git")):
            git("init", "-q")
        git("add", "-A", "--", *(paths or ["."]))
        git("commit", "-q", "-m", "a commit")

    def registration(self):
        return {experiment["name"]: experiment["registration"] for experiment in json.loads(self.ledger("--json"))["experiments"]}

    STATED = ("name: growth\nbaseline: base-1\nbaseline_note: base-1's round 0\nhypothesis: growing trains faster\nnull: no difference beyond noise\n"
              "prediction: arm-1 0.03 below base-1 at round 0; refuted if not\narms:\n  - run: arm-1\n    differs: grown\n")

    # The experiment committed alone, then the relay's records: the history the runs repo keeps.
    def registered_then_run(self, stated=None):
        self.write("experiments/growth.yaml", stated or self.STATED)
        self.commit(f"{DAY}09:00:00Z", "experiments")
        self.commit(f"{DAY}14:00:00Z")

    # A hypothesis is registered when the version in force now was committed before its arms' first claim, in the runs
    # repo's history: an ancestor of the commit adding that claim. After, or edited after, it's post hoc, as is one that
    # says so; not yet committed, it isn't one. Dates are shown, not trusted.
    def test_a_hypothesis_committed_before_its_arms_first_claim_is_registered(self):
        self.registered_then_run()
        self.assertEqual(self.registration()["growth"], {"status": "registered", "committed": f"{DAY}09:00:00Z", "first_claim": f"{DAY}14:00:00Z"})
        text = self.ledger()
        self.assertIn("  registration: registered, committed 2026-12-26T09:00:00Z, before its arms' first claim, 2026-12-26T14:00:00Z", text)
        self.assertIn("  null: no difference beyond noise", text)
        self.write("experiments/growth.yaml", self.STATED.replace("0.03", "0.02"))
        self.assertEqual(self.registration()["growth"]["status"], "not committed")
        self.assertIn("  registration: not committed: the file as it reads now isn't in the clone's history", self.ledger())
        self.write("experiments/growth.yaml", self.STATED.replace("prediction: arm-1 0.03 below base-1 at round 0; refuted if not",
                                                                  "prediction:\n  - arm-1 0.03 below base-1 at round 0; refuted if not\n"
                                                                  "  - arm-1 0.02 below, by round 1 (post hoc, 2026-12-26)"))
        self.commit(f"{DAY}20:00:00Z")  # an amendment, as the convention writes one: the original stays, and stays credited
        self.assertEqual(self.registration()["growth"], {"status": "registered", "committed": f"{DAY}09:00:00Z", "first_claim": f"{DAY}14:00:00Z",
                                                         "amended": True})
        self.assertIn("2026-12-26T14:00:00Z, amended post hoc since", self.ledger())
        self.write("experiments/growth.yaml", self.STATED.replace("0.03", "0.02"))
        self.commit(f"{DAY}21:00:00Z")
        self.assertEqual(self.registration()["growth"], {"status": "post hoc", "committed": f"{DAY}21:00:00Z", "first_claim": f"{DAY}14:00:00Z"})
        self.write("experiments/growth.yaml", "".join(line + (" (post hoc, 2026-12-26)" if line.startswith(("hypothesis", "null", "prediction")) else "") + "\n"
                                                      for line in self.STATED.splitlines()))
        self.assertEqual(self.registration()["growth"], {"status": "post hoc", "why": "its hypothesis is all marked post hoc"})

    # What's pinned is the version in force at the first claim, and every one after: a prediction or null changed after
    # the run, the baseline or an arm swapped, or a wording restored, is post hoc.
    def test_a_change_after_the_first_claim_is_post_hoc_even_reverted(self):
        for changed in ("0.03 below", "no difference beyond noise", "baseline: base-1", "baseline_note: base-1", "differs: grown"):
            with self.subTest(changed=changed):
                self.tmp.cleanup()
                self.setUp()
                self.registered_then_run()
                self.write("experiments/growth.yaml", self.STATED.replace(changed, changed.replace("0.03", "0.5").replace("noise", "0.5")
                                                                          .replace("base-1", "broken").replace("grown", "deeper")))
                self.commit(f"{DAY}16:00:00Z")
                self.assertEqual(self.registration()["growth"]["status"], "post hoc")
                self.write("experiments/growth.yaml", self.STATED)
                self.commit(f"{DAY}20:00:00Z")
                self.assertEqual(self.registration()["growth"]["status"], "post hoc")

    # A stated field added after the claims, all of it marked post hoc, makes the experiment post hoc: a prediction
    # written once the results are in can't make its verdict a registered one.
    def test_a_field_added_after_the_claims_all_marked_is_post_hoc(self):
        self.registered_then_run(self.STATED.replace("prediction: arm-1 0.03 below base-1 at round 0; refuted if not\n", ""))
        self.write("experiments/growth.yaml", self.STATED.replace("refuted if not", "refuted if not (post hoc, 2026-12-26)") + "verdict: supported\n")
        self.commit(f"{DAY}20:00:00Z")
        self.assertEqual(self.registration()["growth"], {"status": "post hoc", "why": "its prediction is all marked post hoc"})

    # An amendment as the dotfiles write one, a new line marked (post hoc, <date>), in either case, keeps the original
    # credited, in a block as in a list; "post hoc" in a sentence isn't the marker, and a key beside the field isn't read.
    def test_an_amendment_is_a_line_marked_with_its_date(self):
        self.registered_then_run()
        for prediction in ("|\n  arm-1 0.03 below base-1 at round 0; refuted if not\n  by round 1, if not round 0 (post hoc, 2026-12-26)\n",
                           "\n  - arm-1 0.03 below base-1 at round 0; refuted if not\n  - (Post hoc, 2026-12-26) by round 1, if not round 0\n"):
            with self.subTest(prediction=prediction):
                self.write("experiments/growth.yaml", self.STATED.replace("prediction: arm-1 0.03 below base-1 at round 0; refuted if not\n",
                                                                          f"prediction: {prediction}"))
                self.commit(f"{DAY}20:00:00Z")
                self.assertEqual(self.registration()["growth"], {"status": "registered", "committed": f"{DAY}09:00:00Z",
                                                                 "first_claim": f"{DAY}14:00:00Z", "amended": True})
        self.write("experiments/growth.yaml", self.STATED.replace("noise", "noise (post hoc tests aside)"))
        self.commit(f"{DAY}21:00:00Z")
        self.assertEqual(self.registration()["growth"]["status"], "post hoc", "a changed null, not an amendment")
        self.assertNotIn("amended", self.registration()["growth"])
        self.write("experiments/growth.yaml", self.STATED + "prediction_post_hoc: by round 1 (post hoc, 2026-12-26)\n")
        found = {experiment["name"]: experiment for experiment in json.loads(self.ledger("--json"))["experiments"]}
        self.assertEqual(found["growth.yaml"]["error"], "its prediction_post_hoc isn't read: an amendment is a line in prediction, marked (post hoc, <date>)")

    # The history decides, not the dates: committed on top of the claims, a commit dated 09:00 isn't before them.
    def test_a_backdated_commit_on_top_of_the_claims_isnt_registered(self):
        os.remove(os.path.join(self.clone, "experiments", "growth.yaml"))
        self.commit(f"{DAY}15:00:00Z")
        self.write("experiments/growth.yaml", self.STATED)
        self.commit(f"{DAY}09:00:00Z")
        self.assertEqual(self.registration()["growth"]["status"], "post hoc")

    # An arm whose run file can't be read still has claims in the history.
    def test_an_arm_whose_run_file_cant_be_read_still_dates_it(self):
        self.write("runs/early-1/rounds/round-0000/claims/mix-1-1.yaml", json.dumps({"kind": "waldo-join-claim", "run": "early-1", "round": 0,
                                                                                      "slot": "mix-1-1", "created_at": f"{DAY}08:00:00Z"}))
        self.commit(f"{DAY}08:00:00Z", "runs/early-1")
        self.registered_then_run(self.STATED + "  - run: early-1\n    differs: other\n")
        self.assertEqual(self.registration()["growth"]["status"], "post hoc")

    # A file renamed keeps its history; one deleted and written again starts a new one.
    def test_a_rename_keeps_registration_and_a_deletion_ends_it(self):
        self.registered_then_run()
        os.rename(os.path.join(self.clone, "experiments", "growth.yaml"), os.path.join(self.clone, "experiments", "growth-16.yaml"))
        self.commit(f"{DAY}20:00:00Z")
        self.assertEqual(self.registration()["growth"]["status"], "registered")
        os.remove(os.path.join(self.clone, "experiments", "growth-16.yaml"))
        self.commit(f"{DAY}21:00:00Z")
        self.write("experiments/growth-16.yaml", self.STATED)
        self.commit(f"{DAY}22:00:00Z")
        self.assertEqual(self.registration()["growth"]["status"], "post hoc")

    # A verdict is its first word, as dotfiles writes it ("supported.") or with a note after it; the rest is its note.
    def test_a_verdicts_first_word_is_the_verdict(self):
        for written, word, note in (("supported.", "supported", None), ("Refuted, by 0.01", "refuted", "by 0.01")):
            self.write("experiments/growth.yaml", f"name: growth\nprediction: lower\nverdict: {written}\narms:\n  - run: arm-1\n")
            found = {experiment["name"]: experiment for experiment in json.loads(self.ledger("--json"))["experiments"]}
            self.assertEqual((found["growth"]["verdict"], found["growth"].get("verdict_note")), (word, note))

    # --against marks an arm of several changes as the listing does; an empty list is no change named.
    def test_against_marks_an_arm_of_several_changes(self):
        self.write("experiments/growth.yaml", "name: growth\nbaseline: base-1\narms:\n  - run: arm-1\n    differs: [grown, another seed]\n")
        self.assertIn("  arm-1: 2 changes, not one: grown; another seed", self.ledger("--against", "arm-1"))
        self.write("experiments/growth.yaml", "name: growth\nbaseline: base-1\narms:\n  - run: arm-1\n    differs: []\n")
        self.assertIn("  arm-1: \n", self.ledger())

    # A merge field of the wrong type counts as missing, as the others do: join decides the round all the same.
    def test_a_merges_evidence_or_model_of_the_wrong_type_counts_as_missing(self):
        self.edit("runs/arm-1/rounds/round-0000/merges/alice.yaml", evidence=5, model=["x"], model_sha256=["c" * 64])
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual([runs["arm-1"]["rounds"][0][key] for key in ("model", "model_sha256", "merged_loss")], [None, None, None])

    # A hand model's score names its experiment; a measured score supersedes one backfilled from prose for the same model.
    def test_a_hand_score_names_its_experiment_and_a_measured_score_supersedes_a_backfilled_one(self):
        self.write("scores/slices/slices-8.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": "slices-8", "run": None,
                                                              "scorer": "yardstick", "mean": 3.1}))
        name = "waldo-arm-1-r0000-merge-cccccccccccc"
        self.write(f"scores/arm-1/{name}.backfilled.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": name, "run": "arm-1",
                                                                       "round": 0, "scorer": "yardstick", "mean": 3.05, "source": "plans.md@abc"}))
        self.edit(f"scores/arm-1/{name}.json", source="measured")
        text = self.ledger("--best")
        self.assertIn("scores/slices/slices-8.json: not read: a hand model's score names no experiment", text)
        self.assertIn(f"scores/arm-1/{name}.backfilled.json: not read: superseded by scores/arm-1/{name}.json, measured", text)
        self.assertIn(f"\n3.000   {name}", text)

    # docs/results.md's example experiment file reads as one.
    def test_the_documented_experiment_file_reads(self):
        with open(os.path.join(ROOT, "docs", "results.md")) as file:
            doc = file.read()
        self.write("experiments/growth.yaml", doc.split("```yaml\nkind: waldo-join-experiment\n", 1)[1].split("```", 1)[0])
        found = {experiment["name"]: experiment for experiment in json.loads(self.ledger("--json"))["experiments"]}
        self.assertNotIn("error", found["growth"])
        self.assertTrue(found["growth"]["null"])

    # With no hypothesis an experiment is unregistered; with no arm that has records, or no history, it can't be checked.
    def test_registration_unregistered_or_uncheckable(self):
        self.write("experiments/slices.yaml", "name: slices\nhypothesis: more slices merge better\narms:\n  - model: slices-8\n")
        self.assertEqual(self.registration(), {"growth": {"status": "unregistered"},
                                               "slices": {"status": "can't check", "why": "the clone has no git history"}})
        self.commit(f"{DAY}09:00:00Z")
        self.assertEqual(self.registration()["slices"], {"status": "can't check", "why": "no arm has records to date it against"})

    # A verdict is one of three, judged against a prediction; an arm that changed several things lists them and is marked.
    def test_a_verdict_needs_a_prediction_and_an_arm_of_several_changes_is_marked(self):
        self.write("experiments/growth.yaml", "name: growth\nverdict: supported\narms:\n  - run: arm-1\n")
        self.write("experiments/maybe.yaml", "name: maybe\nprediction: lower\nverdict: likely\narms: []\n")
        self.write("experiments/two.yaml", "name: two\narms:\n  - run: arm-1\n    differs: [grown to 16 layers, another seed]\n")
        found = {experiment["name"]: experiment for experiment in json.loads(self.ledger("--json"))["experiments"]}
        self.assertEqual(found["growth.yaml"]["error"], "a verdict needs a prediction")
        self.assertEqual(found["maybe.yaml"]["error"], "its verdict isn't supported, refuted or inconclusive")
        self.assertIn("  arm-1: 2 changes, not one: grown to 16 layers; another seed", self.ledger())

    # An arm of several models scored together or not at all is a group, shown by its name.
    def test_a_group_arm_is_shown_by_its_name(self):
        self.write("experiments/slices.yaml", "name: slices\narms:\n  - group: slices-4-mean\n    differs: three subsets of four, averaged\n")
        self.assertIn("  slices-4-mean: three subsets of four, averaged", self.ledger())

    def test_a_run_with_no_decided_round_yet_is_a_row_saying_so(self):
        self.write("runs/grow-1/run.yaml", run_file("grow-1"))
        self.assertRegex(self.ledger(), r"\ngrow-1 +no round decided yet\n")

    def test_a_run_it_cant_read_is_a_row_saying_why(self):
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertRegex(runs["broken"]["error"], "its run file can't be read")
        self.assertRegex(self.ledger(), r"broken +its run file can't be read")

    def test_the_text_shows_each_experiment_and_each_runs_totals(self):
        text = self.ledger()
        self.assertIn("growth: Does growing help?\n  registration: unregistered (no hypothesis)\n  baseline: base-1\n  decision: open\n"
                      "  arm-1: grown to 16 layers", text)
        self.assertIn("base-1: 2 rounds, 3.0 h clock, 3.2 unit-h (alice 2.0, bob 1.2), 400 tokens; in growth", text)

    def test_best_ranks_every_scored_model_with_its_cost_from_scratch(self):
        lines = self.ledger("--best").splitlines()
        self.assertEqual([line.split()[0] for line in lines[1:]], ["3.000", "3.200", "3.400"])
        self.assertRegex(lines[1], r"^3\.000 +waldo-arm-1-r0000-merge-c{12} +450 +4\.2 +4\.2 +init +growth$", "base-1 starts from random weights")

    # A hand experiment's model has no records: its times come from its experiment file.
    def test_best_ranks_a_hand_experiments_model_by_its_experiment_files_times(self):
        self.write("scores/slices/waldo-slices-merge-8.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": "waldo-slices-merge-8",
                                                                          "run": None, "experiment": "slices", "scorer": "yardstick", "mean": 3.1,
                                                                          "source": "abc1234"}))
        self.write("experiments/slices.yaml", "name: slices\nquestion: Do more slices merge better?\narms:\n"
                                              "  - model: waldo-slices-merge-8\n    differs: eight slices\n    clock_hours: 2.0\n    unit_hours: 8.0\n"
                                              "    tokens: 64M\n")  # not a number, so not shown
        lines = self.ledger("--best").splitlines()
        self.assertEqual([line.split()[0] for line in lines[1:]], ["3.000", "3.100", "3.200", "3.400"])
        self.assertRegex(lines[2], r"^3\.100 +waldo-slices-merge-8 +- +2\.0 +8\.0  hand experiment +slices$")

    # A yardstick score on no decided round's merge (a grown base, as yardstick.py --record --run writes it) is ranked too,
    # in its run's experiments, its times unknown; the ranking is the same in every output.
    def test_best_ranks_a_score_on_no_rounds_merge_the_same_in_every_output(self):
        self.write("scores/arm-1/waldo-base-1-grown-16.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": "waldo-base-1-grown-16",
                                                                           "run": "arm-1", "round": None, "scorer": "yardstick", "mean": 3.1}))
        lines = self.ledger("--best").splitlines()
        self.assertRegex(lines[2], r"^3\.100 +waldo-base-1-grown-16 +- +- +-  no round +growth$")
        ranked = list(csv.DictReader(io.StringIO(self.ledger("--best", "--csv"))))
        self.assertEqual([row["model"] for row in ranked], [line.split()[1] for line in lines[1:]])
        self.assertEqual([entry["model"] for entry in json.loads(self.ledger("--best", "--json"))["best"]], [line.split()[1] for line in lines[1:]])

    # A score that doesn't say it's the yardstick's isn't ranked as one.
    def test_a_score_with_no_scorer_isnt_ranked(self):
        self.write("scores/arm-1/waldo-base-1-grown-16.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": "waldo-base-1-grown-16",
                                                                           "run": None, "experiment": "growth", "mean": 0.42}))
        self.assertNotIn("0.420", self.ledger("--best"))

    # A model scored more ways than one (at 64 records, by an eval) shows its yardstick score.
    def test_a_models_yardstick_score_is_the_one_shown(self):
        name = "waldo-arm-1-r0000-merge-cccccccccccc"
        self.write(f"scores/arm-1/{name}.yardstick-64.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": name, "run": "arm-1",
                                                                           "round": 0, "scorer": "yardstick-64", "mean": 3.1}))
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual(runs["arm-1"]["rounds"][0]["score"]["mean"], 3.0)
        self.assertEqual(runs["arm-1"]["rounds"][0]["other_scores"], [{"scorer": "yardstick-64", "mean": 3.1}])

    # Only the yardstick's scores are compared: one measured another way is listed, not ranked.
    def test_a_score_by_another_measure_isnt_ranked(self):
        name = "waldo-base-1-r0000-merge-aaaaaaaaaaaa"
        os.remove(os.path.join(self.clone, "scores", "base-1", f"{name}.json"))
        self.write(f"scores/base-1/{name}.own-records.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": name, "run": "base-1",
                                                                           "round": 0, "scorer": "own-records", "mean": 2.5}))
        self.assertNotIn(name, self.ledger("--best"))
        runs = {run["run"]: run for run in json.loads(self.ledger("--json"))["runs"]}
        self.assertEqual((runs["base-1"]["rounds"][0]["score"], runs["base-1"]["rounds"][0]["other_scores"]),
                         (None, [{"scorer": "own-records", "mean": 2.5}]))

    def edit(self, path, **fields):
        with open(os.path.join(self.clone, path)) as file:
            record = json.load(file)
        record.update(fields)
        self.write(path, json.dumps(record))

    # A record field of the wrong type counts as missing: accepted not a list as none (join decides it so), dropped not a
    # list as none, a time with no zone as unknown, whatever the machine's zone.
    def test_a_record_field_of_the_wrong_type_counts_as_missing(self):
        self.edit("runs/base-1/rounds/round-0000/merges/alice.yaml", accepted=5)
        self.edit("runs/arm-1/rounds/round-0000/merges/alice.yaml", dropped="none")
        self.edit("runs/arm-1/rounds/round-0000/claims/mix-1-1.yaml", created_at=f"{DAY}14:00:00")
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ledger.py"), self.clone, "--json"], capture_output=True, text=True,
                              env=dict(os.environ, TZ="America/Los_Angeles"))
        runs = {run["run"]: run for run in json.loads(done.stdout)["runs"]}
        self.assertEqual((runs["base-1"]["rounds"][0]["accepted"], runs["base-1"]["rounds"][0]["tokens"]), (0, 0))
        self.assertEqual(runs["arm-1"]["rounds"][0]["dropped"], 0)
        self.assertEqual([runs["arm-1"]["rounds"][0][key] for key in ("first_claim", "clock_hours", "unit_hours")], [None, None, 0])

    # A score file that isn't schema 1's shape isn't read, and the ledger says which and why.
    def test_a_score_file_of_the_wrong_shape_is_listed_as_unread(self):
        name = "waldo-arm-1-r0000-merge-cccccccccccc"
        for scorer, fields in (("yardstick", {"mean": "3.0"}), ("go-64", {"losses": [3.0]}), ("eval", {"schema": 2}),
                               ("again", {"scorer": "yardstick", "mean": 2.0, "source": "measured"})):
            self.write(f"scores/arm-1/{name}.{scorer}.json", json.dumps({"kind": "waldo-join-score", "schema": 1, "model": name, "run": "arm-1",
                                                                          "round": 0, "scorer": scorer, **fields}))
        text = self.ledger()
        for scorer, why in (("yardstick", "its mean isn't a number"), ("go-64", "its losses aren't by language"), ("eval", "schema 2, not 1"),
                            ("again", f"one of 2 yardstick scores for {name}")):
            self.assertIn(f"scores/arm-1/{name}.{scorer}.json: not read: {why}", text)
        self.assertIn(f"scores/arm-1/{name}.json: not read: one of 2 yardstick scores for {name}", text)
        best = self.ledger("--best")
        self.assertNotIn(f"\n3.000   {name}", best)
        self.assertIn(f"scores/arm-1/{name}.json: not read: one of 2 yardstick scores for {name}", best)
        self.ledger("--best", "--csv")
        self.ledger("--against", "arm-1")

    # An experiment file is read as written (an unquoted date stays a date's text) or is a row saying why it isn't.
    def test_an_experiment_file_of_the_wrong_shape_is_a_row_saying_why(self):
        self.write("experiments/growth.yaml", "name: 2026\nbaseline: base-1\nstarted: 2026-12-27\narms:\n  - run: arm-1\n")
        self.write("experiments/listed.yaml", "- run: arm-1\n")
        self.write("experiments/runs.yaml", "name: runs\narms:\n  - run: [arm-1]\n")
        self.write("experiments/twice.yaml", "name: 2026\nquestion: the same name again\n")
        found = json.loads(self.ledger("--json"))
        self.assertEqual([(experiment["name"], experiment.get("started"), experiment.get("error")) for experiment in found["experiments"]],
                         [("2026", "2026-12-27", None), ("listed.yaml", None, "isn't a mapping"), ("runs.yaml", None, "an arm's run isn't a name"),
                          ("2026", None, None)])
        text = self.ledger()
        self.assertIn("listed.yaml: isn't a mapping", text)
        self.assertIn("2026: the same name again", text)

    # --against puts an arm beside its baseline round by round, the baseline from the experiment it's an arm of; ahead is
    # how much lower the arm's score is.
    def test_against_puts_an_arm_beside_its_baseline_round_by_round(self):
        lines = self.ledger("--against", "arm-1").splitlines()
        self.assertEqual(lines[:4], ["growth: Does growing help?", "  arm-1: grown to 16 layers", "  baseline: base-1", ""])
        self.assertEqual([line.split() for line in lines[5:7]], [["0", "3.000", "3.400", "0.400", "1.2", "1.5", "1.0", "1.5"],
                                                                  ["1", "-", "3.200", "-", "-", "1.5", "-", "1.8"]])
        self.assertEqual(lines[7:], ["arm-1: 1 round, 1.2 h clock, 1.0 unit-h, 50 tokens", "base-1: 2 rounds, 3.0 h clock, 3.2 unit-h, 400 tokens"])
        compared = json.loads(self.ledger("--against", "arm-1", "--json"))
        self.assertEqual((compared["experiment"], compared["arm"], compared["baseline"]), ("growth", "arm-1", "base-1"))
        self.assertEqual(compared["rounds"][0]["ahead"], 0.4)
        self.assertEqual(compared["rounds"][1]["arm"], None)

    def test_against_a_run_thats_no_arm_needs_its_baseline_given(self):
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ledger.py"), self.clone, "--against", "base-1"], capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("base-1 is no experiment's arm with a baseline; name one with --baseline", done.stderr)
        self.assertIn("base-1: 2 rounds", self.ledger("--against", "base-1", "--baseline", "arm-1"))
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ledger.py"), self.clone, "--against", "nope-1"], capture_output=True, text=True)
        self.assertIn("runs/nope-1 isn't in the clone", done.stderr)

    # A hand model as a baseline is baseline_model, shown with the experiment; --against needs a run, and says so.
    def test_a_hand_model_baseline_is_shown_and_against_says_it_needs_a_run(self):
        self.write("experiments/growth.yaml", "name: growth\nquestion: Does growing help?\nbaseline_model: lockstep-1\narms:\n  - run: arm-1\n")
        self.assertIn("  baseline_model: lockstep-1", self.ledger())
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ledger.py"), self.clone, "--against", "arm-1"], capture_output=True, text=True)
        self.assertIn("arm-1 is no experiment's arm with a baseline; name one with --baseline", done.stderr)
        self.write("experiments/growth.yaml", "name: growth\nbaseline: lockstep-1\narms:\n  - run: arm-1\n")
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "ledger.py"), self.clone, "--against", "arm-1"], capture_output=True, text=True)
        self.assertIn("runs/lockstep-1 isn't in the clone", done.stderr)

    def test_csv_has_a_row_per_decided_round(self):
        rows = list(csv.DictReader(io.StringIO(self.ledger("--csv"))))
        self.assertEqual([(row["run"], row["round"], row["score"]) for row in rows], [("arm-1", "0", "3.0"), ("base-1", "0", "3.4"), ("base-1", "1", "3.2")])
        self.assertEqual(rows[1]["unit_hours_bob"], "0.5")


if __name__ == "__main__":
    unittest.main()
