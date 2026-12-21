"""Store owner-scoped reference conversations independently of booking state."""

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .bootstrap import _private_write
from .contracts import AirlineError


_SOCIAL_RESPONSES = (
    (
        r"(?:你|您)?好(?:呀|啊|哦)?|嗨|哈喽|hello|hi|在吗",
        "你好！我可以查询票规、帮你查看本人订单，以及试算模拟改签差额。",
    ),
    (r"谢谢(?:你|您)?|多谢|感谢(?:你|您)?|辛苦了", "不客气。你可以继续咨询票规或办理当前订单。"),
    (r"再见|拜拜|先这样|没事了", "好的，需要时可以从会话记录继续。"),
    (
        r"(?:你|您)?(?:能|可以)(?:帮我)?(?:做什么|干什么|查什么)(?:呢)?|使用帮助|有什么功能",
        "可以查公开票规并查看 PDF 原页。选中本人订单后，可以查航班、付款方式和模拟改签差额。",
    ),
)
_MAX_CONVERSATIONS = 100
_MAX_TURNS = 100


def _reply(library, text, pending):
    normalized = re.sub(r"[\s，。！？、,.!?~～]", "", text).casefold()
    for pattern, answer in _SOCIAL_RESPONSES:
        if re.fullmatch(pattern, normalized):
            return {"answer": answer, "citations": []}
    if pending is not None:
        return library.search(text, pending=pending)
    return library.search(text)


class ConsultationHistory:
    def __init__(self, path: Path, library):
        self.path = path
        self.library = library

    @staticmethod
    def initialize(path: Path):
        _private_write(path, b"")
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE pdf_conversations (
                    id TEXT PRIMARY KEY,
                    actor TEXT NOT NULL,
                    title TEXT NOT NULL
                );
                CREATE INDEX pdf_conversations_actor ON pdf_conversations(actor);
                CREATE TABLE pdf_turns (
                    seq INTEGER PRIMARY KEY,
                    actor TEXT NOT NULL,
                    turn_id TEXT NOT NULL,
                    requested_conversation TEXT,
                    conversation TEXT NOT NULL REFERENCES pdf_conversations(id),
                    text TEXT NOT NULL,
                    result TEXT NOT NULL,
                    UNIQUE(actor, turn_id)
                );
                CREATE INDEX pdf_turns_conversation ON pdf_turns(conversation, seq);
            """)

    def _connect(self):
        connection = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _view(db, actor, conversation):
        header = db.execute(
            "SELECT title FROM pdf_conversations WHERE id=? AND actor=?", (conversation, actor)
        ).fetchone()
        if header is None:
            raise AirlineError("consultation_not_found", 404)
        rows = db.execute(
            "SELECT turn_id, text, result FROM pdf_turns WHERE conversation=? AND actor=? ORDER BY seq",
            (conversation, actor),
        )
        turns = []
        pending = None
        for row in rows:
            result = json.loads(row["result"])
            pending = result.pop("pending", None)
            turns.append({"turn_id": row["turn_id"], "text": row["text"], **result})
        return {
            "conversation_id": conversation,
            "title": header["title"],
            "turns": turns,
            "pending": pending,
        }

    def list(self, actor):
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id AS conversation_id, title FROM pdf_conversations WHERE actor=? ORDER BY rowid DESC",
                (actor,),
            )
            return {"items": [dict(row) for row in rows]}

    def get(self, actor, conversation):
        with closing(self._connect()) as db, db:
            return self._view(db, actor, conversation)

    def ask(self, actor, conversation, turn_id, text):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT requested_conversation, conversation, text FROM pdf_turns WHERE actor=? AND turn_id=?",
                (actor, turn_id),
            ).fetchone()
            if previous is not None:
                if previous["requested_conversation"] != conversation or previous["text"] != text:
                    raise AirlineError("idempotency_conflict", 409)
                return self._view(db, actor, previous["conversation"])

            pending = None
            if conversation is None:
                count = db.execute(
                    "SELECT count(*) FROM pdf_conversations WHERE actor=?", (actor,)
                ).fetchone()[0]
                if count >= _MAX_CONVERSATIONS:
                    raise AirlineError("consultation_limit", 429)
                current = uuid4().hex
                db.execute("INSERT INTO pdf_conversations VALUES(?,?,?)", (current, actor, text[:48]))
            else:
                current = conversation
                view = self._view(db, actor, current)
                if len(view["turns"]) >= _MAX_TURNS:
                    raise AirlineError("consultation_turn_limit", 429)
                pending = view["pending"]

            result = _reply(self.library, text, pending)
            if pending is not None and "pending" not in result:
                result = {**result, "pending": pending}
            db.execute(
                "INSERT INTO pdf_turns(actor, turn_id, requested_conversation, conversation, text, result)"
                " VALUES(?,?,?,?,?,?)",
                (actor, turn_id, conversation, current, text, json.dumps(result, ensure_ascii=False)),
            )
            return self._view(db, actor, current)

    def document(self, actor, conversation, source_id, version):
        view = self.get(actor, conversation)
        if any(
            citation["source_id"] == source_id and citation["version"] == version
            for turn in view["turns"] for citation in turn["citations"]
        ):
            try:
                return self.library.document(source_id, version)
            except LookupError:
                pass
        raise AirlineError("consultation_document_not_found", 404)
