"""board.json 용 하위 에이전트·배경 작업 훑기"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import datetime
import json
import marina_engine_claude
import marina_session as ms
import os
import re
import time
import marina_room_rules as mru


_BG_SHELL = re.compile(r"Command running in background with ID: (\w+)")


_BG_AGENT = re.compile(r"agentId: (\w+)")


_BG_MOVED = re.compile(r"moved to the background \(ID: (\w+)\)")   # 시간 초과로 하네스가 백그라운드로 옮긴 명령(실측)


_MONITOR_START = re.compile(r"Monitor started \(task (\w+)(?:, (?:timeout (\d+)ms|expires in ([^)]*)))?")


_MONITOR_DEFAULT_S = 3600.0        # 만료 시각을 못 읽으면 이만큼 지나야 끝난 것으로(막는 쪽)


_TASK_DONE = re.compile(r"<task-id>(\w+)</task-id>.*?<status>(\w+)</status>", re.S)


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [str(b.get("text") or "") for b in content if isinstance(b, dict)]
    return []


def background_tasks(transcript: Path) -> list[dict[str, Any]]:
    """지금 뒤에서 도는 일(백그라운드 셸·서브에이전트) = 기록에서 시작됨 − 끝남 알림. 기록 끝 2MB 만 본다."""
    started, done = _scan_tasks(transcript)
    return [t for i, t in started.items() if i not in done]


def _scan_tasks(transcript: Path, monitors: "dict[str, dict[str, Any]] | None" = None) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """monitors 를 주면 Monitor 도구로 건 감시({id: {"at": 시작 시각(0=모름), "ttl": 만료까지 초}})도 채운다 — 셸·에이전트 목록과는 따로(대시보드 표시를 안 바꾼다)."""
    try:
        data = _tail_text(transcript)          # 끝 2MB 만 seek 로(통째로 읽지 않는다)
    except OSError:
        return {}, set()
    descs: dict[str, str] = {}
    bg_use: dict[str, str] = {}          # tool_use_id → 'shell'|'agent' (백그라운드로 띄운 것만, 리뷰 I1)
    started: dict[str, dict[str, Any]] = {}
    done: set[str] = set()
    for raw in data.splitlines():
        if "<task-id>" in raw:
            for m in _TASK_DONE.finditer(raw.replace("\\n", "\n")):
                if m.group(2) != "running":
                    done.add(m.group(1))
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        content = ((row.get("message") or {}) if isinstance(row, dict) else {}).get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and isinstance(b.get("input"), dict):
                descs[str(b.get("id"))] = str(b["input"].get("description") or b.get("name") or "")
                if b["input"].get("run_in_background") and b.get("name") in ("Bash", "Agent", "Task"):
                    bg_use[str(b.get("id"))] = "shell" if b.get("name") == "Bash" else "agent"
                elif b.get("name") == "Bash":
                    bg_use[str(b.get("id"))] = "moved"
                if b.get("name") == "Monitor":
                    bg_use[str(b.get("id"))] = "monitor"
                if b.get("name") in ("TaskStop", "KillShell", "KillBash"):    # 손으로 끈 건 알림이 없다(실측)
                    done.add(str(b["input"].get("task_id") or b["input"].get("shell_id") or b["input"].get("bash_id") or ""))
            elif b.get("type") == "tool_result":
                # 백그라운드로 띄운 도구의 결과만 — 동기 에이전트 결과·파일 내용 속 같은 글자는 무시(리뷰 I1)
                kind = bg_use.get(str(b.get("tool_use_id")))
                if not kind:
                    continue
                if kind == "monitor":
                    for t in _texts(b.get("content")):
                        m = _MONITOR_START.search(t)
                        if m and monitors is not None:
                            monitors[m.group(1)] = {"at": _row_time(row), "ttl": float(m.group(2)) / 1000.0 if m.group(2) else _MONITOR_DEFAULT_S}
                    continue
                rx = {"shell": _BG_SHELL, "agent": _BG_AGENT, "moved": _BG_MOVED}[kind]
                for t in _texts(b.get("content")):
                    for m in rx.finditer(t):
                        started[m.group(1)] = {"id": m.group(1), "kind": "agent" if kind == "agent" else "shell",
                                               "desc": descs.get(str(b.get("tool_use_id")), "")}
    return started, done


def _task_output(transcript: Path, task_id: str) -> Path | None:
    base = Path(os.environ.get("MARINA_CLAUDE_TMP") or "/private/tmp")
    hits = list(base.glob(f"claude-*/{transcript.parent.name}/{transcript.stem}/tasks/{task_id}.output"))
    return hits[0] if hits else None


def _agent_last_words(transcript: Path, task_id: str) -> str:
    p = transcript.parent / transcript.stem / "subagents" / f"agent-{task_id}.jsonl"
    try:
        lines = p.read_bytes()[-300_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if row.get("type") == "assistant":
            t = " ".join(x for x in _texts((row.get("message") or {}).get("content")) if x).strip()
            if t:
                return t
    return ""


AGENT_STALL = 600.0      # 에이전트 기록이 이만큼 안 움직이면 '일하는 중'이 아니라 '멈춤'(화면의 마지막 진행 문구는 그대로 남는다)


_IDLE_WORD = re.compile(r"\bidle\s*$")


def _mark_agents(tr: Path | None, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """에이전트마다 state — work(일함) · rest(화면에 idle, 끝났거나 쉼) · stall(기록이 AGENT_STALL 넘게 안 움직임, age 초).
    판정할 신호가 없으면(기록 파일을 못 찾음) 일하는 것으로 둔다 — 없는 걸 있다고 숨기지 않게."""
    d = tr.parent / tr.stem / "subagents" if tr else None
    names: dict[str, float] = {}
    if d:
        try:
            for m in d.glob("agent-*.meta.json"):
                try:
                    nm = str((json.loads(m.read_text()) or {}).get("name") or "")
                    names[nm] = max(names.get(nm, 0.0), m.with_name(m.name[:-len(".meta.json")] + ".jsonl").stat().st_mtime)
                except (OSError, ValueError, AttributeError):
                    pass
        except OSError:
            pass
    now = time.time()
    for t in tasks:
        if t["kind"] != "agent":
            continue
        t["state"] = "work"
        if t.get("pane") and _IDLE_WORD.search(t["desc"]):
            t["state"] = "rest"
            continue
        mt = names.get(str(t.get("name") or t["id"]))
        if mt is None and d and not t.get("pane"):
            try:
                mt = (d / f"agent-{t['id']}.jsonl").stat().st_mtime
            except OSError:
                pass
        if mt is not None and now - mt > AGENT_STALL:
            t["state"], t["age"] = "stall", now - mt
    return tasks


def _working(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in tasks if t.get("state", "work") == "work"]


def live_tasks(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """기록만 믿으면 틀린다 — 재시작으로 죽은 셸은 끝남 알림이 없다(실측). 셸은 화면의 'N shell' 수만큼(최근 것),
    에이전트는 지금 세션이 뜬 뒤 기록이 움직인 것만."""
    import marina_discord_bot as mb
    tr = mb._session_transcript(rec)
    if not tr:
        return _mark_agents(None, marina_engine_claude._pane_team(str(rec.get("tmux") or "")))
    started, done = _scan_tasks(tr)
    tasks = [t for i, t in started.items() if i not in done]
    n = marina_engine_claude._pane_shells(str(rec.get("tmux") or ""))
    shells = [t for t in tasks if t["kind"] == "shell"]
    keep = {t["id"] for t in (shells[-n:] if n else [])}
    born = mb._session_born(str(rec.get("tmux") or ""))
    for t in tasks:
        if t["kind"] == "agent":
            # 지금 세션(tmux)이 뜬 뒤에 움직인 에이전트만 — 그 전 것은 재시작으로 죽었다(알림이 안 와 있을 뿐)
            p = tr.parent / tr.stem / "subagents" / f"agent-{t['id']}.jsonl"
            try:
                if p.stat().st_mtime >= born:
                    keep.add(t["id"])
            except OSError:
                pass
    out = [t for t in tasks if t["id"] in keep]
    seen = {t["id"] for t in out}
    out += [t for t in _recent_agents(tr, born) if t["id"] not in seen and t["id"] not in done]
    return _mark_agents(tr, out + marina_engine_claude._pane_team(str(rec.get("tmux") or "")))


AGENT_FRESH = 300.0      # 빌드·긴 도구 호출로 몇 분 조용한 에이전트도 — 끝난 것은 끝남 알림으로 뺀다(리뷰 I2)


def _recent_agents(tr: Path, born: float = 0.0, fresh: float = AGENT_FRESH) -> list[dict[str, Any]]:
    """subagents/ 에서 최근 움직인 에이전트 = 도는 중. 띄운 줄이 기록 끝 2MB 밖이거나(긴 세션) 팀·중첩 에이전트라
    agentId 형식이 아니어도 잡힌다(실사용: ovation 19MB 기록, 팀장 에이전트가 띄운 손자 에이전트). 설명은 .meta.json."""
    d = tr.parent / tr.stem / "subagents"
    now, out = time.time(), []
    try:
        files = list(d.glob("agent-*.jsonl"))
    except OSError:
        return []
    for f in files:
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if now - m > fresh or m < born:
            continue
        try:
            meta = json.loads(f.with_suffix(".meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        out.append({"id": f.stem[len("agent-"):], "kind": "agent", "desc": str(meta.get("description") or meta.get("name") or "")[:80],
                    # 팀 에이전트의 agentType 은 붙인 이름이다 — 역할은 customAgentType 에(실측 2026-10-06)
                    "role": str(meta.get("customAgentType") or meta.get("agentType") or ""), "model": str(meta.get("model") or ""),
                    "name": str(meta.get("name") or "")})
    return out


_PANE_TAIL = re.compile(r"\s+(?:(\d+)h\s*)?(?:(\d+)m\s*)?(\d+)s\s*·.*$")


def _pane_now(text: str) -> str:
    """화면 상태 문구 끝의 '11m 30s · ↓ 194.7k tokens' 는 '· 11분' 으로 줄인다(초 단위만이면 뗀다)."""
    m = _PANE_TAIL.search(text)
    mins = int(m.group(1) or 0) * 60 + int(m.group(2) or 0) if m else 0
    return text if not m else text[:m.start()] + (f" · {mins}분" if mins else "")


def _pane_elapsed(text: str) -> "float | None":
    """화면 줄의 '7m 8s' → 초. 마지막으로 시작한(이어 쓴 것 포함) 뒤 지난 시간이다(실측 2026-12-22, 여섯 방 모두 초 단위로 맞음)."""
    m = _PANE_TAIL.search(text)
    return int(m.group(1) or 0) * 3600.0 + int(m.group(2) or 0) * 60 + int(m.group(3)) if m else None


PANE_SLACK = 20.0        # 화면 줄 경과 시간과 역할 훅 시작 시각의 허용 차이(초)


def _agent_meta(tr: Path, agent_id: str) -> dict[str, Any]:
    try:
        meta = json.loads((tr.parent / tr.stem / "subagents" / f"agent-{agent_id}.meta.json").read_text())
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _merge_pane(tr: Path, tasks: list[dict[str, Any]], old: "frozenset[str] | set[str]" = frozenset()) -> list[dict[str, Any]]:
    """같은 에이전트는 한 번만. 화면 아래 팀 목록 줄('pane')은 기록의 에이전트와 같은 이름·같은 역할·같은 설명이면
    그 항목에 합친다(항목의 "now" = 화면 상태 문구). 같은 역할이 여럿이면 경과 시간과 시작 시각이 맞는 것끼리 — 둘 중 하나를
    모를 때만 시작한 순서로. 짝이 없는 줄만 남는다. old = 지금 도는지 모르는 옛 기록 id — 역할만 같다고 붙이지 않는다(쉬는 줄은 예외).
    개수 판정(live_tasks 를 쓰는 #상태·restart_blockers)은 이 목록을 안 쓴다 — 표시만 합친다."""
    def norm(x: str) -> str:
        return " ".join(str(x).split())
    recs = [t for t in tasks if not t.get("pane") and t["kind"] == "agent"]
    for t in recs:
        meta = _agent_meta(tr, t["id"])
        t["name"] = str(t.get("name") or meta.get("name") or "")
        t["role"] = str(t.get("role") or meta.get("customAgentType") or meta.get("agentType") or "")
    runs, now = _role_runs(), time.time()
    began = {t["id"]: (runs.get(t["id"]) or {}).get("began") for t in recs}
    free = sorted(recs, key=lambda r: began[r["id"]] or 0.0)
    panes = [t for t in tasks if t.get("pane")]
    pairs: dict[int, dict[str, Any]] = {}

    def take(i: int, r: "dict[str, Any] | None") -> None:
        if r is not None and i not in pairs:
            free.remove(r)
            pairs[i] = r

    for i, t in enumerate(panes):
        take(i, next((r for r in free if r["name"] == t["id"]), None) or next((r for r in free if norm(r["desc"]) == norm(t["desc"])), None))
    took = [_pane_elapsed(t["desc"]) for t in panes]
    near = sorted((abs(now - began[r["id"]] - took[i]), i, r["id"]) for i, t in enumerate(panes) for r in free
                  if took[i] is not None and began[r["id"]] and r["role"] == t["id"])
    for gap, i, rid in near:
        if gap <= PANE_SLACK:
            take(i, next((r for r in free if r["id"] == rid), None) if i not in pairs else None)
    for i, t in enumerate(panes):
        rest = t.get("state") == "rest"
        take(i, next((r for r in (reversed(free) if rest else free) if r["role"] == t["id"] and (rest or r["id"] not in old)
                      and (took[i] is None or not began[r["id"]])), None) if i not in pairs else None)
    out = [t for t in tasks if not t.get("pane")]
    for i, t in enumerate(panes):
        if i in pairs:
            pairs[i]["now"], pairs[i]["paneState"] = t["desc"], t.get("state")
        else:
            out.append(t)
    return out


_starts_cache: dict[str, Any] = {"stamp": None, "val": {}}


def _role_runs() -> dict[str, dict[str, Any]]:
    """역할 훅 기록(끝 4MB)의 에이전트별 첫 start 줄 + began(마지막 start)·ended(마지막 stop).
    이어 쓰면 같은 id 로 start 가 또 난다 — 처음 것이 실제 시작, 마지막 것이 지금 도는 몫의 시작이다."""
    import marina_discord_roles
    path = marina_discord_roles._role_events_path()
    try:
        st = path.stat()
        stamp = (str(path), st.st_size, st.st_mtime_ns)
        if _starts_cache["stamp"] == stamp:
            return _starts_cache["val"]
        text = _tail_text(path, 4_000_000)
    except OSError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw in text.splitlines():
        if '"start"' not in raw and '"stop"' not in raw:
            continue
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not ev.get("agent") or not isinstance(ev.get("ts"), (int, float)):
            continue
        if ev.get("ev") == "start":
            out.setdefault(str(ev["agent"]), ev)["began"] = ev["ts"]
        elif ev.get("ev") == "stop" and str(ev["agent"]) in out:
            out[str(ev["agent"])]["ended"] = ev["ts"]
    _starts_cache.update(stamp=stamp, val=out)
    return out


def _first_row_time(path: Path) -> float:
    try:
        with open(path, "rb") as fh:
            row = json.loads(fh.readline(2_000_000))
    except (OSError, ValueError):
        return 0.0
    return _row_time(row) if isinstance(row, dict) else 0.0


def _finished(path: Path) -> bool:
    try:
        return _agent_finished(_agent_ends(path)[1])
    except OSError:
        return False


def crew(rec: dict[str, Any], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """board.json 의 하위 에이전트 줄 — live_tasks 결과(개수 판정용, 안 바꾼다)를 한 에이전트 한 줄로 합치고
    model·effort·role·시작·부모를 붙인다. 화면 줄과 짝이 없고 이미 끝난(end_turn) 기록은 뺀다."""
    import marina_discord_bot as mb
    agents = [dict(t) for t in tasks if t.get("kind") == "agent"]
    tr = mb._session_transcript(rec)
    if not tr:
        return agents
    sub = tr.parent / tr.stem / "subagents"
    records = [t for t in agents if not t.get("pane")]
    panes = [t for t in agents if t.get("pane")]
    have = {t["id"] for t in records}
    starts = _role_runs()
    born = mb._session_born(str(rec.get("tmux") or ""))
    # 끝남 알림 뒤에 이어 쓴 에이전트는 live_tasks 가 '끝남'으로 본다 — 마지막 start 가 마지막 stop 보다 늦으면 지금 도는 것이다
    again = [a for a in _recent_agents(tr, born) if a["id"] not in have and "ended" in (starts.get(a["id"]) or {})
             and starts[a["id"]]["began"] > starts[a["id"]]["ended"]]
    records += _mark_agents(tr, again)
    have |= {t["id"] for t in again}
    # 조용해서(AGENT_FRESH 넘게) 목록에서 빠진 것도 화면에 있으면 같은 id 로 — 짝지어진 것만 남긴다
    extra = _mark_agents(tr, [a for a in _recent_agents(tr, born, float("inf")) if a["id"] not in have]) if panes else []
    finished = {t["id"] for t in records if _finished(sub / f"agent-{t['id']}.jsonl")}
    extra_ids = {t["id"] for t in extra}
    merged = _merge_pane(tr, records + extra + panes, extra_ids | finished)
    roles = {str(e.get("role") or "") for e in starts.values()} - {"", "-"}
    out = []
    for t in merged:
        if t.get("pane"):       # 기록을 못 찾은 화면 줄 — 문구는 매번 바뀌므로 제목이 아니라 진행으로
            out.append(dict(t, progress=ms.clean_output(_pane_now(t["desc"])), desc=t["id"], role=t["id"] if t["id"] in roles else ""))
            continue
        paired = "now" in t
        if not paired and (t["id"] in finished or t["id"] in extra_ids):
            continue
        path = sub / f"agent-{t['id']}.jsonl"
        meta, ev = _agent_meta(tr, t["id"]), starts.get(t["id"]) or {}
        model, effort = marina_engine_claude._last_answer(path, sidechain=True)
        role = str(ev.get("role") or "")
        role = str(ev.get("type") or "") if role in ("", "-") else role
        if t.get("paneState") == "rest":
            t["state"] = "rest"
        t.update(model=model or str(ev.get("model") or meta.get("model") or ""), effort=effort or str(ev.get("effort") or ""),
                 role=role or str(t.get("role") or ""), startedAt=ev.get("ts") or _first_row_time(path) or None,
                 parentAgent=str(meta.get("parentAgentId") or ev.get("parent") or ""),
                 progress=ms.clean_output(_pane_now(t["now"])) if paired else "")
        out.append(t)
    return out


def _has_recent_agents(rec: dict[str, Any]) -> bool:
    """4초 판정용 — 파일이 사라지는 경합 등으로 루프를 막지 않게 실패는 '없음'(리뷰 I3)."""
    import marina_discord_bot as mb
    try:
        tr = mb._session_transcript(rec)
        return bool(tr and _recent_agents(tr, mb._session_born(str(rec.get("tmux") or ""))))
    except Exception:
        return False


def _agent_ends(path: Path) -> tuple[bytes, bytes]:
    """기록의 앞 20KB · 끝 300KB 만 — 수십 MB 기록을 30초마다 통째로 읽지 않게(리뷰 M2)."""
    with open(path, "rb") as fh:
        head = fh.read(20_000)
        size = fh.seek(0, 2)
        fh.seek(max(0, size - 300_000))
        return head, fh.read()


def _agent_finished(tail: bytes) -> bool:
    """마지막 줄이 end_turn 인 assistant = 끝난 에이전트. 동기·중첩·팀 에이전트는 끝남 알림이 본 기록에 안 찍힌다(리뷰 I2)."""
    for raw in reversed(tail.decode("utf-8", "replace").splitlines()):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            return False
        return (isinstance(row, dict) and row.get("type") == "assistant"
                and (row.get("message") or {}).get("stop_reason") == "end_turn")
    return False


_MODEL_USED = re.compile(r'"model"\s*:\s*"(claude-[\w.-]+)"')


def _short_model(model: str) -> str:
    """claude-sonnet-5-5 → 'sonnet 5.5' · claude-haiku-4-5-20251001 → 'haiku 4.5'. 이미 짧은 이름(sonnet · inherit)은 그대로."""
    m = re.match(r"claude-([a-z]+)(?:-(\d+)(?:-(\d{1,2}))?(?!\d))?", model)
    if not m:
        return model
    ver = ".".join(x for x in (m.group(2), m.group(3)) if x)
    return m.group(1) + (f" {ver}" if ver else "")


def _agents_running(rec: dict[str, Any], fresh: float = AGENT_FRESH) -> list[dict[str, Any]]:
    """지금 도는 서브에이전트 + 그 기록 파일. 끝남 알림이 왔거나 기록이 end_turn 으로 끝난 것은 뺀다.
    채팅방 세션은 Agent 도구가 없다 — 보지 않는다(혼잣말이 방 사람들에게 나가지 않게, 리뷰 M3)."""
    import marina_discord_bot as mb
    name = str(rec.get("tmux") or "")
    if rec.get("kind") in mru.CHAT_KINDS or not name or not ms.tmux_alive(name):
        return []
    tr = mb._session_transcript(rec)
    recent = _recent_agents(tr, mb._session_born(name), fresh) if tr else []
    if not tr or not recent:
        return []
    done = _scan_tasks(tr)[1]
    d = tr.parent / tr.stem / "subagents"
    out = []
    for a in recent:
        p = d / f"agent-{a['id']}.jsonl"
        try:
            tail = _agent_ends(p)[1]
        except OSError:
            continue
        if a["id"] in done or _agent_finished(tail):
            continue
        used = _MODEL_USED.findall(tail.decode("utf-8", "replace"))      # meta 는 지정값(sonnet) — 실제 쓴 모델·버전은 기록에
        out.append(dict(a, path=p, model=_short_model(used[-1] if used else str(a.get("model") or ""))))
    return out


def _tail_text(path: Path, size: int = 2_000_000) -> str:
    """파일 끝 size 바이트만(seek) — 수십 MB 기록을 통째로 읽지 않는다."""
    with open(path, "rb") as fh:
        end = fh.seek(0, 2)
        fh.seek(max(0, end - size))
        return fh.read().decode("utf-8", "replace")


def _row_time(row: dict[str, Any]) -> float:
    try:
        return datetime.datetime.fromisoformat(str(row.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
