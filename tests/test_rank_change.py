import unittest

import tests  # noqa: F401
from utils.helpers import compute_rank_change


class RankChangeTest(unittest.TestCase):
    def test_lp_changes(self):
        cases = [
            (("Gold II", 40), ("Gold II", 61), (21, None)),
            (("Gold II", 40), ("Gold II", 22), (-18, None)),
            (("Gold I", 90), ("Platinum IV", 10), (20, "promoted")),
            (("Platinum IV", 0), ("Gold I", 75), (-25, "demoted")),
            (("Diamond I", 95), ("Master", 15), (20, "promoted")),
            (("Master", 400), ("Grandmaster", 420), (20, "promoted")),
            (("Unranked", 0), ("Gold IV", 10), (None, None)),
        ]
        for old, new, expected in cases:
            with self.subTest(old=old, new=new):
                self.assertEqual(compute_rank_change(*old, *new), expected)
