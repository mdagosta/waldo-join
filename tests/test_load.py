import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import load  # noqa: E402


# tools/load.py at N=8: what `make load N=500` measures, small enough for `make test`. Every step has to land for its
# numbers to mean anything: the requests admitted, the roll to all N with two replicas, every record taken, the round decided.
class LoadTest(unittest.TestCase):
    def test_a_round_at_n_identities_lands_and_is_measured(self):
        report = load.measure(8)
        self.assertEqual(report["requests"]["count"], 5, "N less the organizer's own three")
        self.assertEqual(report["roll"]["identities"], 8)
        self.assertEqual(report["roll"]["replicas"], "2")
        self.assertEqual(report["records"]["count"], 8 + 8 + 3 + 3, "a claim and a submission each, three close claims and merges")
        self.assertEqual(report["records"]["refused"], 0)
        self.assertTrue(report["reader"]["decided"])
        self.assertEqual(report["reader"]["signature_checks"], 22, "one ssh-keygen a record")
        self.assertGreater(report["repo"]["round_files"], 0)
        for part in ("requests", "records"):
            self.assertTrue({"mean", "p50", "p95", "max"} <= set(report[part]["seconds"]), report[part])


if __name__ == "__main__":
    unittest.main()
