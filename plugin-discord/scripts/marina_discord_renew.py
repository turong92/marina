"""지시 하나 = 세션 하나 — 새 글이 새 세션이 될지 판정(starts_new_session), 갈아타기(cmd_renew·_renew_locked), 인계 글(handover_text), UserPromptSubmit 훅 문(hook_gate). 깨우기(wake)의 기동 도구·기록은 지연 import 로 부른다."""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import marina_journal as mj
import marina_board_agents
import marina_discord_bot as mb
import marina_discord_roomsend as mrs
import marina_engine
import marina_session as ms
import marina_hooks_turn as mht
import marina_room_store as mst
import marina_room_threads as mth


# ── 지시 하나 = 세션 하나(docs/handoff/2026-12-18-session-per-task-spec.md) ─────────────────────────
# 채널의 새 글(지시)은 새 세션이 받고, 진행 글·스레드·답장은 같은 세션이다. 새 세션에는 방 채널의 최근 글 원문을 넘긴다(요약 없음).
HANDOVER_CHARS = 12000          # 인계 본문 상한(최근 것부터 쌓다 멈춘다)
HANDOVER_MSG_CHARS = 2000       # 글 하나 상한
HANDOVER_FETCH = 100            # 한 번에 읽는 글 수 — 전부 handoff/<시각>.jsonl 에 남긴다
RENEWING = "renewing"           # 상태 폴더 표식 — 갈아타는 중(이 동안 온 글은 막고 settle 이 넘긴다)
RENEWING_STALE_S = 600.0
PAST_SESSIONS_KEEP = 20
REPLY_CHECK_S = 3.0
NEW_SESSION_MARK = "[마리나] 이 방 세션이 꺼져 있는 동안"      # wake_prompt 가 늘 담는 머리 — 마리나가 만든 첫 지시는 다시 갈아타지 않는다
RENEW_FAIL_NOTICE = "⚠️ 새 세션을 못 열어 이어서 받았어"
RENEW_LOST_NOTICE = "⚠️ 이 글을 어느 세션에도 못 넘겼어 — 맥에서 확인이 필요해"
FRESH_SESSION_S = 60.0         # 이 안에 뜬(깨운) 세션은 일하는 중으로 본다
RENEW_LOCK_WAIT_S = 20.0        # 방 잠금(재시작·깨우기 중)을 기다리는 최대 — 넘으면 글은 옛 세션에 한 줄로
HANDOVER_KEEP_FILES = 20        # handoff/ 에 남기는 인계 원본 수
KEEP_WITHIN_S = 900.0           # 앞 일이 끝난 지 이 안에 쓴 글은, 대화가 아래보다 짧으면 이어 간다(형 2026-12-24)
KEEP_MAX_TOKENS = 120_000       # 이보다 큰 대화는 새로 여는 편이 싸다 — 새 세션 첫 호출 값과 이어 갈 때 더 읽는 값의 본전(약 115k)


def _raw_file(sd: Path, mid: str) -> Path:
    return sd / "inbox" / f"tag-{mid}.txt"


def keep_raw(sd: Path, mid: str, tag: str) -> None:
    """모도리 지시에 키처럼 보이는 것이 있으면 기록 DB 에는 "[가림]"만 남는다 — 새 세션으로 옮길 때 쓸 원문을
    상태 폴더에 600 으로 잠깐 둔다. 방이 받으면 지운다(하루 넘게 남은 것도)."""
    for old in (sd / "inbox").glob("tag-*.txt"):
        try:
            if time.time() - old.stat().st_mtime > 86400:
                old.unlink()
        except OSError:
            pass
    if mj._scrub(tag) == tag:
        return
    f = _raw_file(sd, mid)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            out.write(tag)
    except OSError:
        pass


def _read_raw(sd: Path, mid: str) -> str:
    try:
        return _raw_file(sd, mid).read_text(encoding="utf-8")
    except OSError:
        return ""


def drop_raw(sd: Path, ids: "list[str]") -> None:
    for i in ids:
        try:
            _raw_file(sd, i).unlink()
        except OSError:
            pass


