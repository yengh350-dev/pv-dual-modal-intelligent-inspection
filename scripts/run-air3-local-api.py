"""Serve a private, isolated LAN instance; never edit the original business DB."""
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import sys

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".air3-lan"
PORT = 8031


def write_private(path, content):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(content)


def main():
    config = dotenv_values(ROOT / ".env.media")
    required = ("JWT_SECRET", "MEDIA_PUBLISH_TOKEN", "MEDIA_BIND_IP", "MEDIA_STREAM_NAME")
    if any(not config.get(key) for key in required):
        raise SystemExit("请先生成并核对 .env.media，未启动服务。")
    address = ipaddress.IPv4Address(config["MEDIA_BIND_IP"])
    if not address.is_private or address.is_loopback or address.is_unspecified:
        raise SystemExit("局域网模式需要实际 Wi-Fi 网卡的私有 IPv4 地址。")
    with socket.socket() as check:
        if check.connect_ex(("127.0.0.1", PORT)) == 0:
            raise SystemExit("8031 端口已使用，未终止或接管其他服务。")
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise SystemExit("请先在 frontend 中执行 npm run build。")
    STATE.mkdir(mode=0o700, exist_ok=True)
    os.chmod(STATE, 0o700)
    endpoint = "host.docker.internal:" + str(PORT)
    # Keep the checked-in gateway/authentication policy as the single source.
    for source, target in [(ROOT / "deploy/srs/srs.conf", STATE / "srs.conf"),
                           (ROOT / "frontend/nginx.conf", STATE / "nginx.conf")]:
        target.write_text(source.read_text().replace("api:8000", endpoint))
    origin = "http://" + str(address) + ":8080"
    credentials_path = STATE / "连接资料.json"
    if credentials_path.exists():
        credentials = json.loads(credentials_path.read_text())
    else:
        credentials = {"email": "local-admin@sentinel-rgbt.com", "password": secrets.token_urlsafe(24)}
        write_private(credentials_path, json.dumps(credentials, ensure_ascii=False, indent=2))
    credentials.update({"platformUrl": origin + "/command-center",
        "rtmpUrl": "rtmp://" + str(address) + ":" + config.get("MEDIA_RTMP_PORT", "1935") +
            "/live/" + config["MEDIA_STREAM_NAME"] + "?token=" + config["MEDIA_PUBLISH_TOKEN"],
        "aircraft": config.get("MEDIA_AIRCRAFT", "DJI Air 3S"), "note": "仅本机保存，不要转发或截图公开；720P、3Mbps 地面联调。"})
    with credentials_path.open("w") as file:
        json.dump(credentials, file, ensure_ascii=False, indent=2)
    os.chmod(credentials_path, 0o600)
    os.environ.update({key: str(value) for key, value in config.items() if value is not None})
    os.environ.update({"APP_ENV": "production", "DATABASE_URL": "sqlite:///" + str(STATE / "platform.db"),
        "MEDIA_ENABLED": "true", "ALLOWED_ORIGINS": origin,
        "AI_PROVIDER": "demo", "AI_DEFAULT_PROVIDER": "demo", "AI_API_KEY": "", "OPENAI_API_KEY": "",
        "DEEPSEEK_API_KEY": "", "DOUBAO_API_KEY": "", "QWEN_API_KEY": ""})
    sys.path.insert(0, str(ROOT / "backend"))
    from sqlalchemy import select
    from app.database import Base, SessionLocal, engine
    from app.models import User
    from app.security import hash_password, verify_password
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == credentials["email"]))
        if user is not None:
            if not user.is_active or user.role != "admin" or not verify_password(credentials["password"], user.password_hash):
                raise SystemExit("已有管理员与本机私有资料不匹配，未修改账号或密码。")
        elif db.scalar(select(User.id).limit(1)) is not None:
            raise SystemExit("本地库已有其他账号，未覆盖或新增管理员。")
        else:
            db.add(User(name="Air 3S 本地管理员", email=credentials["email"],
                        password_hash=hash_password(credentials["password"]), role="admin"))
            db.commit()
    print("隔离 API 启动；连接资料仅保存在 " + str(credentials_path), flush=True)
    print("局域网网页目标：" + origin + "；还需启动 SRS/Nginx 容器。", flush=True)
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
