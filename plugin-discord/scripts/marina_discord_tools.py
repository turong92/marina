"""Discord 도구 묶음 — 엔진을 모르는 공통 모듈. 공식 Discord 채널 플러그인이 없는 방(코덱스·제미나이)의 mcp-chat 이 서빙하는
답·반응·고치기·이력·첨부 도구(공식 플러그인 server.ts 의 안전장치를 옮겼다)와, 제미나이 훅 입구의 MCP 서버 연결."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import marina_engine
import marina_journal as mj
import marina_local_model as mlm
import marina_session as ms
import marina_share
import marina_room_tools as mrt
import marina_room_mcp as mmc
import marina_forum as mfo
import marina_hooks_stop as mhs
import marina_room_store as mst
import marina_room_threads as mth



# ── 아웃바운드(Task 3) — marina MCP 에 더하는 Discord 도구 5개. 공식 플러그인(server.ts)의 안전장치를 옮겼다 ──

MAX_CHUNK = 2000
MAX_ATTACH = 25 * 1024 * 1024
MAX_FILES = 10

_CHAT = {"chat_id": {"type": "string"}}
DISCORD_TOOLS: "list[dict[str, Any]]" = [
    {"name": "reply",
     "description": "Discord 에 답한다. chat_id 는 받은 메시지 태그의 것. reply_to(message_id)로 지시에 답으로 달고, "
                    "files(절대 경로)로 이미지·파일을 첨부한다(10개·파일당 25MB). 2000자를 넘으면 나눠 보낸다.",
     "inputSchema": {"type": "object", "properties": {
         **_CHAT, "text": {"type": "string"},
         "reply_to": {"type": "string", "description": "답으로 달 메시지 ID — 받은 <channel> 태그의 message_id. 비우면 마지막 지시로 채운다."},
         "files": {"type": "array", "items": {"type": "string"}, "description": "첨부할 절대 경로(최대 10개, 25MB씩)."}},
         "required": ["chat_id", "text"]}},
    {"name": "react",
     "description": "Discord 메시지에 이모지 반응을 단다. 유니코드 이모지는 그대로, 커스텀 이모지는 <:name:id> 형태로.",
     "inputSchema": {"type": "object", "properties": {**_CHAT, "message_id": {"type": "string"}, "emoji": {"type": "string"}},
                     "required": ["chat_id", "message_id", "emoji"]}},
    {"name": "edit_message",
     "description": "봇이 보낸 메시지를 고친다. 중간 진행 갱신에 쓴다. 고침은 알림이 가지 않으니 긴 작업이 끝나면 새 reply 를 보낸다.",
     "inputSchema": {"type": "object", "properties": {**_CHAT, "message_id": {"type": "string"}, "text": {"type": "string"}},
                     "required": ["chat_id", "message_id", "text"]}},
    {"name": "fetch_messages",
     "description": "채널의 최근 메시지를 오래된 것부터 메시지 ID 와 함께 가져온다. 봇은 검색을 못 하니 거슬러 볼 때 쓴다.",
     "inputSchema": {"type": "object", "properties": {"channel": {"type": "string"},
                                                      "limit": {"type": "number", "description": "최대 개수(기본 20, 상한 100)."}},
                     "required": ["channel"]}},
    {"name": "download_attachment",
     "description": "메시지의 첨부를 방 상태 폴더 inbox 로 받는다(fetch_messages 에서 +Natt 로 보인 것). 읽을 수 있는 파일 경로를 돌려준다.",
     "inputSchema": {"type": "object", "properties": {**_CHAT, "message_id": {"type": "string"}},
                     "required": ["chat_id", "message_id"]}},
]
DISCORD_TOOL_NAMES = frozenset(t["name"] for t in DISCORD_TOOLS)


def _chunks(text: str, limit: int = MAX_CHUNK) -> list[str]:
    return [text[i:i + limit] for i in range(0, len(text), limit)] or [""]


def _gate(dc: "ms.Discord", sd: Path, chat_id: str) -> None:
    """채널 문지기 — 이 방(access.json.groups)이거나 그 스레드(부모가 groups)일 때만."""
    if not re.fullmatch(r"\d{1,25}", chat_id or ""):
        raise mst.SessionError(f"허용 목록에 없는 채널이야: {chat_id!r}")
    try:
        groups = json.loads((sd / "access.json").read_text(encoding="utf-8")).get("groups") or {}
    except (OSError, ValueError):
        groups = {}
    if chat_id in groups:
        return
    try:
        info = dc._req("GET", f"/channels/{chat_id}") or {}
    except mst.SessionError:
        info = {}
    if info.get("type") in (10, 11, 12) and str(info.get("parent_id") or "") in groups:
        return
    raise mst.SessionError(f"허용 목록에 없는 채널이야: {chat_id}")


def _assert_sendable(f: str, sd: Path) -> None:
    """방 상태 폴더 안 파일(토큰 링크 .env 포함)은 보내지 않는다 — inbox 만 예외. 글자 그대로의 경로와 realpath 둘 다 본다
    (.env 는 토큰 파일로의 심볼릭 링크라 realpath 만 보면 상태 폴더 밖으로 나가 통과한다)."""
    state = os.path.realpath(str(sd))
    inbox = state + os.sep + "inbox" + os.sep
    real = os.path.realpath(f)
    for cand in (real, os.path.abspath(f)):
        if (cand == state or cand.startswith(state + os.sep)) and not cand.startswith(inbox):
            raise mst.SessionError(f"채널 상태 폴더 안 파일은 못 보내: {f}")
    if real == os.path.realpath(str(sd / ".env")):
        raise mst.SessionError(f"채널 상태(토큰) 파일은 못 보내: {f}")


def _check_files(files: Any, sd: Path) -> list[Path]:
    if not isinstance(files, list):
        files = []
    if len(files) > MAX_FILES:
        raise mst.SessionError(f"첨부는 메시지당 최대 {MAX_FILES}개야")
    out = []
    for f in files:
        _assert_sendable(str(f), sd)
        p = Path(str(f))
        try:
            size = p.stat().st_size
        except OSError:
            raise mst.SessionError(f"첨부 파일이 없어: {f}")
        if not p.is_file():
            raise mst.SessionError(f"첨부는 파일만 돼: {f}")
        if size > MAX_ATTACH:
            raise mst.SessionError(f"파일이 너무 커: {f} ({size / 1024 / 1024:.1f}MB, 최대 25MB)")
        out.append(p)
    return out


def _default_reply_to(rec: dict[str, Any], chat_id: str) -> str:
    """reply_to 가 비면 이 방의 마지막 받은 지시로 — 답 = 끝 표시(클로드 방의 hook_reply_to 와 같은 효과)."""
    import marina_engine
    mod = marina_engine.engine_of(rec)        # 제미나이 방은 transcript_full.jsonl — 방 엔진 모듈로(리뷰 I1)
    ro = mod.rollout_of(rec)
    ids = mod.inbound_ids(ro, chat_id) if ro else []
    return ids[-1] if ids else ""


def _reply(rec: dict[str, Any], dc: "ms.Discord", token: str, args: dict[str, Any], close: bool = True) -> str:
    """close = 답한 지시를 여기서 닫는다(클로드는 PostToolUse 훅이 한다).
    켜진 방은 이 방 채널이면 기록 → 디코 통 — 디코가 불통이어도 성공이고 통이 나중에 올린다."""
    sd = Path(str(rec["stateDir"]))
    chat_id, text = str(args.get("chat_id") or ""), str(args.get("text") or "")
    room = str(rec.get("channelId") or "")
    on = mj.enabled(room)
    own = on and chat_id in mth.room_chans(rec)
    if not own:                       # 이 방 채널·스레드는 디코에 묻지 않아도 안다
        _gate(dc, sd, chat_id)
    wanted = args.get("files")
    import marina_local_model as mlm
    if mlm.active(rec) and isinstance(wanted, list):      # 로컬 모델이 준 상대 경로는 그 작업 폴더 기준
        base = mlm.files_dir(rec)
        wanted = [str(base / f) if isinstance(f, str) and f else f for f in wanted]
    files = _check_files(wanted, sd)
    reply_to = str(args.get("reply_to") or "") or (_default_reply_to(rec, chat_id) if close else "")   # 클로드는 훅이 채운다
    mid = mj.alias(reply_to) if on and reply_to else reply_to        # 방이 그 지시를 아는 id
    chunks = _chunks(text)
    ids: list[str] = []
    line = None
    if own:
        line = mj.record(room, "reply", key=f"r:{uuid.uuid4().hex}", text=text, files=[str(f) for f in files],
                         reply_to=mid, sid=str(mlm.view(rec).get("sessionId") or ""), data={"chat": chat_id, "done": mid})
        mj.quick(dc, room)
    dropped = ""                      # 디코가 영영 안 받는 이유(기록에는 남음)
    if mj.claim(line):
        nonce = mj.stamp(line)
        try:
            for i, part in enumerate(chunks):
                ref = ("" if i else reply_to if (real := mj.real_id(reply_to)) is None else real) if reply_to else ""
                if i == 0 and files:
                    sent = marina_share.upload_message(dc.base, token, chat_id, part, files, reply_to=ref, nonce=nonce)
                else:
                    body: dict[str, Any] = {"content": part, "allowed_mentions": {"parse": []}}
                    if nonce:
                        body.update(nonce, nonce=nonce["nonce"] if not i else f"{nonce['nonce'][:20]}.{i}")
                    if ref:
                        body["message_reference"] = {"message_id": ref, "fail_if_not_exists": False}
                    sent = dc._req("POST", f"/channels/{chat_id}/messages", body)
                ids.append(str((sent or {}).get("id") or ""))
                mj.save_part(line, ids[-1])
        except (mst.SessionError, urllib.error.URLError, OSError) as exc:
            code = getattr(exc, "code", 0)
            never = isinstance(code, int) and 400 <= code < 500 and code not in (401, 429)   # 다시 해도 안 된다
            why = f"reply 가 {len(chunks)}조각 중 {len(ids)}조각을 보낸 뒤 실패: {exc}"
            if line is None:
                raise mst.SessionError(why)
            if never:
                dropped = why
                mj.sent(line)                 # 다시 해도 안 된다 — 통에도 안 맡긴다
            else:
                mj.retry(line)
        else:
            mj.sent(line, ids[0])
    delivered = len(ids) == len(chunks)
    if mid:
        mst._write_json(sd / "replied.json", {"mid": mid, "at": time.time()})
        if close and delivered:                # 못 보냈으면 통이 올린 뒤 닫는다
            try:                               # 답한 지시는 그 자리에서 닫는다 — 코덱스 턴은 끝나지 않을 수 있다
                mfo.complete_post(dc, sd, mid, text)        # 포럼 글이면 답을 복사하고 완료·닫기(옛 스레드면 아무것도 안 함)
                mhs.close_instruction(rec, sd, dc, mid)
            except Exception:
                pass
    if dropped:
        return f"기록에는 남겼고 디코에는 못 올렸어: {dropped}. 다시 보내지 마"
    if not delivered:
        if mst.no_channel(chat_id):
            return "남겼어(디코 채널이 없는 방이라 모도리에만 올라가)"
        return "남겼어(디코에는 지금 못 보냈어 — 되는 대로 올라가). 다시 보내지 마"
    if line is None:
        mj.record_reply(rec, chat_id, ids[0] if ids else "", text, [str(f) for f in files], reply_to,
                        str(mlm.view(rec).get("sessionId") or ""))
    return f"sent (id: {ids[0]})" if len(ids) == 1 else f"sent {len(ids)} parts (ids: {', '.join(ids)})"


def _iso(stamp: Any) -> str:
    try:
        d = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return str(stamp)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _fetch(dc: "ms.Discord", sd: Path, args: dict[str, Any]) -> str:
    channel = str(args.get("channel") or "")
    _gate(dc, sd, channel)
    try:
        limit = max(1, min(int(args.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    rows = dc._req("GET", f"/channels/{channel}/messages?limit={limit}") or []
    if not rows:
        return "(no messages)"
    me = dc.me()
    out = []
    for m in reversed(rows):              # Discord 는 최신이 먼저 — 오래된 것부터
        who = "me" if (m.get("author") or {}).get("id") == me else (m.get("author") or {}).get("username", "?")
        atts = f" +{len(m['attachments'])}att" if m.get("attachments") else ""
        body = re.sub(r"[\r\n]+", " ⏎ ", str(m.get("content") or ""))      # 여러 줄이 이웃 줄을 위조하지 못하게
        out.append(f"[{_iso(m.get('timestamp'))}] {who}: {body}  (id: {m.get('id')}{atts})")
    return "\n".join(out)


def _safe_att_name(att: dict[str, Any]) -> str:
    return re.sub(r"[\[\]\r\n;]", "_", str(att.get("filename") or att.get("id") or ""))


def _download(dc: "ms.Discord", sd: Path, args: dict[str, Any]) -> str:
    chat_id, mid = str(args.get("chat_id") or ""), str(args.get("message_id") or "")
    _gate(dc, sd, chat_id)
    if not re.fullmatch(r"\d{1,25}", mid):
        raise mst.SessionError("message_id 는 숫자 ID 여야 해")
    atts = (dc._req("GET", f"/channels/{chat_id}/messages/{mid}") or {}).get("attachments") or []
    if not atts:
        return "message has no attachments"
    inbox = sd / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    lines = []
    for att in atts:
        size = int(att.get("size") or 0)
        if size > MAX_ATTACH:
            raise mst.SessionError(f"첨부가 너무 커: {size / 1024 / 1024:.1f}MB, 최대 25MB")
        ext = re.sub(r"[^a-zA-Z0-9]", "", str(att.get("filename") or "").rpartition(".")[2]) or "bin"
        path = inbox / f"{int(time.time() * 1000)}-{att.get('id')}.{ext}"
        with urllib.request.urlopen(urllib.request.Request(str(att.get("url")), headers={"User-Agent": "marina"}), timeout=60) as r:
            path.write_bytes(r.read(MAX_ATTACH + 1))          # 토큰은 CDN 에 보내지 않는다
        lines.append(f"  {path}  ({_safe_att_name(att)}, {att.get('content_type') or 'unknown'}, {size / 1024:.0f}KB)")
    return f"downloaded {len(lines)} attachment(s):\n" + "\n".join(lines)


def discord_tool(rec: dict[str, Any], name: str, args: dict[str, Any]) -> str:
    """반환 문구는 server.ts 와 같은 모양. 거절·실패는 SessionError. 봇 토큰은 방 .env 링크의 것(방마다 다른 봇 규칙)."""
    sd = Path(str(rec["stateDir"]))
    token = ms.read_token_file(sd / ".env")
    dc = ms.Discord(token)
    if name == "reply":
        return _reply(rec, dc, token, args)
    if name == "fetch_messages":
        return _fetch(dc, sd, args)
    if name == "download_attachment":
        return _download(dc, sd, args)
    chat_id, mid = str(args.get("chat_id") or ""), str(args.get("message_id") or "")
    _gate(dc, sd, chat_id)
    if not re.fullmatch(r"\d{1,25}", mid):
        raise mst.SessionError("message_id 는 숫자 ID 여야 해")
    if name == "react":
        dc.add_reaction(chat_id, mid, str(args.get("emoji") or ""))
        return "reacted"
    if name == "edit_message":
        edited = dc._req("PATCH", f"/channels/{chat_id}/messages/{mid}", {"content": str(args.get("text") or "")})
        return f"edited (id: {(edited or {}).get('id') or mid})"
    raise mst.SessionError(f"없는 도구: {name}")


# ── MCP 서버 연결 — 제미나이 훅 입구(mcp-chat-gemini)가 쓴다. 방 기록 찾기는 엔진 쪽 입구(marina_gemini_hook._mcp_rec)가 한다 ──

def mcp_tool(find_rec: Any, name: str, args: dict[str, Any]) -> str:
    """도구 호출 — 부를 때마다 방 기록을 다시 찾는다(새 방은 서버가 뜰 땐 기록이 없다가 나중에 생긴다)."""
    rec = find_rec()
    if rec is None:
        raise mst.SessionError(f"없는 도구: {name}")
    eng = marina_engine.engine_of(rec)
    if name in {t["name"] for t in eng.DISCORD_TOOLS}:
        return eng.discord_tool(rec, name, args)
    return mrt.chat_tool(name, args)


def mcp_serve(find_rec: Any, stdin: Any = None, stdout: Any = None) -> None:
    rec = find_rec()
    tools = mmc.chat_tools_for(rec) if rec else []
    mmc.mcp_serve(tools, lambda name, args: mcp_tool(find_rec, name, args), stdin, stdout)
