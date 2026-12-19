"""0028 e3a: the B1-r6 generator suite (23 generators x 2000 runs, seed 7), the targeted r5/r6 cases and the
איפכא gen_fix replica, run against command_center.expenses_ledger (the ported module). Synthetic only."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger_r6_suite as S  # noqa: E402

N = int(os.environ.get("LEDGER_GEN_RUNS", "2000"))


class Generators(unittest.TestCase):
    def test_all_generators_zero_errors(self):
        self.assertEqual(len(S.GENERATORS), 23)
        for name, kw in S.GENERATORS.items():
            with self.subTest(name):
                bad, worst = S.run(N, 7, **kw)
                self.assertEqual(bad, 0, (name, worst))

    def test_ifcha_gen_replica(self):
        self.assertEqual(set(S.test_ifcha_gen_replica(N).values()), {0})


class Targeted(unittest.TestCase):
    pass


for _n in ("test_scenarios", "test_window_boundary_exact_7", "test_latest_anchor_wins_and_tie_by_index",
           "test_cross_month_unpaired_attribution", "test_pending_window_floor_and_no_offset", "test_excluded_floor_on_negative_group",
           "test_targeted_r5", "test_r6_n1_exact_tier_pinned", "test_r6_n2_orphans", "test_r6_n3_needs_review",
           "test_r6_n4_settled_through_15", "test_r6_n5_provisional", "test_r6_n7_cardinality_and_order", "test_r6_mutant_pins",
           "test_r7_carry_tie_break_pinned"):
    setattr(Targeted, _n, (lambda f: lambda self: f())(getattr(S, _n)))


if __name__ == "__main__":
    unittest.main()
