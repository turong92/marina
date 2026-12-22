"""활동 훅 — 도구 쓰는 중 표시·진행 스레드 입양·대시보드 신호"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_engine_claude_transcript as mect
import marina_journal as mj
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import marina_room_store as mst
import marina_room_rules as mru


_TEST_CMD = re.compile(r"\b(pytest|run-affected|test-[\w-]+\.sh|npm (run )?test|gradlew\b.*\btest|jest|vitest|go test|cargo test)")


def tool_activity(tool: str, inp: dict[str, Any]) -> tuple[str, str, str]:
    """도구 → (이모지, 하는 일, 짧은 대상)."""
    inp = inp if isinstance(inp, dict) else {}
    base = lambda p: Path(str(p or "")).name
    if tool == "Read":
        return "📖", "파일 읽는 중", base(inp.get("file_path"))
    if tool in ("Glob", "Grep"):
        return "🔍", "찾는 중", str(inp.get("pattern") or "")[:40]
    if tool in ("Edit", "Write", "NotebookEdit"):
        return "✏️", "코드 고치는 중", base(inp.get("file_path") or inp.get("notebook_path"))
    if tool == "Bash":
        cmd = str(inp.get("command") or "")
        what = str(inp.get("description") or "")[:60]     # 명령 원문엔 비밀값이 섞일 수 있다 — 설명만(리뷰 5)
        return ("🧪", "테스트 중", what) if _TEST_CMD.search(cmd) else ("🔧", "명령 실행 중", what)
    if tool in ("WebFetch", "WebSearch"):
        url = str(inp.get("url") or "")
        return "🌐", "웹 보는 중", urllib.parse.urlsplit(url).hostname or str(inp.get("query") or "")[:40]
    if tool in ("Agent", "Task"):
        return "🤖", "하위 작업 맡김", str(inp.get("description") or "")[:40]
    if tool.startswith("mcp__plugin_discord_discord__") or tool == mru._MARINA_REPLY:
        return "💬", "답장 쓰는 중", ""
    return "⚙️", "작업 중", tool.replace("mcp__", "")[:40]


def dashboard_signal_path() -> Path:
    import marina_session as ms
    return mst.marina_home() / "discord-dirty"


def dashboard_signal() -> None:
    """#상태 대시보드에 '바로 다시 그려' 신호(턴 시작·끝, 세션 켜짐·꺼짐). 봇이 없으면 아무도 안 읽는다."""
    try:
        dashboard_signal_path().touch()
    except OSError:
        pass