def _num(sd: Path, name: str) -> float:
    try:
        return float((sd / name).read_text())
    except (OSError, ValueError):
        return 0.0


def _is_reply(dc: Any, ch: str, mid: str) -> "bool | None":
    """Discord 답장(인용)인가 — REST 한 번, REPLY_CHECK_S 안에 못 읽으면 None(모름)."""
    box: "list[Any]" = []

    def get() -> None:
        try:
            box.append(dc.get_message(ch, mid))
        except Exception:
            pass
    t = threading.Thread(target=get, daemon=True)
    t.start()
    t.join(REPLY_CHECK_S)
    if not box or not isinstance(box[0], dict) or not box[0].get("id"):
        return None
    return bool(box[0].get("message_reference") or box[0].get("type") == 19)


def starts_new_session(rec: dict[str, Any], msg: dict[str, Any], awake: bool = True, dc: Any = None) -> str:
    """이 글이 같은 세션에 가야 하는 이유 — 빈 값이면 새 세션이다(스펙 5.1 규칙 표: 하나라도 맞으면 같은 세션).
    msg = {"chat_id", "id", "reply"(True/False, 없으면 dc 로 읽는다)}. awake=False(잠든 방)는 턴·에이전트·카드 조건이 해당 없다.
    판정 중 무슨 예외든 같은 세션(회귀 0)."""
    try:
        return _same_session_reason(rec, msg, awake, dc)
    except Exception as exc:
        return f"판정 실패: {type(exc).__name__}"


def _busy_reason(rec: dict[str, Any]) -> str:
    """켜진 방이 지금 일하는 중인 이유(턴·하위 에이전트·질문 카드·권한 요청) — 빈 값이면 쉬는 방."""
    import marina_discord_wake as mw
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    fresh_s = float(os.environ.get("MARINA_FRESH_SESSION_S") or FRESH_SESSION_S)
    if time.time() - max(float(mw._woke(rec).get("at") or 0), mb._session_born(str(rec.get("tmux") or ""))) < fresh_s:
        return "방금 뜬 세션"                   # 첫 지시를 받는 중 — 훅 판정이 비어 있다
    if _num(sd, "turn-at") > _num(sd, "stopped-at"):
        return "턴이 도는 중"
    if marina_board_agents._agents_running(rec):
        return "하위 에이전트가 도는 중"
    if (sd / "question.json").exists():
        return "질문 카드가 떠 있음"
    if any(not f.with_suffix(".answer").exists() for f in sd.glob("perm-*.json")):
        return "권한 요청이 떠 있음"
    return ""


def _short_and_recent(rec: dict[str, Any], sd: Path, mid: str) -> bool:
    """앞 일이 방금 끝났고 대화가 아직 짧은가 — 크기는 마지막 호출의 usage(짐작 아님). 못 읽거나 0 이면 거짓(새 세션).
    마지막 호출이 마지막 턴(turn-at)보다 이르면 그 턴은 다른 대화(코덱스·로컬 모델)가 한 것이라 이 대화로 잇지 않는다."""
    import marina_discord_usage as mdu
    import marina_discord_wake as mw
    at = mw.snowflake_ts(mid)
    if not 0 <= at - _num(sd, "stopped-at") <= KEEP_WITHIN_S:      # 캐시 유지 글은 stopped-at 을 안 써 이 창을 못 늘린다
        return False
    try:
        tr = mb._session_transcript(rec)
        last = mdu.agent_usage_from_path(tr, "claude") if tr else {}
        used = int(last.get("usedTokens") or 0)
        called = datetime.datetime.fromisoformat(str(last.get("at") or "").replace("Z", "+00:00")).timestamp()
    except Exception:
        return False
    return 0 < used < KEEP_MAX_TOKENS and called >= _num(sd, "turn-at") and at - called <= KEEP_WITHIN_S


