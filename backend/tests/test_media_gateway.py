import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from jose import jwt
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.database import Base, get_db
from app.main import app
from app.models import User
from app.security import current_user, settings as auth_settings


class MediaGatewayTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(id="media-user", name="Viewer", email="media@example.invalid", password_hash="unused", role="viewer")
        self.db.add(self.user)
        self.db.commit()
        self.settings = Settings(_env_file=None, media_enabled=True, media_publish_token="p" * 40,
            media_cookie_secure=False, jwt_secret=auth_settings.jwt_secret)
        self.patcher = patch("app.media_gateway.settings", self.settings)
        self.patcher.start()
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[current_user] = lambda: self.user
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.patcher.stop()
        self.db.close()
        self.engine.dispose()

    def publish(self, **changes):
        return self.client.post("/api/v1/media/srs/publish", json={"action": "on_publish", "app": "live",
            "stream": "air3-01", "param": "?token=" + "p" * 40, **changes})

    def grant(self):
        response = self.client.post("/api/v1/media/session")
        self.assertEqual(response.status_code, 200, response.text)
        return response.cookies.get("sentinel_media")

    def authorize(self, token, path="/stream/live/air3-01.m3u8"):
        return self.client.get("/api/v1/media/authorize", headers={
            "Cookie": "sentinel_media=" + token, "X-Original-URI": path})

    def test_publish_checks_key_stream_vhost_and_action(self):
        self.assertEqual(self.publish().json(), {"code": 0})
        for values in [{"param": ""}, {"param": "?token=wrong"}, {"param": "?token=" + "p" * 40 + "&token=other"},
                       {"app": "other"}, {"stream": "other"}, {"action": "on_play"}, {"vhost": "other"}]:
            self.assertEqual(self.publish(**values).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/media/srs/deny-play", json={}).status_code, 403)

    def test_disabled_or_missing_key_is_fail_closed(self):
        self.settings.media_enabled = False
        self.assertEqual(self.publish().status_code, 503)
        self.assertEqual(self.client.post("/api/v1/media/session").status_code, 503)
        self.settings.media_enabled = True
        self.settings.media_publish_token = "short"
        self.assertEqual(self.publish().status_code, 503)

    def test_session_is_authenticated_rgb_and_does_not_expose_publish_key(self):
        response = self.client.post("/api/v1/media/session")
        self.assertEqual(response.json()["data"]["modality"], "RGB")
        self.assertEqual(response.json()["data"]["aircraft"], "DJI Air 3S")
        self.assertFalse(response.json()["data"]["telemetryAvailable"])
        self.assertFalse(response.json()["data"]["deviceIdentityVerified"])
        self.assertNotIn("p" * 40, response.text)
        cookie = response.headers["set-cookie"]
        for flag in ["HttpOnly", "SameSite=strict", "Path=/stream/live/", "Max-Age=300"]:
            self.assertIn(flag, cookie)
        app.dependency_overrides.pop(current_user)
        self.assertEqual(self.client.post("/api/v1/media/session").status_code, 401)

    def test_both_playlist_and_segments_require_scoped_cookie(self):
        token = self.grant()
        for resource in ["/stream/live/air3-01.m3u8", "/stream/live/air3-01-42.ts"]:
            self.assertEqual(self.authorize(token, resource).status_code, 204)
        for resource in ["/stream/live/other.m3u8", "/stream/live/air3-01.flv", "/stream/live/../secret.ts",
                         "/stream/live/air3-01-abc.ts", ""]:
            self.assertEqual(self.authorize(token, resource).status_code, 403)
        self.assertEqual(self.authorize("invalid").status_code, 401)

    def test_expired_wrong_type_and_other_stream_tickets_are_denied(self):
        now = datetime.now(timezone.utc)
        base = {"sub": self.user.id, "type": "media", "stream": "air3-01", "iat": now,
                "exp": now + timedelta(minutes=5)}
        for changed, expected in [({"exp": now - timedelta(seconds=10)}, 401), ({"type": "access"}, 401),
                                  ({"stream": "other"}, 403)]:
            token = jwt.encode({**base, **changed}, self.settings.jwt_secret, algorithm="HS256")
            self.assertEqual(self.authorize(token).status_code, expected)

    def test_deactivated_user_loses_playback_and_disconnect_clears_cookie(self):
        token = self.grant()
        self.user.is_active = False
        self.db.commit()
        self.assertEqual(self.authorize(token).status_code, 401)
        response = self.client.delete("/api/v1/media/session")
        self.assertEqual(response.status_code, 204)
        self.assertIn("Max-Age=0", response.headers["set-cookie"])

    def test_stream_name_cannot_inject_paths_and_production_cookie_is_secure(self):
        for name in ["../other", "air3/name", "air3?token=", "air3.01", ""]:
            with self.assertRaises(ValidationError):
                Settings(_env_file=None, media_stream_name=name)
        self.settings.media_cookie_secure = True
        self.assertIn("Secure", self.client.post("/api/v1/media/session").headers["set-cookie"])

    def test_srs_hls_does_not_hit_the_direct_rtmp_play_denial_hook(self):
        root = Path(__file__).resolve().parents[2]
        config = (root / "deploy/srs/srs.conf").read_text()
        self.assertIn("hls_ctx off;", config)
        self.assertIn("hls_ts_ctx off;", config)
        self.assertIn("on_play http://api:8000/api/v1/media/srs/deny-play;", config)
        gateway = (root / "frontend/nginx.conf").read_text()
        self.assertIn("auth_request /_stream_authorize;", gateway)
