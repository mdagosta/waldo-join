import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RUN = """join:
  units:
    go: [golang/go]
  closers: 3
  identities:
    alice: {key: ssh-ed25519 AAAA}
    bob: {key: ssh-ed25519 BBBB}
    carol: {key: ssh-ed25519 CCCC}
"""


def at(time):
    return f"2026-12-10T{time}:00+00:00"


class IdleTest(unittest.TestCase):
    def report(self, rounds):
        with tempfile.TemporaryDirectory() as tmp:
            run = os.path.join(tmp, "runs", "code-9")
            os.makedirs(run)
            with open(os.path.join(run, "run.yaml"), "w") as file:
                file.write(RUN)
            for number, records in enumerate(rounds):
                for path, record in records.items():
                    full = os.path.join(run, "rounds", f"round-{number:04d}", path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "w") as file:
                        json.dump(record, file)
            done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "idle.py"), run], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout

    def unit(self, unit, identity, claimed, submitted):
        return {f"claims/{unit}-1.yaml": {"kind": "waldo-join-claim", "slot": f"{unit}-1", "identity": identity, "created_at": at(claimed)},
                f"submissions/{unit}-{identity}.yaml": {"kind": "waldo-join-submission", "unit": unit, "identity": identity,
                                                         "created_at": at(submitted)}}

    def votes(self, *votes):
        return {f"merges/{identity}.yaml": {"kind": "waldo-join-merge", "identity": identity, "model_sha256": sha, "closed_at": at(closed)}
                for identity, sha, closed in votes}

    # A round runs from the round before's decision (its first claim, for round 0) to its last submission; an identity
    # is idle for the part of it that it isn't training a unit, from claim to submission.
    def test_each_identity_is_idle_for_the_rounds_time_it_trains_nothing(self):
        output = self.report([
            {**self.unit("all", "alice", "10:00", "12:00"), **self.votes(("alice", "a", "12:10"), ("bob", "a", "12:20"), ("carol", "a", "12:30"))},
            {**self.unit("go", "alice", "12:21", "13:20"), **self.unit("typescript", "alice", "13:21", "14:21"),
             **self.unit("rust", "bob", "12:22", "14:22"), **self.unit("python", "carol", "12:25", "16:25"),
             **self.votes(("carol", "b", "16:40"), ("alice", "c", "16:42"), ("bob", "b", "16:45"))}])
        lines = output.splitlines()
        self.assertIn("round 0  10:00 to 12:00, 2.0h; decided 12:20", lines)
        self.assertIn("  bob    -               busy 0.0h  idle 2.0h", lines)
        # Round 1 starts at round 0's decision, the second agreeing vote, and is decided at its own second one for b.
        self.assertIn("round 1  12:20 to 16:25, 4.1h; decided 16:45", lines)
        self.assertIn("  alice  go, typescript  busy 2.0h  idle 2.1h", lines)
        self.assertIn("  carol  python          busy 4.0h  idle 0.1h", lines)
        self.assertIn("code-9, 2 rounds, 6.1h: idle alice 2.1h (35%), bob 4.1h (67%), carol 2.1h (34%)", lines)

    def test_a_round_not_yet_decided_says_so_and_counts_nothing(self):
        output = self.report([
            {**self.unit("all", "alice", "10:00", "12:00"), **self.votes(("alice", "a", "12:10"), ("bob", "a", "12:20"))},
            {**self.unit("go", "alice", "12:21", "13:20")}])
        self.assertIn("round 1  not decided yet", output.splitlines())
        self.assertIn("code-9, 1 round, 2.0h: idle alice 0.0h (0%), bob 2.0h (100%), carol 2.0h (100%)", output.splitlines())


if __name__ == "__main__":
    unittest.main()