def _activity_state(sdir: Path) -> dict[str, Any]:
    try:
        d = json.loads((sdir / "activity.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def hook_activity(payload: dict[str, Any], min_gap: float = 5.0) -> None:
    """PreToolUse(모든 도구, 5초 간격): '입력 중…' + 지시 메시지 반응을 도구 종류로 교체 +
    진행 스레드가 있으면 상태 줄 하나를 고쳐 쓴다. Claude 가 아니라 훅이 하므로 토큰 0."""
    import marina_hooks_stop as mhs
    import marina_hooks_turn as mht
    import marina_session as ms
    if mht.is_keep_prompt(str(payload.get("prompt") or "")):
        return                                      # 캐시 유지 글·컴팩트 — 방에 '입력 중…'·반응·추천 지우기를 하지 않는다
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    s = next((x for x in ms.load_sessions() if sdir and x.get("stateDir") == sdir), None)
    if not s or not s.get("channelId"):
        return
    sd, ch = Path(sdir), str(s["channelId"])
    import fcntl
    if payload.get("hook_event_name") == "UserPromptSubmit":
        lockf = mhs._wait_lock(sd / "activity.lock")        # 받은 순간 👀 는 버리지 않는다(리뷰 B-M2)
        if lockf is None:
            return
    else:
        lockf = open(sd / "activity.lock", "w")
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)   # 병렬 도구 호출 — 하나만 지나간다(리뷰 2)
        except OSError:
            lockf.close()
            return
    try:
        _hook_activity_locked(payload, s, sd, ch, min_gap)
    finally:
        lockf.close()


def _mark(dc: "Discord", ch: str, st: dict[str, Any], mid: str, emoji: str) -> None:
    """반응을 달고 activity.json 에 적어 둔다 — 떼는 쪽(턴 끝·정지)은 추론하지 않고 적힌 것을 그대로 뗀다(리뷰 B-I1~I4)."""
    import marina_session as ms
    marked = st.setdefault("marked", {})
    if emoji in marked.get(mid, []):
        return
    target = mj.dc_id(mid)
    if not target:                # 앱에서 온 지시의 디코 글이 아직 없다 — 다음 진행 때 다시
        return
    try:
        dc.add_reaction(ch, target, emoji)
    except mst.SessionError:
        return
    marked.setdefault(mid, []).append(emoji)
    st.setdefault("chans", {})[mid] = str(ch)                 # 스레드 글이면 그 스레드 — 뗄 때 짐작하지 않게
    ever = st.setdefault("ever", {}).setdefault(mid, [])      # 턴 끝이 못 떼고 지나간 것도 다음 턴 끝이 치우게
    if emoji not in ever:
        ever.append(emoji)


def _unmark(dc: "Discord", ch: str, st: dict[str, Any], mid: str, emoji: str, ever: bool = False) -> None:
    """ever=True 면 장부에 '지금 달려 있다'고 안 적혀 있어도 뗀다(밀린 것 치우기 — 없으면 Discord 가 조용히 넘긴다)."""
    import marina_session as ms
    marked = st.setdefault("marked", {})
    if emoji not in marked.get(mid, []) and not ever:
        return
    try:
        dc.remove_reaction(ch, mj.dc_id(mid) or mid, emoji)
    except mst.SessionError:
        pass
    if emoji in marked.get(mid, []):
        marked[mid].remove(emoji)
    if mid in marked and not marked[mid]:
        marked.pop(mid)


def clear_marks(dc: "Discord", ch: str, st: dict[str, Any]) -> None:
    """진행 표시를 뗀다(달았던 채널에서 — 스레드 글이면 그 스레드) — 지금 달려 있다고 적힌 것(`marked`)뿐 아니라 **이 지시에 한 번이라도 달았던 것**(`ever`)까지.
    턴 끝 훅이 떼기 전에 빠져나간 턴이 있으면 그 지시엔 표시가 남는데, 그 뒤엔 새 지시가 마지막이 되어
    아무도 옛 지시를 다시 보지 않는다(2026-10-17 #daeun 에 🛑·💬 가 남았다). `ever` 는 성공적으로 뗀 뒤에만
    비우므로 다음 턴 끝이 밀린 것까지 치운다. 이모지 이름으로 짐작하지 않으니 세션이 `react` 로 단 반응은 안 건드린다."""
    import marina_session as ms
    everything = st.get("ever") or {}
    chans = st.get("chans") or {}
    for mid in list({**(st.get("marked") or {}), **everything}):
        for e in list(dict.fromkeys(list((st.get("marked") or {}).get(mid) or []) + list(everything.get(mid) or []))):
            ms._unmark(dc, str(chans.get(mid) or ch), st, mid, e, ever=True)
    st["marked"] = {}
    st["ever"] = {}
    st["chans"] = {}
    st.pop("emoji", None)


def _stopped_after(sd: Path, at: float) -> bool:
    try:
        return at < float((sd / "stopped-at").read_text())
    except (OSError, ValueError):
        return False


_THREAD_TYPES = (10, 11, 12)        # 공지·공개·비공개 스레드


ADOPT_PER_TURN = 1                  # 한 턴에 물어보는 모르는 채널 수 — 훅 예산(10초)을 지킨다


def adopt_prompt_threads(rec: dict[str, Any], sd: Path, prompt: str, chans: set[str]) -> set[str]:
    """넘겨받은 글에 모르는 chat_id 가 있으면 Discord 에 물어 **이 방 채널의 자식 스레드인 것만** 장부에 적는다.
    사람이 방에서 직접 만든 스레드는 봇이 장부에 적기 전에 훅이 먼저 돌 수 있어 첫 글에 표시가 안 붙었다(리뷰 I-C).
    태그의 chat_id 를 그냥 믿으면 안 된다 — 방 사람이 메시지 본문에 가짜 <channel …> 을 적어 넣으면
    마리나가 엉뚱한 채널에 반응·'입력 중…' 을 쏘게 된다. 그래서 부모를 Discord 에 확인한다."""
    import marina_room_threads as mth
    import marina_session as ms
    ch = str(rec.get("channelId") or "")
    # 가장 최근 태그부터 — 사전순으로 고르면 방 사람이 본문에 적은 가짜 chat_id("1","2")가 앞서서
    # 진짜 새 스레드가 창 밖으로 밀린다(리뷰 I-2)
    order = list(dict.fromkeys(m.group(1) for m in mth._CHANNEL_TAG.finditer(prompt or "")))
    unknown = [c for c in reversed(order) if c not in chans][:ADOPT_PER_TURN]
    got: set[str] = set()
    for cid in unknown:
        try:
            info = ms.Discord(mst.read_token(ms.load_config()))._req("GET", f"/channels/{cid}")
        except mst.SessionError:
            continue
        if str(info.get("parent_id") or "") == ch and int(info.get("type") or 0) in _THREAD_TYPES:
            mth.remember_room_thread(sd, cid)
            got.add(str(cid))
    return got


ASK_MAX = 60


def _ask_line(prompt: str, mid: str) -> str:
    """받은 글에서 그 메시지 본문의 첫 줄(#상태 작업 중 줄에 '무슨 지시인지'로) — 못 찾으면 빈 문자열."""
    m = re.search(r'message_id=\\?"' + re.escape(mid) + r'\\?"[^>]*>(.*?)</channel>', prompt, re.S)
    line = next((x.strip() for x in (m.group(1) if m else "").splitlines() if x.strip()), "")
    return line if len(line) <= ASK_MAX else line[:ASK_MAX - 1] + "…"


_LAST_MID = re.compile(r'message_id=\\?"(\d+)\\?"')


def _activity_fresh(payload: dict[str, Any], min_gap: float = 5.0) -> bool:
    """도구 호출마다 뜨는 hook-typing 이 떼어 낼 프로세스(python 하나 더)를 띄울 필요가 없는가 — 방금(5초 안) 같은 지시에 표시했으면.
    새 지시(UserPromptSubmit)와 도구 중간에 끼어든 글(기록 끝의 마지막 message_id 가 표시한 것과 다름)은 늘 띄운다(2026-11-09 점검)."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    if not sdir or payload.get("hook_event_name") == "UserPromptSubmit":
        return False
    sd = Path(sdir)
    try:
        if time.time() - (sd / "activity-at").stat().st_mtime >= min_gap:
            return False
        with open(str(payload.get("transcript_path") or "/nonexistent"), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 65536))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    mids = _LAST_MID.findall(tail)
    return bool(mids) and mids[-1] == str(_activity_state(sd).get("mid") or "")


def _hook_activity_locked(payload: dict[str, Any], s: dict[str, Any], sd: Path, ch: str, min_gap: float) -> None:
    import marina_room_threads as mth
    import marina_hooks_turn as mht
    import marina_session as ms
    at = float(payload.get("_at") or time.time())
    if _stopped_after(sd, at):      # 턴이 끝나기 전에 떠난 훅이 늦게 도착했다 — 끝난 지시에 다시 달지 않는다(실사용)
        return
    prompt = payload.get("hook_event_name") == "UserPromptSubmit"
    # 앱(원격 조작)·터미널에서 직접 들어온 턴은 방에 아무 표시도 하지 않는다 — 그러지 않으면 아무도 말 안 걸었는데
    # '입력 중…' 이 뜨고, 지난 지시에 🛑·도구 이모지가 다시 달린다(방 사람에겐 비서가 혼자 움직이는 것으로 보인다)
    if not prompt and ms._turn_from_terminal(Path(str(payload.get("transcript_path") or "/nonexistent")), mth.room_chans(s)):
        return
    if prompt:
        mht.clear_suggest(sd, ch, ms.Discord(mst.read_token(ms.load_config())))    # 새 지시 — 지난 추천 버튼은 바로 뗀다
        if (sd / "question.json").exists():                          # 취소돼 PostToolUse 가 안 온 질문도 정리(리뷰 C2)
            import marina_discord_ask
            qst = marina_discord_ask._load(sd)
            # 질문 훅이 아직 답을 기다리면 그대로 둔다 — 질문 대기 중 줄 선 다른 방 글도 이 훅을 부른다.
            # 지우면 훅이 물러나 방은 선택창에서, 형은 '지나간 질문'만 보며 멈춘다(12-16 뽀찌·12-21 PM 방)
            if not (qst and marina_discord_ask.hook_alive(qst)):
                marina_discord_ask.done(sd, ch, "지나간 질문")
    chans = mth.room_chans(s)
    tr = Path(str(payload.get("transcript_path") or "/nonexistent"))
    pairs = mect.inbound_pairs(tr, chans)
    if prompt:      # 막 받은 메시지는 아직 기록에 없을 수 있다 — 넘겨받은 글에서 직접 읽는다
        text = str(payload.get("prompt") or "")
        def tags() -> list[tuple[str, str]]:
            return [(m.group(2), m.group(1)) for m in mth._CHANNEL_TAG.finditer(text) if m.group(1) in chans]
        tagged = tags()
        if not tagged:
            # 이 방 글이 하나도 없다 — 사람이 방에서 직접 만든 스레드의 첫 글일 수 있다(봇이 장부에 적기 전).
            # 아는 글이 있을 때는 묻지 않는다: 훅 예산(10초)을 모르는 채널 확인에 뺏기면 그 턴 표시가 다 사라진다(리뷰 I-1)
            new = adopt_prompt_threads(s, sd, text, chans)
            if new:
                chans |= new
                pairs, tagged = mect.inbound_pairs(tr, chans), tags()
        if not tagged or mth.slash_command(text, chans):
            return      # 터미널에서 친 말(옛 메시지에 표시 안 함, 리뷰 B-M3) · /compact(마리나가 🗜️ 로 따로 표시)
        known = {m for m, _ in pairs}
        pairs += [t for t in dict.fromkeys(tagged) if t[0] not in known]
    ids = [m for m, _ in pairs]
    where = dict(pairs)            # 메시지 → 그 글이 있는 채널(스레드면 그 스레드). 반응은 거기에 단다
    mid = ids[-1] if ids else ""
    st = _activity_state(sd)
    stamp = sd / "activity-at"
    try:   # 같은 지시면 5초 간격. 새 지시(끼어든 메시지 포함)는 바로(리뷰 B-M1)
        if not prompt and str(st.get("mid") or "") == mid and time.time() - stamp.stat().st_mtime < min_gap:
            return
    except OSError:
        pass
    stamp.touch()
    dc = ms.Discord(mst.read_token(ms.load_config()))

    def cof(m: str) -> str:      # 그 글이 있는 채널 — 이번 턴에 읽은 것, 없으면 지난번에 적어 둔 것
        return str(where.get(m) or (st.get("chans") or {}).get(m) or ch)
    try:
        dc._req("POST", f"/channels/{cof(mid) if mid else ch}/typing")
    except mst.SessionError:
        pass
    if not mid:
        return
    try:
        acked = (sd / "acked").read_text().strip()
    except OSError:
        acked = ""
    fresh = ids[ids.index(acked) + 1:] if acked in ids else [mid]
    emoji, label, what = ("👀", "받음", "") if prompt else \
        tool_activity(str(payload.get("tool_name") or ""), payload.get("tool_input") or {})
    if st.get("mid") != mid:
        old = str(st.get("mid") or "")
        if old:        # 끼어든 새 지시 — 이전 지시는 '받음'(👀)으로 돌리고, 정지 버튼은 지금 지시에만(리뷰 3·B-I1)
            ms._unmark(dc, cof(old), st, old, str(st.get("emoji") or ""))
            ms._unmark(dc, cof(old), st, old, "🛑")
            if old in fresh:
                _mark(dc, cof(old), st, old, "👀")
        for m in fresh[:-1]:                        # 한 번에 읽은 앞 메시지들도 '받음'
            if not (st.get("marked") or {}).get(m):
                _mark(dc, cof(m), st, m, "👀")
        st.update(mid=mid, since=time.time(), ask=_ask_line(str(payload.get("prompt") or ""), mid) if prompt else "")
        st.pop("emoji", None)
        st.pop("doing", None)
        ms.dashboard_signal()
    if not prompt:     # #상태 작업 중 줄의 '지금 하는 일'
        st["doing"] = f"{emoji} {label}" + (f" — {what}" if what else "")
    _mark(dc, cof(mid), st, mid, "🛑")             # 누르면 봇이 이 세션에 Esc(봇 1단계). 턴 끝에 뗀다
    if st.get("emoji") != emoji:
        _mark(dc, cof(mid), st, mid, emoji)
        for o in {str(st.get("emoji") or ""), "👀"} - {"", emoji}:
            ms._unmark(dc, cof(mid), st, mid, o)
        st["emoji"] = emoji
    try:
        tid = json.loads((sd / "threads.json").read_text(encoding="utf-8")).get(mid)
    except (OSError, ValueError):
        tid = None
    if tid:
        mins = int((time.time() - float(st.get("since") or time.time())) // 60)
        line = f"{emoji} {label}" + (f" — {what}" if what else "") + (f" · {mins}분째" if mins else "")
        try:
            if st.get("status_tid") == tid and st.get("status_msg"):
                dc._req("PATCH", f"/channels/{tid}/messages/{st['status_msg']}",
                        {"content": line, "allowed_mentions": {"parse": []}})
            else:
                r = dc._req("POST", f"/channels/{tid}/messages",
                            {"content": line, "flags": 4096, "allowed_mentions": {"parse": []}})
                st.update(status_tid=tid, status_msg=str(r.get("id") or ""))
        except mst.SessionError:
            pass
    if _stopped_after(sd, at):
        # 잠금을 오래 쥔 사이 턴 끝·정지가 잠금 없이 정리했다 — 방금 단 것을 되돌린다(리뷰 B-I3)
        clear_marks(dc, ch, st)
    mst._write_json(sd / "activity.json", st)


def cli_hook_typing(a: Any) -> int:       # marina session hook-typing — marina_session.main 이 부른다
    # 표시용 — 도구 실행을 기다리게 하지 않는다: 입력만 넘기고 떼어 낸 프로세스가 Discord 를 부른다(리뷰 1)
    import marina_session as ms
    try:
        try:
            pl = dict(json.loads(sys.stdin.read() or "{}"), _at=time.time())
        except (ValueError, TypeError):
            pl = {}
        data = json.dumps(pl)
        if pl and _activity_fresh(pl):
            return 0
        p = subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "hook-activity-run"],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        p.stdin.write(data.encode())
        p.stdin.close()
    except Exception:
        pass
    return 0
