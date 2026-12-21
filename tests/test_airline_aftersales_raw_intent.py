"""Provider stub tests for the read-only conversation parser."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from airline_aftersales_raw_intent import FIELDS, decide_raw_turn, sanitize_raw_text
from support_workbench.airline.deepseek_provider import ProviderError


class AftersalesRawIntentTest(unittest.TestCase):
    @staticmethod
    def answer(decision):
        return lambda messages, definitions: {"type": "answer", "message": json.dumps(decision)}

    @staticmethod
    def comparison(**fields):
        return {"intent": "compare", "fields": dict.fromkeys(FIELDS) | fields}

    def test_implicit_comparison_leaves_partial_date_for_followup(self):
        text = ("这趟出差改时间了。不去的话原卡能回来多少？如果坐20号的HAT153商务舱，"
                "价格又差多少？先给我个数，我没同意动订单。")
        decision = self.comparison(flight_number="HAT153", cabin="business", reason="change_of_plan")
        self.assertEqual(decide_raw_turn(self.answer(decision), text, {}), decision)
        fabricated = self.comparison(**(decision["fields"] | {"target_date": "2024-05-20"}))
        self.assertEqual(decide_raw_turn(self.answer(fabricated), text, {}), decision)
        incomplete = {"intent": "compare", "fields": {"flight_number": "HAT153",
                                                      "cabin": "business", "reason": "change_of_plan"}}
        self.assertEqual(decide_raw_turn(self.answer(incomplete), text, {}), decision)

    def test_followup_keeps_verified_prior_fields(self):
        decision = self.comparison(target_date="2024-05-20")
        preceding = {"fields": {"flight_number": "HAT153", "cabin": "business", "reason": "change_of_plan"},
                     "missing": ["target_date"]}
        text = "我说的是２０２４年５月２０日，行程有变。"
        explicit = self.comparison(target_date="2024-05-20", reason="change_of_plan")
        # A model cannot drop an unrelated field that the prior pending context established.
        self.assertEqual(decide_raw_turn(self.answer(explicit), text, preceding), self.comparison(
            target_date="2024-05-20", flight_number="HAT153", cabin="business", reason="change_of_plan"
        ))
        # Without a prior missing comparison, the same previous values are unusable.
        with self.assertRaisesRegex(ProviderError, "provider_ungrounded_aftersales_intent"):
            decide_raw_turn(self.answer(self.comparison(**(decision["fields"] | {"flight_number": "HAT153"}))),
                            text, {**preceding, "missing": []})

    def test_explicit_correction_accepts_only_current_flight(self):
        text = ("行程有变，帮我对比改到2024年5月20日的HAT153商务舱和退票。"
                "更正一下，HAT153先别看，目标是同日同舱的HAT214，先算钱别提交。")
        correct = self.comparison(
            flight_number="HAT214", target_date="2024-05-20", cabin="business", reason="change_of_plan")
        self.assertEqual(decide_raw_turn(self.answer(correct), text, {}), correct)
        stale = self.comparison(**(correct["fields"] | {"flight_number": "HAT153"}))
        with self.assertRaisesRegex(ProviderError, "provider_ungrounded_aftersales_intent"):
            decide_raw_turn(self.answer(stale), text, {})
        multiple = "想知道HAT153或者HAT214哪班可改，以及退票金额。"
        self.assertEqual(decide_raw_turn(self.answer(self.comparison(flight_number="HAT153")), multiple, {}),
                         {"intent": "clarify"})

    def test_reason_must_be_grounded_and_cannot_inherit_an_explicit_negation(self):
        prior = {"fields": {"reason": "airline_cancelled"}, "missing": ["target_date"]}
        text = "不是因为航司取消，日期是2024-5-20。"
        invalid = self.comparison(target_date="2024-05-20", reason="airline_cancelled")
        with self.assertRaisesRegex(ProviderError, "provider_ungrounded_aftersales_intent"):
            decide_raw_turn(self.answer(invalid), text, prior)
        valid = self.comparison(target_date="2024-05-20")
        self.assertEqual(decide_raw_turn(self.answer(valid), text, prior), valid)

    def test_retry_and_ambiguous_results_do_not_authorize_actions(self):
        for shape in ({"intent": "refund"}, {"intent": "compare", "fields": {"refund_cents": 10}},
                      {"intent": "unsupported", "quote_id": "abc"}, {"intent": "clarify", "text": "prewritten"}):
            with self.subTest(shape=shape), self.assertRaisesRegex(ProviderError, "provider_invalid_aftersales_intent"):
                decide_raw_turn(self.answer(shape), "先问问退改。", {})
        action = {"type": "tool", "name": "anything", "arguments": {}}
        with self.assertRaisesRegex(ProviderError, "provider_invalid_aftersales_intent"):
            decide_raw_turn(lambda messages, definitions: action, "先问问退改。", {})

    def test_wire_payload_masks_direct_identifiers_and_omits_extraneous_context(self):
        text = ("行程有变，2024年5月20日HAT153，gift_card_sample123，"
                "credit_card_9999，demo@example.com，139-0000-0000，sk-demo_secret12。")
        context = {"fields": {"cabin": "business", "actor": "private_actor"},
                   "missing": ["target_date", "payment_id"], "reservation_id": "private_order"}
        expected = self.comparison(
            flight_number="HAT153", target_date="2024-05-20", cabin="business", reason="change_of_plan")

        def invoke(messages, definitions):
            self.assertEqual(definitions, [])
            self.assertEqual([item["role"] for item in messages], ["system", "user"])
            user = json.loads(messages[-1]["content"])
            self.assertEqual(user["context"], {"fields": {"cabin": "business"}, "missing": ["target_date"]})
            self.assertEqual(user["text"], sanitize_raw_text(text))
            for secret in ("sample123", "credit_card_9999", "demo@example.com", "139-0000-0000", "demo_secret12"):
                self.assertNotIn(secret, user["text"])
            return self.answer(expected)(messages, definitions)

        self.assertEqual(decide_raw_turn(invoke, text, context), expected)
        self.assertEqual(sanitize_raw_text(sanitize_raw_text(text)), sanitize_raw_text(text))
