"""메모리 속 가짜 Notion으로 동기화 전체 흐름을 검증한다."""
import itertools

import pytest

from mytrade.notion_client import Notion, ReadOnlyViolation
from mytrade.sync import COLUMNS, run

_ids = itertools.count(1)


def nid():
    return f"id{next(_ids):04d}"


def norm_rt(rt):
    return [{**t, "plain_text": t["text"]["content"]} for t in rt]


class FakeNotion(Notion):
    def __init__(self):
        super().__init__("x")
        self.blocks = {}      # id -> block
        self.kids = {}        # id -> [child ids]
        self.dbs = {}         # id -> {"properties": {...}}
        self.rows = {}        # db id -> [page]
        self.calls = []

    # --- 구성 도우미 ---
    def add_block(self, parent, type_, payload, after=None):
        bid = nid()
        if type_ in ("paragraph",) or type_.startswith("heading"):
            payload = {**payload, "rich_text": norm_rt(payload["rich_text"])}
        self.blocks[bid] = {"id": bid, "type": type_, type_: payload}
        self.kids.setdefault(parent, [])
        lst = self.kids[parent]
        lst.insert(lst.index(after) + 1 if after else len(lst), bid)
        return bid

    def add_row(self, table, cells, after=None):
        cells = [norm_rt(c) for c in cells]
        return self.add_block(table, "table_row", {"cells": cells}, after)

    def add_table(self, parent, rows, after=None):
        tid = self.add_block(parent, "table", {"table_width": len(rows[0]), "has_column_header": True}, after)
        for r in rows:
            self.add_row(tid, [[{"type": "text", "text": {"content": c}}] for c in r])
        return tid

    def add_db_rows(self, db, rows):
        self.rows.setdefault(db, []).extend(rows)

    # --- API 흉내 ---
    def request(self, method, path, body=None):
        self._guard(method, path)
        self.calls.append((method, path))
        p = [x for x in path.split("?")[0].split("/") if x]
        if p[0] == "blocks" and p[2:] == ["children"] and method == "GET":
            return {"results": [self.blocks[i] for i in self.kids.get(p[1], [])], "has_more": False}
        if p[0] == "blocks" and p[2:] == ["children"] and method == "PATCH":
            after = body.get("after")
            for ch in body["children"]:
                t = ch["type"]
                if t == "table":
                    tid = self.add_block(p[1], "table", {k: v for k, v in ch["table"].items() if k != "children"}, after)
                    for r in ch["table"]["children"]:
                        self.add_row(tid, r["table_row"]["cells"])
                    after = tid
                elif t == "table_row":
                    self.add_row(p[1], ch["table_row"]["cells"])
                else:
                    after = self.add_block(p[1], t, ch[t], after)
            return {}
        if p[0] == "blocks" and method == "PATCH":
            blk = self.blocks[p[1]]
            t = blk["type"]
            if t == "table_row":
                blk[t]["cells"] = [norm_rt(c) for c in body["table_row"]["cells"]]
            else:
                blk[t]["rich_text"] = norm_rt(body[t]["rich_text"])
            return blk
        if p[0] == "blocks" and method == "DELETE":
            for lst in self.kids.values():
                if p[1] in lst:
                    lst.remove(p[1])
            return {}
        if p[0] == "databases" and method == "POST" and len(p) == 1:
            did = nid()
            # 일부러 '이름'(기본 제목 열)만 있는 빈 DB를 돌려준다(열이 비는 상황 재현).
            self.dbs[did] = {"properties": {"Name": {"type": "title", "name": "Name"}}}
            self.add_block(body["parent"]["page_id"], "child_database", {"title": body["title"][0]["text"]["content"]})
            self.blocks[self.kids[body["parent"]["page_id"]][-1]]["id"] = did
            self.blocks[did] = self.blocks.pop(self.kids[body["parent"]["page_id"]][-1])
            self.kids[body["parent"]["page_id"]][-1] = did
            self.rows[did] = []
            return {"id": did}
        if p[0] == "databases" and method == "GET":
            return {"properties": self.dbs[p[1]]["properties"]}
        if p[0] == "databases" and method == "PATCH":
            props = self.dbs[p[1]]["properties"]
            for name, spec in body["properties"].items():
                if "name" in spec:  # 이름 바꾸기
                    props[spec["name"]] = {**props.pop(name), "name": spec["name"]}
                else:
                    t = next(iter(spec))
                    props[name] = {"type": t, "name": name}
            return {}
        if p[0] == "databases" and p[2:] == ["query"]:
            return {"results": self.rows.get(p[1], []), "has_more": False}
        if p[0] == "pages" and method == "POST":
            db = body["parent"]["database_id"]
            page = {"id": nid(), "created_time": "2026-12-16T00:00:00Z", "properties": self._out(body["properties"])}
            self.rows[db].append(page)
            return page
        if p[0] == "pages" and method == "PATCH":
            for rows in self.rows.values():
                for r in rows:
                    if r["id"] == p[1]:
                        if body.get("archived"):
                            rows.remove(r)
                        else:
                            r["properties"].update(self._out(body["properties"]))
                        return r
        raise AssertionError(f"unhandled {method} {path}")

    @staticmethod
    def _out(props):
        out = {}
        for k, v in props.items():
            t = next(iter(v))
            if t in ("title", "rich_text"):
                out[k] = {"type": t, t: norm_rt(v[t])}
            elif t == "select":
                out[k] = {"type": t, t: v[t]}
            else:
                out[k] = {"type": t, t: v[t]}
        return out


