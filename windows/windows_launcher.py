"""Single-process local presentation server; Windows paths are not hard-coded."""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from threading import Timer
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "frontend" / "dist"
STATE = ROOT / ".windows-data"


def free_port(start=8088):
    for port in range(start, min(start + 30, 65536)):
        with socket.socket() as candidate:
            try:
                candidate.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("No free local port; close an unused application and retry.")


def prepare_environment(port):
    from dotenv import dotenv_values
    STATE.mkdir(exist_ok=True)
    config_file = ROOT / "windows.local.env"
    if not config_file.exists():
        fd = os.open(config_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("JWT_SECRET=" + secrets.token_urlsafe(48) + "\n")
            handle.write("AI_PROVIDER=demo\nAI_DEFAULT_PROVIDER=demo\n")
    configuration = dotenv_values(config_file)
    if len(configuration.get("JWT_SECRET") or "") < 32:
        raise RuntimeError("windows.local.env requires a JWT_SECRET of at least 32 characters.")
    # Explicit local defaults prevent inherited production or Mac media settings.
    defaults = {"AI_PROVIDER": "demo", "AI_DEFAULT_PROVIDER": "demo",
                "AI_API_KEY": "", "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "",
                "DOUBAO_API_KEY": "", "QWEN_API_KEY": ""}
    os.environ.update(defaults)
    os.environ.update({k: str(v) for k, v in configuration.items() if v is not None})
    os.environ.update({"APP_ENV": "demo", "DATABASE_URL": "sqlite:///" + (STATE / "platform.db").as_posix(),
        "ALLOWED_ORIGINS": "http://127.0.0.1:" + str(port),
        "MEDIA_ENABLED": "false", "MEDIA_PUBLISH_TOKEN": ""})
    yolo_config = STATE / "ultralytics"
    yolo_config.mkdir(exist_ok=True)
    os.environ.setdefault("YOLO_CONFIG_DIR", str(yolo_config))
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "backend"))


def application():
    from starlette.exceptions import HTTPException
    from starlette.staticfiles import StaticFiles
    from app.main import app

    class PresentationFiles(StaticFiles):
        async def get_response(self, path, scope):
            if path == "api" or path.startswith("api/"):
                raise HTTPException(status_code=404)
            try:
                response = await super().get_response(path, scope)
            except HTTPException as error:
                if error.status_code != 404 or Path(path).suffix:
                    raise
                headers = dict(scope.get("headers", []))
                if b"text/html" not in headers.get(b"accept", b""):
                    raise
                response = await super().get_response("index.html", scope)
            response.headers["Cache-Control"] = "no-cache"
            return response

    app.mount("/", PresentationFiles(directory=str(DIST), html=True), name="presentation")
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65505:
        parser.error("Port must be between 1024 and 65505.")
    if not (DIST / "index.html").is_file():
        raise RuntimeError("Missing frontend/dist/index.html; extract the entire package.")
    if sys.platform == "win32":
        import struct
        if sys.version_info[:2] != (3, 11) or struct.calcsize("P") != 8:
            raise RuntimeError("Use 64-bit Python 3.11 and run 01-install.cmd.")
    port = free_port(args.port)
    prepare_environment(port)
    app = application()
    if args.check:
        import importlib
        for module in ("torch", "torchvision", "ultralytics", "sklearn", "cv2", "scipy", "sahi"):
            importlib.import_module(module)
        from app.multimodel_runtime import model_catalog
        catalog = model_catalog()
        print(json.dumps({"status": "ok", "modelCount": catalog["count"],
            "artifactReady": [m["model_id"] for m in catalog["models"] if m.get("artifactReady")]}, ensure_ascii=False))
        return
    url = "http://127.0.0.1:" + str(port) + "/dashboard"
    print("Sentinel RGBT | LOCAL DEMONSTRATION", flush=True)
    print("Open: " + url, flush=True)
    print("Demo login: admin@sentinel-rgbt.com / Sentinel123!", flush=True)
    print("Keep this window open. Press Ctrl+C to stop only this instance.", flush=True)
    print("Local recordings and model inference are supported; DJI RTMP requires separate media deployment.", flush=True)
    if not args.no_browser:
        Timer(3, lambda: webbrowser.open(url)).start()
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=port, workers=1, access_log=False)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print("Startup failed: " + str(error), file=sys.stderr)
        raise SystemExit(1)
