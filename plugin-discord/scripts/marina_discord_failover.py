"""계정 failover·복귀·한도 깨우기·끝난 자식 뒤 멈춘 부모 깨우기 — 엔진을 모르는 흐름(marina_discord_bot 에서 뗌)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import json
import marina_board
import marina_discord_restart
import marina_engine
import marina_local_model
import marina_engine_claude
import marina_session as ms
import os
import re
import subprocess
import sys
import time


ACCOUNT_TURN_GRACE = 180.0


_LIMIT_DIALOG = re.compile(r"Stop and wait for limit|Usage limit reached|hit your .{0,30}limit", re.I)


def _pane_limit(name: str) -> bool:
    """Claude Code 사용량 한도 선택 창('Stop and wait for limit to reset' 등)에 멈춰 있나 — 이건 바쁨이 아니라 먹통이다."""
    if not name or not ms.tmux_alive(name):
        return False
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-25:]
    return any(_LIMIT_DIALOG.search(l) for l in lines)


def account_switch_restart(ref: str, grace: float = ACCOUNT_TURN_GRACE, poll: float = 5.0) -> bool:
    """/account 로 계정이 바뀐 방을 다시 띄운다 — 뒤에서 도는 일(셸·대기 루프·에이전트)은 기다리지 않고 끊는다.
    지금 턴이 진행 중(화면 스피너)일 때만 그 끝을 grace 초까지 기다리고, 넘기거나 한도 창이면 바로 강제 재시작.
    방 채널에 기다리는 것·끊은 것·결과를 알린다(조용히 포기하는 경로 없음)."""
    import marina_discord_bot as mb
    try:
        rec = ms.find_session(ref)
    except ms.SessionError as exc:
        mb._log(f"account_switch_restart {ref}: {exc}")
        return False
    name = str(rec.get("tmux") or "")
    ch = str(rec.get("channelId") or "")
    def say(text: str) -> None:
        if not ch:
            return
        try:
            mb._dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", {"content": text[:1900], "allowed_mentions": {"parse": []}})
        except ms.SessionError as exc:
            mb._log(f"account_switch_restart say {ref}: {exc}")
    alive = ms.tmux_alive(name)
    note = ""
    if alive and _pane_limit(name):
        note = "사용량 한도 창에 멈춰 있어 바로 "
    elif alive and mb._room_busy(rec)[1]:
        say(f"🔑 계정을 바꾸려고 지금 턴이 끝나길 최대 {int(grace)}초 기다릴게(셸·대기·에이전트는 안 기다려)")
        end = time.time() + grace
        while time.time() < end and mb._room_busy(rec)[1] and not _pane_limit(name):
            time.sleep(poll)
        if mb._room_busy(rec)[1] and not _pane_limit(name):
            note = f"{int(grace)}초가 지나도 턴이 안 끝나 강제로 "
        else:
            note = "턴이 끝나서 "
    else:
        note = "기다리지 않고 "
        say("🔑 계정을 바꾸려고 기다리지 않고 바로 다시 띄울게")
    cut = marina_discord_restart.restart_blockers(rec) if alive else []
    try:
        _done, failed = marina_discord_restart.force_restart([ref])
    except Exception as exc:
        _done, failed = [], [f"✗ {str(exc) or type(exc).__name__}"]
    if failed:
        say(f"🔑 계정 바꾸는 재시작 실패 — {'; '.join(failed)}")
        return False
    if note.startswith("사용량 한도") and _recent_failover(Path(str(rec.get("stateDir") or "/nonexistent"))):
        return True       # 한도 바꿈은 failover 가 이미 한 줄로 알렸다 — 한도 창에선 '끊은 것' 신호도 다 낡은 값이라 덧붙이면 헷갈린다(형 2026-11-17)
    say(f"🔑 {note}다시 띄웠어 ✓" + (f" (끊은 것: {'·'.join(cut)})" if cut else ""))
    return True


def _recent_failover(sd: Path, within: float = 600.0) -> bool:
    """한도로 계정을 바꾼 지 within 초 안인가(account-failover-at)."""
    try:
        return time.time() - float((sd / "account-failover-at").read_text(encoding="utf-8").strip() or 0) < within
    except (OSError, ValueError):
        return False


ACCOUNT_FAILOVER_COOLDOWN = 1800.0     # 같은 방은 30분에 한 번 — 둘 다 바닥인 두 계정 사이를 오가지 않게


_FAILOVER_KEYS = ("fiveHour", "weekly")  # 모델 전용 창(fableWeekly 등)은 다른 모델로 돌면 상관없어 판정에서 뺀다


_SENT_PROMPT = re.compile(r"^❯\s+\S")


def limit_is_latest(lines: list[str]) -> bool:
    """한도 문구가 마지막으로 보낸 입력(❯ …) **뒤에** 있나 — 다시 띄운 뒤 대화 기록에 남은 옛 한도 문구로 또 바꾸지 않게."""
    hit = max((i for i, l in enumerate(lines) if _LIMIT_DIALOG.search(l)), default=-1)
    sent = max((i for i, l in enumerate(lines) if _SENT_PROMPT.match(l)), default=-1)
    return hit > sent


def _pane_limit_latest(name: str) -> bool:
    if not name or not ms.tmux_alive(name):
        return False
    return limit_is_latest((ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-40:])


def _exhausted(windows: "list[dict[str, Any]] | None") -> bool:
    return any(str(w.get("key")) in _FAILOVER_KEYS and float(w.get("usedPercent") or 0) >= 98.0 for w in windows or [])


def _all_account_usage() -> dict[str, list[dict[str, Any]]]:
    return dict(marina_board.account_usage(), **{ms.ACCOUNT_DEFAULT: marina_board._usage()})


def _other_engine_usage() -> dict[str, list[dict[str, Any]]]:
    """state.json 의 windows 에 같이 적을 다른 엔진 창 — 이미 캐시된 값만(제미나이는 뒤에서 읽는다, 새 호출을 더하지 않는다).
    코덱스(codex-b)는 라이브 조회가 코덱스를 띄워 2~5초 걸려 틱에 못 넣는다 — 안 넣는다."""
    try:
        import marina_gemini
        return {"gemini": marina_gemini.rate_windows(), "agy-claude": marina_gemini.claude_windows()}
    except Exception:
        return {}


def _say_channel(ch: str, text: str) -> None:
    import marina_discord_bot as mb
    if not ch:
        return
    try:
        mb._dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", {"content": text[:1900], "allowed_mentions": {"parse": []}})
    except ms.SessionError as exc:
        mb._log(f"account_failover say {ch}: {type(exc).__name__}")


def _free_at(windows: "list[dict[str, Any]] | None") -> float:
    """이 계정을 다시 쓸 수 있는 때 = 바닥난 창들 중 가장 늦게 풀리는 것(5시간 창이 풀려도 주간이 바닥이면 못 쓴다)."""
    ts = [float(w.get("resetsAt") or 0) for w in windows or []
          if str(w.get("key")) in _FAILOVER_KEYS and float(w.get("usedPercent") or 0) >= 98.0 and w.get("resetsAt")]
    return max(ts) if ts else 0.0


def write_account_state(by: "dict[str, list[dict[str, Any]]]", now: float) -> None:
    """계정마다 '다시 쓸 수 있는 때'(바닥 아니면 0)를 accounts/state.json 에 — 방을 띄울 때 바닥난 계정을 피하려고 읽는다."""
    import marina_discord_bot as mb
    d = {"at": now, "freeAt": {n: ((_free_at(w) or now + 3600.0) if _exhausted(w) else 0.0) for n, w in by.items()},
         "windows": {n: [{"key": x.get("key"), "usedPercent": x.get("usedPercent"), "resetsAt": x.get("resetsAt")} for x in w or []]
                     for n, w in by.items()}}   # pick_account(세션 라우팅)이 읽는다
    try:
        ms.accounts_dir().mkdir(parents=True, exist_ok=True)
        tmp = ms.accounts_dir() / "state.json.tmp"
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(ms.accounts_dir() / "state.json")
    except OSError as exc:
        mb._log(f"account state write: {type(exc).__name__}")


def _spawn_account_restart_many(refs: list[str]) -> None:
    """한 tick 에 바꾼 방들을 재시작 한 번으로 — 방마다 따로 띄우면 재시작 잠금 하나를 두고 서로 실패한다(리뷰 I1)."""
    log = ms.marina_home() / "account-restart.log"
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "restart", *refs, "--account-switch"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def account_failover_tick(now: "float | None" = None, limited=None, usage=None, spawn=None, say=None,
                          busy=None, restarting=None) -> list[str]:
    """계정 상호보완(형 2026-11-12): 사용량 한도에 멈춘 클로드 방을 여유 있는 다른 계정으로 바꿔 같은 대화로 다시 띄운다.
    화면 문구만 믿지 않는다 — 지금 계정의 사용량이 실제로 바닥이고, 방이 일하는 중이 아닐 때만(리뷰 C1·C2: 코드·로그에
    찍힌 같은 문구나 다시 띄운 뒤 남은 옛 문구로 멀쩡한 방을 끊지 않게). 다른 계정도 바닥이면 바꾸지 않고 풀리는 때만,
    그 시각이 바뀔 때만 알린다. 바꾼 계정은 잠시다 — 원래 계정이 풀리면 account_return_tick 이 방이 쉴 때 되돌린다."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    limited = limited or _pane_limit_latest
    spawn = spawn or _spawn_account_restart_many
    say = say or _say_channel
    busy = busy or (lambda name: marina_engine_claude._pane_busy(name)[1])
    restarting = restarting or marina_discord_restart.restart_status
    if restarting():
        return []                 # 다른 재시작(안전 재시작 대기 등)이 잠금을 쥐고 있다 — 다음 tick 에
    by: "dict[str, list[dict[str, Any]]] | None" = None
    moved: list[str] = []
    for rec in ms.load_sessions():
        if not marina_engine.engine_of(rec).HAS_ACCOUNT_FAILOVER or marina_local_model.involved(rec):
            continue
        sd, name = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("tmux") or "")
        if not sd.is_dir() or not limited(name) or busy(name):
            continue
        mark = sd / "account-failover-at"
        try:
            last = float(mark.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            last = 0.0
        if now - last < ACCOUNT_FAILOVER_COOLDOWN:
            continue
        if by is None:
            by = (usage or _all_account_usage)() or {}
        cur, ch = ms.running_account(sd), str(rec.get("channelId") or "")
        if not _exhausted(by.get(cur)):
            continue              # 화면엔 한도 문구가 보여도 지금 계정은 여유 — 옛 문구거나 출력 속 같은 글자다
        mark.write_text(f"{now}\n", encoding="utf-8")
        others = ms.failover_order(cur)
        free = [n for n in others if not _exhausted(by.get(n))]
        if not free:
            ats = [t for t in (_free_at(by.get(n)) for n in [cur] + others) if t]
            when = time.strftime("%m-%d %H:%M", time.localtime(min(ats))) if ats else "알 수 없음"
            wait = sd / "account-failover-wait"
            try:
                told = wait.read_text(encoding="utf-8").strip()
            except OSError:
                told = ""
            if told != when:
                say(ch, f"⏳ {ms.account_label(cur)} 계정 한도에 걸렸는데 다른 계정도 바닥이야 — 다시 쓸 수 있는 가장 빠른 때: {when}"
                        " (풀리면 내가 이 방을 깨워 이어서 하게 할게)")
                wait.write_text(when + "\n", encoding="utf-8")
            _mark_stalled(sd, min(ats) if ats else now + 3600.0)
            continue
        to = free[0]
        ms.fallback_account(sd, to)
        ref = f"{rec.get('project')}/{rec.get('task')}"
        say(ch, f"🔑 {ms.account_label(cur)} 계정 한도라 {ms.account_label(to)} 계정으로 바꿔 같은 대화를 이어 띄울게")
        _mark_stalled(sd, 0.0, restarted=True)   # 다시 뜬 뒤 '이어서 해' 를 넣는다 — 재시작만으론 멈췄던 일이 다시 안 굴러간다
        moved.append(ref)
        mb._log(f"account_failover {ref}: {cur} → {to}")
    if moved:
        spawn(moved)
    return moved


# 원래 계정이 이만큼 아래여야 되돌린다 — 막 풀려 거의 찬 계정으로 갔다 또 넘어오지 않게. 주간은 더 낮게: 남은 몇 %는
# 바쁜 날 반나절이면 닳아 되돌림 한 번이 한도 한 번을 부른다(리뷰 I4).
ACCOUNT_RETURN_MAX_USED = {"fiveHour": 90.0, "weekly": 80.0}


def _roomy(windows: "list[dict[str, Any]] | None") -> bool:
    ws = [w for w in windows or [] if str(w.get("key")) in _FAILOVER_KEYS]
    return bool(ws) and all(float(w.get("usedPercent") or 0) < ACCOUNT_RETURN_MAX_USED[str(w.get("key"))] for w in ws)


def _spawn_safe_restart(refs: list[str]) -> None:
    """되돌림은 급하지 않다 — 안전 재시작(조용한 시간을 재고 죽이기 직전에 다시 본다)으로, 2분 안에 안 쉬면 포기한다
    (리뷰 I2: 강제 경로는 그 사이 시작된 일을 끊는다). 오래 쥐면 한도 재시작이 잠금을 못 잡으니 짧게."""
    log = ms.marina_home() / "account-restart.log"
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "restart", *refs, "--wait", "120"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def account_return_tick(now: "float | None" = None, usage=None, blockers=None, limited=None, spawn=None, say=None,
                        restarting=None) -> list[str]:
    """한도로 잠시 옮긴 방을 원래 계정이 풀리면 되돌린다(2026-11-15 형: b 가 풀렸는데 한도 때 옮긴 a 에 박혀 a 만 닳았다).
    떠 있는 방은 일을 안 할 때만(뒤 셸·에이전트도 없을 때) 같은 대화로 다시 띄운다 — 급한 일이 아니라 끊지 않는다.
    잠든 방은 고정만 되돌린다(깰 때 원래 계정으로 뜬다). 사용량을 모르거나 거의 찼으면 그대로."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    blockers = blockers or marina_discord_restart.restart_blockers
    limited = limited or _pane_limit_latest
    spawn = spawn or _spawn_safe_restart
    say = say or _say_channel
    restarting = restarting or marina_discord_restart.restart_status
    by: "dict[str, list[dict[str, Any]]] | None" = None
    back: list[str] = []
    recs = [r for r in ms.load_sessions() if marina_engine.engine_of(r).HAS_ACCOUNT_FAILOVER
            and not marina_local_model.involved(r)]
    if any(Path(str(r.get("stateDir") or "/nonexistent"), LIMIT_STALLED).is_file() for r in recs):
        return back                       # 한도 처리(바꿔 띄우기·깨우기) 중인 방이 있다 — 재시작 잠금을 두고 다투지 않게 미룬다(리뷰 I1)
    for rec in recs:
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        origin = ms.account_origin(sd, chat=str(rec.get("kind") or "") in ms.CHAT_KINDS) if sd.is_dir() else ""
        if not origin:
            continue
        cur = ms.account_of(sd)
        if origin == cur:
            ms.restore_account(sd)        # 그새 원래 계정으로 다시 옮겨졌다 — 기억만 정리
            continue
        try:
            last = float((sd / "account-failover-at").read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            last = 0.0
        if now - last < ACCOUNT_FAILOVER_COOLDOWN:
            continue                      # 막 옮겼다
        if by is None:
            by = (usage or _all_account_usage)() or {}
        if not _roomy(by.get(origin)):
            continue
        name = str(rec.get("tmux") or "")
        ref, ch = f"{rec.get('project')}/{rec.get('task')}", str(rec.get("channelId") or "")
        if not (name and ms.tmux_alive(name)):
            ms.restore_account(sd)
            mb._log(f"account_return {ref}: {cur} → {origin} (잠든 방, 고정만)")
            continue
        if back or restarting() or limited(name) or blockers(rec):
            continue                      # 한 tick 에 한 방만 — 재시작 잠금 하나를 두고 다투지 않게
        ms.restore_account(sd)
        say(ch, f"🔑 원래 {ms.account_label(origin)} 계정이 풀려서 {ms.account_label(cur)} 에서 되돌려 같은 대화로 다시 띄울게")
        back.append(ref)
        mb._log(f"account_return {ref}: {cur} → {origin}")
    if back:
        spawn(back)
    return back


LIMIT_STALLED = "limit-stalled"


LIMIT_REVIVE_TAIL = ("한도로 멈췄던 일을 바로 이어서 해 줘 — 한도로 끊긴 서브에이전트가 있으면 "
                     "SendMessage 로 이어 가거나 다시 맡겨. 할 일이 없으면 아무것도 하지 마.")


def _revive_texts(acct: str) -> "tuple[str, str]":
    """(방 안 글, 방 채널 한 줄). acct = 떠 있는 방이 쓰는 계정(잠든 방은 '' — 깨울 때 여유 계정을 고른다).
    2026-11-20 형: '한도 풀려서 이어서 하게 했대' 를 보고 B 로 넘어간 줄 알았다 — 어느 계정이 풀렸는지·계정은 그대로인지 밝힌다."""
    if acct:
        who = f"이 방이 쓰는 {ms.account_label(acct)} 계정 한도가 다시 풀렸어(계정은 그대로야)"
        return f"[마리나] {who}. {LIMIT_REVIVE_TAIL}", f"🔄 {who}. 한도로 멈췄던 이 방을 깨워 이어서 하게 했어"
    return (f"[마리나] 한도로 멈춰 잠들었던 방이라 지금 여유 있는 계정으로 다시 띄웠어. {LIMIT_REVIVE_TAIL}",
            "🔄 한도로 멈춰 잠들었던 방을 지금 여유 있는 계정으로 깨워 멈췄던 일을 이어서 하게 했어")


def _mark_stalled(sd: Path, free_at: float, restarted: bool = False) -> None:
    """restarted: 이미 같은 대화로 다시 띄웠다 — 다시 뜬 화면엔 대화 기록의 옛 한도 문구가 그대로 보여
    '한도 창이 남았다'로 또 띄우면 1분마다 되풀이한다(2026-11-13 00:20 qwen 방 B→A 뒤 세 번)."""
    try:
        (sd / LIMIT_STALLED).write_text(json.dumps({"freeAt": free_at, "restarted": restarted}), encoding="utf-8")
    except OSError:
        pass


REVIVE_RETRY_S = 120.0         # 깨우기 글을 뒤에서 보내는 동안 다시 안 보내고, 실패하면 이만큼 뒤에 다시


def revive_deliver(sd: str, ref: str, kind: str, text: str) -> None:
    """뒤 프로세스: 글을 넣고 **성공했을 때만** 표시를 지운다 — 재시작이 방 잠금을 쥐고 있어 실패하면 표시가 남아 다음에 다시(리뷰 I1)."""
    import marina_discord_bot as mb
    os.environ["PATH"] = ms.daemon_path() + ":" + os.environ.get("PATH", "")
    import marina_discord_wake as mw
    try:
        how = mw.say(ref, text, source="say") if kind == "chat" else mw.room_send(ref, text, wake=True)
    except Exception as exc:
        mb._log(f"limit_revive {ref}: 전달 실패 — {exc}")
        return
    Path(sd, LIMIT_STALLED).unlink(missing_ok=True)
    mb._log(f"limit_revive {ref}: {how}")


def _spawn_revive(rec: dict[str, Any], text: str) -> None:
    """깨우기는 뒤에서 — 방이 바쁘면 쉬는 틈을 기다리므로 봇 루프를 막지 않게. 채팅방은 say, 개발 방은 room-send --wake."""
    here = str(Path(__file__).resolve().parent)
    args = [str(rec.get("stateDir")), f"{rec.get('project')}/{rec.get('task')}", str(rec.get("kind") or ""), text]
    with open(ms.marina_home() / "account-restart.log", "a") as fh:
        subprocess.Popen([sys.executable, "-c", "import sys, marina_discord_failover as mf; mf.revive_deliver(*sys.argv[1:])", *args],
                         cwd=here, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def limit_revive_tick(now: "float | None" = None, free_at=None, busy=None, send=None, limited=None, restart=None,
                      say=None) -> list[str]:
    """한도로 멈춘 방을 한도가 풀리면 깨워 이어서 하게 한다(형 2026-11-12: 멈춘 방이 사람이 말 걸 때까지 하루를 놀았다).
    표시(limit-stalled)는 account_failover_tick 이 남긴다.
    - 떠 있는 방: 지금 계정이 풀렸을 때. 화면에 한도 창이 남아 있으면 글이 안 들어가니 먼저 다시 띄우고 다음에(리뷰 I3).
    - 잠든 방: 어느 계정이든 풀리면 — 깨울 때 launch_account 가 여유 계정을 고른다(리뷰 I2).
    - 이미 일하는 중이면 표시만 지운다. 보낸 표시는 뒤 프로세스가 성공했을 때 지운다(리뷰 I1)."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    fa = (free_at or ms._account_free_at)() or {}
    busy = busy or (lambda name: marina_engine_claude._pane_busy(name)[1])
    send = send or _spawn_revive
    limited = limited or _pane_limit_latest
    restart = restart or _spawn_account_restart_many
    def usable(n: str) -> bool:
        return fa.get(n, 0.0) <= now and (n == ms.ACCOUNT_DEFAULT or ms.account_token_file(n) is not None)
    woke: list[str] = []
    for rec in ms.load_sessions():
        kind = str(rec.get("kind") or "")
        if not marina_engine.engine_of(rec).HAS_ACCOUNT_FAILOVER or kind.endswith("lobby") or marina_local_model.involved(rec):
            continue
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        mark = sd / LIMIT_STALLED
        if not mark.is_file():
            continue
        try:
            info = json.loads(mark.read_text(encoding="utf-8"))
            at, restarted = float(info.get("freeAt") or 0), bool(info.get("restarted"))
        except (OSError, ValueError, AttributeError, TypeError):
            at, restarted = 0.0, False
        if now < at:
            continue
        name = str(rec.get("tmux") or "")
        alive = ms.tmux_alive(name) if name else False
        ref = f"{rec.get('project')}/{rec.get('task')}"
        if alive:
            if not usable(ms.running_account(sd)):
                continue              # 떠 있는 계정이 아직 바닥 — 다른 계정이 풀렸으면 failover 가 바꿔 띄운다
            if busy(name):
                mark.unlink(missing_ok=True)
                continue              # 누가 먼저 말을 걸어 이미 굴러간다
            if not restarted and limited(name):
                _mark_stalled(sd, now + 60.0, restarted=True)
                restart([ref])        # 한도 창이 남아 있다 — 같은 대화로 다시 띄우고 다음 tick 에 글을 넣는다
                mb._log(f"limit_revive {ref}: 한도 창이 남아 다시 띄움")
                continue
        elif not any(usable(n) for n in ms.accounts()):
            continue
        _mark_stalled(sd, now + REVIVE_RETRY_S)
        msg, line = _revive_texts(ms.running_account(sd) if alive else "")
        send(rec, msg)
        # 형이 방 채널만 봐도 알게 — 방 안 입력창 글은 Discord 에 안 보인다(2026-11-12 "도는데 도는지도 모르겠고").
        # 계정을 바꿔 띄운 방은 한도가 풀린 게 아니고 failover 가 이미 알렸다 — 안 붙인다(2026-11-17)
        if not restarted:
            (say or _say_channel)(str(rec.get("channelId") or ""), line)
        woke.append(ref)
        mb._log(f"limit_revive {ref}: 깨우기 보냄")
    return woke


# ── 끝난 자식을 못 본 부모 ── 형 2026-11-18 "넣어야지"
# mdc 방: 리드(배경 팀원)가 시킨 개발자가 끝났는데 완료 알림이 리드에게 안 가서 리드가 안 깨어났고, 리드를 기다리던 방도
# 형이 글을 쓸 때까지 아홉 시간을 섰다. 자식이 끝난 뒤로 부모 기록이 그대로이고 부모가 턴을 끝낸 채면 방을 깨운다.
ORPHAN_WAIT_S = 600.0         # 자식이 끝나고 이만큼 지나도 부모가 그대로면 — 알림이 오는 중일 수 있는 틈


ORPHAN_MAX_AGE_S = 86400.0    # 이보다 오래된 자식은 안 본다(지난 일)


ORPHAN_SEEN = "orphan-wake.json"


ORPHAN_MSG = ("[마리나] 하위 에이전트가 끝났는데 그걸 맡긴 쪽이 그 뒤로 안 깨어났어(완료 알림을 못 받은 것 같아):\n{lines}\n"
              "맡긴 쪽에게 SendMessage 로 결과를 확인하고 이어 가라고 하거나, 네가 직접 이어 가. 이미 처리했으면 아무것도 하지 마.")


ORPHAN_LINE = "- '{parent}' ← '{child}'({ago}분 전 끝남) · 결과 기록: {path}"


def _room_started(rec: dict[str, Any]) -> "float | None":
    """방 tmux 창의 프로세스가 뜬 시각. 다시 뜬 방엔 예전 팀원(in-process)이 없다 — 그 전에 멈춘 짝은 깨울 대상이 아니다(리뷰 I1)."""
    name = str(rec.get("tmux") or "")
    try:
        pid = (ms._tmux("display", "-p", "-t", name, "#{pane_pid}").stdout or "").strip()
        out = subprocess.run(["ps", "-o", "lstart=", "-p", pid], capture_output=True, text=True, timeout=5).stdout.strip()
        return time.mktime(time.strptime(out, "%a %b %d %H:%M:%S %Y")) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _ended_turn(p: Path) -> bool:
    """기록 끝쪽의 마지막 assistant 줄이 end_turn 이면 쉬는 중(도구를 기다리는 중이 아님)."""
    try:
        with open(p, "rb") as fh:
            fh.seek(max(0, p.stat().st_size - 65536))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            m = (json.loads(line).get("message") or {})
        except (ValueError, AttributeError):
            continue
        if isinstance(m, dict) and m.get("role") == "assistant":
            return m.get("stop_reason") == "end_turn"
    return False


def orphan_waits(tr: Path, now: float) -> list[dict[str, Any]]:
    """끝난 자식(meta finished) 뒤로 부모 기록이 안 움직였고 부모가 턴을 끝낸 채인 짝."""
    import marina_discord_bot as mb
    d = tr.parent / tr.stem / "subagents"
    out: list[dict[str, Any]] = []
    for mp in sorted(d.glob("agent-*.meta.json")) if d.is_dir() else []:
        try:
            if mp.stat().st_mtime < now - ORPHAN_MAX_AGE_S:
                continue              # 끝날 때 meta 도 써진다 — 오래된 건 열지 않는다(방마다 meta 가 백 개 넘음, 리뷰 S1)
        except OSError:
            continue
        meta = mb._load_json_dict(mp)
        parent = str(meta.get("parentAgentId") or "")
        if not parent or meta.get("finished") is not True:
            continue
        child = mp.name[len("agent-"):-len(".meta.json")]
        cp, pp = d / f"agent-{child}.jsonl", d / f"agent-{parent}.jsonl"
        try:
            c_at, p_at = cp.stat().st_mtime, pp.stat().st_mtime
        except OSError:
            continue
        if not (ORPHAN_WAIT_S <= now - c_at <= ORPHAN_MAX_AGE_S) or p_at >= c_at:
            continue
        pmeta = mb._load_json_dict(d / f"agent-{parent}.meta.json")
        if pmeta.get("finished") is True or not _ended_turn(pp):
            continue
        out.append({"parent": parent, "parentName": str(pmeta.get("name") or pmeta.get("description") or parent),
                    "child": child, "childDesc": str(meta.get("description") or child), "at": c_at, "parentAt": p_at,
                    "path": str(cp)})
    return out


def orphan_wait_tick(now: "float | None" = None, transcript=None, busy=None, send=None, started=None) -> list[str]:
    """쉬고 있는 클로드 방마다 orphan_waits 를 보고, 처음 보는 짝을 한 글로 모아 방을 깨운다(같은 자식은 한 번만)."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    transcript = transcript or mb._session_transcript
    busy = busy or mb._room_busy
    send = send or _spawn_revive
    started = started or _room_started
    woke: list[str] = []
    for rec in ms.load_sessions():
        eng = marina_engine.engine_of(rec)
        if not eng.HAS_SUBAGENTS or str(rec.get("kind") or "").endswith("lobby"):
            continue
        sd = Path(str(rec.get("stateDir") or ""))
        if not str(rec.get("stateDir") or "") or (sd / LIMIT_STALLED).is_file():
            continue                  # 한도로 멈춘 방은 limit_revive 몫 — 이 글이 들어가면 한도 표시가 지워진다(리뷰 I3)
        tr = transcript(rec)
        waits = eng.orphan_waits(tr, now) if tr else []
        if not waits:
            continue
        seen_p = sd / ORPHAN_SEEN
        seen = set(mb._load_json_dict(seen_p).get("children") or [])
        new = [w for w in waits if w["child"] not in seen]
        if not new:
            continue
        alive, working = busy(rec)
        if not alive or working:
            continue                  # 꺼진 방은 깨우지 않는다 · 일하는 방은 쉬는 틈에(다음 tick)
        born = started(rec)
        live = [w for w in new if born is None or born < w["parentAt"]]   # 방이 다시 뜨기 전에 멈춘 부모는 이미 없다
        if live:
            send(rec, ORPHAN_MSG.format(lines="\n".join(
                ORPHAN_LINE.format(parent=w["parentName"], child=w["childDesc"], ago=int((now - w["at"]) // 60), path=w["path"])
                for w in live)))
        try:                          # 지금 걸린 것만 남긴다 — 지난 id 가 쌓이지 않게(리뷰 S3)
            keep = {w["child"] for w in waits} & (seen | {w["child"] for w in new})
            seen_p.write_text(json.dumps({"children": sorted(keep)}), encoding="utf-8")
        except OSError:
            pass
        if live:
            ref = f"{rec.get('project')}/{rec.get('task')}"
            woke.append(ref)
            mb._log(f"orphan_wait {ref}: " + ", ".join(f"{w['parentName']}←{w['childDesc']}" for w in live) + " 끝난 걸 못 봄 — 깨움")
    return woke