def jr(date, name, ticker, side, qty, price, cat, diary_id, created):
    def tx(t, s):
        return {"type": t, t: [{"plain_text": s}]}

    return {
        "id": nid(), "created_time": created,
        "properties": {
            "종목이름": tx("title", name), "티커": tx("rich_text", ticker), "사유": tx("rich_text", "적립"),
            "날짜": {"type": "date", "date": {"start": date}},
            "매수/매도": {"type": "select", "select": {"name": side}},
            "분류": {"type": "select", "select": {"name": cat}},
            "수량": {"type": "number", "number": qty}, "단가": {"type": "number", "number": price},
            "매매일기": {"type": "relation", "relation": [{"id": diary_id}]},
        },
    }


def diary(date, title, text, total, profit, rate):
    def tx(t, s):
        return {"type": t, t: [{"plain_text": s}]}

    return {
        "id": nid(), "created_time": date + "T00:00:00Z",
        "properties": {
            "제목": tx("title", title), "일기": tx("rich_text", text),
            "작성일": {"type": "date", "date": {"start": date}},
            "총평가금액": {"type": "number", "number": total},
            "총수익": {"type": "number", "number": profit},
            "총수익률": {"type": "number", "number": rate},
        },
    }


@pytest.fixture
def world():
    f = FakeNotion()
    page = "PAGE"
    f.kids[page] = []
    f.add_block(page, "paragraph", {"rich_text": [{"type": "text", "text": {"content": "옛 첫줄"}}]})
    f.add_block(page, "paragraph", {"rich_text": [{"type": "text", "text": {"content": "옛 둘째줄"}}]})
    f.add_block(page, "heading_2", {"rich_text": [{"type": "text", "text": {"content": "📓 매매일기"}}]})
    f.add_block(page, "paragraph", {"rich_text": [{"type": "text", "text": {"content": "옛 일기"}}]})
    f.add_block(page, "heading_3", {"rich_text": [{"type": "text", "text": {"content": "🧾 매매일지"}}]})
    f.add_table(page, [["날짜", "종목이름", "티커", "매수/매도", "수량", "단가", "분류", "사유"],
                       ["x"] * 8, ["x"] * 8, ["x"] * 8, ["x"] * 8])
    f.add_block(page, "child_page", {"title": "more"})
    for title, key in (("매매일기 DB", "DIARY"), ("매매일지 DB", "JOURNAL")):
        bid = f.add_block(page, "child_database", {"title": title})
        f.blocks[key] = f.blocks.pop(bid)
        f.blocks[key]["id"] = key
        f.kids[page][f.kids[page].index(bid)] = key
        f.rows[key] = []
    d1 = diary("2026-09-01", "9월", "9월 일기", 2343500, -156500, -0.0626)
    d2 = diary("2026-10-06", "2026-10 월 정기 매수", "10월 일기 첫째\n\n10월 일기 둘째", 2970000, -30000, -0.01)
    f.rows["DIARY"] += [d1, d2]
    f.rows["JOURNAL"] += [
        jr("2026-09-01", "삼성전자우", "005935", "매수", 5, 194980, "국내종목", d1["id"], "2026-09-01T00:00:00Z"),
        jr("2026-09-01", "TIGER 200", "102110", "매수", 5, 113089, "국내ETF", d1["id"], "2026-09-01T00:00:01Z"),
        jr("2026-09-01", "TIGER 미국S&P500", "360750", "매수", 17, 27290, "국내ETF-해외", d1["id"], "2026-09-01T00:00:02Z"),
        jr("2026-09-01", "ACE 미국나스닥100", "367380", "매수", 15, 33640, "국내ETF-해외", d1["id"], "2026-09-01T00:00:03Z"),
        jr("2026-10-06", "TIGER 200", "102110", "매수", 2, 111885, "국내ETF", d2["id"], "2026-10-06T00:00:00Z"),
        jr("2026-10-06", "TIGER 미국S&P500", "360750", "매수", 3, 25965, "국내ETF-해외", d2["id"], "2026-10-06T00:00:01Z"),
        jr("2026-10-06", "ACE 미국나스닥100", "367380", "매수", 6, 31845, "국내ETF-해외", d2["id"], "2026-10-06T00:00:02Z"),
    ]
    return f, page, d2


