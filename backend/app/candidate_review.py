"""Append-only per-detection review decisions, shared by review and dispatch."""
from collections import defaultdict
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import load_only

from .models import AnalysisTask, CandidateFollowup, CandidateReview


def followup_tasks(db, observation_ids):
    by_observation = defaultdict(list)
    if not observation_ids:
        return by_observation
    link = CandidateFollowup
    query = (select(link, AnalysisTask.state).join(AnalysisTask, AnalysisTask.id == link.task_id)
             .where(link.observation_id.in_(observation_ids)).order_by(AnalysisTask.created_at, link.task_id))
    for item, state in db.execute(query):
        by_observation[item.observation_id].append({"taskId": item.task_id, "detectionIndex": item.detection_index,
                                                   "revision": item.revision, "state": state})
    return by_observation


def review_entries(db, observation_ids, *, latest_only=False):
    rows = defaultdict(list)
    if not observation_ids:
        return rows
    r = CandidateReview
    query = select(r).where(r.observation_id.in_(observation_ids))
    if latest_only:
        latest = (select(r.observation_id, r.detection_index, func.max(r.revision).label("revision"))
                  .where(r.observation_id.in_(observation_ids))
                  .group_by(r.observation_id, r.detection_index).subquery())
        query = query.options(load_only(r.detection_index, r.decision)).join(latest, (r.observation_id == latest.c.observation_id) &
                           (r.detection_index == latest.c.detection_index) & (r.revision == latest.c.revision))
    for row in db.scalars(query.order_by(r.observation_id, r.detection_index, r.revision)):
        rows[row.observation_id].append(row)
    return rows


def review_snapshot(observation, entries, *, detail=False, count=None):
    latest = {entry.detection_index: entry for entry in entries}
    ordered = {link.detection_index for link in observation.candidate_orders}
    legacy = bool(observation.work_order_id and not ordered)
    dismissed = sum(r.decision == "dismissed" and i not in ordered for i, r in latest.items())
    recapture = sum(r.decision == "recapture" and i not in ordered for i, r in latest.items())
    if count is None:
        count = observation.prediction.get("count", 0)
    result = {"reviewSummary": {"pending": None if legacy else max(0, count-len(ordered)-dismissed-recapture),
              "dismissed": dismissed, "recapture": recapture, "dispatched": len(ordered), "legacyFrameOrder": legacy}}
    if detail:
        history = []
        for r in entries:
            when = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)
            history.append({"detectionIndex": r.detection_index, "decision": r.decision,
                            "revision": r.revision, "note": r.note, "actorId": r.actor_id,
                            "actorName": r.actor_name, "at": when.astimezone(timezone.utc).isoformat()})
        result["reviewHistory"] = history
        result["candidateReviews"] = list({entry["detectionIndex"]: entry for entry in history}.values())
    return result


def append_decision(db, observation_id, index, decision, note, user, expected_revision):
    r = CandidateReview
    latest = db.scalar(select(r).where(r.observation_id == observation_id, r.detection_index == index)
                       .order_by(r.revision.desc()).limit(1))
    revision = latest.revision if latest else 0
    if expected_revision is not None and expected_revision != revision:
        # An identical retry after a dropped response is safe.
        if (latest and revision == expected_revision + 1 and latest.decision == decision
                and latest.actor_id == user.id and latest.note == note):
            return
        raise HTTPException(409, "这处候选已被更新，请核对最新结论")
    state = latest.decision if latest else "pending"
    if state == "dispatched":
        raise HTTPException(409, "此候选已有工单，请在工单中跟进")
    if (state == "pending") == (decision == "pending"):
        raise HTTPException(409, "当前结论已变化，已处置的候选须先重新复核")
    db.add(r(observation_id=observation_id, detection_index=index, revision=revision+1,
             decision=decision, note=note, actor_id=user.id, actor_name=user.name))
    # Composite primary key arbitrates concurrent reviewers, including a race
    # with dispatch. The caller commits this event and any work order together.
    try:
        db.flush()
    except OperationalError as exc:
        db.rollback()
        if "database is locked" in str(exc.orig).lower() or getattr(exc.orig, "pgcode", None) in {"40001", "40P01"}:
            raise HTTPException(503, "复核记录繁忙，请稍后重试", headers={"Retry-After": "1"}) from exc
        raise
    except IntegrityError:
        db.rollback()
        winner = db.scalar(select(r).where(r.observation_id == observation_id, r.detection_index == index)
                           .order_by(r.revision.desc()).limit(1))
        if winner is None:
            raise
        if (winner.revision == revision + 1 and decision != "dispatched"
                and (winner.decision, winner.note, winner.actor_id) == (decision, note, user.id)):
            return
        raise HTTPException(409, "另一位复核员刚刚更新了此候选，请核对最新结论")