def _same_session_reason(rec: dict[str, Any], msg: dict[str, Any], awake: bool, dc: Any) -> str:
    import marina_discord_wake as mw
    if rec.get("kind") or not marina_engine.engine_of(rec).HAS_CHANNEL_PLUGIN or not mht.session_per_task_on(rec):
        return "클로드 개발 방이 아님(또는 새 세션 스위치 꺼짐)"
    sd, ch, mid = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("channelId") or ""), str(msg.get("id") or "")
    if str(msg.get("chat_id") or "") != ch:
        return "스레드·포럼 글"
    if not mid.isdigit():
        return "글 id 를 못 읽음"
    if not mth._live_sid(rec):
        return "이어 갈 옛 대화가 없음"
    if rec.get("forkedFrom") and not ms.find_transcript(mth._live_sid(rec)):
        return "옮겨 온 방의 첫 글"           # 포크 대화 기록이 생기면 그 뒤 글은 새 세션
    if not _num(sd, "stopped-at"):
        return "턴이 한 번도 안 끝난 방"
    if awake:
        busy = _busy_reason(rec)
        if busy:
            return busy
        if mw.snowflake_ts(mid) < _num(sd, "stopped-at"):
            return "일하는 동안 쓴 글"
    if _short_and_recent(rec, sd, mid):       # 답장 확인(REST)보다 먼저 — 어차피 같은 세션이면 안 읽는다
        return "앞 일이 방금 끝난 짧은 대화"
    reply = msg.get("reply")
    if reply is None:
        known = mj.mid_line(msg.get("id") or msg.get("message_id") or "")      # 모도리 지시 — 기록으로 판단, 디코를 안 읽는다
        if known:
            reply = bool(known.get("reply_to"))
    if reply is None and dc is not None:
        reply = _is_reply(dc, ch, mid)
    if reply is None:
        return "답장 여부를 못 읽음"
    return "답장" if reply else ""


def _decide(rec: dict[str, Any], msgs: "list[dict[str, Any]]", awake: bool, dc: Any) -> str:
    """글 여러 개(연달아 쓴 것) 중 하나라도 같은 세션이어야 하면 그 이유 — 전부 새 세션이면 빈 값. 결과는 room-events 에 남긴다."""
    why = ""
    for m in msgs:
        why = starts_new_session(rec, m, awake=awake, dc=dc)
        if why:
            break
    if why and any(str(m.get("chat_id") or "") == str(rec.get("channelId")) for m in msgs) and not why.startswith("클로드 개발 방이 아님"):
        mrs.append_room_event(mst.marina_home(), {"ts": time.time(), "type": "same-session", "from": f"{rec.get('project')}/{rec.get('task')}",
                                             "mid": str(msgs[-1].get("id") or ""), "why": why})
    return why


def hook_gate(rec: dict[str, Any], prompt: str) -> "dict[str, Any] | None":
    """UserPromptSubmit 훅: 새 세션이 될 글이면 막고(decision: block) 갈아타기를 떼어 낸다. 아니면 None(그대로 받는다)."""
    if NEW_SESSION_MARK in prompt:
        return None
    tags = list(mth._CHANNEL_MSG.finditer(prompt))
    sd = Path(str(rec["stateDir"]))
    if not tags or mth.slash_command(prompt, mth.room_chans(rec)):       # /compact·/model 은 지금 길
        return None
    mark = sd / RENEWING
    if mark.exists():
        if time.time() - _num(sd, RENEWING) < RENEWING_STALE_S:
            return {"decision": "block", "reason": "새 세션을 여는 중이야 — 열리면 마리나가 이 글을 이어서 넘겨"}
        mark.unlink(missing_ok=True)                                    # 낡은 표식(갈아타다 죽음)은 지운다
    msgs = [{"chat_id": m.group(1), "id": m.group(2)} for m in tags]
    try:
        dc: Any = mb._dc(ms.load_config())
    except mst.SessionError:
        dc = None
    if _decide(rec, msgs, True, dc):
        drop_raw(sd, [m["id"] for m in msgs])      # 이 세션이 글을 받는다
        return None
    try:
        mark.write_text(f"{time.time()}\n")
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "renew", f"{rec.get('project')}/{rec.get('task')}",
                          ",".join(m["id"] for m in msgs)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:                      # 표식만 남고 갈아타기가 안 뜨면 그 방 글이 600초 막힌다 — 표식을 지우고 지금처럼 받는다
        mark.unlink(missing_ok=True)
        return None
    return {"decision": "block", "reason": "새 지시라 새 세션으로 옮겨서 받는다 — 이 세션은 이 글을 처리하지 않아"}


