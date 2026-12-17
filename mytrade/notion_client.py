"""의존성 없는 최소 Notion REST 클라이언트.

매매일기·매매일지 데이터베이스는 읽기 전용이다. 해당 DB의 행(page)을 대상으로 하는
쓰기 호출(PATCH/DELETE)은 `protect()`로 등록된 ID에 대해 코드 레벨에서 차단한다.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("mytrade.notion")

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"


class ReadOnlyViolation(RuntimeError):
    pass


def _norm(i: str) -> str:
    return i.replace("-", "").lower()


class Notion:
    def __init__(self, token: str, dry_run: bool = False):
        self.token = token
        self.dry_run = dry_run
        self._protected: set[str] = set()

    # ---- 읽기 전용 보호 -------------------------------------------------
    def protect(self, *ids: str) -> None:
        self._protected.update(_norm(i) for i in ids if i)

    def _guard(self, method: str, path: str) -> None:
        if method in ("GET",) or path.endswith("/query"):
            return
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and _norm(parts[1]) in self._protected:
            raise ReadOnlyViolation(f"읽기 전용 대상에 대한 쓰기 시도: {method} {path}")

    # ---- HTTP ----------------------------------------------------------
    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        self._guard(method, path)
        if self.dry_run and method != "GET" and not path.endswith("/query"):
            log.info("[dry-run] %s %s", method, path)
            return {"id": "dry-run", "results": [], "properties": {}}
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(4):
            req = urllib.request.Request(
                API + path,
                data=data,
                method=method,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Notion-Version": VERSION,
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                payload = e.read().decode("utf-8", "replace")
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    wait = float(e.headers.get("Retry-After", 2 ** attempt))
                    log.warning("Notion %s, %.0f초 후 재시도", e.code, wait)
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"Notion API {e.code} {method} {path}: {payload}") from None
        raise RuntimeError("unreachable")

    # ---- 편의 메서드 ---------------------------------------------------
    def children(self, block_id: str) -> list[dict]:
        out, cursor = [], None
        while True:
            q = f"?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            r = self.request("GET", f"/blocks/{block_id}/children{q}")
            out += r["results"]
            if not r.get("has_more"):
                return out
            cursor = r["next_cursor"]

    def query_all(self, database_id: str, filter_: dict | None = None) -> list[dict]:
        out, cursor = [], None
        while True:
            body: dict = {"page_size": 100}
            if filter_:
                body["filter"] = filter_
            if cursor:
                body["start_cursor"] = cursor
            r = self.request("POST", f"/databases/{database_id}/query", body)
            out += r["results"]
            if not r.get("has_more"):
                return out
            cursor = r["next_cursor"]

    def get_database(self, database_id: str) -> dict:
        return self.request("GET", f"/databases/{database_id}")

    def create_page(self, parent_db: str, properties: dict) -> dict:
        return self.request("POST", "/pages", {"parent": {"database_id": parent_db}, "properties": properties})

    def update_page(self, page_id: str, properties: dict) -> dict:
        return self.request("PATCH", f"/pages/{page_id}", {"properties": properties})

    def archive_page(self, page_id: str) -> dict:
        return self.request("PATCH", f"/pages/{page_id}", {"archived": True})

    def update_block(self, block_id: str, body: dict) -> dict:
        return self.request("PATCH", f"/blocks/{block_id}", body)

    def append_blocks(self, parent_id: str, children: list[dict], after: str | None = None) -> dict:
        body: dict = {"children": children}
        if after:
            body["after"] = after
        return self.request("PATCH", f"/blocks/{parent_id}/children", body)

    def delete_block(self, block_id: str) -> dict:
        return self.request("DELETE", f"/blocks/{block_id}")


# ---- 속성 값 읽기 헬퍼 -------------------------------------------------
def plain(rich: list[dict]) -> str:
    return "".join(t.get("plain_text", "") for t in rich or [])


def prop_text(page: dict, name: str) -> str:
    p = page["properties"].get(name) or {}
    t = p.get("type")
    if t in ("title", "rich_text"):
        return plain(p[t])
    if t == "select":
        return (p["select"] or {}).get("name", "")
    if t == "date":
        return (p["date"] or {}).get("start", "") or ""
    return ""


def prop_number(page: dict, name: str) -> float | None:
    return (page["properties"].get(name) or {}).get("number")


def prop_relation_ids(page: dict, name: str) -> list[str]:
    return [r["id"] for r in (page["properties"].get(name) or {}).get("relation", [])]
