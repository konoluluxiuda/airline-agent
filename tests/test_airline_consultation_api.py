"""Verify that reference history observes the airline actor and operation boundaries."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

import test_airline_chinese_review as fixtures
from airline_chinese_web import chinese_app
from support_workbench.airline.consultation_history import ConsultationHistory


class LocalLibrary:
    def __init__(self, path):
        self.path = path
        self.calls = Counter()

    def search(self, text):
        self.calls[text] += 1
        return {
            "answer": "请核对公开参考资料。",
            "citations": [{"source_id": "test-policy", "version": "v1", "page": 1,
                           "block_id": "p1-1", "title": "测试资料", "excerpt": "测试条款"}],
        }

    def document(self, source_id, version):
        if (source_id, version) != ("test-policy", "v1"):
            raise LookupError
        return self.path


class ConsultationApiTest(unittest.TestCase):
    def test_fee_clarification_is_saved_and_kept_through_greetings(self):
        pending = {"kind": "demo_fare", "missing": ["hours"]}

        class Library:
            def search(self, text, *, pending=None):
                if text == "查模拟费率":
                    return {"answer": "还需出发前时间。", "citations": [],
                            "pending": {"kind": "demo_fare", "missing": ["hours"]}}
                if text == "起飞前24小时" and pending == {"kind": "demo_fare", "missing": ["hours"]}:
                    return {"answer": "找到了模拟费率。", "citations": [], "pending": None}
                raise AssertionError("unexpected fee search")

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "history.sqlite3"
            ConsultationHistory.initialize(database)
            history = ConsultationHistory(database, Library())
            opened = history.ask("owner", None, str(uuid4()), "查模拟费率")
            self.assertEqual(opened["pending"], pending)
            conversation = opened["conversation_id"]
            greeting = history.ask("owner", conversation, str(uuid4()), "谢谢")
            self.assertEqual(greeting["pending"], pending)
            reopened = ConsultationHistory(database, Library())
            self.assertEqual(reopened.get("owner", conversation)["pending"], pending)
            result = reopened.ask("owner", conversation, str(uuid4()), "起飞前24小时")
            self.assertIsNone(result["pending"])
            self.assertEqual(result["turns"][-1]["answer"], "找到了模拟费率。")
            self.assertNotIn("pending", result["turns"][-1])

    def test_history_pdf_and_booking_state_are_independently_scoped(self):
        host = fixtures.ChineseHostReview()
        host.setUpClass()
        host.setUp()
        self.addCleanup(host.doCleanups)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pdf = root / "reference.pdf"
            pdf.write_bytes(b"%PDF-1.4\n% Test-only payload\n")
            library = LocalLibrary(pdf)
            database = root / "history.sqlite3"
            ConsultationHistory.initialize(database)
            consultations = ConsultationHistory(database, library)
            tokens = {hashlib.sha256(name.encode()).hexdigest(): name for name in ("owner", "other", "operator")}
            owner = {"Authorization": "Bearer owner"}
            other = {"Authorization": "Bearer other"}
            request_before = host.service.get_request(host.owner, host.request_id)
            budget_before = host.controller.current(host.owner, host.request_id)

            def turn(text, **fields):
                return {"turn_id": str(uuid4()), "text": text, **fields}

            app = chinese_app(host.service, tokens, host.controller, consultations=consultations)
            with TestClient(app) as client:
                endpoint = "/consultations"
                self.assertTrue(client.get("/agent-capabilities").json()["pdf_consultation"])
                self.assertEqual(client.get(endpoint).status_code, 401)
                self.assertEqual(client.get(endpoint, headers={"Authorization": "Bearer operator"}).status_code, 403)
                greeting = turn("您好！")

                def send_greeting(_):
                    response = client.post(endpoint, json=greeting, headers=owner)
                    self.assertEqual(response.status_code, 200)
                    return response.json()

                with ThreadPoolExecutor(max_workers=2) as pool:
                    first, duplicate = pool.map(send_greeting, range(2))
                self.assertEqual(first, duplicate)
                self.assertEqual(len(first["turns"]), 1)
                self.assertEqual(library.calls, {})
                conversation = first["conversation_id"]
                read_url = f"{endpoint}/{conversation}"
                pdf_url = f"{read_url}/documents/test-policy/v1"
                self.assertEqual(client.get(pdf_url, headers=owner).status_code, 404)
                self.assertEqual(client.get(read_url, headers=other).status_code, 404)
                self.assertEqual(client.get(endpoint, headers=other).json(), {"items": []})
                self.assertEqual(client.post(endpoint, json={**greeting, "text": "改了"},
                                             headers=owner).status_code, 409)

                question = turn("查票规 自愿与非自愿改签", conversation_id=conversation)
                saved = client.post(endpoint, json=question, headers=owner).json()
                self.assertEqual(len(saved["turns"]), 2)
                self.assertEqual(saved["turns"][-1]["citations"][0]["page"], 1)
                self.assertEqual(client.post(endpoint, json=question, headers=other).status_code, 404)
                self.assertEqual(client.get(pdf_url, headers=other).status_code, 404)
                self.assertEqual(client.get(pdf_url, headers=owner).content, pdf.read_bytes())
                self.assertEqual(client.get(read_url, headers=owner).json(), saved)
                self.assertEqual(library.calls, {question["text"]: 1})

            reopened = ConsultationHistory(database, library)
            self.assertEqual(reopened.get("owner", conversation), saved)
            self.assertEqual(host.service.get_request(host.owner, host.request_id), request_before)
            self.assertEqual(host.controller.current(host.owner, host.request_id), budget_before)
