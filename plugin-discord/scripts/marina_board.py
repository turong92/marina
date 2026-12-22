"""마리나 상황판 수집(snapshot·사용량·로그인 만료·시스템 수치)과 board.json"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import datetime
import json
import marina_board_agents
import marina_discord_boxes
import marina_engine_claude
import marina_engine
import marina_session as ms
import marina_journal as mj
import os
import re
import shutil
import subprocess
import time
import marina_hooks_activity as mha
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_launch as mla


def claude_usage() -> list[dict[str, Any]]:
    try:
        import marina_discord_usage        # discord 자기 사본(분리 B) — 대시보드 코드를 안 부른다
        return marina_discord_usage.claude_windows()
    except Exception:
        return []


_usage_cache: dict[str, Any] = {"at": 0.0, "val": []}


def _row_account(rec: dict[str, Any], alive: bool) -> str:
    """방 줄 계정 — 떠 있으면 실제로 띄운 계정, 잠들었으면 다음에 깨어날 계정(토큰이 없으면 a 로 뜨니 a)."""
    if rec.get("kind") in mru.CHAT_KINDS or not marina_engine.engine_of(rec).HAS_ACCOUNTS:     # 제미나이 방의 account-running("gemini")은 계정이 아니다
        return mla.ACCOUNT_DEFAULT
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    if alive:
        return ms.running_account(sd)
    n = ms.account_of(sd)
    return n if ms.account_token_file(n) is not None else mla.ACCOUNT_DEFAULT


def account_usage() -> dict[str, list[dict[str, Any]]]:
    """토큰 계정(a 말고)마다 5시간·주간 창 — 응답 헤더로 읽고 10분 캐시(marina_discord_usage.token_windows)."""
    import marina_discord_bot as mb
    out: dict[str, list[dict[str, Any]]] = {}
    try:
        import marina_discord_usage
        for n in ms.accounts()[1:]:
            f = ms.account_token_file(n)
            if f is not None:
                out[n] = marina_discord_usage.token_windows(n, f, ms.accounts_dir())
    except Exception as exc:
        mb._log(f"account_usage failed: {type(exc).__name__}")
    return out


LOGIN_WARN_S = 3 * 86400     # 로그인 만료가 이만큼 안으로 오면 #상태 사용량 줄에 🔑(형 2026-11-17 "갱신해야되는거도 상태 채널에")


LOGIN_TTL = 600.0            # claude auth status 는 프로세스 하나 — 10분에 한 번만


TOKEN_LIFE_S = 365 * 86400   # claude setup-token 토큰은 1년


_login_cache: dict[str, Any] = {"at": 0.0, "a": 0.0}


def _parse_login_expiry(out: str) -> float:
    """claude auth status(JSON)의 loginExpiresAt → epoch. 모르면 0."""
    try:
        v = json.loads(out).get("loginExpiresAt")
        return datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() if v else 0.0
    except (ValueError, TypeError, AttributeError):
        return 0.0


def login_expiry() -> dict[str, float]:
    """계정별 로그인 만료 시각. a = claude auth status(10분 캐시), 토큰 계정 = 토큰 파일 만든 때 + 1년."""
    import marina_discord_panel
    now = time.time()
    if now - _login_cache["at"] > LOGIN_TTL:
        _login_cache["at"] = now
        def probe() -> None:      # 뒤에서 — #상태 갱신 루프를 claude 기동(수 초)만큼 막지 않게. 이번 판은 지난 값
            try:
                env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
                r = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, timeout=20,
                                   cwd=str(Path.home()), env=env)
                _login_cache["a"] = _parse_login_expiry(r.stdout)
            except (OSError, subprocess.SubprocessError):
                pass
        marina_discord_panel._spawn_bg(probe)
    out = {mla.ACCOUNT_DEFAULT: float(_login_cache["a"])}
    for n in ms.accounts()[1:]:
        f = ms.account_token_file(n)
        if f is not None:
            try:
                out[n] = f.stat().st_mtime + TOKEN_LIFE_S
            except OSError:
                pass
    return out


def _usage() -> list[dict[str, Any]]:
    import marina_discord_bot as mb
    now = time.time()
    if now - _usage_cache["at"] > mb.USAGE_TTL:
        _usage_cache.update(at=now, val=claude_usage())
    return _usage_cache["val"]


def _last_work(rec: dict[str, Any], sdir: Path) -> "float | None":
    """마지막으로 일한 때 — 훅이 적는 시각(turn-at·stopped-at·activity-at). 없으면 대화 기록 mtime, 그것도 없으면 None."""
    import marina_discord_bot as mb
    seen: list[float] = []
    for name in ("turn-at", "stopped-at", "activity-at"):
        try:
            seen.append((sdir / name).stat().st_mtime)
        except OSError:
            pass
    if not seen:
        try:
            tr = mb._session_transcript(rec)
            seen = [Path(tr).stat().st_mtime] if tr else []
        except OSError:
            pass
    return max(seen) if seen else None


def _who(rec: dict[str, Any], sdir: Path, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """board.json 전용 칸 — 회사·모델·에포트·마지막 작업 시각·하위 에이전트. 한 방이 깨져도 나머지는 나간다."""
    import marina_discord_bot as mb
    try:
        engine = marina_engine.engine_of(rec)
        return {"company": engine.NAME, **engine.answered_by(rec), "lastWork": _last_work(rec, sdir),
                "crew": marina_board_agents.crew(rec, tasks) if engine.HAS_SUBAGENTS else []}
    except Exception as exc:
        mb._log(f"board 방 칸 실패: {type(exc).__name__}: {exc}")
        return {}


def board_sig(light: dict[str, Any]) -> tuple:
    """4초 판마다 보는 싼 지문 — 바뀌면 30초를 안 기다리고 board.json 을 쓴다. 파일 내용은 읽지 않는다(stat 만):
    맨 앞 칸은 질문(바뀌면 간격 하한 없이 쓴다), 그다음 방의 바쁨, 역할 훅 기록(에이전트 시작·끝), 방끼리 보낸 말, 하위 에이전트 기록 파일 생김."""
    import marina_discord_bot as mb
    import marina_discord_roles

    def stamp(path: Path) -> "tuple[int, int]":
        try:
            st = path.stat()
        except OSError:
            return 0, 0
        return st.st_size, st.st_mtime_ns

    rows = tuple((r.get("ref"), r.get("alive"), r.get("busy"), r.get("bg")) for r in light.get("sessions") or [])
    alive = {r[0] for r in rows if r[1]}
    rooms, asking = [], []
    for rec in ms.load_sessions():
        if f"{rec.get('project')}/{rec.get('task')}" not in alive:
            continue
        sdir = Path(str(rec.get("stateDir") or "/nonexistent"))
        tr = mb._session_transcript(rec) if marina_engine.engine_of(rec).HAS_SUBAGENTS else None
        asking.append((rec.get("sessionId"), (sdir / "question.json").exists()))
        rooms.append(stamp(Path(tr).parent / Path(tr).stem / "subagents") if tr else None)
    return tuple(asking), rows, tuple(rooms), stamp(marina_discord_roles._role_events_path()), stamp(mst.marina_home() / "room-events.jsonl")


def snapshot(full: bool = True, board_only: bool = False) -> dict[str, Any]:
    """full=False: 4초마다 도는 가벼운 판정(작업 중 여부만). ctx·사용량·서버는 그릴 때만.
    board_only: board.json 에 필요한 방 줄까지만(full 행, 사용량·원격 박스 ssh·디스크는 건너뜀) — 쉬는 동안 30초마다 쓰는 용."""
    import marina_discord_bot as mb
    rows = []
    import marina_discord_wake as mw
    try:
        wake_on = mw.enabled(ms.load_config())
    except mst.SessionError:
        wake_on = False
    for rec in ms.load_sessions():
        if str(rec.get("kind") or "").endswith("lobby") or not rec.get("channelId"):
            continue
        alive, busy = mb._room_busy(rec)
        if busy and mb._hook_asking(rec):        # 질문 훅이 Discord 답을 기다리는 중 — 화면은 '훅 실행 중'이지만 일하는 게 아니다
            busy = False
        bg = alive and (marina_engine_claude._pane_shells(str(rec.get("tmux") or "")) > 0 or bool(marina_board_agents._working(marina_board_agents.live_tasks(rec)))
                        or (not busy and marina_board_agents._has_recent_agents(rec)))
        sdir = Path(str(rec.get("stateDir") or "/nonexistent"))
        act = mha._activity_state(sdir)
        rows.append({"ref": f"{rec.get('project')}/{rec.get('task')}", "channelId": str(rec["channelId"]),
                     "alive": alive, "busy": busy, "bg": bg, "emoji": str(act.get("emoji") or "") if busy else "",
                     "wakeable": (not alive) and wake_on and (Path(str(rec.get("root") or "/nonexistent")).is_dir() or bool(rec.get("archived"))),   # 글을 쓰면 깨어나는 방
                     "ctx": mb._ctx_percent(rec) if alive and full else None,
                     "tasks": marina_board_agents.live_tasks(rec) if alive and full else [],
                     "lastAsk": str(act.get("ask") or "") if full else "",
                     "asking": alive and full and (Path(str(rec.get("stateDir") or "/nonexistent")) / "question.json").exists(),
                     "permission": alive and full and marina_engine_claude._pane_permission(str(rec.get("tmux") or "")),
                     "account": _row_account(rec, alive), "codex": marina_engine.engine_of(rec).HAS_OWN_HUB,
                     **(_turn_info(act, sdir) if busy and full else {})})
        if alive and full:
            rows[-1].update(_who(rec, sdir, rows[-1]["tasks"]))
        # (실사용 11-30) 답을 다 한 뒤 자동 압축이 돌면 지난 지시가 붙은 '작업 중'으로 보여 '아직 답변 중?'으로 읽혔다
        if busy and full and marina_engine.engine_of(rec).WATCHES_PANE and "Compacting conversation" in marina_engine_claude._status_line(str(rec.get("tmux") or "")):
            rows[-1].update(emoji="🗜", ask="", doing="대화 압축 중")
    if not full:
        # 뒤에서 도는 일(셸·팀 에이전트)도 '바쁨'으로 쳐서 #상태를 30초마다 — 끝나면 바로 보이게(입력 중 표시는 busy·도는 에이전트만)
        return {"sessions": rows, "anyBusy": any(r["busy"] or r["bg"] for r in rows)}
    if board_only:
        return {"sessions": rows, "anyBusy": any(r["busy"] for r in rows)}
    try:
        free = shutil.disk_usage(str(Path.home())).free
    except OSError:
        free = 0
    try:
        load = os.getloadavg()[0]
    except OSError:
        load = 0.0
    use = _usage()
    try:
        ru = role_usage(_week_start(use))
    except Exception:
        ru = []
    try:
        stats = sys_stats()
    except Exception:
        stats = {}
    try:
        boxes = marina_discord_boxes.box_stats(ms.load_config())
    except Exception:
        boxes = []
    try:
        import marina_resources
        resources = marina_resources.cached_text(ms.load_sessions())
    except Exception:
        resources = ""
    try:
        expiry = login_expiry()
    except Exception:
        expiry = {}
    try:
        import marina_gemini
        gemini = marina_gemini.rate_windows()
        agy_claude = marina_gemini.claude_windows()
    except Exception:
        gemini, agy_claude = [], []
    try:
        images = marina_gemini.images_today()
    except Exception:
        images = {}
    return {**stats, "usage": use, "accountUsage": account_usage(), "loginExpiry": expiry, "roleUsage": ru, "geminiUsage": gemini, "agyClaudeUsage": agy_claude, "geminiImages": images, "diskFree": free, "load": load, "sessions": rows,
            "boxes": boxes, "resources": resources, "hostName": str(ms.load_config().get("statusHostName") or ""),
            "anyBusy": any(r["busy"] for r in rows)}


def _turn_info(act: dict[str, Any], sdir: Path) -> dict[str, Any]:
    """작업 중 줄에 붙일 것 — 받은 지시 첫 줄·시작 시각·지금 하는 일·마지막으로 도구를 쓴 뒤 지난 초(진행 훅이 activity-at 을 만진다)."""
    def num(name: str) -> float:
        try:
            return float((sdir / name).read_text())
        except (OSError, ValueError):
            return 0.0
    try:
        moved = (sdir / "activity-at").stat().st_mtime
    except OSError:
        moved = 0.0
    turn = num("turn-at")
    since = act.get("since") if isinstance(act.get("since"), (int, float)) else 0.0
    out = {"ask": str(act.get("ask") or ""), "since": since or None, "doing": str(act.get("doing") or "")}
    if turn and since < turn - 2:
        # 이번 턴은 디스코드에서 오지 않았다(이어받기·재촉·터미널) — 진행 훅이 안 돌아 지난 지시가 남아 있다(리뷰 I1)
        out = {"ask": "", "since": turn, "doing": ""}
    last = max(moved, turn)
    out["quiet"] = max(0.0, time.time() - last) if last else None
    return out


def _cmd_out(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=3).stdout or ""
    except Exception:
        return ""


def heavy_counts() -> "tuple[int, int] | None":
    """무거운 명령 줄(heavy — 맥 전체에서 빌드·테스트를 동시에 몇 개만)의 (실행, 대기) 수. 줄 장치가 없으면 None.
    상태 폴더의 파일만 읽는다(잠금은 건드리지 않는다): slot-N.json 은 자리를 쥔 동안만, waiting-<pid>.json 은 기다리는 동안만 있다.
    죽은 프로세스가 남긴 파일은 세지 않는다."""
    d = Path(os.environ.get("HEAVY_HOME") or Path.home() / ".local/state/heavy")
    if not d.is_dir():
        return None

    def alive(pid: Any) -> bool:
        try:
            os.kill(int(pid), 0)
            return True
        except PermissionError:
            return True
        except (OSError, ValueError, TypeError, OverflowError):
            return False
    running = waiting = 0
    for f in d.glob("slot-*.json"):
        try:
            running += alive(json.loads(f.read_text(encoding="utf-8")).get("pid"))
        except (OSError, ValueError, AttributeError):
            pass
    for f in d.glob("waiting-*.json"):
        waiting += alive(f.stem[len("waiting-"):])
    return running, waiting


def sys_stats() -> dict[str, Any]:
    """CPU·메모리 — 못 읽은 값은 None(그 항목은 안 그린다). 맥 기준이고 리눅스에서는 CPU 만 나온다."""
    out: dict[str, Any] = {"cpu": None, "ncpu": os.cpu_count() or None, "memUsed": None, "memLevel": None, "memTotal": None,
                           "swapUsed": None, "swapTotal": None, "heavy": heavy_counts()}
    try:                                   # 모든 프로세스의 %CPU 합 ÷ 코어 수 = 전체 중 몇 %
        out["cpu"] = sum(float(x) for x in _cmd_out(["ps", "-A", "-o", "%cpu="]).split()) / (out["ncpu"] or 1)
    except ValueError:
        pass
    m = re.search(r"free percentage:\s*(\d+)%", _cmd_out(["memory_pressure"]))
    if m:
        out["memUsed"] = 100.0 - float(m.group(1))
    lv = _cmd_out(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    if lv.isdigit():
        out["memLevel"] = int(lv)          # 1 정상 · 2 경고 · 4 위험(macOS 가 스스로 매긴다)
    t = _cmd_out(["sysctl", "-n", "hw.memsize"]).strip()
    if t.isdigit():
        out["memTotal"] = float(t)
    m = re.search(r"total = ([\d.]+)([MG]).*?used = ([\d.]+)([MG])", _cmd_out(["sysctl", "-n", "vm.swapusage"]))
    if m:
        unit = lambda u: 1 << 30 if u == "G" else 1 << 20
        out["swapTotal"] = float(m.group(1)) * unit(m.group(2))
        out["swapUsed"] = float(m.group(3)) * unit(m.group(4))
    return out


def _week_start(usage: list[dict[str, Any]]) -> float:
    """이번 주 시작 = 주간 한도 리셋 − 7일. 모르면 최근 7일."""
    for w in usage or []:
        if w.get("key") == "weekly" and isinstance(w.get("resetsAt"), (int, float)):
            return float(w["resetsAt"]) - 7 * 86400
    return time.time() - 7 * 86400


def role_usage(since: float) -> list[dict[str, Any]]:
    """역할별 호출 수·토큰(입력+출력+캐시 쓰기 — 캐시 읽기는 싸서 뺀다)·모델. 많은 순, 비역할·넘친 역할은 '기타'."""
    import marina_discord_roles
    import marina_discord_bot as mb
    try:
        with open(marina_discord_roles._role_events_path(), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 4_000_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    agg: dict[str, dict[str, Any]] = {}
    last: dict[str, dict[str, Any]] = {}
    stops: list[dict[str, Any]] = []
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("ev") != "stop" or float(ev.get("ts") or 0) < since:
            continue
        aid = ev.get("agent")
        if aid:                                       # SendMessage 로 이어 쓰면 같은 id 로 stop 이 또 난다 — 토큰은 누적값이라 창 안 마지막 것만
            if str(aid) in last and float(last[str(aid)].get("ts") or 0) > float(ev.get("ts") or 0):
                continue
            last[str(aid)] = ev
            continue
        stops.append(ev)                              # agent 칸 없는 옛 이벤트는 줄마다
    stops.extend(last.values())
    for ev in stops:
        t = ev.get("tokens") if isinstance(ev.get("tokens"), dict) else {}
        n = sum(int(t.get(k) or 0) for k in ("in", "out", "cache_write"))
        if not n:
            continue                                  # 토큰 0 = 하네스 내부·기록 못 읽음 — 통계에서 뺀다
        role = str(ev.get("role") or "-")
        if role == "-":                               # 비역할은 종류(Explore·general-purpose …)로, 모르면 기타(형 2026-10-04)
            role = str(ev.get("type") or "-")
            role = "기타" if role == "-" else role
        a = agg.setdefault(role, {"role": role, "calls": 0, "tokens": 0, "models": []})
        a["calls"] += 1
        a["tokens"] += n
        for m in ev.get("models") or []:
            m = str(m).replace("claude-", "", 1)
            if m not in a["models"]:
                a["models"].append(m)
    rows = sorted((a for a in agg.values() if a["role"] != "기타"), key=lambda a: -a["tokens"])
    other = [agg["기타"]] if "기타" in agg else []
    if len(rows) > marina_discord_roles.ROLE_ROWS - 1:
        extra = rows[marina_discord_roles.ROLE_ROWS - 1:]
        rows = rows[:marina_discord_roles.ROLE_ROWS - 1]
        o = other[0] if other else {"role": "기타", "calls": 0, "tokens": 0, "models": []}
        for a in extra:
            o["calls"] += a["calls"]; o["tokens"] += a["tokens"]
        other = [o]
    return rows + other


# ── board.json — 화면(Discord #상태·웹·모도리)이 읽기만 하는 상태 한 장. 모양은 모도리 data/tasks.json(스펙 7절) ──
_AGENT_STATE = {"work": "working", "stall": "waiting", "rest": "done"}


def _iso(ts: Any) -> "str | None":
    """모도리 허브는 시각을 RFC3339 글자로만 읽는다(숫자면 파일 시각으로 대신함)."""
    if not isinstance(ts, (int, float)) or ts <= 0:
        return None
    try:            # turn-at 에 nan·inf 가 들어 있어도 한 장 전체가 멈추지 않게
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None


def _board_id(raw: str, used: "set[str]") -> str:
    """모도리 id 는 영문·숫자·-·_·: 로 80자까지, 겹치면 안 된다 — 하나라도 어기면 허브가 목록 전체를 버린다.
    길면 끝을 해시로, 이미 쓴 id 면 빈 번호가 나올 때까지 -2, -3 … 을 붙인다."""
    import hashlib
    base = re.sub(r"[^A-Za-z0-9_:-]", "-", raw)
    if len(base) > 80:
        base = base[:71] + "-" + hashlib.sha1(raw.encode()).hexdigest()[:8]
    out, k = base, 1
    while out in used:
        k += 1
        tail = f"-{k}"
        out = base[:80 - len(tail)] + tail
    used.add(out)
    return out


MOVES_MAX = 20
MOVES_FRESH = 600.0      # 이보다 오래된 상자·편지는 뺀다 — 에이전트가 끝나 상자가 빠지면 잘려 있던 옛 편지가 새 소식처럼 들어온다


def _letters(rids: dict[str, str]) -> list[tuple[float, dict[str, Any]]]:
    """room-events.jsonl 끝부분의 room-send → 편지. 내용은 싣지 않는다. 깨진 줄은 그 줄만 버린다."""
    import hashlib
    try:
        text = marina_board_agents._tail_text(mst.marina_home() / "room-events.jsonl", 200_000)
    except OSError:
        return []
    out = []
    for raw in text.splitlines():
        if "room-send" not in raw:
            continue
        try:
            ev = json.loads(raw)
            if ev.get("type") != "room-send":
                continue
            ts, src, dst = float(ev.get("ts")), str(ev.get("from") or ""), str(ev.get("to") or "")
        except (ValueError, TypeError, AttributeError):
            continue
        if not ("/" in src and "/" in dst and _iso(ts)):        # '/' 가 없으면 방이 아니다(터미널에서 보낸 말)
            continue
        ids = [rids.get(x) or _board_id(f"room:{x}", set()) for x in (src, dst)]
        mid = hashlib.sha1(f"{ev.get('ts')}|{src}|{dst}".encode()).hexdigest()[:16]
        out.append((ts, {"id": f"letter:{mid}", "at": _iso(ts), "kind": "letter", "from": ids[0], "to": ids[1]}))
    return out


def _known(row: dict[str, Any]) -> dict[str, Any]:
    """모르는 칸은 뺀다(계약 — 짐작 금지)."""
    return {k: v for k, v in row.items() if v not in (None, "")}


def board_json(snap: dict[str, Any], guild: str = "", now: float | None = None) -> dict[str, Any]:
    """snapshot(full) → board.json 내용. 잠든 방(alive=False)은 넣지 않는다. 'stopped'(뜻밖에 죽음)·한도 대기는 snapshot 에 신호가 없어 아직 안 낸다."""
    now = time.time() if now is None else now
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    rids: dict[str, str] = {}
    boxes: list[tuple[float, dict[str, Any]]] = []
    for r in snap.get("sessions") or []:
        if not r.get("alive"):
            continue
        ref = str(r.get("ref") or "")
        rid = rids[ref] = _board_id(f"room:{ref}", used)
        project, _, room = ref.partition("/")
        tasks = list(r.get("tasks") or [])
        if r.get("asking") or r.get("permission"):
            state = "needs_input"
        elif r.get("busy"):
            state = "working"
        elif r.get("bg") or marina_board_agents._working(tasks):
            state = "waiting"
        else:
            state = "done"
        since = r.get("since") or None
        quiet = r.get("quiet")
        doing = str(r.get("doing") or "")
        out.append({"id": rid, "ref": ref, "title": str(r.get("ask") or "").strip() or str(r.get("lastAsk") or "").strip() or ref or "방", "source": "마리나", "assignee": ref, "state": state,
                    "progress": doing, "progressAt": _iso(now - quiet) if isinstance(quiet, (int, float)) else _iso(now),
                    "steps": [doing] if doing else [], "startedAt": _iso(since),
                    # 쉬는 방은 '마지막으로 일한 때' — 앱이 이걸로 오래 쉼을 가른다. 낡음 판정은 progressAt
                    "updatedAt": _iso(r["lastWork"]) if state == "done" and "lastWork" in r else _iso(now), "turnStartedAt": _iso(since),
                    "link": f"https://discord.com/channels/{guild}/{r.get('channelId')}" if guild and r.get("channelId") else None,
                    **({"chat": f"room-{r.get('channelId')}"} if mj.enabled(str(r.get("channelId"))) else {})})
        if "company" in r:
            out[-1].update(_known({"company": r["company"], "model": r.get("model"), "effort": r.get("effort"),
                                   "role": "lead", "project": project, "room": room}))
        out_at = out[-1]["updatedAt"]        # 방이 쉬면 쉬는 하위 에이전트도 그때까지 일한 것 — 늘 '방금'이면 끝난 카드가 안 빠진다
        agents = r["crew"] if "crew" in r else [t for t in tasks if t.get("kind") == "agent"]
        # id 를 먼저 다 정해야 손자가 부모 줄을 가리킬 수 있다. 같은 이름 하위 에이전트 둘(리드 둘 등)은 번호가 붙는다
        ids = [_board_id(f"{rid}/agent:{t.get('id')}", used) for t in agents]
        by_agent = {str(t.get("id")): i for t, i in zip(agents, ids) if not t.get("pane")}
        for t, aid in zip(agents, ids):
            idle = _AGENT_STATE.get(str(t.get("state") or "work"), "working") == state == "done"
            row = {"id": aid, "title": str(t.get("desc") or "").strip() or str(t.get("name") or "").strip() or "하위 에이전트",
                   "source": ref, "assignee": str(t.get("role") or t.get("name") or ""),
                   "state": _AGENT_STATE.get(str(t.get("state") or "work"), "working"), "updatedAt": out_at if idle else _iso(now), "progressAt": _iso(now),
                   "parent": by_agent.get(str(t.get("parentAgent") or ""), rid)}
            if "company" in r:
                started = t.get("startedAt")
                row.update(_known({"company": r["company"], "model": t.get("model"), "effort": t.get("effort"), "role": t.get("role"),
                                   "project": project, "room": room, "progress": t.get("progress"), "startedAt": _iso(started)}))
                if "startedAt" in row:
                    boxes.append((started, {"id": _board_id(f"box:{t.get('id')}", set()), "at": row["startedAt"], "kind": "box",
                                            "from": row["parent"], "to": aid}))
            out.append(row)
    moves = [m for at, m in sorted(boxes + _letters(rids), key=lambda x: x[0]) if now - at < MOVES_FRESH][-MOVES_MAX:]
    return {"staleMinutes": 2, "tasks": [], "sessions": out, "moves": moves}


def _modori_workspace() -> "Path | None":
    """모도리 허브 작업 폴더(있을 때만). 허브를 새로 깔거나 폴더를 만들지는 않는다."""
    ws = Path(os.environ.get("MODORI_WORKSPACE") or Path.home() / ".local/share/modori/workspace")
    return ws if ws.is_dir() else None


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_board(snap: dict[str, Any]) -> None:
    """snapshot 결과로 ~/.marina/board.json 을 쓴다(임시 파일 → rename 으로 읽는 쪽이 반쪽 파일을 못 보게). 실패해도 봇은 계속."""
    try:
        try:
            guild = str(ms.load_config().get("guildId") or "")
        except mst.SessionError:
            guild = ""
        board = board_json(snap, guild)
        _write_atomic(mst.marina_home() / "board.json", json.dumps(board, ensure_ascii=False))
    except Exception as exc:
        import marina_discord_bot as mb
        mb._log(f"board.json 쓰기 실패: {type(exc).__name__}: {exc}")
        return
    try:
        write_modori(board)
    except Exception as exc:
        import marina_discord_bot as mb
        mb._log(f"모도리 tasks.json 쓰기 실패: {type(exc).__name__}: {exc}")


def write_modori(board: dict[str, Any]) -> None:
    """같은 한 장을 모도리 '작업' 화면에도 — 허브 작업 폴더가 있을 때만. data/tasks.json 의 마리나 몫은 sessions·staleMinutes·moves 뿐이라
    tasks·archivedIds 등 다른 작성자(비서·프로그램)의 칸은 읽어서 그대로 둔다. 허브는 extensions/tasks.json 이 있어야 목록을 보인다."""
    ws = _modori_workspace()
    if ws is None:
        return
    path = ws / "data" / "tasks.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    doc = doc if isinstance(doc, dict) else {}
    doc.setdefault("tasks", [])
    doc.update(staleMinutes=board["staleMinutes"], sessions=board["sessions"], moves=board["moves"])
    _write_atomic(path, json.dumps(doc, ensure_ascii=False))
    ext = ws / "extensions" / "tasks.json"
    if not ext.exists():        # 형이 앱에서 끈 설정(enabled·deleted 칸)을 덮지 않게 없을 때만
        _write_atomic(ext, json.dumps({"name": "작업", "surfaces": [{"kind": "tasks", "id": "tasks"}]}, ensure_ascii=False))
