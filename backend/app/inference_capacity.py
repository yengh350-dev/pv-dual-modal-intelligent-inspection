"""Shared CPU admission: formal queued evidence takes precedence over requests."""
from contextlib import contextmanager
from threading import Lock

from fastapi import HTTPException
from sqlalchemy import select

from .models import AnalysisTask

inference_slot = Lock()


@contextmanager
def interactive_inference(db):
    if db.scalar(select(AnalysisTask.id).where(
            AnalysisTask.state.in_(["queued", "running", "cancel_requested"])).limit(1)):
        raise HTTPException(429, "正式检测优先，请稍后重试本次交互检测", headers={"Retry-After": "2"})
    if not inference_slot.acquire(blocking=False):
        raise HTTPException(429, "检测服务忙，请稍后重试", headers={"Retry-After": "1"})
    try:
        yield
    finally:
        inference_slot.release()
