"""한국 표준시(KST, UTC+9) 유틸. 이 프로그램의 모든 시간 표기는 KST 기준이다."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")


def now_kst() -> datetime:
    return datetime.now(KST)


def to_kst(iso: str) -> datetime:
    """Notion의 ISO-8601 시각(UTC 'Z' 등)을 KST로 변환한다."""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


class KSTFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):  # noqa: N802
        dt = datetime.fromtimestamp(record.created, KST)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S KST")


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    handler = logging.StreamHandler()
    handler.setFormatter(KSTFormatter("%(asctime)s [%(levelname)s] %(message)s"))
    root = logging.getLogger("mytrade")
    root.handlers[:] = [handler]
    root.setLevel(level)
    return root
