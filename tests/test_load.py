import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import load  # noqa: E402


# tools/load.py at N=7, odd so one unit has a replica alone: what `make load N=500` measures, small enough for `make test`. Every step has to land for its
# numbers to mean anything: the requests admitted, the roll to all N with two replicas, every record taken, the round decided.
class LoadTest(unittest.TestCase):
    def test_a_round_at_n_identities_lands_and_is_measured(self):
        report = load.measure(7)
        self.assertEqual(report["requests"]["count"], 4, "N less the organizer's own three")
        self.assertEqual(report["roll"]["identities"], 7)
        self.assertEqual(report["roll"]["replicas"], "2")
        self.assertEqual(report["records"]["count"], 7 + 7 + 3 + 3, "a claim and a submission each, three close claims and merges")
        self.assertEqual(report["records"]["refused"], 0)
        self.assertTrue(report["reader"]["decided"])
        self.assertEqual(report["reader"]["signature_checks"], 20, "one ssh-keygen a record")
        self.assertGreater(report["repo"]["round_files"], 0)
        self.assertEqual(report["repo"]["round_commits"], 3, "one a batch: the claims, the submissions, the closing")
        self.assertEqual(set(report["repo"]["kib_after"]), {"loose", "packed"})
        self.assertGreater(report["waldo_join_load_seconds"], 0, "loaded from its file, once a relay process, not a cache hit")
        for part in ("requests", "records"):
            self.assertTrue({"mean", "p50", "p95", "max"} <= set(report[part]["seconds"]), report[part])


if __name__ == "__main__":
    unittest.main()
