import json
import os
import re

from journal import api, broker, db, fills

SETTLE, FILL = "결제", "체결"
FOLDER = {SETTLE: broker.IMPORT_DIR, FILL: fills.FILL_DIR}
FOLDER_LABEL = {SETTLE: "imports", FILL: "imports/체결"}
STALE_DAYS = 7
FILL_MONTHS = 12
URGENT_DAYS = 31
_HALF = re.compile(r"(20\d\d)\s*(상반기|하반기)")
_SAFE_NAME = re.compile(r"^[^\\/:*?\"<>|]+$")
_cache = {}
_undo = {}
_undo_meta = {}
UPLOAD_DIR = os.path.join(db.DATA_DIR, "uploads")
ARCHIVE_DIR = os.path.join(UPLOAD_DIR, "원본")
LEDGER = os.path.join(UPLOAD_DIR, "uploads.jsonl")
ACCOUNTS_FILE = os.path.join(UPLOAD_DIR, "accounts.json")
KIND_NAME = {SETTLE: "결제 및 거래내역", FILL: "체결 및 요약거래내역"}
FILL_MAX_DAYS = 184
NUMBER_MIN = 4


_STD = re.compile(r"_(20\d\d)(\d\d)(\d\d)-(20\d\d)(\d\d)(\d\d)")
_RANGE = re.compile(r"_(\d\d)(\d\d)-(\d\d)(\d\d)")


def read_ledger():
    out = []
    try:
        with open(LEDGER, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


