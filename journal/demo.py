"""투자 점검 시연 서버: 예시 기록만 담은 임시 폴더로 켠다. 실행: demo_start.bat 또는 python -m journal.demo

실제 기록과 섞이지 않게 하는 것:
  - journal을 불러오기 전에 데이터 경로를 모두 새 임시 폴더로 바꾼다. 외장 SSD · .env는 보지 않는다. Ctrl+C로 끄면 폴더를 지운다.
    창을 닫아 끄면 폴더가 남는다. 하루 지난 것은 다음에 켤 때 지운다.
  - 이 PC 밖으로 나가는 연결을 막는다 (증권사 · 시세 · 공시를 부르지 않는다).
  - 투자 점검 화면과 그 화면이 쓰는 API만 연다. 백업 · 수집 · 관심 목록 맞추기는 하지 않는다.
  - 실제 서버(8790)와 다른 포트(8791)를 쓴다. 둘을 함께 켤 수 있다.
"""

import atexit
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import webbrowser

import datahome

PORT = 8791
PREFIX = "journal-demo-"
MARK = os.path.join("journal", ".demo")   # demo_cases.MARKER와 같은 파일
FILES = {"/": "demo.html", "/demo": "demo.html", "/journal/demo.html": "demo.html", "/journal/demo.js": "demo.js",
         "/journal/check.html": "check.html", "/journal/check.js": "check.js"}
API = re.compile(r"/api/journal/(interview|accounts|transfers|trade-reasons|presets$)")
CLOSED = ("<!DOCTYPE html><html lang='ko'><meta charset='utf-8'><title>시연</title><body style='font:15px/1.6 \"Malgun Gothic\",sans-serif;display:grid;place-items:center;height:90vh;color:#14263b'>"
          "<p>시연에서는 이 화면을 열지 않아요. '처음부터'를 누르세요.</p></body></html>").encode("utf-8")


def isolate():
    """데이터 경로를 새 임시 폴더로 바꾼다. journal.db를 불러오기 전에 불러야 한다. 돌려주는 값: 임시 폴더."""
    if "journal.db" in sys.modules:
        raise RuntimeError("journal을 이미 불러왔어요. 시연은 새 프로그램으로 켜세요.")
    home = tempfile.mkdtemp(prefix=PREFIX)
    for k in [k for k in os.environ if k.startswith("KIS_") or k in ("TRADING_DATA", "TV_WEBHOOK_SECRET")]:
        del os.environ[k]
    os.environ.update({k: os.path.join(home, v) for k, v in {**datahome.LAYOUT, **datahome.ECON_LAYOUT}.items()})
    os.environ.update(REQUIRE_SSD="0", AUTO_COLLECT="0")
    datahome.apply = lambda *a, **k: None          # webhook_server가 부른다: SSD를 찾지 않는다
    datahome.read_env = lambda *a, **k: {}         # .env를 읽지 않는다
    os.makedirs(os.environ["JOURNAL_DATA_DIR"])
    return home


def clean_old():
    """창을 닫아 끈 예전 시연 폴더를 지운다. 시연 표시가 있고 하루가 지난 것만."""
    root = tempfile.gettempdir()
    for n in os.listdir(root):
        mark = os.path.join(root, n, MARK)
        if n.startswith(PREFIX) and os.path.isfile(mark) and time.time() - os.path.getmtime(mark) > 86400:
            shutil.rmtree(os.path.join(root, n), ignore_errors=True)


def _local(host):
    return host in (None, "", "localhost", "::1") or str(host).startswith("127.")


def go_offline():
    """이 프로그램에서 바깥 주소로 나가는 연결을 막는다."""
    find = socket.getaddrinfo

    def getaddrinfo(host, *a, **k):
        if not _local(host.decode() if isinstance(host, bytes) else host):
            raise OSError("시연에서는 인터넷을 쓰지 않아요.")
        return find(host, *a, **k)
    socket.getaddrinfo = getaddrinfo
    try:
        import requests
    except ImportError:   # 공개 목업에는 바깥을 부르는 코드가 없어서 requests를 설치하지 않는다 (scripts/export_demo.py)
        return

    def send(self, request, **k):
        raise requests.ConnectionError("시연에서는 인터넷을 쓰지 않아요.")
    requests.Session.send = send


def make_handler():
    from urllib.parse import urlparse

    from journal import db, demo_cases, macro
    home = os.path.realpath(os.environ["JOURNAL_DATA_DIR"])
    if os.path.realpath(db.DATA_DIR) != home or not home.startswith(os.path.realpath(tempfile.gettempdir())):
        raise RuntimeError("시연 폴더가 아니라서 켜지 않았어요. 기록은 그대로예요.")
    macro.load_env = lambda *a, **k: None          # 한투 · 시세 코드가 .env의 키를 읽지 않게
    with open(os.path.join(db.DATA_DIR, demo_cases.MARKER), "w", encoding="utf-8"):
        pass
    db.init_all()
    from tradingview import webhook_server as web
    here = os.path.dirname(os.path.abspath(__file__))

    class Handler(web.Handler):
        def log_message(self, *a):
            pass

        def translate_path(self, path):
            return os.path.join(here, FILES[urlparse(path).path])

        def send_head(self):
            if self._is_local() and urlparse(self.path).path not in FILES:
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(CLOSED)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(CLOSED)
                return None
            return super().send_head()

        def _journal(self, method):
            if not API.match(urlparse(self.path).path):
                return self._reply(404, {"error": "시연에서는 쓰지 않는 기능이에요"})
            return super()._journal(method)

        def do_GET(self):
            if urlparse(self.path).path == "/demo/cases" and self._is_local():
                return self._reply(200, demo_cases.listing())
            return super().do_GET()

        def do_POST(self):
            path = urlparse(self.path).path
            m = re.fullmatch(r"/demo/open/([A-Z0-9-]+)", path)
            if not m:
                return self._journal("POST")
            origin = self.headers.get("Origin")
            if not self._is_local() or (origin and urlparse(origin).netloc != self.headers.get("Host")):
                return self._reply(404, {"error": "not found"})
            try:
                with LOCK:
                    return self._reply(200, demo_cases.open_case(m[1]))
            except (ValueError, RuntimeError) as e:
                return self._reply(400, {"error": str(e)})
    return Handler


LOCK = threading.Lock()


def main(argv=None):
    import argparse
    from http.server import ThreadingHTTPServer
    ap = argparse.ArgumentParser(description="투자 점검 시연 (예시 기록만)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    clean_old()
    home = isolate()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    go_offline()
    handler = make_handler()
    url = f"http://127.0.0.1:{args.port}/demo"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError:
        print(f"[멈춤] {args.port}번 자리를 이미 쓰고 있어요. 켜 둔 시연 창을 닫고 다시 실행하세요.")
        return 1
    print(f"시연 화면: {url}\n예시 기록만 써요. 실제 기록은 열지 않아요.\n이 창을 닫으면 시연이 끝나요.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
