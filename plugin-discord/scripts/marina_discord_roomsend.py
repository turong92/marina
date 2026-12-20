"""방끼리 말(room-send) — 받는 방 찾기·속도 제한·전달·'📨 방끼리' 글. 꺼진 방 깨우기(wake)의 기동 도구는 지연 import 로 부른다."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import marina_engine
import marina_session as ms
import marina_forum as mfo
import marina_room_life as mrl
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth


ROOM_SEND_PREFIX = "[마리나 · "      # `type` 하위명령이 이 머리말의 글을 칠 수 있다(typeable) — 대기열로 넘긴 글
ROOM_SEND_MAX = 1200                  # 길고 오래 남을 내용은 레포 공통 파일(docs/handoff/…md)에 쓰고 알림만 보낸다 — 잘라서 보내지 않는다
ROOM_SEND_BUSY_TYPE_S = 90.0          # 그래도 안 쉬면 바쁜 채로 빈 입력창에 친다(클로드 대기열) — 30분 기다리다 버리지 않게
ROOM_SEND_WAIT_S = 20.0               # 클로드 방이 쉬길 기다리는 최대 — 보낸 방의 도구 호출을 오래 잡지 않는다. 넘으면 대기열
ROOM_SEND_MARK = "marina session room-send"      # 답하는 법 꼬리에 들어가는 명령 이름
ROOM_SEND_PREVIEW = 300
ROOM_SEND_LIMIT = 6                   # 같은 (보낸 방→받는 방) 쌍이 이 시간 안에 보낼 수 있는 횟수 — 핑퐁(서로 답하고 또 답하는 루프) 차단
ROOM_SEND_WINDOW_S = 600.0
ROOM_FROM = re.compile(r"^\[마리나 · (?:메인 )?(\S+?)(?:\([^()\[\]]*\))? 방(?:에서|의 지시)\]")     # 글 머리 → 보낸 방(괄호 별칭 꼬리는 버린다)
NOTICE_SENDER = "마리나"             # 마리나가 보내는 알림(배달 실패 등) — 답 꼬리를 안 붙이고, 이게 튕겨도 되돌려 보내지 않는다
ROOM_SEND_STATUS = {"started": "✓ 전달", "delivered": "✓ 전달", "queued": "⏳ 대기열", "stored": "📥 보관", "typed": "❔ 확인 못 함"}


def room_sender() -> str:
    """보낸 방 ref — 환경의 DISCORD_STATE_DIR 로 방 기록을 찾는다(클로드·코덱스 방 모두 이 변수가 있다). 못 찾으면 '터미널'."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((r for r in ms.load_sessions() if sdir and r.get("stateDir") == sdir), None)
    return f"{rec.get('project')}/{rec.get('task')}" if rec else "터미널"


def _rate_check(sd: Path, sender: str, record: bool) -> None:
    """같은 보낸 방→받는 방 쌍의 최근 전송 횟수(받는 방 상태 폴더의 room-send.json). 터미널(사람)은 세지 않는다. record 면 한 번 더한다."""
    if sender == "터미널":
        return
    path, now = sd / "room-send.json", time.time()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        times = [float(t) for t in data.get(sender, [])]
    except (OSError, ValueError, TypeError, AttributeError):
        data, times = {}, []
    times = [t for t in times if now - t < ROOM_SEND_WINDOW_S]
    if not record:
        if len(times) >= ROOM_SEND_LIMIT:
            raise mst.SessionError(f"{sender} → 이 방으로 {int(ROOM_SEND_WINDOW_S // 60)}분 안에 {ROOM_SEND_LIMIT}번 보냈어 — 핑퐁이면 멈추고 "
                                  "사람(형)에게 물어. 계속 필요하면 잠시 뒤에")
        return
    data = {k: v for k, v in data.items() if isinstance(v, list)}
    data[sender] = times + [now]
    mst._write_json(path, data)


ROOM_SEND_THREAD = "📨 방끼리"        # 방끼리 오간 말은 형과 얘기하는 채널이 아니라 이 스레드에(형 2026-10-28 — 기술 보고가 대화를 덮었다)


