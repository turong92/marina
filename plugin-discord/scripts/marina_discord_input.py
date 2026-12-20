"""봇의 보기·끼어들기·say·추천·끼어든 글 풀기·터미널 끝 알림 (marina_discord_bot 에서 뗌, 엔진 나누기 E6-5)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import json
import marina_board_agents
import marina_discord_panes
import marina_discord_roles
import marina_discord_slash
import marina_engine
import marina_engine_claude
import marina_session as ms
import os
import re
import time
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth


def _words_line(text: str) -> str:
    """에이전트 마지막 말 → 첫 줄 한 줄 140자. 목록 기호·굵게·백틱은 풀고, 번역하지 않는다."""
    for ln in str(text).splitlines():
        ln = re.sub(r"^[\s>#*+\-•]+", "", ln).replace("**", "").replace("`", "")
        ln = " ".join(ln.split())
        if ln:
            return ln[:139] + "…" if len(ln) > 140 else ln
    return ""


_PANE_TAIL = re.compile(r"\s+(?:(\d+)m\s*)?\d+s\s*·.*$")


def _pane_now(text: str) -> str:
    """화면 상태 문구 끝의 '11m 30s · ↓ 194.7k tokens' 는 '· 11분' 으로 줄인다(초 단위만이면 뗀다)."""
    m = _PANE_TAIL.search(text)
    return text if not m else text[:m.start()] + (f" · {m.group(1)}분" if m.group(1) else "")


def _view_agents(tr: Path, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """[보기] 표시용 — 같은 에이전트는 한 번만. 화면 아래 팀 목록 줄('pane')은 기록의 에이전트와 같은 이름·같은 역할·같은 설명이면
    그 항목에 합친다(항목의 "now" = 화면 상태 문구) — 같은 역할이 여럿이면 순서대로 짝짓는다. 짝이 없는 줄만 남는다.
    개수 판정(live_tasks 를 쓰는 #상태·restart_blockers)은 이 목록을 안 쓴다 — 표시만 합친다."""
    def norm(x: str) -> str:
        return " ".join(str(x).split())
    recs = [t for t in tasks if not t.get("pane") and t["kind"] == "agent"]
    for t in recs:
        try:
            meta = json.loads((tr.parent / tr.stem / "subagents" / f"agent-{t['id']}.meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        t["name"] = str(t.get("name") or meta.get("name") or "")
        t["role"] = str(t.get("role") or meta.get("customAgentType") or meta.get("agentType") or "")
    free = list(recs)
    out = []
    for t in tasks:
        if not t.get("pane"):
            out.append(t)
            continue
        pair = next((r for r in free if r["name"] == t["id"]), None) or next((r for r in free if norm(r["desc"]) == norm(t["desc"])), None) \
            or next((r for r in free if r["role"] == t["id"]), None)      # 이름 → 설명 → 역할 — 같은 역할이 여럿일 때 엉뚱한 항목에 붙는 걸 줄인다
        if pair:
            free.remove(pair)
            pair["now"] = t["desc"]
        else:
            out.append(t)
    return out


def view(channel: str, user: str) -> str:
    """[보기]: 뒤에서 도는 셸의 출력 끝·에이전트의 마지막 말. 응답은 공개(#상태 채널을 보는 사람 누구나 — bot.ts 가 deferReply 를 공개로 한다).
    명령 원문은 안 보낸다(설명만)."""
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    if not mb._allowed(rec, channel, user, mb._dc(ms.load_config())):
        return "볼 권한이 없어"
    tr = mb._session_transcript(rec)
    tasks = _view_agents(tr, marina_board_agents.live_tasks(rec)) if tr else []
    if not tasks or not tr:
        return "지금 뒤에서 도는 일은 없어"
    parts = []
    budget = max(120, 1800 // len(tasks))
    titles = [mb._clean(t["id"] if t.get("pane") else (t["desc"] or t["id"])).strip()[:80] for t in tasks]
    for t, title in zip(tasks[:12], titles):
        if t["kind"] == "agent" and titles.count(title) > 1:
            title += " #" + marina_discord_roles._agent_tag(t["id"], str(t.get("name") or ""))      # 같은 설명으로 둘 띄움 — 진행 줄과 같은 꼬리표
        head = f"{'⏳' if t['kind'] == 'shell' else '🤖'} **{title}**"
        room = max(40, budget - len(head) - 12)
        if t["kind"] == "agent" and not t.get("pane") and t.get("now"):
            room = max(40, room - len(f"\n지금: {mb._clean(_pane_now(t['now']))}"))      # 지금: 줄도 예산에 넣는다
        if t["kind"] == "shell":
            p = marina_board_agents._task_output(tr, t["id"])
            try:
                tail = mb._clean(p.read_bytes()[-4000:].decode("utf-8", "replace")) if p else ""
            except OSError:
                tail = ""
            body = "\n".join(tail.rstrip().splitlines()[-8:])[-room:].replace("```", "ʼʼʼ")
            parts.append(head + ("\n```\n" + body + "\n```" if body else "\n-# 출력 없음"))
        elif t.get("pane"):
            parts.append(head + (f"\n지금: {mb._clean(_pane_now(t['desc']))}" if t["desc"] else "\n-# 아직 말 없음"))
        else:
            words = mb._clean(_words_line(marina_board_agents._agent_last_words(tr, t["id"])))[:room]
            now = f"\n지금: {mb._clean(_pane_now(t['now']))}" if t.get("now") else ""
            parts.append(head + now + ("\n" + words if words else ("" if now else "\n-# 아직 말 없음")))
    if len(parts) == len(tasks) and len("\n".join(parts)) <= 1900:
        return "\n".join(parts)
    out, shown, cap = "", 0, 1900 - 16          # 16 = 맨 끝 "… 외 N개" 줄 자리
    for part in parts:                 # 조각 단위로 자른다 — 코드 펜스가 중간에 끊기지 않게(리뷰 M2)
        if len(out) + len(part) + 1 > cap:
            break
        out += ("\n" if out else "") + part
        shown += 1
    if not out:
        out, shown = parts[0][:cap], 1
    return out + f"\n… 외 {len(tasks) - shown}개"


def interrupt(channel: str, user: str, message: str) -> str:
    """🛑 → 그 세션에 Esc. 대상 지시 = 기록의 마지막 메시지(누른 메시지가 스레드 상태 줄·옛 메시지여도, 리뷰 I3).
    진행 훅과 같은 잠금 안에서 한다 — 떼자마자 진행 훅이 다시 달거나, 두 번 눌려 Esc 가 두 번 가지 않게(리뷰 I2·I4)."""
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    dc = mb._dc(ms.load_config())
    if not mb._allowed(rec, channel, user, dc):
        return "멈출 권한이 없어"
    lockf = ms._wait_lock(sd / "activity.lock", timeout=3.0)
    try:
        alive, busy = mb._room_busy(rec)
        if not busy and not (sd / "question.json").exists():     # 질문 기다리는 중에도 멈출 수 있게
            return "지금 쉬고 있어"
        tr = mb._session_transcript(rec)
        ids = ms.inbound_messages(tr, mth.room_chans(rec)) if tr else []
        mid = ids[-1] if ids else ""
        mark = sd / "interrupted"
        try:
            last_mid, last_at = mark.read_text().split()
            if last_mid == mid and time.time() - float(last_at) < 10:
                return "이미 멈췄어"
        except (OSError, ValueError):
            pass
        ms.tmux_leave_mode(str(rec["tmux"]))        # 보기 모드면 Esc 가 보기 모드만 끈다
        ms._tmux("send-keys", "-t", str(rec["tmux"]), "Escape")
        if sd.is_dir():
            mark.write_text(f"{mid} {time.time()}\n")
        # Esc 로 끝난 턴엔 Stop 훅이 안 돈다 — 턴 끝과 같은 정리(달아 둔 표시 전부 떼기·끝 표시 전진)를 여기서(리뷰 B-I2)
        # 멈춤 표시를 달 채널 — 스레드 지시였으면 그 스레드(_clear_locked 가 장부를 비우기 전에 읽는다)
        och = str((ms._activity_state(sd).get("chans") or {}).get(mid) or channel) if mid else str(channel)
        ms._clear_locked(rec, sd, dc, ids)
        marina_discord_slash.clear_perms(sd, str(channel))                 # 기다리던 권한 요청 버튼도
        if (sd / "question.json").exists():          # 질문 중에 멈췄으면 그 질문 메시지도 정리
            import marina_discord_ask
            marina_discord_ask.done(sd, str(channel), "멈춤")
        if mid:
            try:
                dc.add_reaction(och, mid, "⏹️")
            except mst.SessionError:
                pass
    finally:
        if lockf:
            lockf.close()
    mb.mark_dirty()
    return "멈췄어"


_DIM = re.compile(r"\x1b\[2m.*?(?:\x1b\[(?:22|0)?m|$)")


def _input_empty_text(line: str) -> bool:
    """입력창 줄(❯)이 비었나. 흐린 글씨(다음 입력 추천)는 빈 것으로 본다. '❯ 1. Yes' 같은 선택·권한 창은 아니다."""
    import marina_discord_bot as mb
    t = mb._ANSI.sub("", _DIM.sub("", line))
    i = t.find("❯")
    return i >= 0 and not t[i + 1:].strip()


def _input_empty(tmux: str) -> bool:
    import marina_discord_bot as mb
    lines = (ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or "").rstrip().splitlines()
    box = [ln for ln in lines if "❯" in mb._ANSI.sub("", ln)]
    return bool(box) and _input_empty_text(box[-1])


_GHOST = re.compile(r"❯[\s\xa0]*\x1b\[2m(.*?)(?:\x1b\[(?:22|0)?m|$)")


SAY_PREFIX = "marina-say:"


SUGGEST_MARK = "[Discord 추천 버튼] "


def ghost_text(line: str) -> str:
    """입력창의 흐린 글씨(ESC[2m) = Claude Code 의 다음 입력 추천(실측). 흐리지 않은 글은 쓰던 초안이라 아니다."""
    import marina_discord_bot as mb
    m = _GHOST.search(line)
    return mb._ANSI.sub("", m.group(1)).strip() if m else ""


def run_suggest(tmux: str, channel: str, msg: str, settle: float = 6.0, started: float | None = None) -> None:
    """턴 끝: 추천이 뜰 틈을 두고 입력창을 읽어, 있으면 마지막 답장에 [▶ 추천] 버튼을 단다.
    그 사이 새 지시가 와서 지웠으면(suggest-cleared-at) 단 것을 되돌린다(리뷰 I4)."""
    import marina_discord_bot as mb
    started = time.time() if started is None else started
    time.sleep(settle)
    if not ms.tmux_alive(tmux):
        return
    lines = (ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or "").rstrip().splitlines()
    box = [ln for ln in lines if "❯" in mb._ANSI.sub("", ln)]
    text = ghost_text(box[-1]) if box else ""
    rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(channel)), None)
    if not text or not rec or not rec.get("stateDir"):
        return
    sd = Path(str(rec["stateDir"]))
    def cleared() -> bool:
        try:
            return float((sd / "suggest-cleared-at").read_text()) > started
        except (OSError, ValueError):
            return False
    if cleared() or marina_engine_claude._pane_busy(tmux)[1]:
        return
    dc = mb._dc(ms.load_config())
    try:
        dc._req("PATCH", f"/channels/{channel}/messages/{msg}", {"components": [{"type": 1, "components": [
            {"type": 2, "style": 1, "label": ("▶ " + text)[:80], "custom_id": SAY_PREFIX + str(channel)}]}]})
    except mst.SessionError:
        return
    mst._write_json(sd / "suggest.json", {"text": text, "msg": str(msg)})
    if cleared():
        ms.clear_suggest(sd, str(channel), dc)


SLEEPING_TEXT = "이 방은 잠들어 있어 — 글을 쓰면 깨어나"


def _term_rec(channel: str) -> "dict[str, Any] | None":
    """터미널을 요청한 개발 세션 기록 — 모르는 채널(지워진 방)·채팅 세션이면 None(ask_terminal 은 개발 세션 전용)."""
    rec = next((x for x in ms.load_sessions() if channel and str(x.get("channelId")) == channel), None)
    return None if not rec or rec.get("kind") in mru.CHAT_KINDS else rec


def notify_term_done(token: str, data: dict) -> None:
    """ask_terminal 로 넘긴 명령이 끝났다 — 켜진 세션엔 **내용 없는** 고정 문구만 입력창에(턴 중이면 기다렸다 친다), 꺼진 방은 깨우지 않고
    채널에 조용한 한 줄. 화면은 사람이 페이지에서 넘길 때만 간다(share_term_screen). 채널 POST 가 429 아닌 4xx 로 실패하면 다시 해도 같으니 닫는다."""
    import marina_discord_bot as mb
    channel = str(data.get("channel") or "")
    rec = _term_rec(channel)
    if not rec:
        return
    if ms.tmux_alive(str(rec.get("tmux") or "")):
        mb._spawn_type(str(rec["tmux"]), TERM_DONE_TEXT, channel, "")
        return
    try:
        mb._dc(ms.load_config())._req("POST", f"/channels/{channel}/messages",
                                   {"content": TERM_DONE_LINE, "flags": 4096, "allowed_mentions": {"parse": []}})
    except mst.DiscordError as exc:
        if exc.code == 429 or exc.code >= 500:
            raise
        mb._log(f"term done: 꺼진 방 알림을 못 올려 닫음({exc.code})")


def share_term_screen(token: str) -> dict[str, Any]:
    """페이지의 [화면 끝 40줄을 세션에 넘기기] — 호출 쪽(서버)이 쿠키 주인·Origin 을 이미 확인했다.
    끝 40줄을 `[보기]` 와 같은 비밀 가림으로 <상태 폴더>/term-last-<tmux id>.txt(0600)에 쓰고 세션에 두 번째 고정 문구를 친다.
    돌려줌: {"ok": True} | {"ok": False, "reason": "asleep"(세션 꺼짐) | "failed"}."""
    import marina_discord_bot as mb
    import marina_termbridge as tb
    data = tb._load(token) or {}
    rec = _term_rec(str(data.get("channel") or ""))
    if not rec or not rec.get("stateDir"):
        return {"ok": False, "reason": "failed"}
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return {"ok": False, "reason": "asleep"}
    dest = Path(str(rec["stateDir"])) / f"term-last-{str(data['tmux']).removeprefix('term-')}.txt"
    if not _TERM_PATH_RE.fullmatch(str(dest)):          # 허용 밖 문자가 든 경로는 입력창에 치지 않는다
        return {"ok": False, "reason": "failed"}
    if not tb.save_tail(token, dest, clean=mst.clean_output):
        return {"ok": False, "reason": "failed"}
    mb._spawn_type(str(rec["tmux"]), f"{TERM_SHARE_PRE}{dest}{TERM_SHARE_POST}", str(data["channel"]), "")
    return {"ok": True}


def say(channel: str, user: str, message: str = "") -> str:
    """[▶ 추천] 누름: 한 번만. 허용 명령은 그대로, 글은 '[Discord 추천 버튼]' 을 붙여 입력창에(답은 Discord 로 — 규칙).
    누른 버튼이 지금 추천의 메시지가 아니면(남은 옛 버튼) 치지 않고 그 버튼을 뗀다(리뷰 I3)."""
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    dc = mb._dc(ms.load_config())
    if not mb._allowed(rec, channel, user, dc):
        return "누를 권한이 없어"
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return SLEEPING_TEXT
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        sug = json.loads((sd / "suggest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sug = {}
    if message and str(sug.get("msg") or "") != str(message):
        try:
            dc._req("PATCH", f"/channels/{channel}/messages/{message}", {"components": []})
        except mst.SessionError:
            pass
        return "지난 추천이라 뗐어" if sug else "지금 누를 추천이 없어"
    claim = sd / f"suggest.json.{os.getpid()}.{time.time_ns()}"
    try:
        os.rename(sd / "suggest.json", claim)      # 먼저 가져간 쪽만 친다 — 두 번 눌러도 한 번(리뷰 I5)
    except OSError:
        return "지금 누를 추천이 없어"
    try:
        sug = json.loads(claim.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sug = {}
    finally:
        claim.unlink(missing_ok=True)
    text = str(sug.get("text") or "")
    # 누른 게 채널에 남게 — 버튼을 '✓ 보냄: …' 회색(못 누름)으로 바꾼다(실사용: 비밀 답장만 떠서 뭘 보냈는지 몰랐다)
    try:
        dc._req("PATCH", f"/channels/{channel}/messages/{sug.get('msg')}", {"components": [{"type": 1, "components": [
            {"type": 2, "style": 2, "label": ("✓ 보냄: " + text)[:80], "custom_id": "marina-said", "disabled": True}]}]} if text
            else {"components": []})
    except mst.SessionError:
        pass
    if not text:
        return "지금 누를 추천이 없어"
    # 봇 답장엔 진행 반응을 달지 않는다(✅ 없음 결정과 맞춤, 리뷰 M5)
    mb._spawn_type(str(rec.get("tmux") or ""), text if mth.slash_allowed(text) else SUGGEST_MARK + text, str(channel), "",
                str(sug.get("msg") or ""))
    return "입력할게"


# 터미널 끝 알림은 내용 없는 고정 문구 — 화면(prod 조회 결과·토큰이 있을 수 있다)은 사람이 넘길 때만 세션에 간다
TERM_DONE_TEXT = "[마리나] 터미널에서 넘긴 명령이 끝났어 — 결과는 형이 넘겨 주거나 말해 줄 때까지 기다려."


TERM_SHARE_PRE = "[마리나] 형이 터미널 화면을 넘겼어: "


TERM_SHARE_POST = " — 읽고 이어서 해. 내용을 Discord 에 그대로 옮기지 마."


TERM_SHARE_RE = re.compile(re.escape(TERM_SHARE_PRE) + r"(/[A-Za-z0-9._/-]+/term-last-[0-9a-f]+\.txt)" + re.escape(TERM_SHARE_POST))


_TERM_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]+/term-last-[0-9a-f]+\.txt")


TERM_DONE_LINE = "🖥️ 터미널 명령이 끝났어"


TERM_WATCH_EVERY = 5.0


def _room_send_lost(channel: str, text: str) -> None:
    import marina_discord_bot as mb
    shown = text[:120] + ("…" if len(text) > 120 else "")
    try:
        mb._dc(ms.load_config()).send_message(channel, f"⚠️ 다른 방이 보낸 글을 끝내 입력창에 못 넣었어(방이 꺼졌거나 오래 바빴어): {shown}")
    except mst.SessionError as exc:
        mb._log(f"room-send 유실 알림 실패 {channel}: {exc}")
    import marina_discord_wake as mw
    m = mw.ROOM_FROM.match(text)
    rec = next((r for r in ms.load_sessions() if str(r.get("channelId")) == str(channel)), None)
    if m and rec:                                   # 보낸 방에도 — 못 받은 줄 모르고 기다리지 않게
        marina_discord_panes._room_bounce(m.group(1), f"{rec.get('project')}/{rec.get('task')}", "끝내 입력창에 못 넣었어(꺼졌거나 오래 바빴어)",
                     text[m.end():], wait=True, lost=True)


def typeable(text: str, channel: str = "") -> bool:
    """`type` 하위명령이 입력창에 칠 수 있는 글 — 추천 버튼·슬래시 표시가 붙은 글, 이어받기·다시 깨우기 안내, 터미널 끝 안내(고정 문구 정확 일치),
    화면 넘김 안내(고정 앞뒤 + 그 채널 상태 폴더 아래 term-last-<id>.txt 정확 경로 — channel 을 모르면 거절), 허용 명령만."""
    import marina_discord_wake as mw
    if text in (TERM_DONE_TEXT, ms.RESUME_TEXT, ms.NUDGE_TEXT, mw.WAKE_LATE_TEXT, ms.KEEPALIVE_TEXT, ms.COMPACT_KEEP_TEXT, ms.CONTINUE_TEXT, ms.FLUSH_TEXT):
        return True
    m = TERM_SHARE_RE.fullmatch(text)
    if m:
        rec = next((x for x in ms.load_sessions() if channel and str(x.get("channelId")) == str(channel)), None)
        return bool(rec and rec.get("stateDir")) and os.path.dirname(m.group(1)) == str(rec["stateDir"])
    if text.startswith(mw.ROOM_SEND_PREFIX):       # room-send 가 바빠서 넘긴 글 — 개발 방(채팅방·로비 아님)에만
        rec = next((x for x in ms.load_sessions() if channel and str(x.get("channelId")) == str(channel)), None)
        return bool(rec) and rec.get("kind") not in mru.CHAT_KINDS
    return mth.slash_allowed(text) or text.startswith((SUGGEST_MARK, marina_discord_slash.SLASH_MARK))


def room_send_busy_after(text: str) -> float:
    """room-send 글은 상대가 계속 바빠도 이만큼 뒤엔 친다(대기열로 들어간다). 그 밖의 글(슬래시·추천)은 쉴 때만."""
    import marina_discord_wake as mw
    return mw.ROOM_SEND_BUSY_TYPE_S if text.startswith(mw.ROOM_SEND_PREFIX) else 0.0


def type_timeout(text: str) -> float:
    """추천은 금방 안 쉬면 포기(옛 추천을 나중에 치지 않게), 슬래시·명령은 끝날 때까지 기다린다(리뷰 I5)."""
    return 120.0 if text.startswith(SUGGEST_MARK) or ms.is_keep_prompt(text) or text == ms.CONTINUE_TEXT else 1800.0


def _restore_suggest(channel: str, msg: str, text: str) -> None:
    """누른 추천을 못 쳤다(세션이 계속 바쁨) — 조용히 사라지지 않게 버튼을 '⚠️ 다시' 로 되살린다(실사용: '둘다해' 유실)."""
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or not rec.get("stateDir"):
        return
    try:
        mb._dc(ms.load_config())._req("PATCH", f"/channels/{channel}/messages/{msg}", {"components": [{"type": 1, "components": [
            {"type": 2, "style": 1, "label": ("⚠️ 못 보냄 · 다시: " + text)[:80], "custom_id": SAY_PREFIX + str(channel)}]}]})
    except mst.SessionError:
        return
    mst._write_json(Path(str(rec["stateDir"])) / "suggest.json", {"text": text, "msg": str(msg)})


def input_holds(screen: str, text: str) -> "bool | None":
    """친 글이 입력창에 그대로 남았나 — 마지막 ❯ 줄부터 그 아래 구분선(─) 앞까지(줄바꿈으로 이어진 칸 포함)에 글 머리·꼬리나
    붙여넣기 표시('[Pasted text')가 있으면 True. 입력창(❯)을 못 찾으면 None(모른다 — 호출자가 '갔다'고 단정하지 않는다).
    흐린 글씨(ESC[2m = Claude Code 의 다음 입력 추천)는 내가 친 글이 아니다 — 빼고 본다. 방금 보낸 글이 추천으로 되비치면
    안 들어갔다고 오해해 Enter 를 또 치고, say 는 '넣었는지 모르겠다'로 끝났다(2026-10-16 실측). 화면은 `-e` 로 받아야 한다."""
    import marina_discord_bot as mb
    box = _input_box_lines(screen)
    if box is None:
        return None
    if "[Pastedtext" in "".join(mb._ANSI.sub("", ln).strip() for ln in box).replace(" ", ""):
        return True                                   # 접힌 긴 글은 흐리든 아니든 남아 있는 것
    squeezed = "".join(mb._ANSI.sub("", _DIM.sub("", ln)).strip() for ln in box).replace(" ", "")
    return any(k in squeezed for k in (text[:12].replace(" ", ""), text[-12:].replace(" ", "")))


def _input_box_lines(screen: str) -> "list[str] | None":
    """마지막 ❯ 줄부터 그 아래 구분선(─) 앞까지(줄바꿈으로 이어진 칸 포함). 입력창이 없으면 None."""
    import marina_discord_bot as mb
    lines = screen.splitlines()
    idx = [i for i, ln in enumerate(lines) if "❯" in mb._ANSI.sub("", ln)]
    if not idx:
        return None
    tail = lines[idx[-1]:]
    end = next((i for i, ln in enumerate(tail) if i and mb._ANSI.sub("", ln).lstrip().startswith("─")), len(tail))  # 구분선 아래는 상태줄
    return tail[:end]


def input_box_text(screen: str) -> "str | None":
    """입력창에 쓰여 있는 글(흐린 추천 빼고, 줄 앞뒤 공백 정리해 이음). 입력창이 없으면 None."""
    import marina_discord_bot as mb
    box = _input_box_lines(screen)
    if box is None:
        return None
    joined = " ".join(mb._ANSI.sub("", _DIM.sub("", ln)).strip() for ln in box).strip()
    return joined[joined.find("❯") + 1:].strip() if "❯" in joined else joined


STUCK_INPUT = "stuck-input.json"


STUCK_INPUT_S = 60.0


def _human_at_pane(tmux: str, now: float) -> bool:
    """사람이 그 창을 보고 있나 — 보기·복사 모드이거나, 붙은 터미널에서 최근 STUCK_INPUT_S 안에 키를 쳤으면 True."""
    if (ms._tmux("display-message", "-p", "-t", tmux, "#{pane_in_mode}").stdout or "").strip() == "1":
        return True
    for ln in (ms._tmux("list-clients", "-t", tmux, "-F", "#{client_activity}").stdout or "").split():
        try:
            if now - float(ln) < STUCK_INPUT_S:
                return True
        except ValueError:
            continue
    return False


def _stopped_at(sd: Path) -> float:
    """Discord /stop 이 남긴 멈춘 시각(없으면 0)."""
    try:
        return float((sd / "interrupted").read_text().split()[1])
    except (OSError, ValueError, IndexError):
        return 0.0


def stuck_input_tick(now: "float | None" = None, screen=None, busy=None, enter=None, human=None) -> list[str]:
    """쉬는 클로드 방 입력창에 마리나가 친 글('[마리나 …')이 60초 넘게 그대로 남아 있으면 Enter 로 보낸다.
    남아 있으면 입력창이 안 비어 뒤 글이 전부 '못 침'으로 막힌다(2026-11-18 ppojji-launch-dev: 일하는 중 친 글이 대기열에서
    입력창으로 되돌아와 1시간 넘게 남음). 사람이 쓰던 초안(마리나 머리 없음)·일하는 중·꺼진 방·사람이 보고 치는 창은 건드리지 않는다.
    /stop 직후(10분 안) 되돌아온 글은 형이 멈춘 것이라 그 글이 바뀔 때까지 보내지 않는다(리뷰 I1)."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    screen = screen or (lambda r: ms._tmux("capture-pane", "-p", "-e", "-t", str(r.get("tmux") or "")).stdout or "")
    busy = busy or mb._room_busy
    enter = enter or (lambda r: ms._tmux("send-keys", "-t", str(r.get("tmux") or ""), "Enter"))
    human = human or (lambda r: _human_at_pane(str(r.get("tmux") or ""), now))
    sent: list[str] = []
    for rec in ms.load_sessions():
        if not marina_engine.engine_of(rec).WATCHES_PANE or not str(rec.get("stateDir") or "") or not str(rec.get("tmux") or ""):
            continue
        ref = f"{rec.get('project')}/{rec.get('task')}"
        try:                          # 방 하나의 예외가 뒤 방을 막지 않게(리뷰 S3)
            sd = Path(str(rec["stateDir"]))
            p = sd / STUCK_INPUT
            alive, working = busy(rec)
            text = input_box_text(screen(rec)) if alive and not working else None
            if not text or not text.startswith("[마리나"):
                p.unlink(missing_ok=True)
                continue
            last = mb._load_json_dict(p)
            if last.get("text") != text or human(rec):     # 새 글이거나 사람이 만지는 중 — 처음부터 다시 잰다(리뷰 I2·S2)
                held = last.get("held") if last.get("text") == text else 0 <= now - _stopped_at(sd) < 600
                mst._write_json(p, {"text": text, "since": now, "held": bool(held)})
                continue
            if last.get("held") or now - float(last.get("since") or now) < STUCK_INPUT_S:
                continue
            enter(rec)
            p.unlink(missing_ok=True)
            sent.append(ref)
            mb._log(f"stuck_input {ref}: 입력창에 남은 마리나 글 보냄 {text[:60]!r}")
        except Exception as exc:
            mb._log(f"stuck_input {ref} failed: {type(exc).__name__}: {exc}")
    return sent
