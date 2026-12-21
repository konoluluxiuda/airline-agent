"""The same host-bound read operations serve fixed RAG and Onyx tools."""
from uuid import uuid4
from .guard import Rejected, validate_tool
from .knowledge import AccessDenied, EvidenceUnavailable


class KnowledgeAccess:
    def __init__(self, store, principal, version, ledger, host_run_id, ledger_workspace):
        self.store, self.principal, self.version = store, principal, version
        self.ledger, self.host_run_id = ledger, host_run_id
        self.ledger_workspace = ledger_workspace
        self.receipts = []
        self.exposed_ids = set()

    def execute(self, name, arguments, *, dispatch_id=None):
        try:
            args = validate_tool(name, arguments)
            if name == 'search_knowledge' and args['version'] != self.version:
                raise Rejected('version_mismatch')
            did = dispatch_id or str(uuid4())
            self.ledger.reserve(self.host_run_id, self.ledger_workspace, did, 'tools')
            try:
                if name == 'search_knowledge':
                    result = self.store.search(self.principal, expected_workspace=self.ledger_workspace, **args)
                else:
                    result = {'status': 'ok', 'evidence': self.store.read(self.principal,
                        evidence_id=args['evidence_id'], version=self.version, expected_workspace=self.ledger_workspace)}
            except (AccessDenied, EvidenceUnavailable):
                result = {'status': 'unavailable'}
            self.ledger.receipt(self.host_run_id, self.ledger_workspace, did, result)
        except Rejected as exc:
            result = {'status': 'rejected', 'reason': str(exc)}
        for hit in result.get('hits', []):
            self.exposed_ids.add(hit['evidence_id'])
        if 'evidence' in result:
            self.exposed_ids.add(result['evidence']['evidence_id'])
        self.receipts.append({'tool': name, 'result': result})
        return result

    def search(self, *, query, version):
        return self.execute('search_knowledge', {'query': query, 'version': version})

    def check_delivery(self, answer):
        """Deterministic citation gate; not a claim-support/semantic judge."""
        if (not isinstance(answer, dict) or set(answer) != {'text', 'citations'}
                or not isinstance(answer['text'], str) or not answer['text'].strip()
                or len(answer['text']) > 20_000 or not isinstance(answer['citations'], list)
                or not all(isinstance(e, str) for e in answer['citations'])):
            raise Rejected('invalid_delivery')
        if not set(answer['citations']).issubset(self.exposed_ids):
            raise EvidenceUnavailable('unobserved_citation')
        # Re-check active run/revision/deadline as well as document permissions.
        with self.ledger.transaction() as db:
            self.ledger._active(db, self.host_run_id, self.ledger_workspace)
            if self.store.shares_database(self.ledger):
                self.store._validate_citations(db, self.principal, version=self.version,
                    evidence_ids=answer['citations'], expected_workspace=self.ledger_workspace)
            else:
                # Legacy standalone SQLite retrieval probes have separate files.
                self.store.validate_citations(self.principal, version=self.version,
                    evidence_ids=answer['citations'], expected_workspace=self.ledger_workspace)
        return answer