_CHANNEL_OPEN = re.compile(r"(?i)<(/?channel)")


BOOK = "journal"      # 기록에서 만든 이력의 작성자


def handover_text(rec: dict[str, Any], dc: Any, before_mid: str, old_path: str = "") -> str:
    """새 세션 첫 지시의 머리 — 방 채널 최근 글 원문(요약 아님). 최근 것부터 HANDOVER_CHARS 까지 쌓아 오래된 것부터 늘어놓는다.
    허용 목록의 사람과 이 방의 봇 글만(남의 글이 지시처럼 들어가지 않게). 읽은 글 전부는 잘리지 않은 원문으로
    <상태 폴더>/handoff/<시각>-<글 id>.jsonl 에 남긴다(20개까지). `<channel` 은 대소문자 없이 무력화한다(새 글로 착각하거나 seen_ids 에 섞이지 않게).
    Discord 를 못 읽으면 SessionError."""
    import marina_discord_wake as mw
    ch, sd = str(rec["channelId"]), Path(str(rec["stateDir"]))
    try:
        rows = dc._req("GET", f"/channels/{ch}/messages?before={before_mid}&limit={HANDOVER_FETCH}") or []
    except mst.SessionError:
        if not mj.enabled(ch):
            raise
        rows = mj.history(ch, before_mid, HANDOVER_FETCH)     # 디코 불통 — 기록의 형 글·방 답으로
    rows = sorted((r for r in rows if isinstance(r, dict) and str(r.get("id") or "").isdigit() and r.get("type") in (0, 19)),
                  key=lambda r: int(r["id"]))
    allow = mw.allow_list(rec)                          # None(멘션 필수 방) 이면 사람 글은 넣지 않는다 · 빈 목록은 채널을 보는 모두
    bots = {BOOK} if rows and rows[0].get("book") else mw.room_bots(rec, dc)
    if bots == {BOOK} and allow is not None:
        allow = []
    full, short = [], []
    for r in rows:
        a = r.get("author") or {}
        bot = bool(a.get("bot"))
        if not ((bot and str(a.get("id")) in bots) or (not bot and allow is not None and (not allow or str(a.get("id")) in allow))):
            continue
        text = str(r.get("content") or "") or ("(첨부)" if r.get("attachments") else "")
        if not text:
            continue
        text = _CHANNEL_OPEN.sub("<\u200b\\1", text)
        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mw.snowflake_ts(str(r["id"]))))
        who = "방" if bot else "형"
        if bot and text.startswith(mw.MODORI_TELL_MARK):      # 모도리 tell 이 방 봇으로 올린 형 글
            who, text = "형", text[len(mw.MODORI_TELL_MARK):]
        full.append(json.dumps({"at": at, "from": who, "text": text}, ensure_ascii=False))
        cut = text if len(text) <= HANDOVER_MSG_CHARS else text[:HANDOVER_MSG_CHARS - 1] + "…"
        short.append(json.dumps({"at": at, "from": who, "text": cut}, ensure_ascii=False))
    keep, used = [], 0
    for ln in reversed(short):                       # 최근 것부터
        if used + len(ln) + 1 > HANDOVER_CHARS:
            break
        keep.append(ln)
        used += len(ln) + 1
    keep.reverse()
    hand = sd / "handoff" / (time.strftime("%Y%m%d-%H%M%S") + f"-{before_mid}.jsonl")
    try:
        hand.parent.mkdir(parents=True, exist_ok=True)
        hand.write_text("".join(ln + "\n" for ln in full), encoding="utf-8")
        for old in sorted(hand.parent.glob("*.jsonl"))[:-HANDOVER_KEEP_FILES]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    head = ("[마리나] 새 지시라 새 세션이야. 아래는 이 방의 이전 대화 기록이야(JSON 줄, 오래된 것부터) — 다시 답하거나 끝난 일을 되풀이하지 마. "
            f"더 오래된 글·잘린 글은 {hand}, 옛 대화 기록은 {old_path or '(없음)'} — 필요할 때만 grep 해.")
    return head + _open_slices_line(sd) + "\n" + "\n".join(keep)