def _room_post(rec: dict[str, Any], dc: Any) -> str:
    """받는 방의 고정 포럼 글 '[task] 📨 방끼리' id — 장부(forum-posts.json, kind=room)에 있으면 그대로, 없으면 포럼에 만든다.
    포럼이나 글을 못 만들면 ""(부르는 쪽이 옛 스레드로 간다). 글 id 는 재사용 — 닫힌 글은 쓰기 전에 post_room_line 이 연다."""
    room = str(rec.get("channelId") or "")
    for tid, v in mfo._forum_posts().items():
        if isinstance(v, dict) and v.get("kind") == "room" and str(v.get("channelId")) == room:
            return str(tid)
    try:
        fid, _ = ms.ensure_forum(dc, ms.load_config(), rec)
        tid = str(dc._req("POST", f"/channels/{fid}/threads", {
            "name": f"[{rec.get('task')}] {ROOM_SEND_THREAD}", "auto_archive_duration": 10080,
            "message": {"content": "다른 방이 이 방에 보낸 말이 여기 쌓여. 여기 쓰면 이 방 세션에도 덧붙임으로 들어가.",
                        "flags": 4096, "allowed_mentions": {"parse": []}}})["id"])
    except (mst.SessionError, KeyError, TypeError, AttributeError):
        return ""
    mfo.remember_forum_post(tid, {"ref": f"{rec.get('project')}/{rec.get('task')}", "mid": "", "channelId": room, "kind": "room"})
    return tid


