"""매매일기·매매일지 DB → 보유주식 DB / My Trading Log 페이지 본문 동기화."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from .holdings import Holding, Trade, Valuation, replay, value
from .notion_client import (
    Notion,
    plain,
    prop_number,
    prop_relation_ids,
    prop_text,
)
import re

from .kst import now_kst, to_kst
from .prices import fetch_prices

log = logging.getLogger("mytrade.sync")

TITLE_COL = "종목이름"
HOLDINGS_TITLE = "보유주식"
HOLDINGS_HEADING = "💼 보유주식"
COLUMNS = ["종목이름", "티커", "평가금액", "수익", "수익률", "보유수량", "매입가", "평가단가", "분류"]
CATEGORIES = ["국내종목", "국내ETF", "해외종목", "국내ETF-해외", "해외ETF"]

# 종목이름(제목) 외 열 정의
EXTRA_PROPS: dict[str, dict] = {
    "티커": {"rich_text": {}},
    "평가금액": {"number": {"format": "won"}},
    "수익": {"number": {"format": "won"}},
    "수익률": {"number": {"format": "percent"}},
    "보유수량": {"number": {"format": "number"}},
    "매입가": {"number": {"format": "won"}},
    "평가단가": {"number": {"format": "won"}},
    "분류": {"select": {"options": [{"name": c} for c in CATEGORIES]}},
}


@dataclass
class Context:
    page_id: str
    diary_db: str
    journal_db: str
    holdings_db: str | None


# ============================== 발견 ====================================
def discover(nt: Notion, page_id: str) -> tuple[list[dict], Context]:
    blocks = nt.children(page_id)
    found: dict[str, str] = {}
    for b in blocks:
        if b["type"] == "child_database":
            title = b["child_database"]["title"]
            for key in ("매매일기", "매매일지", HOLDINGS_TITLE):
                if key in title and key not in found:
                    found[key] = b["id"]
    for key in ("매매일기", "매매일지"):
        if key not in found:
            raise RuntimeError(f"My Trading Log 페이지에서 '{key}' 데이터베이스를 찾지 못했습니다.")
    ctx = Context(page_id, found["매매일기"], found["매매일지"], found.get(HOLDINGS_TITLE))
    nt.protect(ctx.diary_db, ctx.journal_db)
    return blocks, ctx


# ============================== 읽기 ====================================
def read_trades(nt: Notion, journal_db: str) -> tuple[list[Trade], list[dict]]:
    rows = nt.query_all(journal_db)
    nt.protect(*(r["id"] for r in rows))
    trades = []
    for r in rows:
        qty = prop_number(r, "수량")
        price = prop_number(r, "단가")
        if qty is None or price is None or not prop_text(r, "매수/매도"):
            log.warning("불완전한 매매일지 행 건너뜀: %s", r["id"])
            continue
        trades.append(
            Trade(
                date=prop_text(r, "날짜"),
                created=r["created_time"],
                name=prop_text(r, "종목이름"),
                ticker=prop_text(r, "티커"),
                side=prop_text(r, "매수/매도"),
                qty=qty,
                price=price,
                category=prop_text(r, "분류"),
            )
        )
    return trades, rows


def read_latest_diary(nt: Notion, diary_db: str) -> dict | None:
    rows = nt.query_all(diary_db)
    nt.protect(*(r["id"] for r in rows))
    if not rows:
        return None
    return max(rows, key=lambda r: (prop_text(r, "작성일"), r["created_time"]))


# ===================== 보유주식 DB (없으면 생성) ==========================
def ensure_holdings_db(nt: Notion, ctx: Context) -> str:
    if ctx.holdings_db is None:
        log.info("보유주식 데이터베이스가 없어 새로 생성합니다.")
        r = nt.request(
            "POST",
            "/databases",
            {
                "parent": {"type": "page_id", "page_id": ctx.page_id},
                "is_inline": True,
                "title": [{"type": "text", "text": {"content": HOLDINGS_TITLE}}],
                "properties": {TITLE_COL: {"title": {}}, **EXTRA_PROPS},
            },
        )
        ctx.holdings_db = r["id"]
        if ctx.holdings_db == "dry-run":
            return ctx.holdings_db
    verify_schema(nt, ctx.holdings_db)
    return ctx.holdings_db


def verify_schema(nt: Notion, db_id: str) -> None:
    """생성 직후 열이 비어 있을 수 있으므로 실제 속성을 확인하고 빠진 열을 채운다."""
    db = nt.get_database(db_id)
    props = db.get("properties", {})
    patch: dict[str, dict] = {}

    # '종목이름'은 새로 추가하지 않고 기본 제목 열의 이름을 바꾼다.
    title_name = next((n for n, p in props.items() if p["type"] == "title"), None)
    if title_name and title_name != TITLE_COL:
        patch[title_name] = {"name": TITLE_COL}
    for name, spec in EXTRA_PROPS.items():
        if name not in props:
            patch[name] = spec
    if patch:
        log.info("보유주식 DB 열 보정: %s", ", ".join(patch))
        nt.request("PATCH", f"/databases/{db_id}", {"properties": patch})
        if not nt.dry_run:
            props = nt.get_database(db_id).get("properties", {})
            missing = [c for c in COLUMNS if c not in props]
            if missing:
                raise RuntimeError(f"보유주식 DB에 열이 아직 없습니다: {missing}")


# ===================== 보유주식 DB 행 갱신 ================================
def _rt(s: str) -> list[dict]:
    return [{"type": "text", "text": {"content": s}}] if s else []


def _row_props(v: Valuation) -> dict:
    h = v.holding
    props = {
        TITLE_COL: {"title": _rt(h.name)},
        "티커": {"rich_text": _rt(h.ticker)},
        "평가금액": {"number": v.value},
        "수익": {"number": v.profit},
        "수익률": {"number": v.rate},
        "보유수량": {"number": h.qty},
        "매입가": {"number": round(h.avg_price, 2)},
        "평가단가": {"number": v.price},
    }
    if h.category:
        props["분류"] = {"select": {"name": h.category}}
    return props


def sync_holdings_db(nt: Notion, db_id: str, vals: list[Valuation]) -> None:
    if db_id == "dry-run":
        return
    existing = {}
    for r in nt.query_all(db_id):
        key = prop_text(r, "티커") or prop_text(r, TITLE_COL)
        existing[key] = r
    want = {(v.holding.ticker or v.holding.name): v for v in vals}
    for key, v in want.items():
        if key in existing:
            nt.update_page(existing[key]["id"], _row_props(v))
        else:
            nt.create_page(db_id, _row_props(v))
    for key, r in existing.items():  # 전량 매도된 종목은 제거
        if key not in want:
            log.info("보유주식에서 제거: %s", key)
            nt.archive_page(r["id"])


# ===================== 페이지 본문: 표 ==================================
def won(n: float) -> str:
    return f"{n:,.0f}원"


def qty_s(n: float) -> str:
    return f"{n:g}주"


def pct(r: float) -> str:
    return f"{r * 100:+.2f}%"


def holdings_cells(v: Valuation) -> list[str]:
    h = v.holding
    return [
        h.name, h.ticker, won(v.value), f"{v.profit:+,}원", pct(v.rate),
        qty_s(h.qty), won(h.avg_price), won(v.price), h.category,
    ]


def _cell(s: str) -> list[dict]:
    return _rt(s)


def _row_block(cells: list[str]) -> dict:
    return {"type": "table_row", "table_row": {"cells": [_cell(c) for c in cells]}}


def _row_text(row: dict) -> list[str]:
    return [plain(c) for c in row["table_row"]["cells"]]


def sync_table_rows(nt: Notion, table_id: str, data_rows: list[list[str]]) -> None:
    """표 블록 자체는 그대로 두고 데이터 행만 갱신한다(헤더 행은 유지)."""
    rows = nt.children(table_id)
    existing = rows[1:]
    for i, cells in enumerate(data_rows):
        if i < len(existing):
            if _row_text(existing[i]) != cells:
                nt.update_block(existing[i]["id"], {"table_row": {"cells": [_cell(c) for c in cells]}})
        else:
            nt.append_blocks(table_id, [_row_block(cells)])
    for extra in existing[len(data_rows):]:
        nt.delete_block(extra["id"])


def _heading_text(b: dict) -> str:
    t = b["type"]
    return plain(b[t]["rich_text"]) if t.startswith("heading_") else ""


def ensure_holdings_table(nt: Notion, ctx: Context, blocks: list[dict], rows: list[list[str]]) -> None:
    for i, b in enumerate(blocks):
        if b["type"] == "heading_2" and HOLDINGS_TITLE in _heading_text(b):
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            if nxt and nxt["type"] == "table":
                sync_table_rows(nt, nxt["id"], rows)  # 이미 있으면 행 내용만 갱신
                return
            _create_table(nt, ctx.page_id, b["id"], rows, with_heading=False)
            return
    # 처음 실행: 매매일기·매매일지 기록 섹션(표/more) 바로 아래, DB들 위에 만든다.
    anchor = None
    for b in blocks:
        if b["type"] in ("table", "child_page"):
            anchor = b["id"]
        if b["type"] == "child_database":
            break
    _create_table(nt, ctx.page_id, anchor, rows, with_heading=True)


def _create_table(nt: Notion, page_id: str, after: str | None, rows: list[list[str]], with_heading: bool) -> None:
    table = {
        "type": "table",
        "table": {
            "table_width": len(COLUMNS),
            "has_column_header": True,
            "has_row_header": False,
            "children": [_row_block(COLUMNS)] + [_row_block(r) for r in rows],
        },
    }
    children = []
    if with_heading:
        children.append(
            {"type": "heading_2", "heading_2": {"rich_text": _rt(HOLDINGS_HEADING)}}
        )
    children.append(table)
    nt.append_blocks(page_id, children, after=after)


# ===================== 페이지 본문: 최신 일기 반영 =========================
def _chunks(s: str, n: int = 1900) -> list[str]:
    return [s[i:i + n] for i in range(0, len(s), n)] or [""]


def _rich(label: str, text: str, color: str | None = None) -> list[dict]:
    out = [{"type": "text", "text": {"content": label}, "annotations": {"bold": True}}]
    ann = {"color": color} if color else {}
    out.append({"type": "text", "text": {"content": text}, **({"annotations": ann} if ann else {})})
    return out


def _signed_color(n: float) -> str | None:
    return "blue" if n < 0 else ("red" if n > 0 else None)


@dataclass(frozen=True)
class Summary:
    total_value: int
    total_profit: int
    total_rate: float   # 총수익 ÷ 총매입금액 (0.0626 == 6.26%)


def summarize(vals: list[Valuation]) -> Summary:
    """보유주식 전체 합산. 총수익률 = 총수익 ÷ 총매입금액(매입가×보유수량의 합)."""
    cost = sum(v.holding.avg_price * v.holding.qty for v in vals)
    market = sum(v.price * v.holding.qty for v in vals)
    profit = market - cost
    return Summary(round(market), round(profit), (profit / cost) if cost else 0.0)


def _diary_date(diary: dict) -> str:
    s = prop_text(diary, "작성일")
    return to_kst(s).strftime("%Y-%m-%d") if len(s) > 10 else s


def sync_top_lines(nt: Notion, blocks: list[dict], summary: Summary) -> None:
    """페이지 최상단 두 줄: 작성일자(갱신 시각, KST) / 보유주식 합산 총평가금액·총수익·총수익률."""
    paragraphs = [b for b in blocks if b["type"] == "paragraph"]
    total, profit, rate = summary.total_value, summary.total_profit, summary.total_rate
    line1 = _rich("📅 작성일자", f"　{now_kst().strftime('%Y-%m-%d %H:%M KST')}")
    line2 = (
        _rich("💰 총평가금액", f" {won(total)}　|　")
        + _rich("총수익", f" {profit:+,.0f}원" if profit else " 0원", _signed_color(profit))
        + [{"type": "text", "text": {"content": "　|　"}}]
        + _rich("총수익률", f" {pct(rate)}", _signed_color(rate))
    )
    if len(paragraphs) < 2:
        log.warning("상단 두 줄 문단을 찾지 못해 건너뜁니다.")
        return
    for blk, rich in ((paragraphs[0], line1), (paragraphs[1], line2)):
        if plain(blk["paragraph"]["rich_text"]) != "".join(t["text"]["content"] for t in rich):
            nt.update_block(blk["id"], {"paragraph": {"rich_text": rich}})


MORE_LABEL = "more ›"


def diary_heading(diary: dict) -> str:
    """'2026-11 투자 현황 및 시장 분석' + 작성일 → '📓 투자 현황 및 시장 분석 (2026-11-12)'."""
    title = re.sub(r"^\d{4}-\d{2}\s+", "", prop_text(diary, "제목")).strip()
    return f"📓 {title} ({_diary_date(diary)})"


def _para_rich(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": c}} for c in _chunks(text)]


def _more_page(blocks: list[dict]) -> str | None:
    for b in blocks:
        if b["type"] == "child_page" and b["child_page"]["title"].strip().lower() == "more":
            return b["id"].replace("-", "")
    return None


def _heading_ok(b: dict, want: str, more_id: str | None) -> bool:
    rich = b["heading_2"]["rich_text"]
    if plain(rich) != want + ("　" + MORE_LABEL if more_id else ""):
        return False
    if more_id:  # 마지막 조각이 more 페이지로 가는 링크인지 확인
        link = (rich[-1].get("text") or {}).get("link") or {}
        return more_id in (link.get("url") or "").replace("-", "")
    return True


def sync_diary_section(nt: Notion, page_id: str, blocks: list[dict], diary: dict) -> None:
    """일기 섹션(제목 줄 + 본문 문단들)을 최신 매매일기와 일치시킨다. 블록 수는 문단 수에 맞춰 조정."""
    h_i = next((i for i, b in enumerate(blocks)
                if b["type"] == "heading_2" and _heading_text(b).startswith("📓")), None)
    if h_i is None:
        log.warning("'📓' 일기 제목을 찾지 못해 일기 섹션 동기화를 건너뜁니다.")
        return
    head = blocks[h_i]
    want_head, more_id = diary_heading(diary), _more_page(blocks)
    if not _heading_ok(head, want_head, more_id):
        rich = [{"type": "text", "text": {"content": want_head}}]
        if more_id:
            rich += [
                {"type": "text", "text": {"content": "　"}},
                {"type": "text", "text": {"content": MORE_LABEL,
                                          "link": {"url": f"https://www.notion.so/{more_id}"}}},
            ]
        nt.update_block(head["id"], {"heading_2": {"rich_text": rich}})

    end = next((i for i in range(h_i + 1, len(blocks))
                if blocks[i]["type"] == "heading_3" and "매매일지" in _heading_text(blocks[i])), len(blocks))
    existing = [b for b in blocks[h_i + 1:end] if b["type"] == "paragraph"]
    want = [p.strip() for p in prop_text(diary, "일기").split("\n\n") if p.strip()]

    for blk, text in zip(existing, want):
        if plain(blk["paragraph"]["rich_text"]) != text:
            nt.update_block(blk["id"], {"paragraph": {"rich_text": _para_rich(text)}})
    if len(want) > len(existing):
        anchor = existing[-1]["id"] if existing else head["id"]
        nt.append_blocks(page_id, [{"type": "paragraph", "paragraph": {"rich_text": _para_rich(t)}}
                                   for t in want[len(existing):]], after=anchor)
    for extra in existing[len(want):]:
        nt.delete_block(extra["id"])


def sync_page_body(nt: Notion, page_id: str, blocks: list[dict], diary: dict | None, trades_rows: list[dict]) -> None:
    """최신 매매일기의 제목·본문·매매일지 표를 DB 내용과 일치시킨다(표 블록은 지우지 않고 행만 갱신)."""
    if diary is None:
        return
    sync_diary_section(nt, page_id, blocks, diary)

    # 매매일지 표: '🧾 매매일지' 제목 다음 표의 행만 갱신
    jr = sorted(trades_rows, key=lambda r: (prop_text(r, "날짜"), r["created_time"]))
    data = [
        [
            prop_text(r, "날짜"), prop_text(r, "종목이름"), prop_text(r, "티커"),
            prop_text(r, "매수/매도"), qty_s(prop_number(r, "수량") or 0),
            won(prop_number(r, "단가") or 0), prop_text(r, "분류"), prop_text(r, "사유"),
        ]
        for r in jr
    ]
    for i, b in enumerate(blocks):
        if b["type"] == "heading_3" and "매매일지" in _heading_text(b):
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            if nxt and nxt["type"] == "table":
                sync_table_rows(nt, nxt["id"], data)
            break


# ============================== 메인 =====================================
def run(nt: Notion, page_id: str, price_fn=fetch_prices) -> dict:
    blocks, ctx = discover(nt, page_id)
    trades, _ = read_trades(nt, ctx.journal_db)
    holdings = replay(trades)
    log.info("보유 종목 %d개: %s", len(holdings), ", ".join(h.name for h in holdings) or "-")

    db_id = ensure_holdings_db(nt, ctx)

    # 현재가 → (실패 시) 기존 평가단가 → 매입가
    live = price_fn([h.ticker for h in holdings])
    old = {}
    if db_id != "dry-run":
        for r in nt.query_all(db_id):
            p = prop_number(r, "평가단가")
            if p:
                old[prop_text(r, "티커")] = p
    vals = []
    for h in holdings:
        price = live.get(h.ticker) or old.get(h.ticker) or h.avg_price
        if h.ticker not in live:
            log.warning("%s 현재가를 가져오지 못해 이전 값/매입가를 사용합니다.", h.name)
        vals.append(value(h, price))

    sync_holdings_db(nt, db_id, vals)
    # 본문 블록은 위 단계에서 바뀌지 않았지만, 표 생성 위치 계산을 위해 다시 읽는다.
    blocks = nt.children(page_id)
    ensure_holdings_table(nt, ctx, blocks, [holdings_cells(v) for v in vals])

    diary = read_latest_diary(nt, ctx.diary_db)
    journal_rows = []
    if diary:
        journal_rows = [
            r for r in nt.query_all(ctx.journal_db)
            if diary["id"].replace("-", "") in [i.replace("-", "") for i in prop_relation_ids(r, "매매일기")]
        ]
    blocks = nt.children(page_id)
    sync_top_lines(nt, blocks, summarize(vals))
    sync_page_body(nt, page_id, blocks, diary, journal_rows)
    return {"holdings": len(holdings), "diary": prop_text(diary, "제목") if diary else None}