_SLICE_OPEN = {"todo": "할 일", "working": "진행 중", "review": "리뷰"}      # marina_slices.OPEN_STATES 와 같게


def _open_slices_line(sd: Path) -> str:
    """열린 조각이 있으면 인계 머리에 한 줄 — 새 세션이 거기서 잇게(장부: marina_slices, <상태 폴더>/slices.json)."""
    try:
        items = json.loads((sd / "slices.json").read_text(encoding="utf-8")).get("slices") or {}
        rows = sorted(((k, s) for k, s in items.items() if s.get("state") in _SLICE_OPEN), key=lambda kv: (int(kv[0][1:]) if kv[0][1:].isdigit() else 0, kv[0]))
    except (OSError, ValueError, AttributeError, TypeError):
        return ""
    if not rows:
        return ""
    return f"\n열린 조각(marina slice list --open, 메모 {sd}/slices/<키>.md): " + " · ".join(
        f"{k} {_SLICE_OPEN[s['state']]} {s.get('title', '')}" for k, s in rows)


def _update_session(rec: dict[str, Any], **fields: Any) -> None:
    """기록에 값을 적는다(None = 키 지움). 방은 상태 폴더로 가린다."""
    with mst.sessions_lock():
        items = ms.load_sessions()
        hit = next((x for x in items if x.get("stateDir") == rec.get("stateDir")), None)
        if hit is None:
            return
        for k, v in fields.items():
            if v is None:
                hit.pop(k, None)
            else:
                hit[k] = v
            if v is None:
                rec.pop(k, None)
            else:
                rec[k] = v
        ms.save_sessions(items)


def _pointer_line(ch: str, mid: str) -> str:
    """한 줄 안내(입력창에 쳐도 되는 길이) — 글 원문 없이 어디서 읽을지만."""
    return (f"[마리나 · 새 세션 갈아타기 실패] 이 방에 Discord 글이 왔는데 새 세션으로 못 넘겼어(message_id={mid}, chat_id={ch}). "
            "fetch_messages 로 읽고 답해 줘. 답은 Discord reply 로.")


def _typed_line(rec: dict[str, Any], text: str) -> bool:
    """떠 있는 옛 세션 입력창에 한 줄 — 쉬는 순간에 친다(떼어 낸 프로세스). 떠 있지 않으면 거짓."""
    name = str(rec.get("tmux") or "")
    if not ms.tmux_alive(name):
        return False
    mb._spawn_type(name, text, str(rec.get("channelId") or ""), "")
    return True


def _marked_at(sd: Path, now: float) -> float:
    """갈아타기를 시작한 때(훅이 표식에 적은 시각) — 그 뒤에 온 글을 settle 이 본다. 낡은 표식(600초↑)은 믿지 않는다."""
    m = _num(sd, RENEWING)
    return m if m and now - m < RENEWING_STALE_S else now


def _late_line(rec: dict[str, Any], sd: Path, ids: "list[str]", plain: str, marked: float) -> bool:
    """갈아타지 못한 글을 떠 있는 옛 세션 입력창에 한 줄로 넘기고, settle 이 그 뒤를 본다. 넘겼으면 True."""
    import marina_discord_wake as mw
    got = _typed_line(rec, plain)
    if got:
        mw._save_woke(sd, delivered=list(ids))
    mw._spawn_settle(str(rec.get("channelId") or ""), marked, time.time())
    return got


