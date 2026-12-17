"""분류별 비율 이미지(파이 차트 + 표) 생성 → mychart 저장소 업로드 → Notion 이미지 블록 링크 갱신."""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import urllib.error
import urllib.request

from .kst import now_kst
from .notion_client import Notion, prop_number, prop_text
from .sync import HOLDINGS_TITLE, discover

log = logging.getLogger("mytrade.chart")

SECTION_HEADING = "📊 분류별 비율"
SECTION_KEY = "분류별 비율"
CHART_OWNER = os.environ.get("MYCHART_OWNER", "dboraemily6945-ops")
CHART_REPO = os.environ.get("MYCHART_REPO", "mychart")
CHART_BRANCH = os.environ.get("MYCHART_BRANCH", "main")
CHART_PATH = "category_ratio.png"  # 항상 같은 경로에 덮어쓴다


def public_url() -> str:
    return f"https://raw.githubusercontent.com/{CHART_OWNER}/{CHART_REPO}/{CHART_BRANCH}/{CHART_PATH}"


# ------------------------- 집계 -------------------------------------------
def category_totals(nt: Notion, holdings_db: str) -> list[tuple[str, float]]:
    """보유주식 DB를 분류별로 합산한다. 평가금액이 0원 이하인 분류는 제외하고 큰 순으로 정렬."""
    sums: dict[str, float] = {}
    for r in nt.query_all(holdings_db):
        cat = prop_text(r, "분류") or "미분류"
        sums[cat] = sums.get(cat, 0.0) + (prop_number(r, "평가금액") or 0.0)
    return sorted(((c, v) for c, v in sums.items() if v > 0), key=lambda x: -x[1])


# ------------------------- 이미지 -----------------------------------------
def _korean_font() -> str | None:
    from matplotlib import font_manager

    names = {f.name for f in font_manager.fontManager.ttflist}
    for cand in ("NanumGothic", "Noto Sans CJK KR", "Noto Sans KR", "Malgun Gothic", "AppleGothic", "NanumBarunGothic"):
        if cand in names:
            return cand
    return None


def render_png(totals: list[tuple[str, float]], stamp: str) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    font = _korean_font()
    if font:
        plt.rcParams["font.family"] = font
    plt.rcParams["axes.unicode_minus"] = False

    labels = [c for c, _ in totals]
    values = [v for _, v in totals]
    total = sum(values)
    colors = plt.cm.Set3(range(len(values)))

    fig, (ax_pie, ax_tbl) = plt.subplots(1, 2, figsize=(11, 4.6), gridspec_kw={"width_ratios": [1, 1.25]})
    ax_pie.pie(values, labels=labels, colors=colors, startangle=90, counterclock=False,
               autopct=lambda p: f"{p:.1f}%", pctdistance=0.72,
               wedgeprops={"edgecolor": "white", "linewidth": 1.5})
    ax_pie.set_title("분류별 비율", fontsize=15, fontweight="bold")

    ax_tbl.axis("off")
    rows = [[c, f"{v:,.0f}원", f"{v / total * 100:.2f}%"] for c, v in totals]
    rows.append(["합계", f"{total:,.0f}원", "100.00%"])
    tbl = ax_tbl.table(cellText=rows, colLabels=["분류", "평가금액", "비율"], loc="center",
                       cellLoc="center", colWidths=[0.38, 0.38, 0.24])
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(12)
    tbl.scale(1, 1.8)
    for (r, c), cell in tbl.get_celld().items():
        cell.set_edgecolor("#cccccc")
        if r == 0:
            cell.set_facecolor("#e8e8e8")
            cell.set_text_props(fontweight="bold")
        elif r == len(rows):
            cell.set_text_props(fontweight="bold")
        elif c == 0:
            cell.set_facecolor(colors[r - 1])

    fig.text(0.99, 0.01, f"갱신 {stamp}", ha="right", va="bottom", fontsize=9, color="#888888")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, facecolor="white")
    plt.close(fig)
    return buf.getvalue()


