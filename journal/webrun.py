"""서버 없이 브라우저 안에서 목업을 돌린다 (docs/worker.js가 부른다). 기록은 그 탭의 메모리에만 있고, 새로 고치면 사라진다."""

import json
import os
from urllib.parse import parse_qs, urlparse

from journal import demo

demo.isolate()

from journal import api, db, demo_cases  # noqa: E402

with open(os.path.join(db.DATA_DIR, demo_cases.MARKER), "w", encoding="utf-8"):
    pass
db.init_all()


def call(method, target, body):
    """화면의 요청 하나. 돌려주는 값: JSON 글 [상태, 답]. 여는 주소는 journal/demo.py와 같다."""
    url = urlparse(target)
    if url.path == "/demo/cases":
        out = 200, demo_cases.listing()
    elif url.path.startswith("/demo/open/"):
        try:
            out = 200, demo_cases.open_case(url.path.rsplit("/", 1)[1])
        except (ValueError, RuntimeError) as e:
            out = 400, {"error": str(e)}
    elif demo.API.match(url.path):
        out = api.handle(method, url.path, parse_qs(url.query), json.loads(body) if body else None if method == "GET" else {})
    else:
        out = 404, {"error": "시연에서는 쓰지 않는 기능이에요"}
    return json.dumps(out, ensure_ascii=False)
