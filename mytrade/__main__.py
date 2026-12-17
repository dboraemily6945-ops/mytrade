from __future__ import annotations

import argparse
import logging
import os
import sys

from .chart import update_category_chart
from .kst import now_kst, setup_logging
from .notion_client import Notion
from .sync import run

DEFAULT_PAGE_ID = "4388e9d7-2f69-81bf-92da-e5e82bff84a8"  # My Trading Log


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mytrade", description="Notion 보유주식 자동 동기화")
    ap.add_argument("--dry-run", action="store_true", help="Notion에 쓰지 않고 동작만 로그로 확인")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    log = setup_logging(logging.DEBUG if args.verbose else logging.INFO)
    token = os.environ.get("NOTION_TOKEN")
    if not token:
        log.error("환경변수 NOTION_TOKEN 이 필요합니다.")
        return 2
    page_id = os.environ.get("NOTION_PAGE_ID") or DEFAULT_PAGE_ID

    log.info("동기화 시작 (%s)", now_kst().strftime("%Y-%m-%d %H:%M KST"))
    nt = Notion(token, dry_run=args.dry_run)
    result = run(nt, page_id)
    # 보유주식 DB 갱신이 끝난 뒤 같은 실행에서 분류별 비율 이미지도 갱신한다.
    result.update(update_category_chart(nt, page_id, os.environ.get("MYCHART_TOKEN")))
    log.info("완료: %s", result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
