"""안전 재시작 — 방마다 막는 이유(작업·예약·모니터)를 보고 끝나길 기다렸다 다시 켠다(marina_discord_bot 에서 뗌)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import datetime
import json
import marina_board_agents
import marina_engine
import marina_engine_claude
import marina_session as ms
import os
import re
import sys
import time


RESTART_AGENT_FRESH = 1800.0     # 재시작 판정: 안 끝난 에이전트는 30분 조용해야 죽은 것으로 본다(긴 빌드·녹화로 5분 넘게 조용한 에이전트가 있었다, 2026-10-07 사고)


WAKEUP_GRACE = 120.0             # 예약 시각이 이만큼 지나도 안 울렸으면 죽은 예약


RESTART_QUIET = 60.0             # 막는 이유 없는 상태가 이만큼 이어져야 재시작한다


def _live_monitors(tr: Path, born: float) -> list[str]:
    """Monitor 도구로 건 감시 중 안 끝난 것 — 끝남 알림(status)·TaskStop·만료 시각 경과로 끝난 것은 뺀다. 세션이 뜨기 전 것은 그 세션과 함께 죽었다.
    시작 시각을 못 읽으면 끝났는지 모르니 막는다."""
    mons: dict[str, dict[str, Any]] = {}
    _started, done = marina_board_agents._scan_tasks(tr, mons)
    now = time.time()
    out = []
    for tid, m in mons.items():
        if tid in done:
            continue
        at = m["at"]
        if at and at < born:
            continue
        if at and at + m["ttl"] < now:
            continue
        out.append(tid)
    return out


_CRON_JOB = re.compile(r"\bjob (\w+)")


CRON_EXPIRE_S = 7 * 86400.0         # 결과 문구 "Auto-expires after 7 days" — 만든 지 이만큼 지난 예약은 이미 사라졌다


def _cron_next(expr: str, after: float) -> float:
    """숫자로만 적힌 5필드 크론 식(분 시 일 월 요일, 일·월·요일은 *도 가능)의 after 다음 발화 시각(로컬). 못 풀면 0."""
    f = str(expr).split()
    if len(f) != 5 or not f[0].isdigit() or not f[1].isdigit() or any(not (x == "*" or x.isdigit()) for x in f[2:]):
        return 0.0
    minute, hour = int(f[0]), int(f[1])
    base = datetime.datetime.fromtimestamp(after)
    for d in range(0, 400):
        day = (base + datetime.timedelta(days=d)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if f[2] != "*" and day.day != int(f[2]) or f[3] != "*" and day.month != int(f[3]):
            continue
        if f[4] != "*" and (day.weekday() + 1) % 7 != int(f[4]) % 7:
            continue
        if day.timestamp() > after:
            return day.timestamp()
    return 0.0


def _pending_crons(tr: Path | None, born: float = 0.0) -> list[str]:
    """세션이 뜬(born) 뒤 CronCreate 로 걸었고 아직 끝나지 않은 예약들(세션 안에만 사는 작업 — 세션을 끄면 같이 죽는다).
    끝난 것: 그 job 의 CronDelete · 만든 지 7일 · recurring:false 인데 예정 시각이 지났거나 그 뒤 scheduled_task_fire 가 있음.
    job id 를 못 찾거나 시각·식을 못 읽으면 살아 있다고 본다. 기록 전체를 줄 단위로 훑는다(예약은 오래전에 걸렸을 수 있다)."""
    if not tr:
        return []
    created: dict[str, dict[str, Any]] = {}    # CronCreate tool_use id → {job, at, once, cron}
    deleted: set[str] = set()
    fires: list[float] = []
    with open(tr, "rb") as fh:
        for rawb in fh:
            if b"Cron" not in rawb and b"Scheduled" not in rawb and b"scheduled_task_fire" not in rawb:
                continue
            try:
                row = json.loads(rawb)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("type") == "system" and row.get("subtype") == "scheduled_task_fire":
                fires.append(marina_board_agents._row_time(row))
                continue
            content = (row.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") == "CronCreate":
                    at = marina_board_agents._row_time(row)
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    if not at or at >= born:
                        created[str(b.get("id") or "")] = {"job": "", "at": at, "once": inp.get("recurring") is False, "cron": inp.get("cron") or ""}
                elif b.get("type") == "tool_use" and b.get("name") == "CronDelete":
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    deleted.add(str(inp.get("id") or ""))
                elif b.get("type") == "tool_result" and str(b.get("tool_use_id") or "") in created:
                    res = b.get("content")
                    text = res if isinstance(res, str) else " ".join(str(x.get("text") or "") for x in res or [] if isinstance(x, dict))
                    m = _CRON_JOB.search(text)
                    if m:
                        created[str(b["tool_use_id"])]["job"] = m.group(1)
    now = time.time()
    live = []
    for tid, c in created.items():
        if c["job"] and c["job"] in deleted:
            continue
        at = c["at"]
        if at and now - at > CRON_EXPIRE_S:
            continue
        if c["once"] and at:
            if any(f > at for f in fires if f):
                continue
            nxt = _cron_next(c["cron"], at)
            if nxt and nxt < now:
                continue
        live.append(tid)
    return live


def _pending_wakeup(tr: Path | None, born: float = 0.0) -> float:
    """기록 끝에서 아직 안 울린 ScheduleWakeup 의 예정 시각(epoch). 없으면 0.
    마지막 ScheduleWakeup 이 {stop:true} 면 없음 · 그 뒤 scheduled_task_fire 가 있으면 없음 ·
    세션이 뜨기(born) 전에 건 예약은 재시작으로 죽었다. 읽기 실패는 예외로 올린다."""
    if not tr:
        return 0.0
    due = 0.0
    for raw in marina_board_agents._tail_text(tr).splitlines():
        if '"ScheduleWakeup"' not in raw and '"scheduled_task_fire"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "system" and row.get("subtype") == "scheduled_task_fire":
            due = 0.0
            continue
        content = (row.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "ScheduleWakeup"):
                continue
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            if inp.get("stop"):
                due = 0.0
                continue
            at = marina_board_agents._row_time(row)
            if not at:
                due = time.time() + WAKEUP_GRACE      # 시각을 못 읽으면 막는 쪽
            elif at < born:
                due = 0.0
            else:
                try:
                    due = at + float(inp.get("delaySeconds") or 0)
                except (ValueError, TypeError):
                    due = time.time() + WAKEUP_GRACE
    return due


def _turn_in_progress(rec: dict[str, Any], tr: Path | None, after: float = 0.0) -> bool:
    """작업 기록으로 본 턴 진행 중 — 엔진 어댑터의 turn_busy 로(클로드·코덱스 rollout·제미나이 transcript)."""
    if not tr:
        return False
    return marina_engine.engine_of(rec).turn_busy(tr, after=after)


def _restart_blockers(rec: dict[str, Any]) -> list[str]:
    import marina_discord_bot as mb
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    def num(name: str) -> float:
        try:
            return float((sd / name).read_text())
        except (OSError, ValueError):
            return 0.0
    out = []
    name = str(rec.get("tmux") or "")
    alive = bool(name) and ms.tmux_alive(name)
    tr = mb._session_transcript(rec)
    # 턴 끝 기록은 Esc·API 오류로 끝난 턴엔 안 남는다 — 10분 지난 턴은 화면만 본다(리뷰 I1)
    turn = num("turn-at")
    if (turn > num("stopped-at") and time.time() - turn < 600) or mb._room_busy(rec)[1]:
        out.append("작업 중")
    if _turn_in_progress(rec, tr, marina_engine.engine_of(rec).born_after(name)):                        # 화면·turn-at 이 놓친 긴 턴(2026-10-07 사고)
        out.append("턴 진행 중")
    t = marina_board_agents.live_tasks(rec) if alive else []
    if t:
        out.append(f"백그라운드 {len(t)}")
    shells = marina_engine.engine_of(rec).shells(name) if alive else 0     # 기록(끝 2MB)이 놓친 셸도 — 화면에 N shell 이 보이면 그것으로 막는다
    if shells > 0:
        out.append(f"백그라운드 셸 {shells}")
    if alive:
        tail = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-8:]
        if any(l.strip() == "⏺ main" for l in tail):    # 아래 에이전트 목록 = SendMessage 로 맡긴 팀 에이전트(재시작하면 같이 죽는다, 실사용)
            out.append("팀 에이전트 일하는 중")
        if marina_engine_claude._pane_permission(name):                   # 서브에이전트 권한 창은 perm-*.json 이 안 생긴다
            out.append("권한 창 기다림")
    # 화면 말고 작업 기록으로도 — 백그라운드·이름 붙은 팀 에이전트, 안 끝났으면 30분까지 조용해도 일하는 중
    agents = marina_board_agents._agents_running(rec, RESTART_AGENT_FRESH)
    if agents:
        out.append(f"에이전트 {len(agents)}개 일하는 중")
    due = _pending_wakeup(tr, mb._session_born(name) if alive else 0.0)
    if due and due + WAKEUP_GRACE > time.time():
        out.append("예약 기다림")
    if alive and _pending_crons(tr, mb._session_born(name)):
        out.append("예약 기다림(cron)")
    if alive and tr and _live_monitors(tr, mb._session_born(name)):
        out.append("감시 중(Monitor)")
    if (sd / "question.json").exists():
        out.append("질문 답 기다림")
    if list(sd.glob("perm-*.json")):
        out.append("권한 버튼 기다림")
    try:
        if tr and time.time() - tr.stat().st_mtime < 30:
            out.append("방금 메시지·작업 기록이 움직임")
    except OSError:
        pass
    return out


def restart_blockers(rec: dict[str, Any]) -> list[str]:
    """안전 재시작을 막는 이유(훅·작업 기록 기준). 빈 목록이면 지금 재시작해도 된다.
    판정 중 예외(기록 못 읽음 등)는 '막는다' — 모르면 죽이지 않는다."""
    try:
        return _restart_blockers(rec)
    except Exception as exc:
        return [f"판정 실패({type(exc).__name__}: {str(exc)[:80]})"]


def _restart_lock_path() -> Path:
    return ms.marina_home() / "restart-wait.lock"


def _write_restart_status(fh: Any, remaining: list[str], started: float) -> None:
    fh.seek(0)
    fh.truncate()
    fh.write(json.dumps({"pid": os.getpid(), "startedAt": started, "remaining": remaining}, ensure_ascii=False))
    fh.flush()


def _acquire_restart_lock(remaining: list[str]) -> Any:
    """재시작 대기는 한 번에 하나 — flock. 이미 있으면 SessionError(pid). 잠금 파일에 pid·시작·남은 세션을 적는다."""
    import fcntl
    path = _restart_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        st = restart_status(_locked=True)
        raise ms.SessionError(f"이미 재시작 대기가 돌고 있다(pid {st['pid'] if st else '?'}) — 끝내려면 marina session restart --cancel")
    _write_restart_status(fh, remaining, time.time())
    return fh


def _release_restart_lock(fh: Any) -> None:
    import fcntl
    try:
        fh.seek(0)
        fh.truncate()
        fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


def restart_status(_locked: bool = False) -> dict[str, Any] | None:
    """돌고 있는 재시작 대기의 {pid, startedAt, remaining}. 없으면 None(잠금이 안 잡혀 있으면 남은 파일은 낡은 것)."""
    import fcntl
    try:
        fh = open(_restart_lock_path(), "a+")
    except OSError:
        return None
    try:
        if not _locked:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                pass                                   # 누가 쥐고 있다 = 돌고 있다
            else:
                fcntl.flock(fh, fcntl.LOCK_UN)
                return None
        fh.seek(0)
        try:
            st = json.loads(fh.read() or "null")
        except ValueError:
            return None
        return st if isinstance(st, dict) and st.get("pid") else None
    finally:
        fh.close()


def restart_cancel() -> int | None:
    """돌고 있는 재시작 대기 프로세스를 끝낸다. 끝낸 pid, 없으면 None."""
    import signal
    st = restart_status()
    if not st:
        return None
    try:
        os.kill(int(st["pid"]), signal.SIGTERM)
    except (OSError, ValueError):
        return None
    return int(st["pid"])


def safe_restart(refs: list[str], wait: float = 30 * 60.0, poll: float = 15.0,
                 log: Any = None, quiet: float = RESTART_QUIET,
                 reasons: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """막는 이유가 없는 상태가 quiet 초 연속으로 이어질 때만(폴링마다 다시 확인, 중간에 막히면 처음부터) 하나씩 재시작한다.
    tmux_stop 직전에도 한 번 더 확인(살아 있는 세션만 — 꺼진 세션은 그냥 시작). 풀릴 때까지 기다리다 시간이 지나면 남은 것을 돌려준다.
    reasons 를 주면 못 한 세션의 마지막 막은 이유를 채운다. 재시작 대기는 한 번에 하나(잠금)."""
    lock = _acquire_restart_lock(list(dict.fromkeys(refs)))
    try:
        return _safe_restart(refs, wait, poll, log, quiet, reasons if reasons is not None else {}, lock)
    finally:
        _release_restart_lock(lock)


def _stop_start(ref: str, rec: dict[str, Any], stop: bool, on_stop: Any = None,
                only_if_clear: bool = False) -> tuple[list[str], list[str], "bool | None"]:
    """(started, failed, up) — 방 잠금을 쥔 채 stop → start. 그 사이에 글이 와도 깨우기(wake)는 busy 로 물러난다.
    only_if_clear 면 잠금 안에서 끄기 직전에 다시 보고, 막는 이유가 있거나 잠금을 못 잡았으면 안 끈다(up=None).
    잠금을 기다리는 사이 깨우기가 먼저 띄웠으면 cmd_start 는 아무것도 안 하고 돌아온다 — 떠 있으면 up(실패 아님)."""
    import marina_discord_bot as mb
    name, sd, t0 = str(rec.get("tmux") or ""), Path(str(rec.get("stateDir") or "/nonexistent")), time.time()
    t_start = t0
    with ms.room_lock(sd, wait=ms.ROOM_LOCK_WAIT) as got:
        if only_if_clear and stop and (not got or (ms.tmux_alive(name) and restart_blockers(rec))):
            return [], [], None
        if not got:
            mb._log(f"restart {ref}: 방 잠금을 못 잡고 진행(깨우기와 겹칠 수 있다)")
        killed_at = 0.0
        if stop and ms.tmux_alive(name):
            killed_at = time.time()
            ms.tmux_stop(name)
            if on_stop:
                on_stop()
        t_start = time.time()                  # 실제 기동 시각 — 잠금을 기다린 시간은 빼고
        started, failed = ms.start_with_launch_env(ref, sd) if ms.launched_by() == "daemon" else ms.cmd_start(ref)
        if started:
            up = True
        elif failed:
            up = False
        else:                                  # 아무것도 안 했다 = 이미 떠 있다. 죽인 방이면 '새로 뜬' 세션일 때만 성공(kill 이 안 먹은 옛 세션을 가리지 않게)
            up = ms.tmux_alive(name) and (not killed_at or mb._session_born(name) >= int(killed_at))
    _settle_after_restart(rec, sd, t0, t_start)
    return started, failed, up


def _settle_after_restart(rec: dict[str, Any], sd: Path, t0: float, started: "float | None" = None) -> None:
    """재시작한 방은 항상 — 새 세션이 못 받은 글이 있는지 한 번 보게 한다(깨우기가 busy 표식을 못 남기고 지나간 경합도 덮는다).
    기준은 실제 기동 시각. 재시작 중에 온 글을 깨우기가 busy 로 돌려보냈다면(표식) 그 글까지 닿게 t0(재시작 시작)부터."""
    base = time.time() if started is None else started
    try:
        if float((sd / "wake-busy-at").read_text()) >= t0:
            base = t0
            (sd / "wake-busy-at").unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    if rec.get("channelId") and ms.tmux_alive(str(rec.get("tmux") or "")):
        import marina_discord_wake as mw
        mw._spawn_settle(str(rec["channelId"]), base)


def force_restart(refs: list[str], log: Any = None, only_if_clear: bool = False) -> tuple[list[str], list[str]]:
    """사람이 시킨 강제 재시작 — 막는 이유는 찍기만 하고 무시, 대기·조용한 시간 없이 바로 stop → start.
    재시작 대기 잠금은 그대로 지킨다(다른 대기가 돌고 있으면 SessionError). 못 켠 세션은 사유와 켜는 법을 담은 줄로 돌려준다.
    세션 하나가 예외로 실패해도 나머지는 계속한다.
    only_if_clear(봇이 미뤄 둔 재시작): 끄기 직전에 막는 이유가 생겼으면 그 방은 done·failed 어디에도 안 넣는다 — 다음에 다시."""
    lock = _acquire_restart_lock(list(dict.fromkeys(refs)))
    try:
        done, failed = [], []
        for ref in dict.fromkeys(refs):
            try:
                rec = ms.find_session(ref)
                name = str(rec.get("tmux") or "")
                alive = ms.tmux_alive(name)
                why = restart_blockers(rec) if alive else []
                if log:
                    log(f"강제 재시작: {ref} — 무시한 것: {'·'.join(why) if why else '막는 이유 없음'}")
                started, why_not, up = _stop_start(ref, rec, alive, on_stop=lambda r=rec: _drop_pending_prompts(r),
                                                   only_if_clear=only_if_clear)
                if up is None:
                    continue
                if up:
                    done.append(ref)
                    if log:
                        log(f"✓ 재시작: {ref}" if started else f"✓ 이미 떠 있음: {ref}")
                    continue
                detail = "; ".join(why_not) or "시작되지 않았다"
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
            failed.append(f"✗ {detail} — 지금 꺼져 있다: marina session start {ref}")
        return done, failed
    finally:
        _release_restart_lock(lock)


def _drop_pending_prompts(rec: dict[str, Any]) -> None:
    """죽은 세션이 남긴 질문·권한 버튼과 기록을 정리한다(기존 정리 함수 — 버튼은 늦게 눌러도 소용없다)."""
    import marina_discord_slash
    import marina_discord_bot as mb
    sd, ch = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("channelId") or "")
    if not sd.is_dir():
        return
    try:
        import marina_discord_ask
        marina_discord_ask.done(sd, ch, "재시작으로 취소")
        (sd / "question.json").unlink(missing_ok=True)
    except Exception:
        pass
    try:
        marina_discord_slash.clear_perms(sd, ch)
    except Exception:
        pass


def _safe_restart(refs: list[str], wait: float, poll: float, log: Any, quiet: float,
                  reasons: dict[str, str], lock: Any) -> tuple[list[str], list[str]]:
    pending, done, failures = list(dict.fromkeys(refs)), [], []
    started_at = time.time()
    end = started_at + wait
    clear_since: dict[str, float] = {}
    while pending:
        for ref in list(pending):
            try:
                rec = ms.find_session(ref)
            except ms.SessionError:
                pending.remove(ref)          # 기다리는 사이 지워진 세션 — 나머지는 계속(리뷰 S3)
                continue
            if ms.tmux_alive(str(rec.get("tmux") or "")):
                why = restart_blockers(rec)
                if not why:
                    since = clear_since.setdefault(ref, time.time())
                    if time.time() - since < quiet:
                        reasons[ref] = "조용한 시간 재는 중"
                        continue
                    why = restart_blockers(rec)      # 죽이기 직전 한 번 더
                if why:
                    clear_since.pop(ref, None)
                    reasons[ref] = "·".join(why)
                    continue
                stop = True
            else:
                stop = False                 # 꺼진 세션은 막는 이유 없이 시작만
            started, failed, up = _stop_start(ref, rec, stop)
            pending.remove(ref)
            reasons.pop(ref, None)
            if up:
                done.append(ref)             # 그 사이 깨우기가 먼저 띄웠어도(이미 떠 있음) 떠 있으니 성공
            else:
                failures.append(ref)         # 꺼진 채 남았다 — 성공으로 세지 않는다(리뷰 I4)
            if log:
                log((f"✓ 재시작: {ref}" if started else f"✓ 이미 떠 있음: {ref}") if up else f"✗ {failed}")
        _write_restart_status(lock, list(pending), started_at)
        if not pending or time.time() >= end:
            break
        if log:
            log("기다리는 중: " + ", ".join(f"{r}({reasons.get(r, '')})" for r in pending))
        time.sleep(poll)
    return done, pending + failures


def cli_restart(a: Any) -> int:       # marina session restart — marina_session.main 이 부른다
    # 안전 재시작: 쉬고(턴 끝)·뒤에서 도는 일·질문·권한 대기가 없을 때만. 아니면 풀릴 때까지 기다린다
    import marina_discord_bot as mb
    import marina_discord_failover
    if a.status or a.cancel:
        st = restart_status()
        if not st:
            print("돌고 있는 재시작 대기 없음")
            return 0
        when = time.strftime("%m-%d %H:%M:%S", time.localtime(float(st.get("startedAt") or 0)))
        print(f"재시작 대기 pid {st['pid']} · 시작 {when} · 남은 세션: {', '.join(st.get('remaining') or []) or '(없음)'}")
        if a.cancel:
            print(f"✓ 취소: pid {restart_cancel()}")
        return 0
    if a.force and a.all:
        raise ms.SessionError("--force 는 세션 이름을 줘야 한다(--all 과 같이 못 씀)")
    refs = [f"{x['project']}/{x['task']}" for x in ms.load_sessions() if not x.get("archived")] if a.all else \
        [f"{ms.find_session(r)['project']}/{ms.find_session(r)['task']}" for r in a.refs]
    refs = list(dict.fromkeys(refs))          # 별칭+정식 이름이 같은 세션이면 한 번만
    me = ms._session_from_env()               # 세션 안에서 부르면 자기 자신은 빼고(자기를 기다리며 멈춘다, 리뷰 I8)
    if me:
        mine = f"{me['project']}/{me['task']}"
        if mine in refs:
            refs = [r for r in refs if r != mine]
            print(f"⚠ 자기 세션({mine})은 빼고 한다 — 다른 곳에서 restart 해 줘", file=sys.stderr)
    if not refs:
        raise ms.SessionError("restart <작업…> 또는 restart --all")
    if a.account_switch:
        return 0 if all([marina_discord_failover.account_switch_restart(r) for r in refs]) else 1      # 하나 실패해도 나머지는 띄운다
    if a.force:
        done, failed = force_restart(refs, log=print)
        for x in failed:
            print(x, file=sys.stderr)
        return 1 if failed else 0
    why: dict[str, str] = {}
    done, waiting = safe_restart(refs, wait=a.wait, log=print, reasons=why)
    for x in waiting:
        print(f"✗ 못 함(계속 바쁨): {x}" + (f" — {why[x]}" if why.get(x) else ""), file=sys.stderr)
    return 1 if waiting else 0
