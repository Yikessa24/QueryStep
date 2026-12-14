"""Private SQL submission ledger. Never used for formal knowledge-tracing events."""

from datetime import datetime, timedelta
from hashlib import sha256
import re
from uuid import uuid4

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy import DateTime, ForeignKey, Index, LargeBinary, String, UniqueConstraint, delete, func, select, update
from sqlalchemy.orm import Mapped, mapped_column

from api.db import Base
from sql_lab.assessment import input_verdict
from sql_lab.input_rules import MAX_SQL_BYTES, MAX_SQL_CHARS


RAW_DAYS = 30
MAX_INVALID_PER_LEARNER = 100


class Submission(Base):
    __tablename__ = "sql_submissions"
    __table_args__ = (
        UniqueConstraint("learner_id", "key_digest"),
        Index("ix_sql_submission_history", "learner_id", "task_id", "created_at"),
        Index("ix_sql_submission_expiry", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    learner_id: Mapped[str] = mapped_column(ForeignKey("learners.id"))
    task_id: Mapped[str] = mapped_column(String(80))
    key_digest: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str | None] = mapped_column(ForeignKey("sql_runs.id"), unique=True)
    # Binary holds an embedded NUL even on PostgreSQL. Malformed Unicode and
    # over-limit input never enter storage, logs, provider prompts or errors.
    raw_sql: Mapped[bytes | None] = mapped_column(LargeBinary)
    validation: Mapped[str] = mapped_column(String(24))
    assisted: Mapped[bool]
    ordinal: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime)


def purge_expired(db, now):
    expired = Submission.created_at < now - timedelta(days=RAW_DAYS)
    db.execute(delete(Submission).where(expired, Submission.run_id.is_(None)))
    db.execute(update(Submission).where(expired, Submission.raw_sql.is_not(None)).values(raw_sql=None))


def new_submission(db, learner, task, key, raw, now, *, run=None, assisted=False):
    valid = run is not None
    data = None
    if isinstance(raw, str) and len(raw) <= MAX_SQL_CHARS:
        try:
            encoded = raw.encode()
            if len(encoded) <= MAX_SQL_BYTES:
                data = encoded
        except UnicodeError:
            pass
    # Validation failures never consume the run idempotency key or quota.
    digest = sha256(f"{task}:{key}:{valid}".encode())
    if not valid:
        digest.update(data if data is not None else b"omitted")
    key_digest = digest.hexdigest()
    if not valid:
        if db.scalar(select(Submission.id).where(Submission.learner_id == learner,
                                                 Submission.key_digest == key_digest)):
            return
        # Keep only a bounded recent window even if the client spams invalid input.
        stale = select(Submission.id).where(
            Submission.learner_id == learner, Submission.run_id.is_(None)
        ).order_by(Submission.created_at.desc(), Submission.id.desc()).offset(MAX_INVALID_PER_LEARNER - 1)
        db.execute(delete(Submission).where(Submission.id.in_(stale)).execution_options(synchronize_session=False))
    previous = db.scalar(select(func.max(Submission.ordinal)).where(
        Submission.learner_id == learner, Submission.task_id == task))
    db.add(Submission(id=uuid4().hex, learner_id=learner, task_id=task, run_id=run.id if valid else None,
                      key_digest=key_digest, raw_sql=data, validation="accepted" if valid else input_verdict(raw),
                      ordinal=(previous or 0) + 1, assisted=assisted, created_at=now))


class SubmissionRoute(APIRoute):
    """Capture only authenticated, identifiable SQL field rejections, with no input echo."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                learner = getattr(request.state, "sql_learner", None)
                if learner is None:
                    raise
                body = exc.body if isinstance(exc.body, dict) else {}
                task_id = request.path_params["task_id"]
                service = request.app.state.workbench
                key = body.get("idempotency_key")
                valid_envelope = (isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]{8,80}", key)
                                  and body.get("action") in ("run", "coach", "check")
                                  and all(e["loc"][:2] == ("body", "sql") for e in exc.errors()))
                if service and valid_envelope:
                    service.record_invalid(learner, task_id, key, body.get("sql"))
                raise HTTPException(422, "请核对 SQL 内容、长度和提交字段。") from None
        return handle
