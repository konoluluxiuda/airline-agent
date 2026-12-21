#!/usr/bin/env python3
"""Verify reviewed PDF publication and historical citations in local PostgreSQL."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import socket
from threading import Barrier
import time
from uuid import uuid4

from airline_postgres_aftersales_replay import ROOT, source_hashes
from airline_postgres_pdf_jobs import SOURCE_ID, SOURCE_VERSION
from airline_postgres_pdf_jobs_replay import Replay as PdfJobsReplay
from airline_postgres_pdf_replay import CORPUS, POLICY_QUESTION
from airline_postgres_replay import local, probe, require


PORT = 18244
CATALOG = "/pdf-catalog"
PUBLISH_JOB = "acceptance-publish"
STALE_JOB = "acceptance-stale"
REJECT_JOB = "acceptance-reject"


class Replay(PdfJobsReplay):
    def __init__(self, output, corpus, mineru=None):
        super().__init__(output, corpus, mineru)
        self.port = PORT
        self.report.update(
            stage="postgresql_pdf_candidate_review_and_publication",
            mode="local-postgresql-http-pdf-publication",
            loopback_port=PORT,
            limitations=[
                "Local PostgreSQL, API and parser worker processes on one host.",
                ("The published candidate is parsed by local MinerU." if mineru else
                 "The published candidate uses a previously registered MinerU artifact."),
                "The revision retains the same registered original PDF.",
                "Publication activates a consultation revision in the isolated instance.",
            ],
        )

    def operator(self, method, path, body=None, *, expected=200):
        return self.http(method, path, body, actor="operator", expected=expected)

    @staticmethod
    def candidate_path(job):
        return f"/pdf-candidates/{job}"

    @staticmethod
    def document_path(conversation, version):
        return f'/consultations/{conversation["conversation_id"]}/documents/{SOURCE_ID}/{version}'

    def lookup(self, conversation=None, *, actor=None):
        return self.http("POST", "/consultations", {
            "conversation_id": None if conversation is None else conversation["conversation_id"],
            "turn_id": str(uuid4()),
            "text": POLICY_QUESTION,
        }, actor=actor or self.actor)

    def check_citations(self, conversation, version, original):
        citations = conversation["turns"][-1]["citations"]
        return (
            {(item["source_id"], item["version"], item["page"]) for item in citations}
            == {(SOURCE_ID, version, 6), (SOURCE_ID, version, 7)}
            and self.original_pdf(self.document_path(conversation, version)) == original
        )

    def enqueue_candidate(self, job):
        parse = job == PUBLISH_JOB and self.mineru is not None
        inputs = () if parse else ("--middle-json",)
        enqueued = self.job_command(f"{job}-enqueue", "enqueue", "--job-key", job, *inputs)
        endpoint = self.candidate_path(job)
        queued = self.operator("GET", endpoint)
        require(enqueued["queue"]["state"] == "queued" and queued["state"] == enqueued["state"]
                and queued["run_id"] == enqueued["run_id"],
                "publication_queued_job_not_visible")
        parser_options = ("--mineru", self.mineru, "--lease-seconds", "8") if parse else ()
        self.job_command(f"{job}-worker", "worker", "--once", *parser_options, timeout=50 if parse else 15)
        completed = self.operator("GET", endpoint)
        result = completed["result"]
        require(
            completed["job_key"] == job and completed["run_id"] == enqueued["run_id"]
            and completed["state"] == "completed" and completed["review"] is None
            and completed["publication"] is None and result["state"] == "candidate_ready"
            and result["source_id"] == SOURCE_ID and result["mode"] == (
                "local_parse" if parse else "registered_middle_json")
            and result["pages"] == 22 and result["articles"] == 6,
            "publication_candidate_did_not_complete",
        )
        return completed

    def preview_original(self, endpoint):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            client.request("GET", endpoint + "/original",
                           headers={"Authorization": "Bearer " + self.tokens["operator"]})
            response = client.getresponse()
            require(response.status == 200 and response.headers.get_content_type() == "application/pdf",
                    "operator_candidate_original_unavailable")
            return response.read(10_000_001)
        finally:
            client.close()

    @staticmethod
    def review_body(candidate, active, *, decision="approved"):
        return {
            "manifest_sha256": candidate["result"]["manifest_sha256"],
            "expected_active_version": active,
            "decision": decision,
            "note": "已核对原件第 6、7 页及第 22 至 27 条。",
        }

    @staticmethod
    def publish_body(candidate):
        return {"manifest_sha256": candidate["result"]["manifest_sha256"]}

    def activate(self, candidate):
        path = self.candidate_path(candidate["job_key"]) + "/publish"
        body = self.publish_body(candidate)
        simultaneous = Barrier(2, timeout=5)

        def publish(_):
            simultaneous.wait()
            return self.operator("POST", path, body)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(publish, range(2))
        self.record("concurrent_publications_return_one_identical_activation",
                    first == second == self.operator("POST", path, body) and first["publication"] is not None)
        return first

    def execute(self):
        self.stage = "prepare_isolated_instance"
        self.prepare_instance()
        marker = self.state / "postgres-agent-state.json"
        original_marker = local.digest(marker.read_bytes())
        original = (self.corpus / SOURCE_ID / SOURCE_VERSION / "original.pdf").read_bytes()
        before_business, before_audit = self.protected(), self.audit_rows()
        initial = self.operator("GET", CATALOG)
        require(initial["active"][SOURCE_ID] == SOURCE_VERSION and type(initial["generation"]) is int,
                "publication_initial_catalog_invalid")
        old = self.lookup()
        self.record("original_consultation_uses_bootstrap_revision", self.check_citations(old, SOURCE_VERSION, original))

        self.stage = "enqueue_candidates_and_authorization"
        candidate, stale, rejected = (self.enqueue_candidate(job) for job in (PUBLISH_JOB, STALE_JOB, REJECT_JOB))
        path = self.candidate_path(PUBLISH_JOB)
        review, publish = path + "/review", path + "/publish"
        review_body, publish_body = self.review_body(candidate, SOURCE_VERSION), self.publish_body(candidate)
        for actor, status in ((None, 401), (self.actor, 403), ("viewer", 403)):
            self.http("GET", CATALOG, actor=actor, expected=status)
            self.http("GET", path, actor=actor, expected=status)
            self.http("GET", path + "/preview", actor=actor, expected=status)
            self.http("GET", path + "/original", actor=actor, expected=status)
            self.http("POST", review, review_body, actor=actor, expected=status)
            self.http("POST", publish, publish_body, actor=actor, expected=status)
        self.record("publication_read_review_and_publish_require_operator")
        preview = self.operator("GET", path + "/preview")
        self.record("operator_previews_candidate_clauses_and_original_pdf_before_review",
                    preview["manifest_sha256"] == review_body["manifest_sha256"]
                    and preview["manifest"]["source_id"] == SOURCE_ID
                    and {article["number"] for article in preview["articles"]} == set(range(22, 28))
                    and {block["page"] for article in preview["articles"] for block in article["blocks"]} == {6, 7}
                    and self.preview_original(path) == original)
        self.record("unreviewed_candidate_does_not_activate",
                    self.operator("POST", publish, publish_body, expected=409).get("detail")
                    == "pdf_candidate_approval_required"
                    and self.operator("GET", CATALOG) == initial and self.operator("GET", path) == candidate)
        prospective_version = f"2021-03-r-{candidate['run_id']}"
        self.http("GET", self.document_path(old, prospective_version), actor=self.actor, expected=404)
        self.record("private_candidate_unavailable_from_citation_route")

        self.stage = "validate_and_record_review"
        wrong = "0" * 64
        mismatch = self.operator("POST", review, {**review_body, "manifest_sha256": wrong}, expected=409)
        outdated = self.operator("POST", review, {**review_body, "expected_active_version": "wrong-version"},
                                 expected=409)
        self.record("approval_binds_candidate_digest_and_current_catalog_version",
                    mismatch.get("detail") == "pdf_candidate_digest_mismatch"
                    and outdated.get("detail") == "pdf_active_version_changed" and self.operator("GET", path) == candidate)
        approval = self.operator("POST", review, review_body)
        self.record("approval_retry_preserves_original_review",
                    approval["review"] == {**review_body, "job_key": PUBLISH_JOB, "run_id": candidate["run_id"],
                                           "reviewed_by": self.metadata["accounts"]["operator"]["actor_id"]}
                    and approval["publication"] is None
                    and self.operator("POST", review, review_body) == approval
                    and self.operator("GET", path) == approval)
        conflict = self.operator("POST", review, {**review_body, "decision": "rejected"}, expected=409)
        self.record("review_note_and_decision_cannot_be_replaced_after_recording", conflict.get("detail") ==
                    "pdf_review_locked" and self.operator("GET", path) == approval)
        stale_path, rejected_path = (self.candidate_path(job) for job in (STALE_JOB, REJECT_JOB))
        stale_body = self.review_body(stale, SOURCE_VERSION)
        stale_review = self.operator("POST", stale_path + "/review", stale_body)
        rejected_body = self.review_body(rejected, SOURCE_VERSION, decision="rejected")
        rejection = self.operator("POST", rejected_path + "/review", rejected_body)
        blocked = self.operator("POST", rejected_path + "/publish", self.publish_body(rejected), expected=409)
        self.record("rejection_keeps_candidate_private_and_catalog_unchanged",
                    rejection["review"]["decision"] == "rejected" and rejection["publication"] is None
                    and blocked.get("detail") == "pdf_candidate_approval_required"
                    and self.operator("GET", rejected_path) == rejection
                    and self.operator("GET", CATALOG) == initial
                    and self.check_citations(self.lookup(), SOURCE_VERSION, original))
        wrong_publish = self.operator("POST", publish, {"manifest_sha256": wrong}, expected=409)
        self.record("publish_requires_exact_approved_manifest_digest",
                    wrong_publish.get("detail") == "pdf_candidate_approval_required"
                    and self.operator("GET", path) == approval)
        middle = self.candidate_artifacts(candidate) / "middle.json"
        original_middle = middle.read_bytes()
        try:
            middle.write_bytes(b'{"corrupted":true}\n')
            unavailable = self.operator("POST", publish, publish_body, expected=409)
            self.record("corrupted_parser_output_blocks_publish_without_changing_active_citations",
                        unavailable.get("detail") == "pdf_candidate_unavailable"
                        and self.operator("GET", path) == approval and self.operator("GET", CATALOG) == initial
                        and self.check_citations(self.lookup(), SOURCE_VERSION, original))
        finally:
            middle.write_bytes(original_middle)

        self.stage = "activate_new_catalog_revision"
        # Reproduce a directory rename whose database transaction had no
        # commit. Only the audit-bound catalog can make it visible.
        self.stage_orphan(candidate, prospective_version)
        self.record("uncommitted_version_directory_does_not_change_current_answers",
                    self.operator("GET", CATALOG) == initial
                    and self.check_citations(self.lookup(), SOURCE_VERSION, original))
        activated = self.activate(candidate)
        active = self.operator("GET", CATALOG)
        self.record("one_publication_switches_only_target_source_and_advances_generation",
                    active["generation"] == initial["generation"] + 1
                    and active["active"] == {**initial["active"], SOURCE_ID: prospective_version}
                    and activated["publication"]["version"] == prospective_version
                    and activated["publication"]["candidate_manifest_sha256"] == review_body["manifest_sha256"])
        blocked = self.operator("POST", stale_path + "/publish", self.publish_body(stale), expected=409)
        self.record("approval_for_previous_active_revision_cannot_overwrite_current",
                    blocked.get("detail") == "pdf_active_version_changed"
                    and self.operator("GET", stale_path) == stale_review and self.operator("GET", CATALOG) == active)

        self.stage = "read_live_and_historical_citations"
        fresh = self.lookup()
        self.record("new_consultation_uses_new_revision_without_api_restart",
                    self.check_citations(fresh, prospective_version, original))
        self.record("historical_consultation_keeps_old_version_and_original_bytes",
                    self.conversation(old["conversation_id"]) == old and self.check_citations(old, SOURCE_VERSION, original))
        self.http("GET", self.document_path(old, prospective_version), actor=self.actor, expected=404)
        self.http("GET", self.document_path(fresh, SOURCE_VERSION), actor=self.actor, expected=404)
        for consultation in (old, fresh):
            for version in (SOURCE_VERSION, prospective_version):
                self.http("GET", self.document_path(consultation, version), actor="traveler-charge", expected=404)
        self.record("old_and_new_versions_are_readable_only_from_authorized_conversations")

        self.stage = "restart_replay_and_business_invariants"
        self.api.stop()
        self.cluster.restart()
        self.start_api()
        self.record("publication_review_and_active_catalog_survive_database_and_api_restart",
                    self.operator("GET", CATALOG) == active and self.operator("GET", path) == activated
                    and self.operator("POST", publish, publish_body) == activated)
        self.record("both_consultation_versions_read_original_after_restart",
                    self.check_citations(self.lookup(), prospective_version, original)
                    and self.conversation(fresh["conversation_id"]) == fresh
                    and self.conversation(old["conversation_id"]) == old
                    and self.check_citations(fresh, prospective_version, original)
                    and self.check_citations(old, SOURCE_VERSION, original))
        self.assert_catalog()
        self.record("bootstrap_catalog_and_binding_are_unchanged",
                    local.digest(marker.read_bytes()) == original_marker)
        audit = self.audit_rows()
        events = [row[1] for event_id, row in audit.items() if event_id not in before_audit]
        self.record("approval_rejection_and_publication_record_one_audit_event_each",
                    sorted(events) == sorted(["pdf_candidate_reviewed"] * 3 + ["pdf_candidate_published"]))
        self.record("publication_and_consultation_do_not_write_booking_or_model_state",
                    self.protected() == before_business
                    and self.pg_counts() == {"jobs": 0, "queue_dispatches": 0, "aftersales_dispatches": 0, "reviews": 0})
        self.report.update(
            publication={
                "source_id": SOURCE_ID,
                "previous_version": SOURCE_VERSION,
                "active_version": prospective_version,
                "run_id": candidate["run_id"],
                "initial_generation": initial["generation"],
                "active_generation": active["generation"],
                "original_sha256": local.digest(original),
                "manifest_sha256": review_body["manifest_sha256"],
                "parse_mode": candidate["result"]["mode"],
                "review_count": 3,
                "publication_count": 1,
                "pages": [6, 7],
            },
            pg_counts=self.pg_counts(),
        )

    def stage_orphan(self, candidate, version):
        from support_workbench.airline.pdf_consultation import _json_bytes
        from support_workbench.airline_postgres_state import _private_write

        original_artifacts = self.candidate_artifacts(candidate)
        destination = self.catalog.parent / SOURCE_ID / version
        destination.mkdir(mode=0o700)
        manifest = json.loads((original_artifacts / "manifest.json").read_bytes())
        _private_write(destination / "manifest.json", _json_bytes({**manifest, "version": version}))
        for filename in ("original.pdf", "middle.json"):
            _private_write(destination / filename, (original_artifacts / filename).read_bytes())

    def candidate_artifacts(self, candidate):
        return self.state / candidate["result"]["candidate"] / SOURCE_ID / SOURCE_VERSION


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--corpus", default=CORPUS, type=Path)
    parser.add_argument("--mineru", type=Path, help="parse the published candidate with a local MinerU executable")
    args = parser.parse_args()
    output = (ROOT / args.output).absolute()
    corpus = (ROOT / args.corpus).absolute()
    if (output.parent != ROOT / "evidence" or output.exists() or output.is_symlink()
            or not output.name.startswith("airline-postgres-pdf-publication-")
            or not (corpus / "catalog.json").is_file()
            or args.mineru is not None and (not args.mineru.is_absolute() or not args.mineru.is_file())):
        parser.error("new PDF publication replay evidence directory and registered corpus required")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", PORT))
    output.mkdir(mode=0o700)
    replay = Replay(output, corpus, args.mineru)
    hashes = source_hashes()
    began = time.monotonic()
    try:
        replay.execute()
        replay.report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        replay.report.update(status="failed", failed_stage=replay.stage, error_type=type(error).__name__)
        if isinstance(error, local.ReplayError):
            replay.report["safe_error_code"] = str(error)
    finally:
        try:
            replay.cleanup(replay.report["status"] == "passed")
        except Exception:
            replay.report.update(status="failed", cleanup_error="owned_resource_cleanup_failed")
        replay.report["source_sha256"] = hashes
        replay.report["sources_unchanged_during_execution"] = hashes == source_hashes()
        if not replay.report["sources_unchanged_during_execution"]:
            replay.report["status"] = "failed"
        replay.report["seconds"] = round(time.monotonic() - began, 3)
        with (output / "report.json").open("x", encoding="utf-8") as report:
            json.dump(replay.report, report, ensure_ascii=False, indent=2)
            report.write("\n")
    print(json.dumps({"status": replay.report["status"], "checks": len(replay.checks), "provider_calls": 0,
                      "report": str(output / "report.json"), "failed_stage": replay.report.get("failed_stage"),
                      "safe_error_code": replay.report.get("safe_error_code")}))
    return int(replay.report["status"] != "passed")


if __name__ == "__main__":
    probe.configure_driver()
    raise SystemExit(main())
