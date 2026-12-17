"""marina_plane.py — Plane(셀프호스팅) REST 클라이언트·설정·키 보관. runtime 모듈(Discord 모듈 import 금지).

Plane 이 꺼져도 방은 돈다 — 이 모듈은 방 쪽 경로에서 부르지 않는다(동기화 틱만 쓴다).
실패 분류: 연결 실패·타임아웃·5xx·429 → PlaneDown(그 판을 멈춤) / 그 밖의 4xx → PlaneError(그 항목만 건너뜀).
키는 오류 메시지·로그에 남기지 않는다."""
from __future__ import annotations
import http.client
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

EXTERNAL_SOURCE = "marina"
_MAX_PAGES = 200  # 커서가 안 끝나는 서버에 매이지 않게


class PlaneError(Exception):
    """4xx(429 제외) — 이 항목만 실패."""
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class PlaneDown(Exception):
    """Plane 에 닿지 않음 또는 과부하(연결·타임아웃·5xx·429)."""


class PlaneConflict(PlaneError):
    """409 — create_issue 가 잡아 기존 일감으로 바꾼다. 다른 호출에서 나오면 PlaneError 로 보인다."""
    def __init__(self, body):
        super().__init__("HTTP 409", 409)
        self.existing_id = body.get("id") if isinstance(body, dict) else None


class BudgetExhausted(Exception):
    """한 판 호출 한도(Client.budget)를 다 썼다 — 남은 것은 다음 판."""


def plane_dir(home) -> Path:
    return Path(home) / "plane"


def load_config(home) -> Optional[dict]:
    """~/.marina/plane.json. 없거나 깨졌거나 enabled 가 거짓이면 None."""
    try:
        cfg = json.loads((Path(home) / "plane.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return None
    return cfg


def save_key(home, key: str) -> None:
    d = plane_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    dst = d / "api-key"
    tmp = d / ("api-key.%d.tmp" % os.getpid())
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.strip() + "\n")
    os.chmod(str(tmp), 0o600)
    os.replace(str(tmp), str(dst))


def read_key(home) -> str:
    try:
        return (plane_dir(home) / "api-key").read_text().strip()
    except OSError:
        return ""


class Client:
    def __init__(self, base: str, ws: str, key: str, timeout: float = 5.0):
        self.base = base.rstrip("/")
        self.ws = ws
        self._key = key
        self.timeout = timeout
        self.budget: Optional[int] = None   # None = 무제한. 숫자면 요청마다 1씩 줄고 0 이면 BudgetExhausted

    def _scrub(self, text) -> str:
        text = str(text)
        return text.replace(self._key, "***") if self._key else text

    def _request(self, method, path, body=None, query=None):
        if self.budget is not None:
            if self.budget <= 0:
                raise BudgetExhausted("호출 한도 소진")
            self.budget -= 1
        url = "%s/api/v1/workspaces/%s/%s" % (self.base, urllib.parse.quote(self.ws), path)
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None if body is None else json.dumps(body).encode()
        try:
            req = urllib.request.Request(url, data=data, method=method, headers={
                "X-API-Key": self._key, "Content-Type": "application/json", "Accept": "application/json"})
        except ValueError as e:                          # baseUrl 이 비었거나 스킴이 없다
            raise PlaneError(self._scrub("%s %s → 주소가 잘못됨: %s" % (method, path, e)))
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = self._scrub(e.read().decode("utf-8", "replace")[:300])
            if e.code >= 500 or e.code == 429:
                raise PlaneDown("%s %s → HTTP %d" % (method, path, e.code))
            if e.code == 409:
                try:
                    exc = PlaneConflict(json.loads(detail))
                except ValueError:
                    exc = PlaneConflict({})
                raise exc
            raise PlaneError("%s %s → HTTP %d %s" % (method, path, e.code, detail), e.code)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:   # 연결 거부·타임아웃·끊김
            raise PlaneDown(self._scrub("%s %s → %s" % (method, path, e)))
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            raise PlaneError("%s %s → 응답이 JSON 이 아님" % (method, path), 200)

    def _paged(self, path, query=None):
        out, cursor = [], None
        for _ in range(_MAX_PAGES):
            q = dict(query or {})
            q["per_page"] = 100
            if cursor:
                q["cursor"] = cursor
            page = self._request("GET", path, query=q)
            if isinstance(page, list):
                return out + page
            out += (page or {}).get("results", [])
            if not (page or {}).get("next_page_results") or not page.get("next_cursor"):
                break
            cursor = page["next_cursor"]
        return out

    def projects(self) -> list:
        return self._paged("projects/")

    def states(self, pid) -> list:
        return self._paged("projects/%s/states/" % pid)

    def create_state(self, pid, name, group, color="#6B7280") -> dict:
        return self._request("POST", "projects/%s/states/" % pid, {"name": name, "group": group, "color": color})

    def update_state(self, pid, sid, name) -> dict:
        return self._request("PATCH", "projects/%s/states/%s/" % (pid, sid), {"name": name})

    def create_issue(self, pid, name, html, state_id, ext_id) -> dict:
        """만든 일감 dict. 같은 ext_id 로 이미 있으면(409) 기존 일감에 duplicate=True 를 달아 돌려준다."""
        body = {"name": name, "description_html": html, "state": state_id,
                "external_source": EXTERNAL_SOURCE, "external_id": ext_id}
        try:
            return self._request("POST", "projects/%s/work-items/" % pid, body)
        except PlaneConflict as c:
            found = self._request("GET", "projects/%s/work-items/" % pid,
                                  query={"external_id": ext_id, "external_source": EXTERNAL_SOURCE})
            if not isinstance(found, dict) or not found.get("id"):
                if not c.existing_id:
                    raise PlaneError("409 인데 기존 일감을 못 찾음", 409)
                found = {"id": c.existing_id}
            found["duplicate"] = True
            return found

    def update_issue(self, pid, iid, **fields) -> dict:
        return self._request("PATCH", "projects/%s/work-items/%s/" % (pid, iid), fields)

    def list_issues(self, pid) -> list:
        return self._paged("projects/%s/work-items/" % pid)

    def add_comment(self, pid, iid, html) -> dict:
        return self._request("POST", "projects/%s/work-items/%s/comments/" % (pid, iid), {"comment_html": html})

    def add_relation(self, pid, iid, others, kind="relates_to"):
        return self._request("POST", "projects/%s/work-items/%s/relations/" % (pid, iid),
                             {"relation_type": kind, "issues": list(others)})

