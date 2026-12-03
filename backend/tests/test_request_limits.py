import asyncio
import json
from tempfile import SpooledTemporaryFile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.request_limits import RequestBodyLimitMiddleware


class RequestLimitTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.add_middleware(RequestBodyLimitMiddleware, max_bytes=8)
        @self.app.post("/upload")
        async def upload(request: Request):
            return {"size": len(await request.body())}
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()

    def test_declared_and_streamed_bytes_are_bounded(self):
        self.assertEqual(self.client.post("/upload", content=b"x", headers={"Content-Length": "100"}).status_code, 413)
        self.assertEqual(self.client.post("/upload", content=iter([b"12345", b"67890"])).status_code, 413)
        self.assertEqual(self.client.post("/upload", content=b"12345678").json()["size"], 8)

    def test_chunked_request_stops_before_consuming_rest_of_stream(self):
        messages = iter([{"type": "http.request", "body": b"12345", "more_body": True},
                         {"type": "http.request", "body": b"67890", "more_body": True},
                         {"type": "http.request", "body": b"not-consumed", "more_body": False}])
        output, reads = [], []
        async def receive():
            message = next(messages)
            reads.append(message)
            return message
        async def send(message):
            output.append(message)
        asyncio.run(self.app({"type": "http", "method": "POST", "path": "/upload", "raw_path": b"/upload",
            "query_string": b"", "headers": [], "scheme": "http", "server": ("localhost", 80),
            "client": ("localhost", 100), "http_version": "1.1"}, receive, send))
        self.assertEqual(len(reads), 2)
        self.assertEqual(output[0]["status"], 413)

    def test_route_specific_limit_preserves_larger_waveform_uploads(self):
        app = FastAPI()
        app.add_middleware(RequestBodyLimitMiddleware, max_bytes=8, route_limits={"/waveform": 12})
        @app.post("/waveform")
        async def upload(request: Request):
            return {"size": len(await request.body())}
        with TestClient(app) as client:
            self.assertEqual(client.post("/waveform", content=b"x" * 12).json()["size"], 12)
            self.assertEqual(client.post("/waveform", content=b"x" * 13).status_code, 413)

    def test_oversized_multipart_closes_spooled_files_and_returns_413(self):
        app = FastAPI()
        app.add_middleware(RequestBodyLimitMiddleware, max_bytes=256)
        completed, files, output, reads = [], [], [], []
        @app.post("/upload")
        async def upload(request: Request):
            async with request.form():
                completed.append(True)
            return {"ok": True}
        first = (b"--boundary\r\nContent-Disposition: form-data; name=\"image\"; filename=\"image.png\"\r\n"
                 b"Content-Type: image/png\r\n\r\n12345678")
        messages = iter([{"type": "http.request", "body": first, "more_body": True},
                         {"type": "http.request", "body": b"x" * 300, "more_body": True},
                         {"type": "http.request", "body": b"not-consumed", "more_body": False}])
        def spool(*args, **kwargs):
            file = SpooledTemporaryFile(*args, **kwargs)
            files.append(file)
            return file
        async def receive():
            message = next(messages)
            reads.append(message)
            return message
        async def send(message):
            output.append(message)
        with patch("starlette.formparsers.SpooledTemporaryFile", side_effect=spool):
            asyncio.run(app({"type": "http", "method": "POST", "path": "/upload", "raw_path": b"/upload",
                "query_string": b"", "headers": [(b"content-type", b"multipart/form-data; boundary=boundary")],
                "state": {"request_id": "test-upload"}, "scheme": "http", "server": ("localhost", 80),
                "client": ("localhost", 100), "http_version": "1.1"}, receive, send))
        self.assertEqual(len(reads), 2)
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].closed)
        self.assertEqual(completed, [])
        self.assertEqual(output[0]["status"], 413)
        payload = json.loads(output[1]["body"])
        self.assertEqual(payload["error"]["code"], "PAYLOAD_TOO_LARGE")
        self.assertEqual(payload["requestId"], "test-upload")
