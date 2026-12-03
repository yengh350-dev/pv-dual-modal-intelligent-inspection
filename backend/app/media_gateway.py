"""SRS publish admission and short-lived, same-origin HLS playback grants."""
from datetime import datetime, timedelta, timezone
import hmac
import re
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from jose import jwt
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .config import get_settings
from .database import get_db
from .models import User
from .security import current_user, decode_token

router = APIRouter(prefix="/api/v1/media", tags=["media"])
settings = get_settings()
COOKIE = "sentinel_media"
COOKIE_PATH = "/stream/live/"
GRANT_SECONDS = 300


def require_media():
    if not settings.media_enabled or len(settings.media_publish_token) < 32:
        raise HTTPException(503, "Air 3S 媒体网关未启用，请先部署 SRS 并配置推流鉴权")


class PublishEvent(BaseModel):
    action: str = Field(max_length=32)
    app: str = Field(max_length=64)
    stream: str = Field(max_length=128)
    param: str = Field(default="", max_length=2048)
    vhost: str = Field(default="__defaultVhost__", max_length=128)


@router.post("/srs/publish")
def authorize_publish(event: PublishEvent):
    require_media()
    tokens = parse_qs(event.param.lstrip("?"), keep_blank_values=True).get("token", [])
    if (event.action != "on_publish" or event.app != "live" or
            event.stream != settings.media_stream_name or event.vhost != "__defaultVhost__" or
            len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), settings.media_publish_token.encode())):
        raise HTTPException(403, "推流鉴权失败")
    # SRS expects code=0, not the platform's usual envelope.
    return {"code": 0}


@router.post("/session")
def open_session(response: Response, _: User = Depends(current_user)):
    require_media()
    now = datetime.now(timezone.utc)
    grant = jwt.encode({"sub": _.id, "type": "media", "stream": settings.media_stream_name,
        "iat": now, "exp": now + timedelta(seconds=GRANT_SECONDS)}, settings.jwt_secret, algorithm="HS256")
    response.set_cookie(COOKIE, grant, max_age=GRANT_SECONDS, path=COOKIE_PATH,
        httponly=True, secure=settings.media_cookie_secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"data": {"playbackUrl": f"/stream/live/{settings.media_stream_name}.m3u8",
        "aircraft": settings.media_aircraft, "modality": "RGB", "grantSeconds": GRANT_SECONDS,
        "deviceIdentityVerified": False, "telemetryAvailable": False}}


@router.post("/srs/deny-play")
def deny_direct_play():
    # The public RTMP port must not bypass authenticated browser playback.
    raise HTTPException(403, "请通过平台登录后观看视频")


@router.delete("/session", status_code=204)
def close_session(_: User = Depends(current_user)):
    response = Response(status_code=204)
    response.delete_cookie(COOKIE, path=COOKIE_PATH, secure=settings.media_cookie_secure,
        httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/authorize", status_code=204)
def authorize_playback(request: Request, db: Session = Depends(get_db)):
    require_media()
    payload = decode_token(request.cookies.get(COOKIE, ""), "media")
    resource = urlsplit(request.headers.get("X-Original-URI", "")).path
    pattern = r"/stream/live/" + re.escape(settings.media_stream_name) + r"(?:\.m3u8|-\d+\.ts)"
    if payload.get("stream") != settings.media_stream_name or not re.fullmatch(pattern, resource):
        raise HTTPException(403, "视频通道不匹配")
    user = db.get(User, payload["sub"])
    if user is None or not user.is_active:
        raise HTTPException(401, "用户不可用")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
