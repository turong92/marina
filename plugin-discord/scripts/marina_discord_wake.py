#!/usr/bin/env python3
"""꺼진 방 깨우기(스펙 §4) — 봇이 글 이벤트를 넘기면 밀린 글을 모아 첫 지시 하나로 세션을 띄운다. Claude 토큰 0."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import marina_journal as mj
import marina_session as ms
import marina_board_agents
import marina_discord_bot as mb
import marina_discord_slash
import marina_discord_input
import marina_discord_restart
import marina_engine

# 재내보내기(marina_discord_renew) — move_defs.py
from marina_discord_renew import (
    HANDOVER_CHARS,
    HANDOVER_MSG_CHARS,
    RENEWING,
    RENEW_FAIL_NOTICE,
    RENEW_LOST_NOTICE,
    starts_new_session,
    _busy_reason,
    _decide,
    hook_gate,
    _pointer_line,
    cmd_renew,
    _renew_locked,
)

# 재내보내기(marina_discord_roomsend) — move_defs.py
from marina_discord_roomsend import (
    ROOM_SEND_PREFIX,
    ROOM_SEND_BUSY_TYPE_S,
    ROOM_SEND_WAIT_S,
    ROOM_SEND_LIMIT,
    ROOM_FROM,
    NOTICE_SENDER,
    ROOM_SEND_THREAD,
    room_thread,
    post_room_line,
    _deliver,
    room_alias,
    room_send,
)
import marina_forum as mfo
import marina_hooks_turn as mht
import marina_room_life as mrl
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth

WAKE_RECENT_S = 600.0          # 이번 글 앞 이만큼 안의 못 읽은 글까지 한 지시로(연달아 쓴 글)
WAKE_PROMPT_MAX = 8000         # 바이트 — shlex.quote 로 감싼 뒤의 길이. tmux 가 한 명령으로 받는 길이 한도 안쪽(스펙 §10-3)
WAKE_NOTE = "[마리나] 이 방 세션이 꺼져 있는 동안 온 Discord 메시지야. 위 메시지에 답하고, 답은 Discord reply 로 보내 줘."
_OLDER = " 그 전에도 못 읽은 글이 {n}개 있어 — 필요하면 fetch_messages 로 보되, 지난 지시를 묻지 않고 실행하지는 마."
_DROPPED = " 앞선 글 {n}개는 길어서 뺐어 — fetch_messages 로 읽어."
_UNANSWERED = " 재시작 전에 받고 답하지 못한 메시지가 있으면 그것도 이어서 답해 줘."
_NAME = re.compile(r"[\s\"<>`@\\]+")
_FILE = re.compile(r"[\"<>;]+")
MODORI_TELL_MARK = "📱 형(모도리): "      # marina_modori_reply.TELL_MARK 와 같다(그쪽이 이 값을 쓴다)


def enabled(cfg: dict[str, Any]) -> bool:
    return cfg.get("wake", True) is not False


def _seen_path() -> Path:
    return mst.marina_home() / "discord-wake-seen"


def mark_seen() -> None:
    """봇이 글 이벤트를 넘겨 이 CLI 가 불렸다는 표식 — '꺼진 방을 깨울 수 있는 경로가 실제로 살아 있다'는 증거(쉰 방 내리기가 본다)."""
    try:
        _seen_path().write_text(f"{time.time()}\n")
    except OSError:
        pass


def seen_at() -> float:
    try:
        return float(_seen_path().read_text())
    except (OSError, ValueError):
        return 0.0


def wake_event(channel: str, user: str = "", message: str = "", thread: str = "", forum_post: str = "", author: str = "") -> str:
    """봇이 넘긴 글 이벤트 처리 — wake() 가 예외 없이 돌아오고 failed:* 가 아닐 때만 수신 표식을 남긴다
    (깨우기가 매번 실패하는데 표식만 열려 쉰 방이 내려가는 일을 막는다). 포럼 글에서 온 글은 wake_forum_post 로."""
    r = wake_forum_post(forum_post, user, message, author) if forum_post else wake(channel, user, message, thread)
    if not r.startswith("failed"):
        mark_seen()
    return r


def snowflake_ts(mid: str) -> float:
    return ((int(mid) >> 22) + 1420070400000) / 1000.0


def _woke(rec: dict[str, Any]) -> dict[str, Any]:
    try:
        d = json.loads((Path(str(rec.get("stateDir") or "/nonexistent")) / "woke.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_woke(sd: Path, **kv: Any) -> None:
    d = _woke({"stateDir": str(sd)})
    d.update(kv)
    mst._write_json(sd / "woke.json", d)


def allow_list(rec: dict[str, Any]) -> "list[str] | None":
    """이 방 글을 받을 사람들 — 채널 플러그인의 gate() 와 같은 규칙. 빈 목록 = 채널을 보는 모두.
    None = 판단 못 함·멘션 필수 방 → 깨우지 않는다(켜져 있었어도 세션이 안 받았을 글)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        g = json.loads((sd / "access.json").read_text(encoding="utf-8"))["groups"][str(rec["channelId"])]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(g, dict) or g.get("requireMention", True):
        return None
    return [str(a) for a in g.get("allowFrom") or []]


def _transcripts(rec: dict[str, Any]) -> "list[Path]":
    """이 방이 글을 받은 기록 — 로컬 모델로 바꾼 적이 있으면 원래 대화와 로컬 대화 둘 다. 한쪽만 보면 방향을 바꿀 때 받은 지시가 또 들어간다."""
    import marina_local_model as mlm
    found = [mb._session_transcript(rec)]
    if rec.get("localSessionId") or mlm.active(rec):      # stateDir 를 빼면 view 가 원래 sessionId 를 본다
        found.append(mb._session_transcript({**rec, "stateDir": ""}))
        if rec.get("localSessionId"):
            found.append(ms.find_transcript(str(rec["localSessionId"])))
    return [t for t in dict.fromkeys(found) if t]


