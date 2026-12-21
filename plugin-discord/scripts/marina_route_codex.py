"""'코덱스로 할까?' 예 = 그 지시 하나만 코덱스 세션 — 바꾸기·되돌리기 순서(판단 한 벌). 설계: docs/handoff/2026-12-21-route-codex-task-spec.md.
방은 클로드 방 그대로(kind 불변), 방 기록 `engine:"codex"` 하나로 어댑터를 갈아 끼운다(marina_engine.engine_name 이 engine 을 kind 보다 먼저 읽는다).
엔진 모듈(codex·claude)은 안 고친다 — 띄우기는 marina_room_life.cmd_start 한 길. 파이썬 3.9 문법."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import marina_room_store as mst
import marina_session as ms

ROUTE_BUSY_PCT = 90.0                 # 코덱스 창 하나라도 이만큼 차면 안 넘긴다
TASK_FILE = "codex-task.json"         # {at, mid, back:{sessionId, forkedFrom}} — 되돌릴 클로드 값(R1c 가 읽는다)
LOCK_WAIT_S = 20.0
STALE_S = 24 * 3600.0                 # 표식이 이만큼 남아 있으면 낡은 것 — 다음 글에서 판정 없이 되돌린다
HEADER = "[마리나] 클로드 계정이 한도라 이 지시만 코덱스가 맡는다. 앞 클로드 세션이 일부 했을 수 있다 — git status·diff 로 확인하고 이어서 해"
RESUME_LINE = "코덱스를 못 띄워 이어서 해 줘 — 하던 지시를 계속"
BUSY_NOTICE = "코덱스도 90% 넘어서 그대로 클로드로 계속할게"
DONE_NOTICE = "코덱스로 넘겼어 — 이 지시만"
LOCK_NOTICE = "방이 바빠서 코덱스로 못 넘겼어 — 그대로 클로드로 계속할게"
FALLBACK_NOTICE = "코덱스를 못 띄워 클로드로 이어서 받았어"


def codex_full(account: str) -> bool:
    """코덱스 primary·secondary 중 하나라도 ROUTE_BUSY_PCT 이상이면 True. 조회 실패(None)는 막힌 게 아니다(일단 시도)."""
    import marina_codex
    lim = marina_codex.live_rate_limits(account)
    for k in ("primary", "secondary"):
        w = (lim or {}).get(k)
        try:
            if isinstance(w, dict) and w.get("used_percent") is not None and float(w["used_percent"]) >= ROUTE_BUSY_PCT:
                return True
        except (TypeError, ValueError):
            continue
    return False


def restore_claude(sd: Path) -> None:
    """방 기록을 클로드로 되돌린다 — engine·codexAccount 를 지우고 codex-task.json 의 back 값을 sessionId·forkedFrom 으로, 표식 파일 삭제.
    표식이 없으면 engine 만 지운다. 실패 되돌림과 R1c(다음 새 지시에서 복귀)가 함께 쓴다."""
    import marina_discord_renew as mr
    back: dict[str, Any] = {}
    try:
        back = (json.loads((sd / TASK_FILE).read_text()).get("back")) or {}
    except (OSError, ValueError, AttributeError):
        pass
    fields: dict[str, Any] = {"engine": None, "codexAccount": None, "rollout": None}
    if back:
        fields.update(sessionId=back.get("sessionId") or None, forkedFrom=back.get("forkedFrom") or None)
    rec = next((x for x in ms.load_sessions() if x.get("stateDir") == str(sd)), None)
    if rec is not None:
        mr._update_session(rec, **fields)
    (sd / TASK_FILE).unlink(missing_ok=True)


def _cleanup(sd: Path) -> None:
    import marina_discord_ask as mda
    for n in (mda.ROUTE_CLAIM, mda.ROUTE_FIRST):
        (sd / n).unlink(missing_ok=True)


def _start(ref: str, sd: Path, first: str) -> bool:
    try:                                                # renew·wake 와 같이 사람의 로그인 환경을 입혀 띄운다(봇 자식은 daemon_path 뿐)
        started, failed = ms.start_with_launch_env(ref, sd, first)
    except Exception:
        return False
    return bool(started) and not failed


def swap_to_codex(ref: str) -> str:
    """'예' 를 이긴 쪽이 부른다(`marina session route-codex`). swapped | stale | busy | codex-full | fell-back | failed. 방 잠금 안에서."""
    import marina_codex
    import marina_discord_ask as mda
    import marina_discord_bot as mb
    import marina_discord_renew as mr
    import marina_discord_roomsend as mrs
    rec = ms.find_session(ref)
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    ch = str(rec.get("channelId") or "")
    try:
        claim = json.loads((sd / mda.ROUTE_CLAIM).read_text())
    except (OSError, ValueError):
        _cleanup(sd)
        return "stale"
    dc: Any = None

    def say(text: str) -> None:
        try:
            mr._notice(dc if dc is not None else mb._dc(ms.load_config()), sd, ch, text, False, time.time())
        except Exception as exc:                        # 알림이 못 가도 되돌림·정리는 끝까지
            mb._log(f"route-codex {ref}: 알림 실패 {type(exc).__name__}: {str(exc)[:200]}")

    try:
        dc = mb._dc(ms.load_config())
    except Exception as exc:
        mb._log(f"route-codex {ref}: Discord 설정 못 읽음 {type(exc).__name__}: {str(exc)[:200]}")
        _cleanup(sd)
        return "failed"
    with ms.room_lock(sd, wait=LOCK_WAIT_S) as got:
        if not got:
            _cleanup(sd)
            say(LOCK_NOTICE)
            return "busy"
        rec = ms.find_session(ref)                      # 잠금을 기다린 사이 바뀌었을 수 있다 — 유효성은 잠금 안에서 한 번 더
        why = mda._route_stale(sd, rec, claim)
        if why:
            _cleanup(sd)
            say(why)
            return "stale"
        account = str(rec.get("codexAccount") or marina_codex.DEFAULT_ACCOUNT)
        if codex_full(account):
            _cleanup(sd)
            say(BUSY_NOTICE)
            return "codex-full"
        try:
            first = HEADER + "\n\n" + (sd / mda.ROUTE_FIRST).read_text()
        except OSError:
            _cleanup(sd)
            return "stale"
        import marina_room_threads as mth
        old_sid = mth._live_sid(rec)
        now = time.time()
        mst._write_json(sd / TASK_FILE, {"at": now, "mid": str(claim.get("mid") or ""),
                                         "back": {"sessionId": rec.get("sessionId"), "forkedFrom": rec.get("forkedFrom")}})
        mr._update_session(rec, engine="codex", codexAccount=account, sessionId=None, forkedFrom=None, rollout=None)
        ms.tmux_stop(str(rec.get("tmux") or ""))
        if _start(ref, sd, first):
            _cleanup(sd)
            mrs.append_room_event(mst.marina_home(), {"ts": now, "type": "route-codex", "from": ref, "mid": str(claim.get("mid") or ""),
                                                      "old": old_sid, "account": account})
            say(DONE_NOTICE)
            return "swapped"
        mb._log(f"route-codex {ref}: 코덱스 기동 실패 — 옛 클로드 대화로 되돌림")
        ms.tmux_stop(str(rec.get("tmux") or ""))
        restore_claude(sd)
        _cleanup(sd)
        if _start(ref, sd, RESUME_LINE):
            say(FALLBACK_NOTICE)
            return "fell-back"
        say(mr.RENEW_LOST_NOTICE)
        return "failed"


def claude_view(rec: dict[str, Any]) -> dict[str, Any]:
    """`engine` 필드를 뺀 사본 — 코덱스로 도는 중에도 '클로드 방이면 이 글이 새 지시인가'(marina_discord_renew._decide)를 같은 규칙으로 묻는 용."""
    return {k: v for k, v in rec.items() if k != "engine"}


def _ended(rec: dict[str, Any], sd: Path, why: str, message: str) -> "dict[str, Any]":
    """코덱스 세션을 내리고 방을 클로드로 되돌린다(방 잠금 안에서). 새 기록을 돌려준다 — 이어서 기존 깨우기 길이 새 클로드 세션을 연다."""
    import marina_discord_roomsend as mrs
    import marina_discord_wake as mw
    ms.tmux_stop(str(rec.get("tmux") or ""))
    mw._raise_base(rec, list(mw._woke(rec).get("delivered") or []))     # 코덱스 동안 받은 글은 기준에 올린다 — 안 올리면 복귀한 클로드가 옛 대화 기준으로 다시 읽어 실행한다
    restore_claude(sd)
    mrs.append_room_event(mst.marina_home(), {"ts": time.time(), "type": "route-codex-end", "from": f"{rec.get('project')}/{rec.get('task')}",
                                              "mid": message, "why": why})
    return ms.find_session(f"{rec.get('project')}/{rec.get('task')}")


def end_if_new(rec: dict[str, Any], channel: str, message: str, thread: str = "") -> dict[str, Any]:
    """wake() 앞에서 부른다 — 코덱스 전환 방에 새 지시가 오면 클로드로 되돌린다(새 기록을 돌려줌), 아니면 그대로(코덱스가 받는다).
    판정은 새로 만들지 않는다: marina_discord_renew._decide 를 claude_view 로. 판정·읽기에서 예외면 되돌리지 않는다. 표식이 낡았으면 판정 없이 되돌린다.
    kind 가 코덱스가 아닌데 engine 만 codex 이고 표식이 없으면(자가 치유) engine 만 지운다."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    task = sd / TASK_FILE
    ref = f"{rec.get('project')}/{rec.get('task')}"

    def _healing(r: dict[str, Any]) -> bool:
        return r.get("engine") == "codex" and r.get("kind") != "codex" and not task.exists()

    if not (task.exists() or _healing(rec)):
        return rec
    try:
        with ms.room_lock(sd, wait=LOCK_WAIT_S) as got:
            if not got:
                return rec
            rec = ms.find_session(ref)                  # 잠금을 기다린 사이 swap·되돌림·치유가 있었을 수 있다 — 판정은 지금 기록으로
            healing = _healing(rec)
            if not task.exists():
                if healing:
                    ms.tmux_stop(str(rec.get("tmux") or ""))
                    restore_claude(sd)
                    return ms.find_session(ref)
                return rec
            try:
                at = float(json.loads(task.read_text()).get("at") or 0)
            except (OSError, ValueError, AttributeError):
                at = 0.0
            if at and time.time() - at > STALE_S:
                return _ended(rec, sd, "낡은 표식", message)
            if not str(message or "").isdigit():
                return rec
            import marina_discord_bot as mb
            import marina_discord_renew as mr
            dc = mb._dc(ms.load_config())
            if mr._decide(claude_view(rec), [{"chat_id": str(thread or channel), "id": str(message)}], ms.tmux_alive(str(rec.get("tmux") or "")), dc):
                return rec                                      # 같은 세션이어야 하는 글 — 코덱스가 받는다
            return _ended(rec, sd, "새 지시", message)
    except Exception as exc:
        import marina_discord_bot as mb
        mb._log(f"route-codex end_if_new {rec.get('project')}/{rec.get('task')}: 되돌리지 않음 {type(exc).__name__}: {str(exc)[:200]}")
        return rec


def cli_route_codex(a: Any) -> None:
    import marina_discord_wake as mw
    mw._cli_path()
    print(swap_to_codex(a.ref))
