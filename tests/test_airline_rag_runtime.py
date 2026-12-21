"""A3 actual-graph and in-process HTTP integration, without labels/providers.

Business setup helpers come from the A2 test module by composition, never test
inheritance. All mutations use new temporary business/Agent files. No existing
demo state, credential, review-only material, port or real model is used.
"""

from copy import deepcopy
import hashlib
from importlib.util import find_spec
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import test_airline_agent_runtime as a2_fixture
from fastapi.testclient import TestClient
from support_workbench.airline.agent_runtime import AgentController, RagFeedbackFixture
from support_workbench.airline.agent_store import AgentStore
from support_workbench.airline.api import create_app
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.policy_index import PolicyIndex, RETRIEVER


@unittest.skipUnless(find_spec("langchain") is not None, "isolated pinned framework environment required")
class AirlineRagRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        a2_fixture.AirlineAgentRuntime.setUpClass.__func__(cls)

    def setUp(self):
        a2_fixture.AirlineAgentRuntime.setUp(self)
        self.index = PolicyIndex.load()
        self.intent = "modify flight reservation 2024-05-16 HAT008 economy gift_card_1617909"

    def close_controllers(self):
        a2_fixture.AirlineAgentRuntime.close_controllers(self)

    def request(self, text=None):
        return a2_fixture.AirlineAgentRuntime.request(self, text)

    def wait(self, controller, run_id):
        return a2_fixture.AirlineAgentRuntime.wait(self, controller, run_id)

    def effects(self):
        return a2_fixture.AirlineAgentRuntime.effects(self)

    def controller(self, factory=None, index=None, store=None):
        options = {"policy_index": self.index if index is None else index}
        if factory is not None:
            options["model_factory"] = factory
        controller = AgentController(self.service, store or self.store, **options)
        self.controllers.append(controller)
        return controller

    def client(self, controller):
        tokens = {name: secrets.token_urlsafe(24) for name in self.members}
        headers = {name: {"Authorization": "Bearer " + token} for name, token in tokens.items()}
        client = TestClient(create_app(self.service, {
            hashlib.sha256(token.encode()).hexdigest(): name for name, token in tokens.items()
        }, agent=controller))
        self.addCleanup(client.close)
        return client, headers

    def policy_request(self, client, headers, request, operation, body):
        return client.post(f"/requests/{request['request_id']}/policy-{operation}",
                           headers=headers["owner"], json=body)

    def business_records(self):
        with self.repo.transaction(self.service.workspace) as tx:
            return {kind: tx.list(kind) for kind in ("reservation", "profile", "flight", "request",
                                                     "quote", "confirmation", "ledger", "receipt")}

    def start_and_wait(self, controller, request, key="a3-run"):
        run = controller.start(self.owner, request["request_id"], request["revision"], key)
        return self.wait(controller, run["run_id"])

    def test_real_graph_counts_prefetch_and_consumes_policy_before_flight_feedback(self):
        observed = []
        fixture = RagFeedbackFixture()
        def model(messages, definitions):
            observed.append(deepcopy(messages))
            return fixture(messages, definitions)
        controller, request = self.controller(lambda: model), self.request()
        before = self.effects()
        with patch.object(self.index, "search", wraps=self.index.search) as search:
            run = self.start_and_wait(controller, request)
        self.assertEqual(run["state"], "proposal_ready")
        self.assertEqual(run["counters"], {"models": 4, "tools": 4, "total_models": 4, "total_tools": 4})
        self.assertEqual([row["kind"] for row in run["dispatches"]],
                         ["tool", "model", "tool", "model", "tool", "model", "tool", "model"])
        self.assertEqual([[message["name"] for message in messages if message["role"] == "tool"]
                          for messages in observed], [
                              ["read_reservation"],
                              ["read_reservation", "search_policy"],
                              ["read_reservation", "search_policy", "search_flights"],
                              ["read_reservation", "search_policy", "search_flights", "quote_change"],
                          ])
        search.assert_called_once_with(self.intent, limit=3)
        evidence = run["action"]["host_policy_evidence"]
        self.assertEqual(evidence["query"], self.intent)
        self.assertEqual(evidence["retriever"], RETRIEVER)
        for parent in evidence["parents"]:
            self.assertEqual(parent, self.index.read(parent["evidence_id"]))
        quote = self.service.get_quote(self.owner, run["action"]["quote_id"])
        self.assertEqual(quote["proposal"]["delta_cents"], 4200)
        self.assertEqual(before, self.effects(), "retrieval and quote must not book, consume seats or pay")

    def test_http_graph_start_current_and_idempotent_read_keep_budget_and_evidence(self):
        controller, request = self.controller(), self.request()
        client, headers = self.client(controller)
        capabilities = client.get("/agent-capabilities").json()
        self.assertEqual(capabilities["policy_retriever"], "bm25-parent-child-v1")
        self.assertEqual(capabilities["policy_index"]["counts"]["source_documents"], 1)
        path = f"/requests/{request['request_id']}/agent-runs"
        response = client.post(path, headers=headers["owner"], json={"revision": 1, "start_key": "a3-http"})
        self.assertEqual(response.status_code, 200)
        done = self.wait(controller, response.json()["run_id"])
        self.assertEqual(done["state"], "proposal_ready")
        restored = client.get(path + "/current", headers=headers["owner"]).json()["run"]
        self.assertEqual(restored["action"]["host_policy_evidence"], done["action"]["host_policy_evidence"])
        again = client.post(path, headers=headers["owner"], json={"revision": 1, "start_key": "a3-http"}).json()
        self.assertFalse(again["created"])
        self.assertEqual(again["counters"], done["counters"])
        self.assertEqual(client.get("/agent-runs/" + done["run_id"], headers=headers["other"]).status_code, 403)

    def test_chinese_empty_query_is_verbatim_needs_info_without_flight_or_quote(self):
        text = "基础经济舱可以修改航班吗？"
        controller, request = self.controller(), self.request(text)
        before = self.effects()
        with patch.object(self.index, "search", wraps=self.index.search) as search, \
             patch.object(self.service, "search_flights", wraps=self.service.search_flights) as flights:
            run = self.start_and_wait(controller, request)
        self.assertEqual(run["state"], "needs_info")
        self.assertEqual((run["counters"]["models"], run["counters"]["tools"]), (2, 2))
        self.assertIn("空结果不能证明规则不存在", run["action"]["message"])
        search.assert_called_once_with(text, limit=3)
        flights.assert_not_called()
        self.assertEqual(before, self.effects())
        self.assertIsNone(self.service.get_request(self.owner, request["request_id"])["quote_id"])

    def test_long_saved_query_requests_clarification_without_silent_truncation_or_search(self):
        text = "flight " * 350
        controller, request = self.controller(), self.request(text)
        with patch.object(self.index, "search", wraps=self.index.search) as search:
            run = self.start_and_wait(controller, request)
        self.assertEqual(run["state"], "needs_info")
        self.assertEqual((run["counters"]["models"], run["counters"]["tools"]), (1, 1))
        search.assert_not_called()
        self.assertEqual(self.service.get_request(self.owner, request["request_id"])["text"], text)
        self.assertEqual(next(item["content"] for item in run["transcript"] if item["role"] == "user"), text)

    def test_new_revision_and_reopen_preserve_accumulated_budgets_and_old_delivery_fence(self):
        controller, request = self.controller(), self.request("仅中文检索条件")
        first = self.start_and_wait(controller, request, "first-revision")
        self.assertEqual(first["state"], "needs_info")
        updated = self.service.supplement(self.owner, request["request_id"], 1, self.intent)
        second = self.start_and_wait(controller, updated, "second-revision")
        self.assertEqual(second["state"], "proposal_ready")
        self.assertEqual((second["counters"]["total_models"], second["counters"]["total_tools"]), (6, 6))
        stale = controller.get(self.owner, first["run_id"])
        self.assertTrue(stale["stale"])
        self.assertIsNone(stale["action"])
        self.assertEqual(stale["transcript"], [])
        reopened = AgentStore(self.store.path, clock=lambda: self.now[0])
        self.assertEqual(reopened.recover(self.service.workspace)["recovered"], 0)
        restored = self.controller(store=reopened).get(self.owner, second["run_id"])
        self.assertEqual(restored["counters"], second["counters"])
        self.assertEqual(restored["action"], second["action"])

    def test_startup_unknown_is_queryable_but_never_invokes_graph_or_refunds_prefetch(self):
        request = self.request()
        pending = self.store.start(self.service.workspace, "owner", request["request_id"], 1, "crashed-key")
        self.store.reserve(self.service.workspace, "owner", pending["run_id"], "tool")
        reopened = AgentStore(self.store.path, clock=lambda: self.now[0])
        self.assertEqual(reopened.recover(self.service.workspace)["unknown"], 1)
        invoked = []
        def forbidden(messages, definitions):
            invoked.append(True)
            raise AssertionError("query must not invoke a graph callback")
        controller = self.controller(lambda: forbidden, store=reopened)
        replay = controller.start(self.owner, request["request_id"], 1, "crashed-key")
        self.assertFalse(replay["created"])
        self.assertEqual(replay["state"], "unknown")
        self.assertEqual(replay["counters"]["total_tools"], 1)
        self.assertEqual(controller.current(self.owner, request["request_id"])["run"]["run_id"], pending["run_id"])
        self.assertEqual(invoked, [])

    def test_manual_http_search_and_seen_child_parent_reads_have_no_business_or_agent_side_effect(self):
        controller, request = self.controller(), self.request()
        client, headers = self.client(controller)
        before = self.business_records()
        result = self.policy_request(client, headers, request, "search", {"revision": 1, "query": "basic economy", "limit": 3})
        self.assertEqual(result.status_code, 200)
        data = result.json()
        for evidence in (data["hits"][0], data["parents"][0]):
            response = self.policy_request(client, headers, request, "read", {"revision": 1, "evidence_id": evidence["evidence_id"]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["evidence"], self.index.read(evidence["evidence_id"]))
        self.assertEqual(before, self.business_records())
        self.assertIsNone(self.store.current(self.service.workspace, "owner", request["request_id"], 1))

    def test_manual_observed_ids_are_isolated_by_actor_request_and_revision(self):
        controller, request = self.controller(), self.request()
        client, headers = self.client(controller)
        data = self.policy_request(client, headers, request, "search", {"revision": 1, "query": "basic economy"}).json()
        evidence_id = data["parents"][0]["evidence_id"]
        second = self.request()
        response = self.policy_request(client, headers, second, "read", {"revision": 1, "evidence_id": evidence_id})
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "evidence_not_observed"))
        other_request = self.service.create_request(Actor("other"), "00GMVN", "modify flight")
        response = client.post(f"/requests/{other_request['request_id']}/policy-read", headers=headers["other"],
                               json={"revision": 1, "evidence_id": evidence_id})
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "evidence_not_observed"))
        response = client.post(f"/requests/{request['request_id']}/policy-read", headers=headers["other"],
                               json={"revision": 1, "evidence_id": evidence_id})
        self.assertEqual(response.status_code, 403)
        self.service.supplement(self.owner, request["request_id"], 1, "updated saved text")
        old = self.policy_request(client, headers, request, "read", {"revision": 1, "evidence_id": evidence_id})
        new = self.policy_request(client, headers, request, "read", {"revision": 2, "evidence_id": evidence_id})
        self.assertEqual((old.status_code, old.json()["detail"]), (409, "stale_revision"))
        self.assertEqual((new.status_code, new.json()["detail"]), (409, "evidence_not_observed"))

    def test_manual_http_strict_fields_roles_and_authentication(self):
        controller, request = self.controller(), self.request()
        client, headers = self.client(controller)
        path = f"/requests/{request['request_id']}/policy-search"
        valid = {"revision": 1, "query": "flight", "limit": 3}
        self.assertEqual(client.post(path, json=valid).status_code, 401)
        for role in ("other", "operator", "viewer"):
            self.assertEqual(client.post(path, headers=headers[role], json=valid).status_code, 403)
        for change in ({"limit": True}, {"limit": 4}, {"limit": 0}, {"revision": "1"},
                       {"query": "a" * 2049}, {"query": ""}, {"role": "operator"}):
            self.assertEqual(client.post(path, headers=headers["owner"], json=valid | change).status_code, 422)
        evidence_id = self.index.search("flight")["hits"][0]["evidence_id"]
        response = self.policy_request(client, headers, request, "read", {"revision": 1, "evidence_id": evidence_id})
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "evidence_not_observed"))
        self.assertIsNone(self.store.current(self.service.workspace, "owner", request["request_id"], 1))

    def test_revocation_during_manual_search_blocks_output_and_seen_id_registration(self):
        controller, request = self.controller(), self.request()
        client, headers = self.client(controller)
        original = self.index.search
        expected_id = original("flight")["hits"][0]["evidence_id"]
        def revoked(query, limit=3):
            result = original(query, limit=limit)
            with self.repo.transaction(self.service.workspace, write=True) as tx:
                tx.put_member("owner", "traveler", self.members["owner"]["owner_id"], active=False)
            return result
        with patch.object(self.index, "search", side_effect=revoked):
            response = self.policy_request(client, headers, request, "search", {"revision": 1, "query": "flight"})
        self.assertEqual(response.status_code, 403)
        with self.repo.transaction(self.service.workspace, write=True) as tx:
            tx.put_member("owner", "traveler", self.members["owner"]["owner_id"], active=True)
        response = self.policy_request(client, headers, request, "read", {"revision": 1, "evidence_id": expected_id})
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "evidence_not_observed"))

    def test_revision_change_during_manual_search_blocks_delivery_and_new_revision_read(self):
        controller, request = self.controller(), self.request()
        client, headers = self.client(controller)
        original = self.index.search
        expected_id = original("flight")["hits"][0]["evidence_id"]
        def revised(query, limit=3):
            result = original(query, limit=limit)
            self.service.supplement(self.owner, request["request_id"], 1, "changed during retrieval")
            return result
        with patch.object(self.index, "search", side_effect=revised):
            response = self.policy_request(client, headers, request, "search", {"revision": 1, "query": "flight"})
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "stale_revision"))
        response = self.policy_request(client, headers, request, "read", {"revision": 2, "evidence_id": expected_id})
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "evidence_not_observed"))

    def test_changed_index_read_content_is_not_delivered_as_observed_evidence(self):
        controller, request = self.controller(), self.request()
        result = controller.policy_search(self.owner, request["request_id"], 1, "flight")
        evidence_id = result["parents"][0]["evidence_id"]
        original = self.index.read
        def changed(identifier):
            return original(identifier) | {"text": "modified after observation"}
        with patch.object(self.index, "read", side_effect=changed):
            with self.assertRaises(AirlineError) as raised:
                controller.policy_read(self.owner, request["request_id"], 1, evidence_id)
        self.assertEqual(raised.exception.code, "evidence_changed")

    def test_policy_revocation_after_proposal_blocks_all_historical_delivery_paths(self):
        controller, request = self.controller(), self.request()
        done = self.start_and_wait(controller, request, "revoked-policy-key")
        self.assertEqual(done["state"], "proposal_ready")
        with self.repo.transaction(self.service.workspace, write=True) as tx:
            row = tx.get("policy", "active")
            tx.update("policy", "active", row["data"] | {"active": False}, row["version"])
        projections = [controller.get(self.owner, done["run_id"]),
                       controller.current(self.owner, request["request_id"])["run"],
                       controller.start(self.owner, request["request_id"], 1, "revoked-policy-key"),
                       controller.cancel(self.owner, done["run_id"])]
        for projection in projections:
            self.assertTrue(projection["delivery_blocked"])
            self.assertIsNone(projection["action"])
            self.assertEqual(projection["transcript"], [])
        raw = self.store.get(self.service.workspace, "owner", done["run_id"])
        self.assertIsNotNone(raw["action"], "persisted history is filtered, not erased")

    def test_source_change_after_final_model_fences_proposal_before_delivery(self):
        fixture = RagFeedbackFixture()
        original_metadata = self.index.metadata
        changed = [False]
        def metadata():
            result = original_metadata()
            if changed[0]:
                result["source_sha256"] = "0" * 64
            return result
        def model(messages, definitions):
            action = fixture(messages, definitions)
            if action.get("type") == "proposal":
                changed[0] = True
            return action
        controller, request = self.controller(lambda: model), self.request()
        with patch.object(self.index, "metadata", side_effect=metadata):
            run = self.start_and_wait(controller, request)
        self.assertEqual(run["state"], "unknown")
        self.assertTrue(run["delivery_blocked"])
        self.assertIsNone(run["action"])
        self.assertEqual(run["counters"]["models"], 4)
        self.assertEqual(run["dispatches"][-1]["state"], "reserved_unknown")

    def test_revision_change_during_actual_policy_tool_discards_old_run_delivery(self):
        controller, request = self.controller(), self.request()
        original = self.index.search
        def revised(query, limit=3):
            result = original(query, limit=limit)
            self.service.supplement(self.owner, request["request_id"], 1, "revision changed during policy tool")
            return result
        with patch.object(self.index, "search", side_effect=revised):
            run = self.start_and_wait(controller, request)
        self.assertEqual(run["state"], "cancelled")
        self.assertTrue(run["stale"])
        self.assertIsNone(run["action"])
        self.assertEqual((run["counters"]["models"], run["counters"]["tools"]), (1, 2))

    def test_deadline_during_policy_tool_keeps_charge_and_never_searches_flights(self):
        controller, request = self.controller(), self.request()
        original = self.index.search
        def expired(query, limit=3):
            result = original(query, limit=limit)
            self.now[0] += 60
            return result
        with patch.object(self.index, "search", side_effect=expired), \
             patch.object(self.service, "search_flights", wraps=self.service.search_flights) as flights:
            run = self.start_and_wait(controller, request)
        self.assertEqual(run["state"], "unknown")
        self.assertIsNone(run["action"])
        self.assertEqual((run["counters"]["models"], run["counters"]["tools"]), (1, 2))
        flights.assert_not_called()


if __name__ == "__main__":
    unittest.main()
