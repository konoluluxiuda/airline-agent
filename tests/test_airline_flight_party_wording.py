"""A group price and seat search must cover every member of the party."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from airline_flight_preferences import parse_preferences


def turn(text, previous=None):
    base = {"origin": "PHL", "destination": "LGA", "target_date": "2024-05-16"}
    return parse_preferences(text, previous or base, schedule=True)


class PartyWordingTest(unittest.TestCase):
    def test_named_subgroups_and_explicit_total_are_not_double_counted(self):
        for words in ("两位大人和一位孩子", "2名成人、1名儿童", "两成人一儿童",
                      "一共三人，其中两名成人和一个孩子", "两位成人和一位孩子，总共三人"):
            with self.subTest(words=words):
                criteria, missing, _ = turn(words + "，每人票价最多100元")
                self.assertEqual((criteria["party_size"], criteria["max_total_cents"], missing), (3, 30000, []))

    def test_corrected_total_replaces_prior_counts(self):
        prior, _, _ = turn("2名成人和1名儿童，每人票价最多100元")
        for words in ("原来三个人，改为两个人", "不是三位，是两位", "现在两人"):
            with self.subTest(words=words):
                criteria, missing, _ = turn(words, prior)
                self.assertEqual((criteria["party_size"], criteria["max_total_cents"], missing), (2, 20000, []))

    def test_ambiguous_party_survives_unrelated_followup_until_total_confirmed(self):
        for words in ("两到三人", "三人或四人", "两三个人", "两位大人带孩子", "两位成人一位儿童，共四人", "2.5个人"):
            with self.subTest(words=words):
                criteria, missing, _ = turn(words)
                self.assertEqual(missing, ["party_size"])
                self.assertNotIn("party_size", criteria)
                criteria, missing, _ = turn("选经济舱", criteria)
                self.assertEqual(missing, ["party_size"])
                criteria, missing, _ = turn("一共三人", criteria)
                self.assertEqual((missing, criteria["party_size"]), ([], 3))

    def test_age_specific_fare_needs_explicit_uniform_fare_assumption(self):
        criteria, missing, prompt = turn("两位大人和一位孩子，儿童票能半价吗？")
        self.assertEqual((missing, criteria["party_size"]), (["party_size"], 3))
        self.assertIn("相同模拟舱价", prompt)
        criteria, missing, _ = turn("接受同价", criteria)
        self.assertEqual((missing, criteria["party_size"]), ([], 3))