# ------------------------- mychart 업로드 ----------------------------------
def _gh(method: str, token: str, body: dict | None = None, query: str = "") -> dict | None:
    url = f"https://api.github.com/repos/{CHART_OWNER}/{CHART_REPO}/contents/{CHART_PATH}{query}"
    req = urllib.request.Request(
        url, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        raise RuntimeError(f"GitHub API {e.code} {method} {url}: {e.read().decode('utf-8', 'replace')}") from None


def upload_png(token: str, png: bytes, message: str) -> None:
    """같은 경로의 기존 파일 SHA를 읽어 덮어쓴다(없으면 새로 만든다)."""
    cur = _gh("GET", token, query=f"?ref={CHART_BRANCH}")
    body = {"message": message, "content": base64.b64encode(png).decode(), "branch": CHART_BRANCH}
    if cur and cur.get("sha"):
        body["sha"] = cur["sha"]
    _gh("PUT", token, body)


# ------------------------- Notion 이미지 블록 -------------------------------
def _image_body(url: str) -> dict:
    return {"image": {"external": {"url": url}}}


def _text(b: dict) -> str:
    t = b["type"]
    return "".join(x.get("plain_text", "") for x in b[t].get("rich_text", [])) if t.startswith("heading_") else ""


def ensure_image_block(nt: Notion, page_id: str, blocks: list[dict], url: str) -> str:
    """이미지 블록이 있으면 링크만 바꾸고, 없으면 보유주식 표 아래에 제목+이미지를 만든다."""
    for i, b in enumerate(blocks):
        if b["type"] == "heading_2" and SECTION_KEY in _text(b):
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            if nxt and nxt["type"] == "image":
                nt.update_block(nxt["id"], _image_body(url))
                return "updated"
            nt.append_blocks(page_id, [{"type": "image", **_image_body(url)}], after=b["id"])
            return "image-created"
    anchor = None
    for i, b in enumerate(blocks):
        if b["type"] == "heading_2" and HOLDINGS_TITLE in _text(b):
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            anchor = nxt["id"] if nxt and nxt["type"] == "table" else b["id"]
            break
    if anchor is None:
        raise RuntimeError("보유주식 표를 찾지 못해 분류별 비율 섹션을 만들 수 없습니다.")
    nt.append_blocks(page_id, [
        {"type": "heading_2", "heading_2": {"rich_text": [{"type": "text", "text": {"content": SECTION_HEADING}}]}},
        {"type": "image", **_image_body(url)},
    ], after=anchor)
    return "section-created"


# ------------------------- 진입점 -------------------------------------------
def update_category_chart(nt: Notion, page_id: str, token: str | None) -> dict:
    blocks, ctx = discover(nt, page_id)
    if not ctx.holdings_db:
        log.warning("보유주식 DB가 없어 분류별 비율을 건너뜁니다.")
        return {"chart": "skipped"}
    totals = category_totals(nt, ctx.holdings_db)
    if not totals:
        log.warning("평가금액이 0원을 넘는 분류가 없어 이미지를 만들지 않습니다.")
        return {"chart": "empty"}
    now = now_kst()
    png = render_png(totals, now.strftime("%Y-%m-%d %H:%M KST"))
    if nt.dry_run:
        log.info("[dry-run] 분류별 비율 이미지 %d bytes, 분류 %s", len(png), totals)
        return {"chart": "dry-run"}
    if not token:
        raise RuntimeError("환경변수 MYCHART_TOKEN 이 필요합니다(mychart 저장소 Contents 쓰기 권한).")
    upload_png(token, png, f"update category chart {now.strftime('%Y-%m-%d %H:%M KST')}")
    url = f"{public_url()}?t={now.strftime('%Y%m%d%H%M%S')}"  # 실행 시각을 붙여 매번 링크 변경
    return {"chart": ensure_image_block(nt, page_id, nt.children(page_id), url), "url": url}
