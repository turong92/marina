"""Stop 훅 — 턴이 끝났을 때 지시 닫기·에이전트 핀·완료 표시"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_engine_claude_transcript as mect
import marina_forum as mfo
import marina_guards as mgd
import marina_journal as mj
import json
import time
import marina_hooks_turn as mht
import marina_hooks_activity as mha
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth


def _hook_target(payload: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """상태 폴더로 찾고, 없으면 cwd 로 짐작 — 채팅 세션은 모두 같은 폴더라 짐작하지 않는다."""
    import marina_engine
    return marina_engine.engine_of_payload(payload).hook_target(payload, items)


def hook_stop(payload: dict[str, Any]) -> None:
    """턴 끝: 이번 턴에 읽은 지시들의 진행 표시(👀·도구 이모지·🛑)를 전부 뗀다. 끝났다는 표시는 답장이 한다(✅ 없음, 형 결정 B).
    백그라운드 알림으로 이어서 일한 턴(새 메시지 없음)이 단 이모지도 여기서 뗀다."""
    import marina_session as ms
    ms._ensure_daemon_quiet()
    items = ms.load_sessions()
    s = _hook_target(payload, items)
    if not s:
        return
    mect.sync_session_id(s, payload)      # /clear 뒤 갈아탄 대화 ID 를 기록에 맞춘다(다음 wake 가 옛 대화를 되살리지 않게)
    if not s.get("channelId"):
        return
    flag = mht._keepalive_flag(Path(str(s.get("stateDir") or "/nonexistent")))
    try:                             # 캐시 유지 글의 턴 끝 — 지시도 진행 표시도 없다: stopped-at(사람 활동 시각)·정리·nudge 를 건너뛴다
        at = float(flag.read_text())
        flag.unlink()
        if time.time() - at < mht.KEEPALIVE_FLAG_FRESH:
            return
    except (OSError, ValueError):
        pass                         # 표식이 없거나 낡았다(그 턴의 Stop 이 안 왔다) — 정상 턴 끝으로
    tr = Path(str(payload.get("transcript_path") or "/nonexistent"))
    ms.dashboard_signal()
    ids = mect.inbound_messages(tr, mth.room_chans(s))
    sd = Path(str(s.get("stateDir") or "/nonexistent"))
    cfg = ms.load_config()
    dc = mj.quick(ms.Discord(mst.read_token(cfg)), str(s["channelId"]))
    # 진행 훅(분리 실행)이 반응을 다는 중이면 끝나길 기다린 뒤 읽는다 — 안 그러면 🔧 가 남는다(실사용).
    # 최대 3초: Stop 훅 제한 15초 안에 반응 정리·스레드 접기까지 끝내야 한다(리뷰 I5)
    lockf = _wait_lock(sd / "activity.lock")
    try:
        _clear_locked(s, sd, dc, ids)
    finally:
        if lockf:
            lockf.close()
    # 도구가 늦게 붙어 답장을 못 보낸 채 끝난 턴은 한 번 더 깨운다(2026-10-16 #daeun 23분 침묵)
    mht.nudge_unanswered(s, tr)
    import marina_local_model as mlm
    if mlm.active(s):                # 로컬 모델은 reply 를 잊고 터미널에만 쓰곤 한다 — 마지막 말을 대신 보낸다
        try:
            mlm.reply_if_missing(s, payload, dc)
        except Exception as exc:
            print(f"[marina] 젬마 답 대신 보내기 실패: {exc!r}")
    # 뒤에서 서브에이전트가 도는 동안엔 진행 줄이 올라가는 스레드(가장 최근 지시)만 열어 둔다 — 턴마다 닫히면 쌓이는 줄이 끊기고(형 2026-10-06),
    # 전부 열어 두면 에이전트를 계속 붙든 세션은 지난 지시 스레드가 끝없이 쌓인다(형 2026-10-07).
    # 최근 지시를 모르면(activity.json 에 mid 없음) 아무것도 접지 않는다. 다 끝난 뒤의 턴 끝엔 밀린 것까지 접는다
    _turn_end_archive(s, sd, dc)


def _wait_lock(path: Path, timeout: float = 3.0) -> Any:
    import fcntl
    try:
        f = open(path, "w")
    except OSError:
        return None
    end = time.time() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() > end:
                return f          # 못 잡아도 표시는 진행한다
            time.sleep(0.1)


def _clear_locked(s: dict[str, Any], sd: Path, dc: "Discord", ids: list[str]) -> None:
    """턴 끝·정지 공통: 달아 둔 진행 표시를 기록대로 전부 뗀다. 끝 표시를 먼저 전진 — 중간에 잘려도 같은 일을 반복하지 않게(리뷰 6·B-I4)."""
    import marina_session as ms
    ch = str(s["channelId"])
    if sd.is_dir():
        (sd / "stopped-at").write_text(f"{time.time()}\n")   # 이 시각 전에 떠난 진행 훅은 늦게 도착해도 아무것도 안 단다
        if ids:
            (sd / "acked").write_text(ids[-1] + "\n")
    st = mha._activity_state(sd)
    mha.clear_marks(dc, ch, st)
    # 스레드의 '지금 하는 일' 줄을 끝으로 바꾼다 — 안 그러면 '💬 답장 쓰는 중 · 2분째'가 영원히 남아 진행 중으로 보인다(2026-11-11 형)
    tid, smsg = str(st.pop("status_tid", "") or ""), str(st.pop("status_msg", "") or "")
    if tid and smsg:
        mins = int((time.time() - float(st.get("since") or time.time())) // 60)
        try:
            dc._req("PATCH", f"/channels/{tid}/messages/{smsg}",
                    {"content": "✔ 끝" + (f" · {mins}분" if mins else ""), "allowed_mentions": {"parse": []}})
        except mst.SessionError:
            pass
    if sd.is_dir():
        mst._write_json(sd / "activity.json", st)


def _running_agent_ids(s: dict[str, Any]) -> set[str]:
    """지금 뒤에서 도는 서브에이전트 id들(봇의 판정을 그대로 쓴다). 판정을 못 하면 빈 집합 — 스레드를 접는 쪽으로."""
    try:
        import marina_board_agents
        return {str(a["id"]) for a in marina_board_agents._agents_running(s)}
    except Exception:
        return set()


def _turn_end_archive(s: dict[str, Any], sd: Path, dc: "Discord") -> None:
    """턴 끝 접기. 뒤에서 도는 에이전트가 없으면 밀린 것까지 모두, 있으면 최근 지시 + 도는 에이전트가 줄을 쓰는(고정된) 스레드만 남긴다."""
    import marina_session as ms
    running = ms._running_agent_ids(s)                  # 한 번만 — 도는 판정과 id 를 같이 쓴다
    if not running:
        _archive_threads(s, dc)
        return
    cur = str(mha._activity_state(sd).get("mid") or "")
    if cur:
        pins = _agent_pins(sd)
        # 도는 중인 에이전트는 자기 이벤트가 30분 넘게 없어도 keep(실행의 ~10%) — 이벤트 시각 대신 지금 도는 id 로 본다
        keep = {cur} | _live_pinned_mids(sd, time.time()) | {str(pins[i]["mid"]) for i in running if i in pins}
        _archive_threads(s, dc, keep=keep)


AGENT_PIN_LIVE = 1800.0      # 마지막 이벤트가 이 안이면 '살아 있는' 에이전트(리드는 중간 stop 이 나서 이벤트로 정확히 못 가린다)


def _agent_pins(sd: Path) -> dict[str, Any]:
    """에이전트 id → {mid: 처음 시작된 때의 지시 메시지, ts: 마지막 이벤트 시각}. 깨졌으면 빈 것."""
    try:
        d = json.loads((sd / "agent-threads.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict) and v.get("mid") and isinstance(v.get("ts", 0), (int, float))}


def _live_pinned_mids(sd: Path, now: float) -> set[str]:
    return {str(v["mid"]) for v in _agent_pins(sd).values() if now - float(v.get("ts") or 0) < AGENT_PIN_LIVE}


def _archive_threads(s: dict[str, Any], dc: "Discord", keep: Any = "") -> None:
    # 끝난 지시의 진행 스레드는 접는다 — 채널 목록에 계속 쌓이지 않게(열면 기록은 그대로)
    # 턴이 끝났고 뒤에서 도는 일도 없으니 아직 안 접은 스레드는 모두 끝난 것. 접은 스레드는 목록에서 뺀다(다음 턴에 다시 안 부르게).
    import marina_session as ms
    tfile = Path(str(s.get("stateDir") or "")) / "threads.json"
    try:
        threads = json.loads(tfile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        threads = {}
    afile = tfile.with_name("threads-archived.json")
    try:
        archived = set(json.loads(afile.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        archived = set()
    kept = {keep} if isinstance(keep, str) else set(keep)
    done = [m for m in threads if threads.get(m) and m not in archived and m not in kept]
    for mid in done:
        mfo.finish_progress(Path(str(s.get("stateDir") or "")), mid)
        try:
            dc._req("PATCH", f"/channels/{threads[mid]}", {"archived": True})
        except mst.SessionError:
            pass
    if done:
        # 스레드 기록은 남긴다 — 같은 지시로 다시 progress 하면 그 스레드에 이어 쓰고 Discord 가 다시 연다(리뷰 4)
        mst._write_json(afile, sorted(archived | set(done))[-200:])


def close_instruction(s: dict[str, Any], sd: Path, dc: "Discord", mid: str) -> None:
    """한 지시를 끝낸다 — 그 지시에 단 진행 표시만 떼고 그 진행 스레드를 접는다. 턴 끝을 기다리지 않는다:
    코덱스는 일하는 중 온 지시를 같은 턴에 받아(steer) 턴이 한 시간 넘게 이어져 스레드가 안 닫혔다(형 2026-10-28)."""
    import marina_session as ms
    if not mid or not sd.is_dir():
        return
    ch = str(s.get("channelId") or "")
    lockf = _wait_lock(sd / "activity.lock")
    try:
        st = mha._activity_state(sd)
        chans = st.get("chans") or {}
        for e in list(dict.fromkeys(list((st.get("marked") or {}).get(mid) or []) + list((st.get("ever") or {}).get(mid) or []))):
            ms._unmark(dc, str(chans.get(mid) or ch), st, mid, e, ever=True)
        for k in ("marked", "ever", "chans"):
            (st.get(k) or {}).pop(mid, None)
        mst._write_json(sd / "activity.json", st)
    finally:
        if lockf:
            lockf.close()
    mfo.finish_progress(sd, mid)
    try:
        threads = json.loads((sd / "threads.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    afile = sd / "threads-archived.json"
    try:
        archived = set(json.loads(afile.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        archived = set()
    if not (isinstance(threads, dict) and threads.get(mid)) or mid in archived:
        return
    try:
        dc._req("PATCH", f"/channels/{threads[mid]}", {"archived": True})
    except mst.SessionError:
        return
    mst._write_json(afile, sorted(archived | {mid})[-200:])


def hook_reply_done(payload: dict[str, Any]) -> None:
    """PostToolUse(reply): 지시에 reply_to 로 답이 나갔으면 그 지시의 포럼 글을 완료로(코덱스 방은 marina_codex._reply 가 한다)."""
    import marina_session as ms
    s = ms._session_from_env()
    inp = payload.get("tool_input") or {}
    if not s or payload.get("tool_name") not in mru._REPLY_TOOLS or not isinstance(inp, dict):
        return
    # PostToolUse 의 tool_input 에 PreToolUse 가 채운 reply_to 가 안 올 수 있다 — 같은 규칙으로 다시 정한다
    mid = str(inp.get("reply_to") or "") or (mgd._inferred_reply_to(s, payload) if s.get("kind") not in mru.CHAT_KINDS else "")
    mid = mj.alias(mid)
    if payload.get("tool_name") == mru._MARINA_REPLY:      # 기록은 도구가 했다. 못 보낸 답은 통이 올리고 닫는다
        if "sent " not in json.dumps(payload.get("tool_response"), ensure_ascii=False):
            return
    else:
        mj.record_reply_hook(s, payload, mid)
    if not mid:
        return
    dc = ms.Discord(ms.read_token_file(ms.token_file(ms.load_config(), str(s.get("project") or ""))))
    mfo.complete_post(mj.quick(dc, str(s.get("channelId") or "")),
                  Path(str(s["stateDir"])), mid, str(inp.get("text") or ""))