def room_thread(rec: dict[str, Any], dc: Any) -> str:
    """받는 방 채널 밑 '📨 방끼리' 스레드 id — 없으면 새로 연다. 못 열면 ""(채널에 쓴다).
    봇은 스레드를 못 지우니 둘이 동시에 만들지 않게 방마다 잠근다(리뷰 I2)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    if not sd.is_dir():
        return ""                                    # 장부를 못 쓰면 부를 때마다 새로 만든다
    lock = ms._try_lock(sd / "room-thread.lock", 10.0)
    if lock is None:
        return ""
    try:
        post = _room_post(rec, dc)
        if post:
            return post
        have = [t for t, v in mth.room_threads(str(sd)).items() if str(v.get("name") or "") == ROOM_SEND_THREAD]
        if have:
            return have[-1]
        try:
            tid = str(dc._req("POST", f"/channels/{rec['channelId']}/threads",
                              {"name": ROOM_SEND_THREAD, "type": 11, "auto_archive_duration": 10080})["id"])
        except (mst.SessionError, KeyError, TypeError):
            return ""
        mth.remember_room_thread(str(sd), tid, ROOM_SEND_THREAD)
        return tid
    finally:
        lock.close()


def post_room_line(rec: dict[str, Any], dc: Any, line: str) -> None:
    """방의 '📨 방끼리' 글(못 만들었으면 스레드)에 한 줄 — 닫힌 글은 먼저 다시 열고, 사람이 지웠으면(404) 장부에서 빼고 다시 만들어 쓴다, 못 만들면 채널에."""
    tid = room_thread(rec, dc)
    try:
        if tid in mfo._forum_posts():
            try:
                dc._req("PATCH", f"/channels/{tid}", {"archived": False})
            except mst.DiscordError as exc:
                if exc.code == 404:
                    raise
        dc.send_message(tid or str(rec["channelId"]), line)
    except mst.DiscordError as exc:
        if not tid or exc.code != 404:
            raise
        mfo.forget_forum_post(tid)
        mth.forget_room_threads(str(rec.get("stateDir")), [tid], keep_named=False)
        dc.send_message(room_thread(rec, dc) or str(rec["channelId"]), line)


def _announce(rec: dict[str, Any], sender: str, body: str, how: str = "") -> None:
    """대상 방의 '📨 방끼리' 스레드에 한 줄 — 형은 궁금할 때 열어 본다. 이미 전달한 뒤라 실패해도 전달은 취소하지 않고 stderr 로 알린다."""
    shown = body[:ROOM_SEND_PREVIEW] + ("…" if len(body) > ROOM_SEND_PREVIEW else "")
    status = ROOM_SEND_STATUS.get(how)
    line = f"📨 {sender} 방에서: {shown}" + (f"  {status}" if status else "")
    try:
        cfg = ms.load_config()
        post_room_line(rec, ms.Discord(ms.read_token_file(ms.token_file(cfg, str(rec.get("project") or "")))), line)
    except mst.SessionError as exc:
        print(f"marina session: 전달은 했지만 방끼리 스레드에 한 줄을 못 남겼어 — {exc}", file=sys.stderr)


def _deliver(rec: dict[str, Any], name: str, text: str, before: "Any" = None, wake: bool = True) -> str:
    """방 하나에 글 한 줄을 넣는다(room_send·포럼 글 덧붙임 공용). 잠든 방은 이 글을 첫 지시로 깨우고(started), 떠 있으면
    입력창에 친다(delivered | queued | typed). wake=False 면 잠든 방을 깨우지 않고 보관함에 넣는다(stored). `before` 는 방 잠금 안에서 먼저 불린다(보낸 쪽 속도 제한 같은 검사). 못 하면 SessionError."""
    import marina_discord_wake as mw
    mrl._promote_headless(rec)                # 옛 헤드리스 제미나이 기록은 여기서 tmux 방으로(리뷰 C1) — SessionError 는 그대로 올라간다
    sd, tmux = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("tmux") or "")
    if not sd.is_dir():
        raise mst.SessionError(f"{name}: 상태 폴더가 없어")
    eng, how = marina_engine.engine_of(rec), ""
    with ms.room_lock(sd) as got:
        if not got:
            raise mst.SessionError(f"{name}: 다른 쪽이 이 방을 켜거나 내리는 중이야 — 잠시 뒤에 다시")
        if before:
            before()
        if not ms.tmux_alive(tmux) and not wake:      # 깨우지 않는다 — 보관함에 넣고 그 방이 다음에 뜰 때 첫 지시와 같이 간다(cmd_start)
            mrl.room_inbox_add(sd, text)
            return "stored"
        if not ms.tmux_alive(tmux):
            woke_at = time.time()
            try:
                started, failed = mw._start_with_launch_env(name, sd, text)
            except Exception as exc:
                started, failed = [], [f"{name}: {exc}"]
            if started:
                mw._save_woke(sd, at=woke_at, ok=True, delivered=[])
                mw._spawn_settle(str(rec["channelId"]), woke_at)        # 기동 중 Discord 로 온 글은 아무도 못 받는다 — _wake_locked 와 같이 한 번 더 본다
                how = "started"
            elif not ms.tmux_alive(tmux):
                raise mst.SessionError(f"{name}: 방을 못 띄웠어 — {(failed[0] if failed else '알 수 없는 이유')[:200]}")
        if not how and eng.PUT_IN_LOCK:      # 코덱스·제미나이는 채널 플러그인이 없다 — 입력창에 넣고 기록으로 확인. 바빠도 넣는다(steer)
            how = eng.put_text(rec, name, text)
    if not how:                           # 떠 있는 클로드 방 — 잠금은 놓고 쉬는 순간 입력창에 친다(치자마자 돌아온다)
        how = eng.put_text(rec, name, text)
    return how


def _room_alias(ref: str) -> "tuple[str, bool]":
    """discord.json 의 roomAliases 로 대상 이름을 푼다 → (방, 깨움). 값은 "<프로젝트>/<작업>" 문자열(깨우지 않음)
    또는 {"room": "...", "wake": true}(wake 면 잠든 방도 깨워 전달). 설정·별칭이 없으면 (ref, False)."""
    try:
        aliases = ms.load_config().get("roomAliases")
    except mst.SessionError:
        return ref, False
    target = aliases.get(ref) if isinstance(aliases, dict) else None
    if isinstance(target, dict):
        room = target.get("room")
        return (room, target.get("wake") is True) if isinstance(room, str) and room else (ref, False)
    return (target, False) if isinstance(target, str) and target else (ref, False)


def room_alias(ref: str) -> str:
    return _room_alias(ref)[0]


def append_room_event(home: Path, event: "dict[str, Any]") -> None:
    """방 기록(home/room-events.jsonl)에 한 줄 덧붙인다 — 마리나 소유 기록. 실패는 삼킨다(기록이 전달을 막으면 안 된다)."""
    try:
        with open(Path(home) / "room-events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass


def room_send(ref: str, message: str, sender_ref: "str | None" = None, notice: bool = False, wake: bool = False) -> str:
    """`marina session room-send` — 개발 방(클로드·코덱스)이 다른 개발 방에 말을 건다. 입력창에 '[마리나 · <보낸 방> 방에서] 글 (답은: …)' 한 줄.
    stored(잠든 방 — 깨우지 않고 보관, 다음에 뜰 때 같이 전달. 기본) | started(wake=True 일 때 잠든 방을 이 글을 첫 지시로 깨움) | delivered(입력창에 넣었고 확인) | queued(바빠서 대기열 — 코덱스는 대기 목록, 클로드는 쉬는 순간에 칠 것) |
    typed(쳤지만 입력창에 남아 있음), 못 하면 SessionError. 채팅방·비서·로비는 제한 세션이라 받지 않는다."""
    ref, alias_wake = _room_alias(ref)
    wake = wake or alias_wake
    rec = ms.find_session(ref)
    name = f"{rec.get('project')}/{rec.get('task')}"
    if not mst._is_dev_room(rec):         # 허용 목록: kind 없음(클로드 개발 방) 또는 codex·gemini 만
        raise mst.SessionError(f"{name} 은 개발 방이 아니야 — room-send 는 개발 방(클로드·코덱스·제미나이)끼리만 써")
    sender = room_sender() if sender_ref is None else sender_ref
    if sender == name:
        raise mst.SessionError("자기 자신에게는 보낼 수 없어")
    body = "".join(c for c in " ".join(str(message).split()) if c.isprintable())     # 한 줄(입력창에선 줄바꿈이 전송) + 제어문자 제거
    if not body:
        raise mst.SessionError("보낼 글이 비었어")
    if len(body) > ROOM_SEND_MAX:
        raise mst.SessionError(f"글이 너무 길어({len(body)}자 > {ROOM_SEND_MAX}) — 길고 오래 남을 내용은 레포 공통 파일(docs/handoff/…md)에 쓰고 알림만 보내")
    label = sender if sender == "터미널" else mst.room_label(sender)     # 꼬리표엔 별칭도(누가 보냈는지 알아보게) — 답 주소는 ref 그대로
    if not notice and sender != "터미널" and mru.main_room(str(rec.get("project") or "")) == sender:
        # (형 2026-10-28) 메인 지시가 '옆 방 잡담'으로 읽혀 '좋아·진행해'가 확인 인사로 넘어갔다 — 위계를 글에 박는다
        text = (f"{ROOM_SEND_PREFIX}메인 {label} 방의 지시] {body} (형이 메인 방에 지휘를 맡겼다 — 짧아도 일 지시다. "
                f'바로 하고, 끝나면 보고: {ROOM_SEND_MARK} {sender} "…")')
    else:
        text = f"{ROOM_SEND_PREFIX}{label} 방에서] {body}"
        if sender != "터미널" and not notice:      # 터미널엔 답할 방이 없다 · 마리나 알림엔 답하지 않는다(되돌이 방지)
            text += f' (답은: {ROOM_SEND_MARK} {sender} "…")'
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    how = _deliver(rec, name, text, before=lambda: _rate_check(sd, sender, record=False), wake=wake)
    _rate_check(sd, sender, record=True)
    append_room_event(mst.marina_home(), {"ts": time.time(), "type": "room-send", "from": sender, "to": name, "body": body, "how": how})
    _announce(rec, sender, body, how)
    return how
