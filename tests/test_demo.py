"""목업 확인: 서버를 켜고, 케이스마다 카드와 지난 기록 질문을 끝까지 답해 본다."""

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from journal import demo

demo.isolate()
demo.go_offline()
SERVER = ThreadingHTTPServer(("127.0.0.1", 0), demo.make_handler())
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SERVER.server_port}"


def call(method, path, body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body or {}).encode() if method != "GET" else None, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=60) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class Demo(unittest.TestCase):
    def ok(self, method, path, body=None):
        code, d = call(method, "/api/journal" + path if not path.startswith("/demo") else path, body)
        self.assertEqual(code, 200, f"{method} {path}: {d}")
        return d

    def talk(self, card, pick):
        """카드 하나를 끝까지 답하고 저장한다. pick: 고를 보기 번호."""
        s = self.ok("POST", "/interview/sessions", {"key": card["key"]})
        for _ in range(12):
            q = s["question"]
            if not q:
                break
            body = {"code": q["code"]}
            if q["options"]:
                body["value"] = q["options"][min(pick, len(q["options"]) - 1)]["value"]
            else:
                body["text"] = "9000" if q["num"] else "다음 실적에서 매출이 줄지 않는지 숫자로 확인하기로 했어요"
            s = self.ok("POST", f"/interview/sessions/{s['id']}/answer", body)
        done = self.ok("POST", f"/interview/sessions/{s['id']}/commit", {"hash": s["hash"]})
        self.assertTrue(done["saved"], done)

    def past(self, x):
        """지난 기록 질문 하나에 답하고 되돌린다."""
        body = {"key": x["key"]}
        if x.get("steps"):
            body.update(value="save", answers={s["key"]: {"value": s["choices"][0]["value"]} if s["choices"] else {"text": "나눠서 판다"} for s in x["steps"]})
        elif x["type"] == "trade":
            t = self.ok("POST", "/trade-reasons", {"keys": [x["key"]], "state": "적음", "reason": x["reasons"][0]})
            return self.ok("POST", "/trade-reasons/undo", {"token": t["token"]})
        elif x["type"] == "missing":
            body["value"] = x["choices"][0]["value"]
        else:
            body.update(value="save", text="9000" if x.get("num") else "실적이 좋아서")
        self.ok("POST", "/interview/past/undo", {"token": self.ok("POST", "/interview/past", body)["token"]})

    def test_every_case(self):
        cases = [c for g in self.ok("GET", "/demo/cases")["groups"] for c in g["cases"]]
        self.assertEqual(len(cases), 31)
        for c in cases:
            for pick in (0,) if c["no"].startswith("L") else (0, 1, 2):
                with self.subTest(c["no"], pick=pick):
                    self.ok("POST", f"/demo/open/{c['no']}")
                    seen = set()
                    for card in self.ok("GET", "/interview/today")["cards"]:
                        if card["kind"] not in seen:   # 카드 종류마다 하나
                            seen.add(card["kind"])
                            self.talk(card, pick)
                    for x in self.ok("GET", "/interview/past")["items"][:1]:
                        self.past(x)
                    for p in ("/accounts", "/transfers", "/presets", "/interview/history", "/trade-reasons"):
                        self.ok("GET", p)
                    for e in self.ok("GET", "/interview/entries")["items"][:3]:
                        self.ok("GET", f"/interview/memory/{e['entry_id']}")

    def test_accounts_and_transfers(self):
        self.ok("POST", "/demo/open/L-1")
        a = self.ok("POST", "/accounts", {"key": "새 계좌", "name": "새 계좌", "broker": "기타 증권사", "method": "수기", "env": "실계좌"})
        self.assertTrue(a)
        h = self.ok("GET", "/transfers/holdings")["holdings"][0]
        src = h["accounts"][0]["account"]
        t = self.ok("POST", "/transfers", {"instrument_id": h["instrument_id"], "from_account": src, "to_account": "새 계좌", "quantity": 1, "out_on": __import__("datetime").date.today().isoformat(), "status": "진행"})
        self.assertTrue(t)

    def test_only_the_demo_is_open(self):
        for p in ("/api/journal/entries", "/journal/api.py", "/README.md"):
            try:
                urllib.request.urlopen(BASE + p, timeout=10)
                self.fail(p)
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 404)


if __name__ == "__main__":
    unittest.main()
