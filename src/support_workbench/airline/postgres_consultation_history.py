"""PostgreSQL persistence for actor-scoped PDF consultations."""

import json
from uuid import uuid4

from .consultation_history import ConsultationHistory, _MAX_CONVERSATIONS, _MAX_TURNS, _reply
from .contracts import AirlineError
from .service import guarded, require


CONSULTATION_TABLES = frozenset({"airline_pdf_conversations", "airline_pdf_turns"})


def initialize_postgres_consultations(repository, workspace):
    """Install the two tables during provisioning of a new workspace."""
    with repository.transaction(workspace, write=True) as tx:
        tx._execute("""CREATE TABLE airline_pdf_conversations (
            seq BIGINT GENERATED ALWAYS AS IDENTITY,
            workspace TEXT NOT NULL,
            actor TEXT NOT NULL,
            id TEXT NOT NULL,
            title TEXT NOT NULL,
            PRIMARY KEY (workspace, actor, id)
        )""")
        tx._execute("""CREATE INDEX airline_pdf_conversations_actor_idx
            ON airline_pdf_conversations(workspace, actor, seq DESC)""")
        tx._execute("""CREATE TABLE airline_pdf_turns (
            seq BIGINT GENERATED ALWAYS AS IDENTITY,
            workspace TEXT NOT NULL,
            actor TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            requested_conversation TEXT,
            conversation TEXT NOT NULL,
            text TEXT NOT NULL,
            result TEXT NOT NULL,
            PRIMARY KEY (workspace, actor, turn_id),
            FOREIGN KEY (workspace, actor, conversation)
                REFERENCES airline_pdf_conversations(workspace, actor, id)
        )""")
        tx._execute("""CREATE INDEX airline_pdf_turns_conversation_idx
            ON airline_pdf_turns(workspace, actor, conversation, seq)""")


class PostgresConsultationHistory(ConsultationHistory):
    """Store PDF turns in PostgreSQL using the existing consultation projection."""

    def __init__(self, repository, workspace, library):
        self.repository = repository
        self.workspace = workspace
        self.library = library

    @staticmethod
    def _require_traveler(tx, actor):
        member = tx.member(actor)
        require(member is not None and member["active"] and member["role"] == "traveler", "access_denied", 403)

    @staticmethod
    def _view(tx, actor, conversation):
        header = tx._execute(
            "SELECT title FROM airline_pdf_conversations WHERE workspace=? AND actor=? AND id=?",
            (tx.workspace, actor, conversation),
        ).fetchone()
        require(header is not None, "consultation_not_found", 404)
        rows = tx._execute(
            """SELECT turn_id,text,result FROM airline_pdf_turns
                WHERE workspace=? AND actor=? AND conversation=? ORDER BY seq""",
            (tx.workspace, actor, conversation),
        )
        turns, pending = [], None
        for row in rows:
            result = json.loads(row["result"])
            pending = result.pop("pending", None)
            turns.append({"turn_id": row["turn_id"], "text": row["text"], **result})
        return {"conversation_id": conversation, "title": header["title"], "turns": turns, "pending": pending}

    @guarded
    def list(self, actor):
        with self.repository.transaction(self.workspace) as tx:
            self._require_traveler(tx, actor)
            rows = tx._execute(
                """SELECT id AS conversation_id,title FROM airline_pdf_conversations
                    WHERE workspace=? AND actor=? ORDER BY seq DESC""",
                (tx.workspace, actor),
            )
            return {"items": [dict(row) for row in rows]}

    @guarded
    def get(self, actor, conversation):
        with self.repository.transaction(self.workspace) as tx:
            self._require_traveler(tx, actor)
            return self._view(tx, actor, conversation)

    def _existing(self, tx, actor, turn_id, conversation, text):
        previous = tx._execute(
            """SELECT requested_conversation,conversation,text FROM airline_pdf_turns
                WHERE workspace=? AND actor=? AND turn_id=?""",
            (tx.workspace, actor, turn_id),
        ).fetchone()
        if previous is None:
            return None
        if previous["requested_conversation"] != conversation or previous["text"] != text:
            raise AirlineError("idempotency_conflict", 409)
        return self._view(tx, actor, previous["conversation"])

    def _pending(self, tx, actor, conversation):
        if conversation is None:
            count = tx._execute(
                "SELECT count(*) AS count FROM airline_pdf_conversations WHERE workspace=? AND actor=?",
                (tx.workspace, actor),
            ).fetchone()["count"]
            require(count < _MAX_CONVERSATIONS, "consultation_limit", 429)
            return None
        # Only the most recent committed reply can influence the next reply.
        header = tx._execute(
            "SELECT id FROM airline_pdf_conversations WHERE workspace=? AND actor=? AND id=?",
            (tx.workspace, actor, conversation),
        ).fetchone()
        require(header is not None, "consultation_not_found", 404)
        rows = tx._execute(
            """SELECT result,count(*) OVER () AS count FROM airline_pdf_turns
                WHERE workspace=? AND actor=? AND conversation=? ORDER BY seq DESC LIMIT 1""",
            (tx.workspace, actor, conversation),
        ).fetchone()
        if rows is None:
            return None
        require(rows["count"] < _MAX_TURNS, "consultation_turn_limit", 429)
        return json.loads(rows["result"]).get("pending")

    @guarded
    def ask(self, actor, conversation, turn_id, text):
        with self.repository.transaction(self.workspace) as tx:
            self._require_traveler(tx, actor)
            existing = self._existing(tx, actor, turn_id, conversation, text)
            if existing is not None:
                return existing
            pending = self._pending(tx, actor, conversation)

        # Search reads the pinned catalog and runs outside PostgreSQL locks.
        # If another request changed the pending state, discard the old reply
        # and use the latest state before adding this turn.
        for _ in range(3):
            result = _reply(self.library, text, pending)
            if pending is not None and "pending" not in result:
                result = {**result, "pending": pending}
            with self.repository.transaction(self.workspace, write=True) as tx:
                self._require_traveler(tx, actor)
                existing = self._existing(tx, actor, turn_id, conversation, text)
                if existing is not None:
                    return existing
                latest = self._pending(tx, actor, conversation)
                if latest != pending:
                    pending = latest
                    continue
                current = conversation
                if current is None:
                    current = uuid4().hex
                    tx._execute(
                        """INSERT INTO airline_pdf_conversations(workspace,actor,id,title)
                            VALUES(?,?,?,?)""",
                        (tx.workspace, actor, current, text[:48]),
                    )
                tx._execute(
                    """INSERT INTO airline_pdf_turns
                        (workspace,actor,turn_id,requested_conversation,conversation,text,result)
                        VALUES(?,?,?,?,?,?,?)""",
                    (tx.workspace, actor, turn_id, conversation, current, text, json.dumps(result, ensure_ascii=False)),
                )
                return self._view(tx, actor, current)
        raise AirlineError("consultation_busy", 503)
