"""Database-serialized admission, shared by enqueue and retry transactions."""
from contextlib import contextmanager

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError

from .models import AnalysisAdmission, AnalysisTask

ACTIVE = ["queued", "running", "cancel_requested"]
GLOBAL_LIMIT = 32
ACTOR_LIMIT = 8


@contextmanager
def admission_transaction(db):
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        raise HTTPException(503, "当前数据库尚未支持分析队列事务限额")
    try:
        db.execute(insert(AnalysisAdmission).values(id="analysis", revision=0).on_conflict_do_nothing())
        # SQLite takes a write lock; PostgreSQL locks this row until commit/rollback.
        db.execute(update(AnalysisAdmission).where(AnalysisAdmission.id == "analysis").values(
            revision=AnalysisAdmission.revision + 1))
        yield
        db.commit()
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(503, "队列存储暂时繁忙，请稍后重试", headers={"Retry-After": "2"}) from exc
    except Exception:
        db.rollback()
        raise


def check_capacity(db, actor_id):
    total = db.scalar(select(func.count()).select_from(AnalysisTask).where(AnalysisTask.state.in_(ACTIVE)))
    own = db.scalar(select(func.count()).select_from(AnalysisTask).where(
        AnalysisTask.state.in_(ACTIVE), AnalysisTask.actor_id == actor_id))
    if total >= GLOBAL_LIMIT or own >= ACTOR_LIMIT:
        raise HTTPException(429, "分析队列已满，请等待任务完成后重试", headers={"Retry-After": "5"})