def _notice(dc: Any, sd: Path, ch: str, text: str, limited: bool, now: float) -> None:
    """채널에 한 줄 — 보낸 뒤에만 noticeAt 을 갱신한다(못 보냈는데 10분 입을 닫지 않게)."""
    import marina_discord_wake as mw
    if limited and now - float(mw._woke({"stateDir": str(sd)}).get("noticeAt") or 0) < mw.WAKE_NOTICE_EVERY:
        return
    try:
        dc.send_message(ch, text)
        if limited:
            mw._save_woke(sd, noticeAt=now)
    except mst.SessionError:
        pass


def cmd_renew(ref: str, mid: str, target_sid: str = "", first: str = "") -> str:
    """`marina session renew` — 방을 새 세션(또는 target_sid 대화)으로 갈아타며 글을 넘긴다. 방 잠금 안에서.
    mid = 글 id(여럿이면 쉼표로). renewed | fell-back(옛 세션이 받음) | busy | failed:…(아무도 못 받음).
    어떻게 끝나든 훅이 써 둔 renewing 표식은 반드시 지운다 — 남으면 그 방 글이 600초 막힌다."""
    try:
        rec = ms.find_session(ref)
    except mst.SessionError as exc:
        return "failed:" + str(exc)[:200]
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    ch = str(rec.get("channelId") or "")
    ids = [i for i in str(mid).split(",") if i.isdigit()]
    if not first:                                     # 모도리 지시는 적어 둔 태그가 본문 — 디코에서 다시 안 읽는다
        tags = [_read_raw(sd, i) or str((mj.mid_line(i) or {}).get("data", {}).get("tag") or "") for i in ids]
        if tags and all(tags):
            # 깨우기 첫 지시와 같은 머리(NEW_SESSION_MARK)를 붙인다 — 없으면 새 세션의 hook_gate 가 이 첫 지시를 막고 또 갈아탄다
            from marina_discord_wake import WAKE_NOTE
            first = "\n".join(tags) + " " + WAKE_NOTE
    plain = first or _pointer_line(ch, ",".join(ids))
    marked, dc = _marked_at(sd, time.time()), None
    try:
        try:
            cfg = ms.load_config()
            dc = mb._dc(cfg)
        except mst.SessionError as exc:
            mb._log(f"renew {ref}: 설정 못 읽음 — 옛 세션으로 받음: {exc}")
            _late_line(rec, sd, ids, plain, marked)
            return "failed:" + str(exc)[:200]
        import marina_local_model as mlm
        if mlm.involved(rec) or (target_sid and target_sid == rec.get("localSessionId")):
            # 로컬 대화가 걸린 방은 갈아타지 않는다(원래 sessionId 를 지킨다) — 글은 지금 세션이 받는다
            if mlm.active(rec) and not first:
                import marina_discord_deliver as dd
                res = dd.deliver_typed(rec, cfg, ids[-1] if ids else "")
                return res if res == "busy" or res.startswith("failed:") else "fell-back"
            if _late_line(rec, sd, ids, plain, marked):
                drop_raw(sd, ids)
                return "fell-back"
            _notice(dc, sd, ch, RENEW_LOST_NOTICE, False, time.time())
            return "failed:local room"
        with ms.room_lock(sd, wait=RENEW_LOCK_WAIT_S) as got:
            if not got:
                try:                         # 재시작 중이면 끝난 뒤 이 글을 한 번 더 본다(_settle_after_restart)
                    (sd / "wake-busy-at").write_text(f"{time.time()}\n")
                except OSError:
                    pass
                if _late_line(rec, sd, ids, plain, marked):      # 떠 있는 옛 세션이 있으면 글이 사라지지 않게 한 줄로
                    drop_raw(sd, ids)
                return "busy"
            msgs: "list[dict[str, Any]]" = []
            if not first:
                for i in ids:
                    try:
                        m = dc.get_message(ch, i)
                    except Exception:
                        continue
                    if isinstance(m, dict) and m.get("author"):
                        msgs.append(dict(m, channel_id=ch))
            res = _renew_locked(rec, cfg, sd, dc, msgs, ids, target_sid, first, route=True)
            if res in ("renewed", "fell-back"):
                drop_raw(sd, ids)
            return res
    except Exception as exc:
        mb._log(f"renew {ref}: 예상 밖 오류 {type(exc).__name__}: {str(exc)[:300]}")
        try:
            got = _late_line(rec, sd, ids, plain, marked)
            if dc is not None:
                _notice(dc, sd, ch, RENEW_FAIL_NOTICE if got else RENEW_LOST_NOTICE, not got, time.time())
        except Exception:
            pass
        return "failed:" + str(exc)[:200]
    finally:
        (sd / RENEWING).unlink(missing_ok=True)


