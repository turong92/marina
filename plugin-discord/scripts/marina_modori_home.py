"""모도리 홈 — code.sock 의 `GET /code/home`(답할 것·끝난 것·방금 시킨 것). 약속: 2026-12-23-modori-home-contract.md.

켜진 개발 방만(채팅방·비서·로비·보관된 방은 안 나간다). 모델·네트워크·디코를 안 부르고 1초 안에 답한다 —
DB 는 한 번에 읽고(mj.home_rows), 화면(tmux)은 끝난 것 후보만 묶어서 본다."""
from __future__ import annotations

import datetime
import json
import re
import time
from pathlib import Path
from typing import Any

import marina_session as ms
import marina_room_store as mst
import marina_journal as mj
import marina_discord_bot as mb
import marina_modori_bridge as br
import marina_modori_control as mc
import marina_modori_reply as mr

DAY_S = 86400.0
ROUTES = "modori:routes"
TEXT_MAX = 160
RECENT, ASKS_MAX, RECENT_CHARS = 5, 20, 4000


def _iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _first_line(text: str) -> str:
    """답의 첫 글 줄 — 마크다운 기호를 빼고 160자."""
    for raw in str(text).splitlines():
        if re.fullmatch(r"[\s|:*_=-]*|\s*```.*", raw):       # 빈 줄·구분선·코드 울타리
            continue
        s = re.sub(r"^\s*(?:(?:#{1,6}|-#|>|[-*+•])\s+)+", "", raw)
        s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
        s = re.sub(r"\*\*|~~|`|(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)", "", s).strip()
        if s:
            return s[:TEXT_MAX]
    return ""


def _perms(sd: Path) -> list[Path]:
    """아직 결정 안 한 권한 요청 파일, 먼저 온 것부터."""
    return sorted((f for f in sd.glob("perm-*.json") if not f.with_suffix(".answer").exists()), key=_mtime)


def _mtime(f: Path) -> float:
    try:
        return f.stat().st_mtime
    except OSError:
        return 0.0


def _pending(rec: dict[str, Any]) -> "dict[str, Any] | None":
    """이 방의 답할 것 하나 — 질문 카드의 첫 미답 질문, 없으면 권한 요청. key = 기록 줄(허브 글 id·시각이 거기 있다)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    for card in mr.pending_asks([rec]):
        left = [q for q in card["questions"] if not q["answered"]]
        if left:
            q = left[0]
            return {"kind": "question", "key": f"q:{card['msg']}:{q['n']}", "file": sd / "question.json", "question": q["question"],
                    "options": [{"label": l, "description": d} for l, d in zip(q["options"], q["details"])],
                    "multi": q["multi"], "other": True, "more": len(left) - 1}
    perms = _perms(sd)
    if not perms:
        return None
    return {"kind": "perm", "key": f"perm:{perms[0].stem[5:]}", "file": perms[0], "question": "", "options": [],
            "multi": False, "other": False, "more": len(perms) - 1}


def _asks(rooms: dict[str, dict[str, Any]], pending: dict[str, dict[str, Any]], cards: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for ch, p in pending.items():
        line = cards.get(p["key"]) or {}
        if p["kind"] == "perm":                      # 권한의 글·선택지는 기록 줄에만 있다
            p["question"] = str(line.get("text") or "권한 요청")
            p["options"] = [{"label": str(o), "description": ""} for o in (line.get("data") or {}).get("options") or []]
        out.append((float(line.get("at") or _mtime(p["file"])), dict(
            _who(ch, rooms[ch]), kind=p["kind"], messageId=line.get("remote_id") or None, question=p["question"],
            options=p["options"], multi=p["multi"], other=p["other"], more=p["more"])))
    return [dict(row, at=_iso(at)) for at, row in sorted(out, key=lambda x: x[0], reverse=True)]


def _who(ch: str, rec: dict[str, Any]) -> dict[str, str]:
    return {"room": f"room-{ch}", "title": str(rec.get("title") or f"{rec.get('project')}/{rec.get('task')}"),
            "project": str(rec.get("project") or "")}


def _done(rooms: dict[str, dict[str, Any]], data: dict[str, Any]) -> list[dict[str, Any]]:
    since = time.time() - DAY_S
    found = []
    for ch, reply in data.get("replies", {}).items():
        if (reply["id"] > data["owners"].get(ch, 0) and reply["id"] > data["seen"].get(ch, 0)
                and reply["at"] > since and not mr._waiting_on_owner(rooms[ch])):
            found.append((ch, reply))
    if not found:
        return []
    busy = busy_rooms({ch: rooms[ch] for ch, _ in found})
    return [dict(_who(ch, rooms[ch]), at=_iso(reply["at"]), line=str(reply["id"]), text=_first_line(reply["text"]))
            for ch, reply in sorted(found, key=lambda x: x[1]["at"], reverse=True) if ch not in busy]


def busy_rooms(rooms: dict[str, dict[str, Any]]) -> "set[str]":
    """일하는 중인 방 — 앱의 '일하는 중' 과 같은 판정, 화면은 묶어 한 번."""
    with ms.tmux_tick_cache():
        names = [str(rec.get("tmux") or "") for rec in rooms.values()]
        br._prime_screens([n for n in names if ms.tmux_alive(n)])
        return {ch for ch, rec in rooms.items() if mb._room_busy(rec)[1]}


def recent() -> list[dict[str, Any]]:
    """24시간 안의 task.route — 최신 5개 + 아직 안 고른 ask·확인 못 한(unknown) 것 전부(합쳐 최대 20), 최신이 위. 쓰는 쪽(marina_modori_route)은
    meta `modori:routes` 에 [{"id": clientId, "text", "at": epoch, "route"}] 를 두고 쓸 때 24시간 지난 것을 뺀다.
    상태·말·route 는 조작 결과가 먼저(그쪽은 못 적어도 들고 있다)."""
    try:
        rows = json.loads(mj.meta_get(ROUTES, "") or "[]")
    except ValueError:
        return []
    rows = sorted((r for r in rows if r["at"] > time.time() - DAY_S), key=lambda r: r["at"], reverse=True)
    out, asks = [], 0
    for i, r in enumerate(rows):
        done = mc.stored(r["id"]) or {}
        to = done.get("route") or r.get("route")
        ask = bool(to) and to.get("how") == "ask" and not to.get("moved")
        unchosen = (ask or done.get("state") == "unknown") and asks < ASKS_MAX     # 앱이 그 카드에서만 다시 옮긴다
        asks += unchosen
        if i >= RECENT and not unchosen:
            continue
        item = {"id": r["id"], "text": (r.get("text") or "")[:RECENT_CHARS], "at": _iso(r["at"]), "state": done.get("state"),
                "message": done.get("message"), "route": to}
        if len(r.get("text") or "") > RECENT_CHARS:
            item["cut"] = True                  # 옮길 때는 저장한 원문을 쓴다
        out.append(item)
    return out


def dev_rooms() -> dict[str, dict[str, Any]]:
    """홈과 task.route 가 보는 방 — 켜진 개발 방 중 보관 안 된 것."""
    return {ch: rec for ch, rec in br._rooms().items() if not rec.get("archived") and mst._is_dev_room(rec)}


def home() -> dict[str, Any]:
    rooms = dev_rooms()
    pending = {ch: p for ch, rec in rooms.items() for p in [_pending(rec)] if p}
    data = mj.home_rows(list(rooms), [p["key"] for p in pending.values()])
    return {"asks": _asks(rooms, pending, data.get("cards", {})), "done": _done(rooms, data), "recent": recent()}
