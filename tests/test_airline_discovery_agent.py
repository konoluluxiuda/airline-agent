"""The constrained discovery agent uses actual search feedback and the existing attempt ledger."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import Mock, patch
import unittest
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("src", "scripts", "experiments/airline_business")]
from airline_postgres_aftersales import PostgresAftersales, build_aftersales
from airline_discovery_agent import PROBES, SEARCH
from run_aftersales_pair import ACTOR, OTHER_ACTOR, WORKSPACE, business_digest, seed
from run_aftersales_provider_probe import completion
from support_workbench.airline.aftersales_provider_dispatch import initialize_aftersales_provider_runs
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.provider_store import ProviderBudgetStore
from support_workbench.airline_postgres_state import AFTERSALES_BUDGET_FILE, AFTERSALES_LIVE_BUDGET_CONFIG
from types import SimpleNamespace


class FlightDiscoveryAgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source, cls.policy, _, _ = validate_sources()
        cls.booking_end = max(day for flight in cls.source["flights"].values() for day in flight["dates"])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)
        self.service = seed(path, {"order_id": "0BMOWC", "mutations": []}, self.source, self.policy, self.booking_end)
        initialize_aftersales_provider_runs(self.service.repository, WORKSPACE)
        self.budget = ProviderBudgetStore(path / AFTERSALES_BUDGET_FILE, workspace=WORKSPACE,
                                          **AFTERSALES_LIVE_BUDGET_CONFIG)
        state = SimpleNamespace(workspace=WORKSPACE, path=path, metadata={"aftersales_provider":"deepseek-v2"},
                                config={"dsn":"unused","queue_schema":"unused"})
        queue = Mock()
        queue.effect_guard.side_effect = nullcontext
        queue.bound.side_effect = lambda _claim: nullcontext()
        queue.current_claim.return_value = {}
        with patch("airline_postgres_aftersales.AftersalesQueueStore", return_value=queue):
            self.host = build_aftersales(state, self.service, worker=True,
                                         api_key="sk-synthetic-discovery-only")._agent

    def run_turn(self, text, responses, *, schedule=False):
        def reply(_transport, request):
            checkpoint = self.budget.summary()
            self.assertEqual(checkpoint["pending_attempts"], 1)
            history = json.loads(request.content)["messages"]
            self.assertNotIn("0BMOWC", history[-1]["content"])
            stage = responses.pop(0)
            action = stage(json.loads(history[-1]["content"])) if callable(stage) else stage
            return completion(action, checkpoint["attempts_reserved"])
        inputs = {"reservation_id": "0BMOWC", "reservation_version": 1, "fields": {},
                  "text": text, "party_size": 2, "previous_criteria": {}, "search_flights": True}
        actor = OTHER_ACTOR if schedule else ACTOR
        if schedule:
            owner = self.service.session(actor)["owner_id"]
            inputs.update(reservation_id=None, reservation_version=None, party_size=None, schedule_owner=owner)
        before = business_digest(self.service)
        with patch.object(httpx.HTTPTransport, "handle_request", autospec=True, side_effect=reply):
            result = self.host.execute(actor, uuid4().hex, inputs, time.time()+50)
        self.assertEqual(before, business_digest(self.service))
        self.assertEqual(responses, [])
        return result

    def test_decisions_bracket_actual_search_and_all_amounts_are_host_owned(self):
        def deliver(user):
            self.assertEqual(user["tool_feedback"]["items"][0]["flight_number"], "HAT019")
            self.assertEqual(user["tool_feedback"]["items"][0]["delta_cents"], -2400)
            return {"type":"answer","message":"fictional receipt and 0 payment"}
        result = self.run_turn("请给两人找2024年5月16日最晚15:00起飞最便宜的经济舱。",
                               [{"type":"tool", "name":SEARCH, "arguments":{}}, deliver])
        self.assertEqual(result["counters"], {"model_calls":2, "tool_calls":1})
        self.assertEqual(result["trace"][0]["tool"], SEARCH)
        self.assertEqual(result["flight_options"]["items"][0]["total_fare_cents"], 29400)
        self.assertNotIn("fictional", str(result))
        self.assertEqual(self.budget.summary()["settled_attempts"], 2)

    def test_schedule_traveler_without_ticket_can_search_but_cannot_quote_a_difference(self):
        with patch.object(self.service, "_reservation", side_effect=AssertionError("read nonexistent ticket")):
            result = self.run_turn("两人从迈阿密到洛杉矶，2024年5月16日最晚15:00起飞，预算300元，找经济舱。", [
                {"type": "tool", "name": SEARCH, "arguments": {}},
                {"type": "answer", "message": "show_options"},
            ], schedule=True)
        options = result["flight_options"]
        self.assertEqual(options["mode"], "schedule")
        self.assertIsNone(options["reservation_id"])
        self.assertEqual(options["items"][0]["total_fare_cents"], 29400)
        self.assertIsNone(options["items"][0]["delta_cents"])
        self.assertEqual(result["counters"], {"model_calls": 2, "tool_calls": 1})
        with self.assertRaises(AirlineError):
            PostgresAftersales._followup_result(result, "0BMOWC", 1, True)

    def test_schedule_extra_budget_or_missing_party_requires_clarification(self):
        for msg in ("从迈阿密到洛杉矶，2024年5月16日经济舱，预算300元。",
                    "两人从迈阿密到洛杉矶，2024年5月16日经济舱，最多补差30元。"):
            with self.subTest(msg=msg):
                result = self.run_turn(msg, [{"type":"needs_info", "message":"clarify"}], schedule=True)
                self.assertEqual(result["state"], "needs_info")
                self.assertTrue(result["flight_options"]["missing"])
                self.assertEqual(result["counters"]["tool_calls"], 0)

    def test_missing_budget_basis_cannot_trigger_an_underconstrained_search(self):
        result = self.run_turn("预算300元，想找2024年5月16日最便宜的经济舱。", [
            {"type":"tool","name":SEARCH,"arguments":{}}])
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["counters"]["tool_calls"], 0)

    def negotiation_turn(self, actions, *, locked=(), earliest="06:00", latest="11:59", cap=3000, **policy):
        # Isolate the worker permission boundary: these criteria stand in for
        # the previously tested parser, while fares and inventory are real fixture rows.
        criteria = {"target_date": "2024-05-16", "cabin": "economy", "earliest_departure": earliest,
                    "latest_departure": latest, "max_extra_cents": cap,
                    "negotiation": {"allowed": ["budget", "time"], "locked": list(locked), **policy}}
        with patch("airline_flight_preferences.parse_preferences", return_value=(criteria, [], "")):
            return self.run_turn("预算和时间冲突先算给我看，仍只查询。", actions)

    @staticmethod
    def call(name):
        return {"type":"tool", "name":name, "arguments":{}}

    def test_exact_empty_then_model_can_choose_time_first_and_budget_second(self):
        def choose_budget(user):
            self.assertEqual([h["tool"] for h in user["tool_history"]], [SEARCH, PROBES["time"]])
            self.assertEqual(user["tool_feedback"]["items"][0]["flight_number"], "HAT232")
            self.assertEqual(user["tool_feedback"]["minutes_later"], 61)
            self.assertEqual(user["original_status"], "empty")
            self.assertEqual(user["next_actions"], [self.call(PROBES["budget"])])
            return self.call(PROBES["budget"])
        def choose_stop(user):
            self.assertEqual(user["tool_feedback"]["over_budget_cents"], 1200)
            self.assertEqual(user["next_actions"], [{"type": "needs_info", "message": "choose_tradeoff"}])
            return {"type":"needs_info", "message":"traveler decides"}
        result = self.negotiation_turn([self.call(SEARCH), self.call(PROBES["time"]), choose_budget, choose_stop])
        self.assertEqual(result["state"], "needs_info")
        options = result["flight_options"]
        self.assertEqual((options["status"], options["items"], options["matched_count"]), ("empty", [], 0))
        self.assertEqual(options["criteria"]["max_extra_cents"], 3000)
        self.assertEqual(options["criteria"]["latest_departure"], "11:59")
        budget, later = options["tradeoffs"]
        self.assertEqual((budget["item"]["flight_number"], budget["over_budget_cents"]), ("HAT008", 1200))
        self.assertEqual((later["item"]["flight_number"], later["item"]["delta_cents"]), ("HAT232", 2800))
        self.assertEqual(result["counters"], {"model_calls":4, "tool_calls":3})
        self.assertEqual(self.budget.summary()["settled_attempts"], 4)

    def test_single_fallback_goal_stops_on_success_but_can_continue_after_empty_probe(self):
        actions = [self.call(SEARCH), self.call(PROBES["budget"])]
        finish = {"type": "needs_info", "message": "choose_tradeoff"}
        early = self.negotiation_turn([*actions, finish], goal="first_feasible", preferred="budget")
        self.assertEqual([(r["dimension"], r["status"]) for r in early["flight_options"]["tradeoffs"]],
                         [("budget", "available")])
        self.assertEqual(early["counters"], {"model_calls": 3, "tool_calls": 2})

        def inspect_failed_probe(user):
            self.assertEqual(user["tool_feedback"]["status"], "empty")
            return self.call(PROBES["time"])
        later = self.negotiation_turn([*actions, inspect_failed_probe, finish], latest="10:00",
                                      goal="first_feasible", preferred="budget")
        self.assertEqual([(r["dimension"], r["status"]) for r in later["flight_options"]["tradeoffs"]],
                         [("budget", "empty"), ("time", "available")])

    def test_hard_window_or_nonempty_result_cannot_trigger_extra_diagnostics(self):
        output = self.negotiation_turn([self.call(SEARCH), self.call(PROBES["time"])], locked=["time"])
        self.assertEqual(output["state"], "stopped")
        self.assertEqual([step["tool"] for step in output["trace"]], [SEARCH])
        output = self.negotiation_turn([self.call(SEARCH), self.call(PROBES["budget"])], cap=4500)
        self.assertEqual(output["state"], "stopped")
        self.assertEqual([step["tool"] for step in output["trace"]], [SEARCH])

    def test_probe_requires_exact_empty_once_and_no_repeated_diagnostics(self):
        for sequence, expected in (([PROBES["time"]], []),
                                   ([SEARCH, PROBES["budget"], PROBES["budget"]], [SEARCH, PROBES["budget"]])):
            result = self.negotiation_turn([self.call(name) for name in sequence])
            self.assertEqual(result["state"], "stopped")
            self.assertEqual([step["tool"] for step in result["trace"]], expected)
            self.assertNotIn("flight_options", result)
            self.assertEqual(result["rejected_tool"], sequence[-1])

    def test_settled_malformed_model_action_after_empty_hands_off_to_fixed_probes(self):
        # These are actual mock HTTP completion bodies processed by the real adapter,
        # lease-aware host and persistent budget ledger, not an injected host exception.
        invalid = {"type": "invalid_tool", "message": "untrusted near misses"}
        output = self.negotiation_turn([self.call(SEARCH), invalid])
        self.assertEqual(output["state"], "needs_info")
        self.assertIn("固定规则", output["action"]["message"])
        self.assertNotIn("untrusted", str(output))
        data = output["flight_options"]
        self.assertEqual((data["delivery_mode"], data["fallback_reason"], data["items"]),
                         ("fixed_fallback", "settled_invalid_action", []))
        self.assertEqual([(row["dimension"], row["item"]["flight_number"]) for row in data["tradeoffs"]],
                         [("budget", "HAT008"), ("time", "HAT232")])
        self.assertEqual(data["criteria"]["max_extra_cents"], 3000)
        self.assertEqual(output["counters"], {"model_calls": 2, "tool_calls": 3})
        self.assertEqual([step.get("decision_source") for step in output["trace"]],
                         [None, "fixed_fallback", "fixed_fallback"])
        self.assertTrue(all(step["model_step"] is None for step in output["trace"][1:]))
        self.assertEqual(self.budget.summary()["settled_attempts"], 2)
        self.assertEqual(self.budget.summary()["unknown_attempts"], 0)

    def test_offline_negotiation_is_fixed_rules_with_no_model_or_ledger_reservations(self):
        self.host.provider_mode = "postgres-worker-v2-mock"
        with patch.object(self.host, "discovery_factory", side_effect=AssertionError("unexpected model decision")):
            both = self.negotiation_turn([])
            strict = self.negotiation_turn([], locked=["budget", "time"])
            early = self.negotiation_turn([], goal="first_feasible", preferred="time")
        self.assertEqual(both["flight_options"]["delivery_mode"], "fixed_rules")
        self.assertEqual(both["counters"], {"model_calls": 0, "tool_calls": 3})
        self.assertEqual([r["item"]["flight_number"] for r in both["flight_options"]["tradeoffs"]], ["HAT008", "HAT232"])
        for step in both["trace"]:
            self.assertEqual((step["decision_source"], step["model_step"]), ("fixed_rules", None))
        self.assertEqual(strict["flight_options"]["status"], "empty")
        self.assertEqual(strict["counters"], {"model_calls": 0, "tool_calls": 1})
        self.assertNotIn("tradeoffs", strict["flight_options"])
        self.assertEqual([r["dimension"] for r in early["flight_options"]["tradeoffs"]], ["time"])
        self.assertEqual(self.budget.summary()["attempts_reserved"], 0)

    def test_fixed_handoff_respects_locks_preference_and_previously_completed_reads(self):
        invalid = {"type": "answer", "message": "untrusted", "other": 42}
        original = self.negotiation_turn([self.call(SEARCH), self.call(PROBES["time"]), invalid])
        self.assertEqual([step["tool"] for step in original["trace"]], [SEARCH, PROBES["time"], PROBES["budget"]])
        self.assertEqual(original["trace"][-1]["decision_source"], "fixed_fallback")
        self.assertEqual(original["counters"], {"model_calls": 3, "tool_calls": 3})
        locked = self.negotiation_turn([self.call(SEARCH), invalid], locked=["time"])
        self.assertEqual([r["dimension"] for r in locked["flight_options"]["tradeoffs"]], ["budget"])
        early = self.negotiation_turn([self.call(SEARCH), invalid], goal="first_feasible", preferred="time")
        self.assertEqual([r["dimension"] for r in early["flight_options"]["tradeoffs"]], ["time"])
        self.assertEqual(self.budget.summary()["settled_attempts"], 7)

    def test_malformed_answer_never_recovers_available_no_permission_unknown_or_illegal_tool(self):
        def timeout(_):
            raise httpx.ReadTimeout("opaque transport loss")

        invalid = {"unexpected": "format"}
        cases = [
            ([invalid], {}, "aftersales_provider_rejected", 0),
            ([self.call(SEARCH), invalid], {"cap": 4500}, "aftersales_provider_rejected", 1),
            ([self.call(SEARCH), invalid], {"locked": ["time", "budget"]}, "aftersales_provider_rejected", 1),
            ([self.call(SEARCH), self.call("submit_quote")], {}, "aftersales_provider_rejected", 1),
            ([self.call(SEARCH), timeout], {}, "aftersales_provider_unknown", 1),
        ]
        for actions, policy, reason, tool_count in cases:
            result = self.negotiation_turn(actions, **policy)
            self.assertEqual((result["state"], result["stop_reason"], result["counters"]["tool_calls"]),
                             ("stopped", reason, tool_count))
            self.assertNotIn("flight_options", result)
        self.assertEqual(self.budget.summary()["unknown_attempts"], 1)
        self.assertEqual(self.budget.summary()["attempts_reserved"], 9)

    def test_fixed_handoff_stops_before_lookup_when_dependencies_change(self):
        original = self.host._active
        def stale_after_model_rejection(tx, actor, run_id, tools):
            if self.budget.summary()["settled_attempts"] == 2:
                raise AirlineError("stale_state")
            return original(tx, actor, run_id, tools)
        with patch.object(self.host, "_active", side_effect=stale_after_model_rejection):
            with self.assertRaises(AirlineError) as error:
                self.negotiation_turn([self.call(SEARCH), {"invalid": "format"}])
        self.assertEqual(error.exception.code, "stale_state")
        self.assertEqual(self.budget.summary()["settled_attempts"], 2)

    def test_reusing_finished_search_requires_same_flight_order_and_version(self):
        previous = {"state":"answer", "flight_options":{"reservation_id":"0BMOWC","reservation_version":1},
                    "comparison":None}
        self.assertEqual(PostgresAftersales._followup_result(previous,"0BMOWC",1,True), previous["flight_options"])
        for order, version, search in [("4G94T6",1,True), ("0BMOWC",2,True), ("0BMOWC",1,False)]:
            with self.assertRaises(AirlineError):
                PostgresAftersales._followup_result(previous,order,version,search)