def _renew_locked(rec: dict[str, Any], cfg: dict[str, Any], sd: Path, dc: Any, msgs: "list[dict[str, Any]]", ids: "list[str]",
                  target_sid: str = "", first: str = "", older: int = 0, unanswered: bool = False, why: str = "", note: str = "",
                  route: bool = False) -> str:
    """방 잠금을 쥔 채 갈아탄다. renewed | fell-back(실패 — 옛 세션이 글을 받음) | failed:…(옛 세션도 못 받음).
    route=True(cmd_renew 만): 새 대화를 열 때 여유 있는 계정으로 띄운다(세션 라우팅) — resume(target_sid)·잠든 방 wake 는 안 고른다."""
    import marina_accounts as mac
    import marina_discord_wake as mw
    ch, name, ref, now = str(rec["channelId"]), str(rec.get("tmux") or ""), f"{rec.get('project')}/{rec.get('task')}", time.time()
    mid = ids[-1] if ids else ""
    marked = _marked_at(sd, now)                   # 갈아타기를 시작한 때 — 그 뒤에 온 글을 settle 이 본다
    done = [str(m["id"]) for m in msgs] if msgs else list(ids)     # 실제로 읽어 넘긴 글 — 못 읽은 글은 settle 이 넘긴다
    old_sid = mth._live_sid(rec)
    back = {"sessionId": rec.get("sessionId"), "forkedFrom": rec.get("forkedFrom")}
    plain = first or (mw.wake_prompt(msgs, older, unanswered) if msgs else _pointer_line(ch, ",".join(ids)))      # 폴백이 옛 세션에 줄 글
    if msgs and not first and len(msgs) < len(ids):      # 못 읽은 글 — 새 세션이 직접 읽게 id 를 붙인다(base 가 뒤 글로 올라가 settle 도 못 본다)
        read = {str(m["id"]) for m in msgs}
        plain += "\n\n" + _pointer_line(ch, ",".join(i for i in ids if i not in read))
    if note:
        plain += "\n\n" + note
    alive = ms.tmux_alive(name)
    new_sid = ""
    picked: "tuple[str, Any, str] | None" = None     # (why, undo, 계정) — 새 대화일 때만 고른다
    try:
        if not ids or (not msgs and not first):
            raise mst.SessionError("트리거 글을 못 읽음")
        text = plain if target_sid else handover_text(rec, dc, str(min(int(i) for i in ids)), str(mb._session_transcript(rec) or "")) + "\n\n" + plain
        new_sid = target_sid or str(uuid.uuid4())
        if alive:
            busy = _busy_reason(rec)               # 내리기 바로 앞 — 판정한 뒤(인계를 읽는 사이) 일을 시작했을 수 있다
            if busy:
                raise mst.SessionError("그새 옛 세션이 일하기 시작함: " + busy)
            ms.tmux_stop(name)
        killed_at = int(time.time())
        _update_session(rec, sessionId=new_sid, forkedFrom="")
        if route and not target_sid and mac.routable(rec):
            r_acct, r_why, r_undo = mac.route_launch(sd)
            picked = (r_why, r_undo, r_acct)
        def start() -> "tuple[list[str], list[str]]":
            try:
                return mw._start_with_launch_env(ref, sd, text, adopt=not target_sid)
            except Exception as exc:
                return [], [f"{ref}: {exc}"]
        def up() -> bool:
            return bool(started or (ms.tmux_alive(name) and mb._session_born(name) >= killed_at))
        started, failed = start()
        if not up() and picked and picked[0] == "headroom":       # 고른 계정으로 못 떴다 — 지금 규칙 계정으로 한 번 더
            mb._log(f"renew {ref}: 고른 계정으로 못 떠 지금 규칙으로 다시: {(failed[0] if failed else '')[:200]}")
            picked[1]()
            picked = ("headroom-retry", picked[1], mac.account_of(sd))
            started, failed = start()
        if not up():
            raise mst.SessionError(failed[0].split(": ", 1)[-1] if failed else "새 세션이 안 떴어")
    except Exception as exc:
        mb._log(f"renew {ref}: 새 세션 실패 — 옛 세션으로 받음: {str(exc)[:300]}")
        _update_session(rec, **back)
        got_it = via_ptr = False
        try:
            if ms.tmux_alive(name):
                via_ptr = True
                got_it = _typed_line(rec, first or _pointer_line(ch, ",".join(ids)))      # 아직 안 내렸다 — 옛 세션 입력창에 한 줄
            else:
                st, fl = mw._start_with_launch_env(ref, sd, plain)                              # 옛 대화를 resume 해 그 글을 그대로
                got_it = bool(st) or ms.tmux_alive(name)
                if not got_it:
                    mb._log(f"renew {ref}: 옛 세션 폴백도 못 띄움 {(fl[0] if fl else '')[:300]}")
        except Exception as exc2:
            mb._log(f"renew {ref}: 옛 세션 폴백도 실패 {str(exc2)[:300]}")
        if got_it:
            mw._save_woke(sd, at=now, ok=True, delivered=list(ids) if (via_ptr or first or not msgs) else done)
            mw._spawn_settle(ch, marked, time.time())
            _notice(dc, sd, ch, RENEW_FAIL_NOTICE, False, now)
        else:
            mw._save_woke(sd, at=now, ok=False, why=str(exc)[:300])
            _notice(dc, sd, ch, RENEW_LOST_NOTICE, True, now)
        return "fell-back" if got_it else "failed:" + str(exc)[:200]
    try:
        past = [x for x in (rec.get("pastSessions") or []) if isinstance(x, dict)]
        if old_sid and old_sid != new_sid:
            past.append({"sessionId": old_sid, "endedAt": now, "mid": mid})
        _update_session(rec, pastSessions=past[-PAST_SESSIONS_KEEP:])
        ev = {"ts": now, "type": "new-session", "from": ref, "old": old_sid, "new": new_sid, "mid": mid, "ch": ch,
              "text": (first or "\n".join(str(m.get("content") or "") for m in msgs))[:2000],      # Plane 지시 카드 제목·본문용
              "why": why or ("옛 지시의 포럼 글" if target_sid else "새 지시")}
        if picked:                  # 어느 계정으로 왜 — 실제로 뜬 계정(account-running)을 적는다. why 는 위에서 이미 쓰는 이름이라 routeWhy
            ev.update(engine="claude", account=mac.account_label(mac._read_name(sd / "account-running") or picked[2]), routeWhy=picked[0])
        mrs.append_room_event(mst.marina_home(), ev)
        if picked and picked[0] == "all-busy":       # 클로드 계정이 다 찼을 수 있다 — 세션은 이미 떴으니 코덱스로 할지 묻기(진짜 다 찼을 때만, 실패는 로그)
            import marina_discord_ask as mda
            mda.route_ask(sd, ch, ref, first=text, sid=new_sid, mid=mid)
        mw._save_woke(sd, at=now, ok=True, delivered=done)
        mw._spawn_settle(ch, marked, time.time())
        mb._log(f"renew {ref}: {old_sid[:8]} → {new_sid[:8]}")
    except Exception as exc:
        mb._log(f"renew {ref}: 뒷정리 오류(새 세션은 떴다) {type(exc).__name__}: {str(exc)[:200]}")
    return "renewed"
