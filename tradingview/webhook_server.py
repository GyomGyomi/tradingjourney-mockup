"""이 PC에서만 열리는 작은 웹 서버. 화면 파일과 /api/journal 요청에 답한다 (journal/demo.py가 이어받아 쓴다)."""

import json
from http.server import SimpleHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from journal import api as journal_api

MAX_BODY = 1_000_000


class Handler(SimpleHTTPRequestHandler):
    def _is_local(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1") and not self.headers.get("X-Forwarded-For")

    def end_headers(self):
        if not urlparse(self.path).path.startswith(journal_api.PREFIX):   # 화면을 고친 뒤 새로 고치면 바로 보이게
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_head(self):
        if not self._is_local():
            self.send_error(404)
            return None
        return super().send_head()

    def _reply(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _journal(self, method):
        if not self._is_local():
            return self._reply(404, {"error": "not found"})
        url, body = urlparse(self.path), None
        if method != "GET":   # 다른 사이트가 브라우저를 통해 보내는 요청을 막는다
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):
                return self._reply(403, {"error": "다른 출처의 요청은 받지 않습니다"})
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._reply(415, {"error": "JSON 요청만 받습니다"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 <= n <= MAX_BODY:
                    return self._reply(413, {"error": "요청이 너무 큽니다"})
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            except ValueError:
                return self._reply(400, {"error": "JSON 본문이 아닙니다"})
            if not isinstance(body, dict):
                return self._reply(400, {"error": "JSON 객체로 보내세요"})
        return self._reply(*journal_api.handle(method, url.path, parse_qs(url.query), body))

    def do_GET(self):
        return self._journal("GET") if urlparse(self.path).path.startswith(journal_api.PREFIX) else super().do_GET()

    def do_PATCH(self):
        return self._journal("PATCH")

    def do_PUT(self):
        return self._journal("PUT")

    def do_DELETE(self):
        return self._journal("DELETE")