PRICES = {"005935": 190000.0, "102110": 115000.0, "360750": 26000.0, "367380": 32000.0}


def texts(f, parent):
    return [f.blocks[i] for i in f.kids[parent]]


def table_rows(f, tid):
    return [[t["plain_text"] for c in f.blocks[r]["table_row"]["cells"] for t in c] for r in f.kids[tid]]


def holdings_db(f):
    return next(d for d, v in f.dbs.items())


def test_first_run_creates_db_columns_table_and_syncs_body(world):
    f, page, _ = world
    run(f, page, price_fn=lambda t: {k: PRICES[k] for k in t})

    # DB 자동 생성 + 빠진 열 보정, 제목 열은 이름만 변경(새로 추가하지 않음)
    props = f.dbs[holdings_db(f)]["properties"]
    assert "Name" not in props and props["종목이름"]["type"] == "title"
    assert [c for c in COLUMNS if c not in props] == []
    assert sum(1 for p in props.values() if p["type"] == "title") == 1

    rows = f.rows[holdings_db(f)]
    assert len(rows) == 4
    t200 = next(r for r in rows if r["properties"]["티커"]["rich_text"][0]["plain_text"] == "102110")
    assert t200["properties"]["보유수량"]["number"] == 7
    assert t200["properties"]["매입가"]["number"] == pytest.approx((5 * 113089 + 2 * 111885) / 7, abs=0.01)

    # 표는 기록 섹션(more) 아래, 데이터베이스 위
    types = [b["type"] for b in texts(f, page)]
    i_more, i_head = types.index("child_page"), types.index("heading_2", 3)
    first_db = types.index("child_database")
    assert i_more < i_head < first_db
    assert types[i_head + 1] == "table"
    hrows = table_rows(f, f.kids[page][i_head + 1])
    assert hrows[0] == COLUMNS and len(hrows) == 5

    # 본문: 최신(10월) 일기·일지로 맞춰짐 — 상단 두 줄은 최신 매매일기 DB 값 그대로
    blocks = texts(f, page)
    rt = lambda b: "".join(t["plain_text"] for t in b[b["type"]]["rich_text"])
    cost = 5 * 194980 + (5 * 113089 + 2 * 111885) + (17 * 27290 + 3 * 25965) + (15 * 33640 + 6 * 31845)
    market = 5 * 190000 + 7 * 115000 + 20 * 26000 + 21 * 32000
    assert rt(blocks[0]).startswith("📅 작성일자　20") and rt(blocks[0]).endswith(" KST")   # 갱신 시각(KST)
    assert rt(blocks[1]) == (f"💰 총평가금액 {market:,}원　|　총수익 {round(market - cost):+,}원"
                             f"　|　총수익률 {(market - cost) / cost * 100:+.2f}%")
    # 일기 제목 줄: 제목(연월 접두어 제거) + 작성일 + more 링크, 본문은 DB 문단 수에 맞춰 늘어남
    assert rt(blocks[2]) == "📓 월 정기 매수 (2026-10-06)　more ›"
    link = blocks[2]["heading_2"]["rich_text"][-1]["text"]["link"]["url"]
    more_id = next(b["id"] for b in blocks if b["type"] == "child_page")
    assert more_id in link
    assert [rt(blocks[3]), rt(blocks[4])] == ["10월 일기 첫째", "10월 일기 둘째"]
    assert blocks[5]["type"] == "heading_3"
    jt = next(i for i in f.kids[page] if f.blocks[i]["type"] == "table")
    assert len(table_rows(f, jt)) == 4  # 헤더 + 10월 3건