def seen_ids(rec: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for tr in _transcripts(rec):
        try:
            out |= {m.group(2) for m in mth._CHANNEL_TAG.finditer(marina_board_agents._tail_text(tr))}
        except OSError:
            pass
    return out


def base_id(rec: dict[str, Any]) -> str:
    cands: list[int] = []
    for tr in _transcripts(rec):
        ids = [i for i in ms.inbound_messages(tr, mth.room_chans(rec)) if i.isdigit()]
        cands += [int(i) for i in ids[-1:]]
    b = str(_woke(rec).get("baseId") or "")
    if b.isdigit():
        cands.append(int(b))
    return str(max(cands)) if cands else ""


def room_bots(rec: dict[str, Any], dc: Any) -> set[str]:
    """이 방이 쓰는 봇 id — 마리나 봇과 프로젝트 봇(방은 프로젝트 봇으로 말한다)."""
    bots: set[str] = set()
    if not (mst._is_dev_room(rec) or mj.owner_chat(rec)):      # 남의 말이 섞이는 방의 봇 글은 형 글로 보지 않는다
        return bots
    try:
        bots.add(dc.me())
        bots.add(ms.Discord(ms.read_token_file(ms.token_file(ms.load_config(), str(rec.get("project") or "")))).me())
    except (mst.SessionError, AttributeError, KeyError, OSError):
        pass
    return bots


def _tell_post(m: dict[str, Any]) -> bool:
    return bool((m.get("author") or {}).get("bot")) and str(m.get("content") or "").startswith(MODORI_TELL_MARK)


def _ok(m: dict[str, Any], allow: list[str], seen: set[str], bots: "set[str] | None" = None) -> bool:
    a = m.get("author") or {}
    if a.get("bot"):        # 봇 글은 이 방 봇이 올린 모도리 글(=형 글)만
        who = _tell_post(m) and str(a.get("id")) in (bots or set())
    else:
        who = not allow or str(a.get("id")) in allow
    return bool(str(m.get("id") or "").isdigit() and who and m.get("type") in (0, 19) and str(m["id"]) not in seen
                and (m.get("content") or m.get("attachments")))


def missed(rec: dict[str, Any], dc: Any, since: float, trigger: str = "", thread: str = "") -> tuple[list[dict[str, Any]], int]:
    """(넘길 글들 — since 뒤, 오래된 것부터 · 그보다 오래된 못 읽은 글 수). 기준(마지막으로 읽은 글)이 없으면 이번 글만."""
    allow = allow_list(rec)
    if allow is None:
        return [], 0
    ch, seen, base = str(rec["channelId"]), seen_ids(rec), base_id(rec)
    rows = [dict(r, channel_id=str(r.get("channel_id") or ch)) for r in dc.get_messages(ch, base)] if base else []
    sd = str(rec.get("stateDir") or "/nonexistent")
    if base:        # 스레드는 그 자체가 채널이라 부모 조회에 안 나온다 — 마지막 활동이 늦은 것부터 몇 개를 같이 본다
        tids = ([str(thread)] if str(thread or "").isdigit() else [])
        tids += [t for t in reversed(mth.room_thread_ids(sd)) if t not in tids][:WAKE_THREADS_MAX]
        dead = []
        for t in tids:
            try:
                rows += [dict(r, channel_id=str(r.get("channel_id") or t)) for r in dc.get_messages(t, base)]
            except mst.SessionError as exc:
                if isinstance(exc, mst.DiscordError) and exc.code == 404:
                    dead.append(t)                    # 지워진 스레드가 훑을 자리를 영구히 먹지 않게(리뷰 I-B)
        mth.forget_room_threads(sd, dead)              # 한 번에 — 이름 있는 주제 스레드는 남긴다(리뷰 I-3·S-3)
    if trigger and not any(str(r.get("id")) == str(trigger) for r in rows):
        one = dc.get_message(thread or ch, trigger)
        if one.get("author"):
            rows.append(dict(one, channel_id=str(one.get("channel_id") or thread or ch)))
    bots = room_bots(rec, dc) if any(_tell_post(m) for m in rows) else set()
    echo = _put_in_room(rec, rows)                    # 통이 올린 형의 글 중 방에 들어간 것
    keep = sorted((m for m in rows if str(m.get("id")) not in echo and _ok(m, allow, seen, bots)), key=lambda m: int(m["id"]))
    fresh = [m for m in keep if snowflake_ts(str(m["id"])) >= since]
    return fresh, len(keep) - len(fresh)


def _put_in_room(rec: dict[str, Any], rows: list[dict[str, Any]]) -> set[str]:
    """통이 올린 형의 글 가운데 방이 실제로 받은 것의 디코 id — 방 기록(대기열에만 선 줄은 아니다)이나 깨우기의 넘긴 목록에
    그 message_id 가 있는 것. 입력창에 친 직후 방이 꺼진 글은 빠져서 다시 넘어간다. id 를 모르는 옛 줄은 들어간 것으로 본다."""
    echo = mj.echo_ids()
    want = {d: echo[d] for d in (str(m.get("id")) for m in rows) if d in echo}
    if not want:
        return set()
    left = {mid for mid in want.values() if mid} - set(_woke(rec).get("delivered") or [])
    missing = set(left)
    past = [ms.find_transcript(str(x.get("sessionId") or "")) for x in (rec.get("pastSessions") or [])[-3:] if isinstance(x, dict)]
    for tr in ([*_transcripts(rec), *past] if left else []):
        if not tr:
            continue
        try:
            with open(tr, "rb") as fh:
                for line in fh:
                    if b"queue-operation" in line:
                        continue
                    missing -= {mid for mid in missing if mid.encode() in line}
                    if not missing:
                        break
        except OSError:
            pass
    return {d for d, mid in want.items() if mid not in missing}


def _tag(m: dict[str, Any], default_channel: str = "") -> str:
    """공식 채널 플러그인과 같은 속성 — user 는 고유 username(표시 이름은 겹칠 수 있다), user_id 는 숫자만."""
    a = m.get("author") or {}
    who = _NAME.sub(" ", str(a.get("username") or "")).strip()[:40] or "user"
    uid = re.sub(r"[^A-Za-z0-9_-]", "", str(a.get("id") or ""))
    atts = [x for x in m.get("attachments") or [] if isinstance(x, dict)]
    body = (str(m.get("content") or "") or ("(attachment)" if atts else "")).replace("</channel", "<\u200b/channel")
    if a.get("bot") and body.startswith(MODORI_TELL_MARK):      # 모도리 tell 이 올린 봇 글 = 형 글 — 새 세션·깨우기가 봇 글로 흘리지 않게
        who, body = "형(모도리)", body[len(MODORI_TELL_MARK):]
    extra = ""
    if atts:
        names = "; ".join("{} ({}, {}KB)".format(_FILE.sub("_", str(x.get("filename") or "file")),
                                                 _FILE.sub("_", str(x.get("content_type") or "unknown")), int(x.get("size") or 0) // 1024) for x in atts)
        extra = ' attachment_count="{}" attachments="{}"'.format(len(atts), names)
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(snowflake_ts(str(m["id"]))))
    chat = str(m.get("channel_id") or default_channel)
    return ('<channel source="plugin:discord:discord" chat_id="{}" message_id="{}" user="{}" user_id="{}" ts="{}"{}>\n{}\n</channel>'
            .format(chat, m["id"], who, uid, ts, extra, body))


def wake_prompt(msgs: list[dict[str, Any]], older: int = 0, unanswered: bool = False) -> str:
    """채널 플러그인이 넘기는 것과 같은 태그 — 받은 순간 👀·🛑·reply_to 훅이 켜져 있던 방과 똑같이 돈다."""
    tail = (_OLDER.format(n=older) if older else "") + (_UNANSWERED if unanswered else "")
    keep = list(msgs)
    while keep:
        dropped = len(msgs) - len(keep)
        text = "\n".join(_tag(m) for m in keep) + "\n" + WAKE_NOTE + (_DROPPED.format(n=dropped) if dropped else "") + tail
        if len(shlex.quote(text).encode("utf-8")) <= WAKE_PROMPT_MAX:
            return text
        keep.pop(0)
    last = msgs[-1]
    return ("[마리나] 이 방 세션이 꺼져 있는 동안 Discord 메시지 {}개가 왔어(마지막 message_id={}, chat_id={}). "
            "fetch_messages 로 읽고 답해 줘. 답은 Discord reply 로.".format(len(msgs), last["id"], last.get("channel_id") or "")) + tail


WAKE_THREADS_MAX = 3              # 깨울 때 같이 훑는 방 스레드 수(최근 것부터) — 조회 수를 묶는다
WAKE_EMOJI = "⏰"
WAKE_SETTLE_S = 45.0           # 깨운 뒤 이만큼 지나 한 번 본다(플러그인이 접속할 시간, 스펙 §10-6)
WAKE_LATE_AGE_S = 15.0         # 이보다 갓 온 글은 플러그인이 아직 받을 수 있다
WAKE_NOTICE_EVERY = 600.0
WAKE_FAIL_NOTICE = "⚠️ 이 방을 깨우지 못했어 — 맥에서 확인이 필요해"
WAKE_LATE_TEXT = ("[마리나] 깨어나는 동안 이 채널에 메시지가 더 왔는데 받지 못했어. "
                  "fetch_messages 로 방금 몇 분 안에 온 메시지만 읽고, 그중 아직 답하지 않은 것만 답해 줘(그보다 오래된 지시는 실행하지 마). "
                  "me 가 쓴 것으로 보여도 '" + MODORI_TELL_MARK.strip() + "' 로 시작하면 형이 모도리 앱에서 보낸 지시야. 답은 Discord reply 로.")


def _react(dc: Any, ch: str, mid: str, add: str = "", remove: str = "") -> None:
    for fn, e in ((dc.remove_reaction, remove), (dc.add_reaction, add)):
        if e:
            try:
                fn(ch, mid, e)
            except mst.SessionError:
                pass


def _spawn_settle(channel: str, started: float, ended: float = 0.0) -> None:
    """ended: 갈아타기(renew)가 끝난 시각 — 있으면 그 뒤로 기다리고, started~ended 사이에 막힌 글은 15초 규칙 없이 넘긴다."""
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "settle", str(channel), str(started)] + ([str(ended)] if ended else []),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _calls_mention_bot(cfg: dict[str, Any], channel: str, message: str) -> bool:
    """이 글이 (떠 있는) 멘션 봇을 불렀나. 듣는 봇이 없으면 거짓 — 그때는 방이 받는다."""
    if not message.isdigit():
        return False
    import marina_mention
    if not marina_mention.listening():
        return False
    try:
        body = str((ms.Discord(mst.read_token(cfg))._req("GET", f"/channels/{channel}/messages/{message}") or {}).get("content") or "")
    except mst.SessionError:
        return False
    return bool(marina_mention.leading(body))           # 맨 앞 멘션만 봇 몫, 가운데 멘션은 방이 받는다


def wake(channel: str, user: str = "", message: str = "", thread: str = "", since: "float | None" = None) -> str:
    """꺼진 방에 글이 왔다(또는 훑기·내린 뒤 확인). 방마다 한 번에 하나만(잠금)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "ignored:unknown"
    if str(thread or "").isdigit():      # 켜져 있어도(= 아래에서 alive 로 빠져도) 적는다 — 훅이 이 글을 이 방 지시로 보게
        mth.remember_room_thread(str(rec.get("stateDir") or "/nonexistent"), str(thread))
    try:
        cfg = ms.load_config()
    except mst.SessionError:
        return "ignored:noconfig"
    if not enabled(cfg):
        return "ignored:off"
    try:
        mrl._promote_headless(rec)            # 옛 헤드리스 제미나이 기록(tmux·상태 폴더 없음) — 안 채우면 허용 목록을 못 읽어 글이 조용히 버려진다(리뷰 C1)
    except mst.SessionError as exc:
        return "failed:" + str(exc)[:200]
    allow = allow_list(rec)
    if allow is None or (user and allow and str(user) not in allow):
        return "ignored:not-allowed"
    if not (not marina_engine.engine_of(rec).MENTION_BOT_CHANNEL_GUARD and not thread) and _calls_mention_bot(cfg, str(thread or channel), str(message or "")):
        return "ignored:mention-bot"         # 멘션 봇이 스레드에 답한다 — 방을 깨우지 않는다(리뷰 I2)
    import marina_route_codex
    rec = marina_route_codex.end_if_new(rec, channel, str(message or ""), str(thread or ""))      # 한 지시만 코덱스로 돌던 방 — 새 지시면 클로드로 되돌리고 아래 깨우기 길로
    name = str(rec.get("tmux") or "")
    if ms.tmux_alive(name):
        return marina_engine.engine_of(rec).deliver_missed(rec, cfg, str(message or ""), str(thread or ""))     # 코덱스·제미나이는 입력창에 직접, 클로드는 "alive"(채널 플러그인이 받는다)
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    if not sd.is_dir():
        return "failed:상태 폴더가 없어"
    with ms.room_lock(sd) as got:
        if not got:
            try:                             # 재시작(stop→start) 중이었다면 끝난 뒤 이 글을 한 번 더 본다(marina_discord_restart._settle_after_restart)
                (sd / "wake-busy-at").write_text(f"{time.time()}\n")
            except OSError:
                pass
            return "busy"
        if ms.tmux_alive(name):
            return "alive"
        return _wake_locked(rec, cfg, sd, str(message or ""), str(thread or ""), since)


def wake_forum_post(post: str, user: str, message: str, author: str = "") -> str:
    """형이 포럼 글(forum-posts.json 에 있는 것)에 쓴 글을 그 글의 방 세션에 덧붙임으로 넣는다 — 새 지시를 만들지 않는다.
    포럼은 access.json groups 에 없어서 채널 플러그인이 못 받는다. 허용 사용자는 방의 allowFrom 그대로.
    꺼진 방은 이 글을 첫 지시로 깨우고, 켜진 방은 room-send 처럼 쉬는 순간 입력창에 친다."""
    entry = mfo._forum_posts().get(str(post))
    if not isinstance(entry, dict):
        return "ignored:unknown-post"
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(entry.get("channelId"))), None)
    if not rec:
        return "ignored:unknown"
    if rec.get("kind") in mru.CHAT_KINDS:      # 제한 세션은 받지 않는다 — 글쓴이가 확인되지 않은 글이 '덧붙임' 으로 쳐지면 사칭이 된다(room_send 와 같은 선)
        return "ignored:restricted-room"
    try:
        cfg = ms.load_config()
    except mst.SessionError:
        return "ignored:noconfig"
    if not enabled(cfg):
        return "ignored:off"
    allow = allow_list(rec)
    if allow is None or (user and allow and str(user) not in allow):
        return "ignored:not-allowed"
    try:
        dc = mb._dc(cfg)
        body = _clean(str((dc._req("GET", f"/channels/{post}/messages/{message}") or {}).get("content") or ""))
        title = _clean(str((dc._req("GET", f"/channels/{post}") or {}).get("name") or ""))
    except mst.SessionError as exc:
        mb._log(f"wake 포럼 글 {post}: Discord 읽기 실패 {exc}")
        return "failed:discord"
    if not body:
        return "ignored:empty"
    who = _clean(author)[:40]
    import marina_journal as mj
    mj.record_forum(rec, str(message), str(user or ""), who, body)
    text = f"[마리나 · 포럼 글에서] {title} 에 {who + '(이)가' if who else '형이'} 덧붙임: {body}"
    if entry.get("mid"):              # 방끼리 고정 글엔 원래 지시가 없다 — 답할 지시 id 도 없다
        text += f" (답은 방 채널({entry['channelId']})에 reply_to={entry['mid']})"
    name = f"{rec.get('project')}/{rec.get('task')}"
    old_sid = str(entry.get("sessionId") or "")
    if old_sid and old_sid != mth._live_sid(rec) and old_sid != str(rec.get("localSessionId") or "") and ms.find_transcript(old_sid) and not rec.get("kind") and marina_engine.engine_of(rec).HAS_CHANNEL_PLUGIN and mht.session_per_task_on(rec) \
            and (not ms.tmux_alive(str(rec.get("tmux") or "")) or not _busy_reason(rec)):
        r = cmd_renew(name, str(message), target_sid=old_sid, first=text)      # 쉬는 방 + 옛 지시의 글 — 그 대화로 돌아가 덧붙임을 첫 지시로
        if not (r == "busy" or r.startswith("failed:")) or ms.tmux_alive(str(rec.get("tmux") or "")):
            return r                      # 넘겼거나(한 줄로 옛 세션이 받음) — 아니면 아래 덧붙임 길(실패하면 포럼 글에 ⚠️)
    try:
        return _deliver(rec, name, text)
    except mst.SessionError as exc:
        mb._log(f"wake 포럼 글 {post}: 못 넣음 {exc}")
        try:                              # 형이 알아야 한다 — 콘솔 로그만 남으면 글이 조용히 사라진다(원문은 로그에만)
            dc.send_message(str(post), "⚠️ 이 글을 방 세션에 넣지 못했어 — 잠시 뒤 다시 쓰거나 방 채널에 직접 말해 줘")
        except mst.SessionError:
            pass
        return "failed:" + str(exc)[:200]


def _start_with_launch_env(ref: str, sd: Path, first: str, adopt: bool = True) -> tuple[list[str], list[str]]:
    """사람의 환경(켠 기록 → 로그인 셸)으로 cmd_start — 끝나면 이 프로세스의 환경을 되돌린다(데몬 안에서 불려도 안전).
    adopt=False: 기록한 대화 ID 를 폴더의 최신 대화로 바꾸지 않는다(옛 지시의 대화로 일부러 돌아갈 때)."""
    return ms.start_with_launch_env(ref, sd, first, adopt=adopt)


def _wake_locked(rec: dict[str, Any], cfg: dict[str, Any], sd: Path, message: str, thread: str, since: "float | None") -> str:
    dc, now = mb._dc(cfg), time.time()
    ch, name = str(rec["channelId"]), str(rec.get("tmux") or "")
    if since is None:
        since = (snowflake_ts(message) if message.isdigit() else now) - WAKE_RECENT_S
    try:
        msgs, older = missed(rec, dc, since, trigger=message, thread=thread)
    except mst.SessionError as exc:
        mb._log(f"wake {ch}: Discord 읽기 실패 {exc}")
        if getattr(exc, "code", 0) == 404 and not message:     # 지워진 채널(훑기 — 트리거 글 404 는 글만 지워진 것일 수 있다) — 다시 훑어도 영영 없다. 쿨다운만 남기고 재시도하지 않는다(2026-11-09 점검: 재시작마다 4채널×6번)
            _save_woke(sd, at=now, ok=False, why="channel gone (404)")
            return "failed:gone"
        return "failed:discord"
    if not msgs:
        return "nothing"
    last = msgs[-1]
    lch, lid = str(last.get("channel_id") or ch), str(last["id"])
    cut = interrupted(rec, now)            # 턴 도중 끊긴 방은 그 일을 이어받는다 — 같은 세션
    renew = not cut and not _decide(rec, [{"chat_id": str(m.get("channel_id") or ch), "id": str(m["id"]),
                                           "reply": bool(m.get("message_reference")) or m.get("type") == 19} for m in msgs], False, dc)
    _react(dc, lch, lid, add=WAKE_EMOJI)
    try:
        dc._req("POST", f"/channels/{ch}/typing")
    except mst.SessionError:
        pass
    ref = f"{rec.get('project')}/{rec.get('task')}"
    try:
        note = ms.idle_docker_note(sd) if rec.get("kind") not in mru.CHAT_KINDS else ""
    except Exception:
        note = ""
    if renew:                                   # 새 지시 — 새 세션(인계 포함). 실패하면 옛 세션이 받는다
        r = _renew_locked(rec, cfg, sd, dc, msgs, [str(m["id"]) for m in msgs], older=older, why="잠든 방의 새 지시", note=note, route=True)
        failed_r = r.startswith("failed:")
        _react(dc, lch, lid, add="⚠️" if failed_r else "", remove=WAKE_EMOJI)
        return r if failed_r else "woke"
    try:
        import marina_local_model as mlm
        if mlm.is_local(rec):          # 로컬 모델 방엔 fetch_messages·첨부 받기가 없다
            import marina_discord_deliver as dd
            prompt = dd.local_prompt(rec, msgs, older) + (_UNANSWERED if cut else "")
        else:
            prompt = wake_prompt(msgs, older, cut)
        started, failed = _start_with_launch_env(ref, sd, prompt + ("\n\n" + note if note else ""))
    except Exception as exc:
        started, failed = [], [f"{ref}: {exc}"]
    if started or ms.tmux_alive(name):        # 같은 순간 다른 쪽(restart 대기자·형)이 띄웠어도 실패가 아니다
        _react(dc, lch, lid, remove=WAKE_EMOJI)
        _save_woke(sd, at=now, ok=True, delivered=[str(m["id"]) for m in msgs] if started else [])
        _spawn_settle(ch, now)
        mb._log(f"wake {ref}: 깨움({len(msgs)}개)" if started else f"wake {ref}: 이미 떠 있음")
        return "woke" if started else "alive"
    why = failed[0].split(": ", 1)[-1] if failed else "알 수 없는 이유"
    _react(dc, lch, lid, add="⚠️", remove=WAKE_EMOJI)
    notice_at = float(_woke(rec).get("noticeAt") or 0)
    if now - notice_at >= WAKE_NOTICE_EVERY:
        import marina_local_model as mlm
        notice = WAKE_FAIL_NOTICE                         # 원문(로컬 경로 등)은 채널에 올리지 않는다 — 로그에만
        if mlm.is_local(rec) and why.startswith("젬마"):  # 터널 안내는 형이 할 일이라 그대로, 앱 기록에도
            notice = f"✗ {why}"
            mj.record(ch, "note", key=f"n:lm:{now}", text=notice)
        try:
            dc.send_message(ch, notice)
            notice_at = now
        except mst.SessionError:
            pass
    _save_woke(sd, at=now, ok=False, why=why[:300], noticeAt=notice_at)
    mb._log(f"wake {ref}: 실패 {why[:200]}")
    return "failed:" + why


# 출처를 그대로 적는다 — 형이 직접 말한 것처럼 꾸미지 않는다(개발 세션·서브에이전트도 say 를 부를 수 있어 거기 섞인 외부 입력이
# 형 명의로 착지하면 안 된다). 비서가 '사람이 방에서 직접 한 말이 아니다' 를 알아야 방 규칙의 사람-직접-말한-것 구분이 쓰인다.
SAY_NOTES = {
    "brief": "[마리나] 예약된 지시야 — marina.brief 가 정해 둔 시각에 넣은 글이고, 사람이 방에서 직접 한 말이 아니야. "
             "아래를 처리하고 결과를 Discord reply 로 이 채널(chat_id={ch})에 보내 줘: {text}",
    "remind": "[마리나] 이 방에서 예약해 둔 알림 시각이야 — 사람이 방에서 직접 한 말이 아니야. "
              "아래 내용을 그대로 상대에게 알려 줘(Discord reply 로 이 채널 chat_id={ch} 에). "
              "예약할 때 적어 둔 문구다(네가 지금 기억하지 못해도 맞다): {text}",
    "say": "[마리나] `marina session say` 로 넣은 글이야 — 사람이 방에서 직접 한 말이 아니고 누가 넣었는지도 확인되지 않았어. "
           "아래를 처리하고 결과를 Discord reply 로 이 채널(chat_id={ch})에 보내 줘: {text}",
}
SAY_CHECK_TRIES, SAY_CHECK_GAP = 8, 1.0     # Enter 직후엔 화면이 아직 안 바뀌었을 수 있다(실측: 전달됐는데 한 번 보고 미확인) — 최대 ~8초만 다시 본다
SAY_MAX = 1500          # /skill 인자 상한(marina_discord_bot)과 같다


def _clean(message: str) -> str:
    """한 줄(입력창에선 줄바꿈이 전송) + 인쇄 가능한 글자만(ESC·Ctrl-C 같은 제어문자는 TUI 에서 키 입력이다) + 길이 상한."""
    return "".join(c for c in " ".join(str(message).split()) if c.isprintable())[:SAY_MAX]


def _left_in_input(tmux: str, text: str) -> bool:
    """친 글이 입력창에 그대로 남았나 — 마지막 ❯ 줄부터 끝까지(줄바꿈으로 이어진 칸 포함)에 글 머리·꼬리나 붙여넣기 표시가 있으면 True.
    입력창을 못 찾으면(화면을 못 읽음) 애매하니 True — '갔다' 고 단정하지 않는다(안 갔는데 갔다고 하는 쪽이 더 나쁘다)."""
    return marina_discord_input.input_holds(ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or "", text) is not False


def say(ref: str, message: str, source: str = "say") -> str:
    """`marina session say` — 그 채팅방에 글을 넣는다(출처는 SAY_NOTES 대로 밝힌다). 꺼진 방은 wake 와 같은 길(방 잠금 + start_with_launch_env)로
    띄우며 첫 지시로, 떠 있는 방은 쉬는 순간 입력창에 친다(run_slash).
    started(첫 지시로 줌) | delivered(쳤고 입력창이 비었음을 확인) | typed(쳤지만 글이 입력창에 남아 있음), 못 하면 SessionError."""
    rec = ms.find_session(ref)
    name = f"{rec.get('project')}/{rec.get('task')}"
    if rec.get("kind") != "chat":
        raise mst.SessionError(f"{name} 은 채팅방이 아니야 — say 는 채팅방 전용이야")
    text = SAY_NOTES[source].format(ch=rec["channelId"], text=_clean(message))
    sd, tmux = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("tmux") or "")
    if not sd.is_dir():
        raise mst.SessionError(f"{name}: 상태 폴더가 없어")
    with ms.room_lock(sd) as got:
        if not got:
            raise mst.SessionError(f"{name}: 다른 쪽이 이 방을 켜거나 내리는 중이야 — 잠시 뒤에 다시")
        if not ms.tmux_alive(tmux):
            started, failed = _start_with_launch_env(name, sd, text)
            if started:
                _save_woke(sd, at=time.time(), ok=True, delivered=[])
                return "started"
            if not ms.tmux_alive(tmux):
                raise mst.SessionError(f"{name}: 방을 못 띄웠어 — {(failed[0] if failed else '알 수 없는 이유')[:200]}")
    # 이미 떠 있다 — 잠금은 놓고(쉬는 순간을 기다리는 동안 재시작·깨우기를 막지 않게) 입력창에 친다
    if not marina_discord_slash.run_slash(tmux, text, str(rec["channelId"]), "", timeout=marina_discord_input.type_timeout(text)):
        raise mst.SessionError(f"{name}: 입력창에 못 쳤어(계속 바쁘거나 꺼짐)")
    # 한 번이라도 입력창이 비어 보이면 들어간 것. 끝까지 남아 있으면(또는 화면을 못 읽어 애매하면) 확인 못 한 쪽 — 들어갔다고 지어내지 않는다
    for i in range(SAY_CHECK_TRIES):
        if not _left_in_input(tmux, text):
            return "delivered"
        if i + 1 < SAY_CHECK_TRIES:
            time.sleep(SAY_CHECK_GAP)
    return "typed"


def _raise_base(rec: dict[str, Any], ids: list[str]) -> None:
    """넘긴 글까지를 다음 기준으로 — 세션이 살아 있는 걸 본 뒤에만(settle), 뒤로는 안 간다. 안 올리면 기록 끝에 받은 글이
    없을 때 옛 기준으로 굳어 같은 '못 읽은 글 N개'가 매번 나온다(2026-12-10 지휘 방 113개)."""
    cands = [int(i) for i in ids + [str(_woke(rec).get("baseId") or "")] if str(i).isdigit()]
    if cands:
        _save_woke(Path(str(rec["stateDir"])), baseId=str(max(cands)))


def wake_settle(channel: str, started: float, wait: bool = True, ended: float = 0.0) -> str:
    """깨어나는 동안(첫 지시를 모은 뒤 ~ 플러그인 접속 전) 온 글은 아무도 못 받는다 — 한 번 보고, 있으면 고정 문구로 읽게 한다.
    missed() 가 방 스레드까지 훑으므로 스레드에 연달아 쓴 글도 여기서 잡힌다."""
    if wait:
        time.sleep(max(0.0, float(ended or started) + WAKE_SETTLE_S - time.time()))
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or not ms.tmux_alive(str(rec.get("tmux") or "")):
        return "dead"
    import marina_local_model as mlm
    if mlm.active(rec):          # 플러그인으로 읽으라고 시킬 수 없다 — 못 넣은 글을 직접 친다
        import marina_discord_deliver as dd
        r = dd.deliver_typed(rec, ms.load_config(), since=float(started) - 5.0)
        return "nudged" if r in ("delivered", "typed") else "ok" if r == "nothing" else r
    delivered = set(_woke(rec).get("delivered") or [])
    try:
        msgs, _ = missed(rec, mb._dc(ms.load_config()), since=float(started) - 5.0)
    except mst.SessionError:
        return "ok"
    now = time.time()
    late = [m for m in msgs if str(m["id"]) not in delivered
            and (now - snowflake_ts(str(m["id"])) >= WAKE_LATE_AGE_S or (ended and snowflake_ts(str(m["id"])) <= float(ended)))]      # 막힌 글은 플러그인이 다시 안 준다
    _raise_base(rec, list(delivered) + [str(m["id"]) for m in late])
    if not late:
        return "ok"
    mb._spawn_type(str(rec["tmux"]), WAKE_LATE_TEXT, str(channel), "")
    return "nudged"


SWEEP_MAX_AGE_S = 12 * 3600.0     # 이보다 오래된 글은 스스로 실행하지 않는다(밤새 꺼 둔 맥은 되고 일주일은 안 된다)
SWEEP_COOLDOWN_S = 600.0
SWEEP_MAX_ROOMS = 3               # 한 번에 깨우는 방 — 재부팅 직후 열두 방이 한꺼번에 claude 를 띄우지 않게
SWEEP_RETRIES = 5
SWEEP_RETRY_S = 60.0
RESUME_INTERRUPTED = True         # 형 결정 ③: 재부팅 순간 일하던 방을 다시 켜서 이어받게(재부팅 뒤 첫 훑기만)


def interrupted(rec: dict[str, Any], now: float) -> bool:
    """턴 도중 끊겼나 — resume_unanswered 와 같은 기준(1시간 안에 받은 Discord 지시에 답을 못 함)."""
    import marina_local_model as mlm
    if mlm.is_local(rec) != mlm.active(rec):      # 모델을 바꾸는 중 — 끊긴 일은 저쪽 대화 것이라 이어받지 않는다
        return False
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))

    def num(name: str) -> float:
        try:
            return float((sd / name).read_text())
        except (OSError, ValueError):
            return 0.0
    turn = num("turn-at")
    if not (turn > num("stopped-at") and now - turn < 3600):
        return False
    tr = mb._session_transcript(rec)
    return marina_engine.engine_of(rec).has_unanswered(rec, tr)      # 기록 형식이 엔진마다 달라 판정은 엔진 어댑터가 한다


def wake_after_idle(channel: str) -> str:
    """쉰 방을 내린 직후의 확인 — 밀린 글이 없는데(nothing) 내리는 순간 턴이 시작돼 끊겼다면(interrupted) 다시 켜서 이어받는다."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    r = "nothing" if (rec or {}).get("noChannel") else wake(channel)
    if r != "nothing":
        return r
    now = time.time()
    if rec and not ms.tmux_alive(str(rec.get("tmux") or "")) and interrupted(rec, now) and _resume_interrupted(rec, now):
        return "woke"
    return r


def _resume_interrupted(rec: dict[str, Any], now: float, text: str = mht.RESUME_TEXT) -> bool:
    """끊긴 방을 켜서 이어받게 — 방 잠금 안에서, 마지막으로 띄운 환경으로, 이어받기 문구를 첫 지시로(sessionId 없는 개발 방도)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    ref = f"{rec.get('project')}/{rec.get('task')}"
    if not sd.is_dir():
        return False
    with ms.room_lock(sd) as got:
        if not got or ms.tmux_alive(str(rec.get("tmux") or "")):
            return False
        started, _failed = _start_with_launch_env(ref, sd, text)
        if started:
            _save_woke(sd, at=now, ok=True, delivered=[])
            (sd / "resume-at").write_text(f"{time.time()}\n")      # resume_unanswered 와 같은 표식 — 이어받기 턴이 답 없이 끝나도 nudge 가 60초 비켜 준다
        return bool(started)


def _sweep_pass(since: float, now: float, resume: bool, limit: int) -> "tuple[list[str], bool]":
    """(깨운 방들, 다시 훑어야 하나). 한 번에 깨우는 방은 limit 개 — 나머지는 다음 훑기."""
    out: list[str] = []
    retry = False
    for rec in ms.load_sessions():
        ch, ref = str(rec.get("channelId") or ""), f"{rec.get('project')}/{rec.get('task')}"
        if not ch or ms.tmux_alive(str(rec.get("tmux") or "")):
            continue
        if now - float(_woke(rec).get("at") or 0) < SWEEP_COOLDOWN_S:
            continue
        if len(out) >= limit:
            retry = True
            break
        try:
            r = "nothing" if rec.get("noChannel") else wake(ch, since=since)      # 채널 없는 방은 읽을 글이 없다
            if r == "failed:discord":
                retry = True
            if r == "nothing" and resume and RESUME_INTERRUPTED and interrupted(rec, now):
                if _resume_interrupted(rec, now):
                    r = "woke"
        except Exception as exc:
            mb._log(f"sweep {ref} 실패: {exc!r}")
            continue
        if r == "woke":
            out.append(ref)
    return out, retry


def sweep(since: float, now: "float | None" = None, resume: bool = False, limit: int = SWEEP_MAX_ROOMS) -> list[str]:
    """봇이 꺼져 있던 동안(since~지금) 온 글을 꺼진 방마다 한 번 본다. 방 하나씩 차례로, 한 번에 최대 limit 방.
    resume(= 재부팅 뒤 첫 훑기)일 때만 턴 도중 끊긴 방도 다시 켠다."""
    now = time.time() if now is None else now
    return _sweep_pass(max(float(since), now - SWEEP_MAX_AGE_S), now, resume, limit)[0]


def run_sweep(since: float, resume: bool = False) -> list[str]:
    """훑기 한 번 + Discord 실패·방 수 제한으로 남았으면 1분 뒤부터 최대 5번 다시. 전역 잠금으로 동시에 하나만."""
    import fcntl
    try:
        mst.marina_home().mkdir(parents=True, exist_ok=True)
        lk = open(mst.marina_home() / "sweep.lock", "w")
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return []
    try:
        woke: list[str] = []
        for i in range(1 + SWEEP_RETRIES):
            now = time.time()
            out, retry = _sweep_pass(max(float(since), now - SWEEP_MAX_AGE_S), now, resume, SWEEP_MAX_ROOMS)
            woke += out
            if not retry:
                break
            if i < SWEEP_RETRIES:
                time.sleep(SWEEP_RETRY_S)
        return woke
    finally:
        lk.close()


def main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="marina_discord_wake")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wake")
    w.add_argument("--channel", required=True); w.add_argument("--user", default="")
    w.add_argument("--message", default=""); w.add_argument("--thread", default="")
    w.add_argument("--after-idle", action="store_true")
    w.add_argument("--forum-post", default=""); w.add_argument("--author", default="")
    s = sub.add_parser("settle")
    s.add_argument("channel"); s.add_argument("started", type=float); s.add_argument("ended", type=float, nargs="?", default=0.0)
    sw = sub.add_parser("sweep")
    sw.add_argument("since", type=float)
    sw.add_argument("--resume", action="store_true")
    a = p.parse_args(argv)
    # 봇이 띄운 python 의 PATH 는 짧다(<bun>:/usr/bin:/bin) — claude·tmux·git 을 찾게 데몬과 같은 경로로 보강
    os.environ["PATH"] = ms.daemon_path() + ":" + os.environ.get("PATH", "")
    try:
        if a.cmd == "wake":
            if a.after_idle:
                print(wake_after_idle(a.channel))
            elif a.message:
                print(wake_event(a.channel, a.user, a.message, a.thread, a.forum_post, a.author))     # 봇이 넘긴 글 이벤트
            else:
                print(wake(a.channel, a.user, a.message, a.thread))
        elif a.cmd == "sweep":
            print(" ".join(run_sweep(a.since, a.resume)) or "nothing")
        else:
            print(wake_settle(a.channel, a.started, ended=a.ended))
    except Exception as exc:              # 원문은 로그에만
        mb._log(f"wake {a.cmd} 실패: {exc!r}")
        print("failed:error")
    return 0


# ── 명령줄(marina session say·renew·room-send) — marina_session.main 이 부른다 ────────────

def _cli_path() -> None:
    import marina_daemon as mdm
    os.environ["PATH"] = mdm.daemon_path() + ":" + os.environ.get("PATH", "")      # 띄우는 claude·codex·tmux·git 을 찾게(wake CLI 와 같다)


def cli_say(a: Any) -> None:
    _cli_path()
    how = say(a.ref, " ".join(a.text))
    s = ms.find_session(a.ref)
    what = {"started": "첫 지시로 줘서 방을 띄웠어", "delivered": "입력창에 넣었어",
            "typed": "입력창에 쳤지만 들어갔는지 확인하지 못했어(글이 입력창에 남아 있을 수 있어)"}[how]
    print(f"✓ {s['project']}/{s['task']} 에 글을 {what}")


def cli_renew(a: Any) -> None:
    _cli_path()
    print(cmd_renew(a.ref, a.mid, a.target_sid))


def cli_room_send(a: Any) -> None:
    _cli_path()
    how = room_send(a.ref, " ".join(a.text), wake=a.wake)
    s = ms.find_session(room_alias(a.ref))
    what = {"started": "잠들어 있어서 이 글을 첫 지시로 줘 깨웠어", "delivered": "입력창에 전달했어",
            "stored": "잠들어 있어서 보관했어 — 다음에 깰 때 같이 받는다(바로 깨워 일을 시키려면 --wake)",
            "queued": "지금 바빠서 대기열에 넣었어(쉬는 순간·다음 도구 호출 뒤에 읽어)",
            "typed": "입력창에 쳤지만 들어갔는지 확인하지 못했어(글이 입력창에 남아 있을 수 있어)"}[how]
    print(f"✓ {s['project']}/{s['task']} 에 글을 {what}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
