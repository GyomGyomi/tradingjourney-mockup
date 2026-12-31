"""데이터 폴더 이름. 공개 목업은 임시 폴더 하나만 쓴다 (journal/demo.py가 정한다)."""

import sys

LAYOUT = {"JOURNAL_DATA_DIR": "journal", "MONITOR_DIR": "filings"}
ECON_LAYOUT = {}


def running_tests():
    return "unittest" in sys.modules or "pytest" in sys.modules


def apply(*a, **k):
    return None


def read_env(*a, **k):
    return {}