def test_diary_paragraphs_shrink_and_follow_latest_diary(world):
    f, page, d2 = world
    pf = lambda t: {k: PRICES[k] for k in t}
    run(f, page, price_fn=pf)
    # 새 일기가 추가되면 본문은 최신 일기(한 문단)로 바뀌고 남는 문단은 삭제된다
    d3 = diary("2026-11-12", "2026-11 새 일기", "11월 일기 하나", 3779072, 88572, 0.024)
    f.rows["DIARY"].append(d3)
    f.rows["JOURNAL"].append(jr("2026-11-03", "삼성전자", "005930", "매수", 5, 98500, "국내종목", d3["id"], "2026-11-03T00:00:00Z"))
    run(f, page, price_fn=lambda t: {k: {**PRICES, "005930": 99000.0}[k] for k in t})
    rt = lambda b: "".join(t["plain_text"] for t in b[b["type"]]["rich_text"])
    blocks = texts(f, page)
    assert rt(blocks[0]).startswith("📅 작성일자　20") and "KST" in rt(blocks[0])
    assert rt(blocks[2]) == "📓 새 일기 (2026-11-12)　more ›"
    assert rt(blocks[3]) == "11월 일기 하나" and blocks[4]["type"] == "heading_3"
    jt = next(i for i in f.kids[page] if f.blocks[i]["type"] == "table")
    assert [r[1] for r in table_rows(f, jt)[1:]] == ["삼성전자"]
    # 두 번째 실행에서는 아무것도 바뀌지 않으면 쓰기 호출이 없다(같은 내용 재기록 금지)
    f.calls.clear()
    run(f, page, price_fn=lambda t: {k: {**PRICES, "005930": 99000.0}[k] for k in t})
    writes = [(m, p) for m, p in f.calls if m != "GET" and not p.endswith("/query") and not p.startswith("/pages/")]
    assert writes == []


def test_second_run_keeps_table_block_and_removes_sold_out_row(world):
    f, page, d2 = world
    pf = lambda t: {k: PRICES[k] for k in t}
    run(f, page, price_fn=pf)
    types = [b["type"] for b in texts(f, page)]
    table_id = f.kids[page][types.index("heading_2", 3) + 1]
    db = holdings_db(f)

    # 삼성전자우 전량 매도 + TIGER 200 일부 매도
    f.rows["JOURNAL"] += [
        jr("2026-10-07", "삼성전자우", "005935", "매도", 5, 200000, "국내종목", d2["id"], "2026-10-07T00:00:00Z"),
        jr("2026-10-07", "TIGER 200", "102110", "매도", 3, 116000, "국내ETF", d2["id"], "2026-10-07T00:00:01Z"),
    ]
    f.calls.clear()
    run(f, page, price_fn=pf)

    types = [b["type"] for b in texts(f, page)]
    assert f.kids[page][types.index("heading_2", 3) + 1] == table_id      # 같은 표 블록
    assert not any(m == "DELETE" and p.endswith(table_id) for m, p in f.calls)
    assert not any("/databases" == p for m, p in f.calls if m == "POST")  # DB 재생성 없음
    rows = table_rows(f, table_id)
    assert len(rows) == 4 and all(r[1] != "005935" for r in rows[1:])
    t200 = next(r for r in f.rows[db] if r["properties"]["티커"]["rich_text"][0]["plain_text"] == "102110")
    assert t200["properties"]["보유수량"]["number"] == 4
    assert t200["properties"]["매입가"]["number"] == pytest.approx((5 * 113089 + 2 * 111885) / 7, abs=0.01)


def test_diary_and_journal_rows_are_never_written(world):
    f, page, _ = world
    run(f, page, price_fn=lambda t: {k: PRICES[k] for k in t})
    for m, p in f.calls:
        if m != "GET" and not p.endswith("/query"):
            assert not any(row["id"] in p for key in ("DIARY", "JOURNAL") for row in f.rows[key])
    with pytest.raises(ReadOnlyViolation):
        f.update_page(f.rows["DIARY"][0]["id"], {})


def test_price_failure_falls_back_to_previous_then_cost(world):
    f, page, _ = world
    run(f, page, price_fn=lambda t: {})  # 첫 실행: 시세 전부 실패 → 매입가로 대체
    rows = f.rows[holdings_db(f)]
    assert all(r["properties"]["수익"]["number"] == 0 for r in rows)
