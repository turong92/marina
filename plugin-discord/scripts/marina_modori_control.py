"""모도리 방 조작 — control 이벤트 처리·결과 저장, 고를 목록(options).
약속: docs/handoff/2026-12-23-modori-move-contract.md '방 조작 약속'. 다리(marina_modori_bridge)가 받아서 넘기고,
code.sock(marina_code_server)이 결과와 목록을 읽는다. model·effort 는 방 기록에만 적는다 — 입력창에 /model·/effort 를
치면 맥 전체 기본값이 바뀐다."""
from __future__ import annotations

import datetime
import json
import re
import shutil
import subprocess
import threading
import time
import types
from pathlib import Path
from typing import Any, Callable, Optional

import marina_session as ms
import marina_room_store as mst
import marina_journal as mj
import marina_engine
import marina_codex
import marina_room_life as mrl
import marina_discord_restart as mdr
import marina_discord_slash as mds
import marina_discord_renew as mr

KINDS = ("control", "task.new")
KEY = "modori:ctl:"              # + clientId → {"state","message","room"}
APPLY = "modori:apply"           # model·effort 를 바꿨는데 일하는 중이라 다시 띄우기를 미룬 방(채널 id → clientId)
MAX_AGE = 600.0
_live: set[str] = set()          # 이 프로세스에서 지금 돌고 있는 것
_threads: list[threading.Thread] = []
_apply_lock = threading.Lock()
_new_lock = threading.Lock()     # 새 방 이름이 겹치지 않게 한 번에 하나씩


class Refused(Exception):
    """안 하는 이유 — 그대로 앱에 보인다."""


# ── 결과 저장 ──
def stored(cid: str) -> Optional[dict[str, Any]]:
    """저장한 결과. 모르는 id·못 읽음은 None."""
    try:
        return json.loads(mj.meta_get(KEY + cid, "") or "null")
    except ValueError:
        return None


def _put(cid: str, state: str, message: str, room: Optional[str]) -> None:
    mj.meta_set(KEY + cid, json.dumps({"state": state, "message": message, "room": room}, ensure_ascii=False))


def _room_id(e: dict[str, Any]) -> Optional[str]:
    room = str(e.get("channelId") or "")
    return room if room.startswith("room-") else None


def accept(e: dict[str, Any], ident: str) -> Optional[bool]:
    """받자마자 'queued' 로 적는다. True = 처리 줄에 세워라, False = 이미 끝난 것, None = 기록을 못 읽어 나중에."""
    raw = mj.meta_get(KEY + ident, None)
    if raw == "":
        return None
    if raw is None:
        _put(ident, "queued", "곧 할게", _room_id(e))
        return True if stored(ident) else None
    state = (stored(ident) or {}).get("state")
    if state == "running" and ident not in _live:          # 하던 중에 봇이 죽었다 — 다시 하지 않는다
        _put(ident, "unknown", "하다가 마리나 봇이 다시 켜졌어 — 됐는지 확인해 줘", _room_id(e))
        return False
    return state == "queued"


def _finish(bridge: Any, e: dict[str, Any], ident: str, ok: bool, message: str) -> None:
    _put(ident, "ok" if ok else "failed", message, _room_id(e))
    _live.discard(ident)
    with bridge.lock:
        bridge.inflight.discard(int(e.get("seq") or 0))
    room = _room_id(e)
    if room:
        bridge._note(room[len("room-"):], ident, ("⚙️ " if ok else "⚠️ ") + message)


def _age(e: dict[str, Any]) -> float:
    try:
        at = datetime.datetime.fromisoformat(str(e.get("timestamp")).replace("Z", "+00:00"))
        return time.time() - at.timestamp()
    except ValueError:
        return 0.0


def run(bridge: Any, e: dict[str, Any], ident: str) -> None:
    """방 줄에서 부른다. 압축은 쉬기를 기다리므로 따로 띄워 같은 방의 다음 조작을 막지 않는다."""
    if (stored(ident) or {}).get("state") != "queued":
        return
    _live.add(ident)
    _put(ident, "running", "하는 중", _room_id(e))
    if (stored(ident) or {}).get("state") != "running":     # 못 적으면 안 한다(두 번 하기를 막는 자리)
        _finish(bridge, e, ident, False, "기록 DB 를 못 써서 안 했어 — 다시 눌러 줘")
        return

    new = e.get("kind") == "task.new" or e.get("op") == "task.new"

    def go() -> None:
        try:
            _finish(bridge, e, ident, True, _new_task(bridge, e, ident) if new else _execute(e, ident))
        except (Refused, mst.SessionError) as exc:
            _finish(bridge, e, ident, False, str(exc)[:300])
        except Exception as exc:
            print(f"modori control {ident}: {exc!r}")
            _finish(bridge, e, ident, False, f"못 했어 — {exc}"[:300])

    if new or e.get("op") == "compact":
        t = threading.Thread(target=go, daemon=True)
        _threads[:] = [x for x in _threads if x.is_alive()] + [t]
        t.start()
    else:
        go()


def join() -> None:
    for t in list(_threads):
        t.join()


# ── 새 할 일 ──
def _new_task(bridge: Any, e: dict[str, Any], ident: str) -> str:
    """folder new = 새 워크트리+방+첫 지시, room-<id> = 그 방에 새 할 일로. 새 방이면 e 의 channelId 를 그 방으로 바꾼다."""
    import marina_modori_bridge as br
    import marina_modori_reply as reply
    if _age(e) > MAX_AGE:
        raise Refused("너무 늦게 도착해서 안 했어")
    text, folder = str(e.get("text") or ""), str(e.get("folder") or "new")
    if folder != "new":
        rec = br._rooms().get(folder[len("room-"):]) if folder.startswith("room-") else None
        if not rec:
            raise Refused(f"모르는 방이야(또는 모도리 대화가 꺼져 있어): {folder}")
        paths, lost = bridge._files(Path(str(rec.get("stateDir") or "/nonexistent")), e)
        reply.tell(br._name(rec), text or "(첨부를 보냈어)", long=True, tail=f" [첨부: {', '.join(paths)}]" if paths else "")
        e["channelId"] = folder
        return "그 방에 보냈어" + (f" (첨부를 못 받았어: {', '.join(lost)})" if lost else "")
    project, engine = str(e.get("project") or ""), str(e.get("engine") or "auto")
    engine = "claude" if engine == "auto" else engine          # 패널의 새 작업과 같게
    try:
        mst.project_root(project)
    except mst.SessionError:
        raise Refused(f"모르는 프로젝트야: {project or '(없음)'}")
    if engine not in ("claude", "codex", "gemini"):
        raise Refused(f"모르는 회사야: {engine}")
    picked = {k: str(e.get(k) or "") for k in ("model", "effort")}
    cat = _catalog(engine, wait=20.0) if any(picked.values()) else {}
    for k, v in picked.items():
        allowed = [m["id"] for m in cat.get("models", [])] if k == "model" else cat.get("efforts", [])
        if v and v not in allowed:
            raise Refused(f"모르는 {'모델' if k == 'model' else '에포트'}야: {v}")
    lost: list[str] = []

    def first(channel: str) -> str:
        sd = mst.state_dir(project, slug)
        paths, missing = bridge._files(sd, e)
        lost.extend(missing)
        body = (text or "(첨부를 보냈어)") + (f" [첨부: {', '.join(paths)}]" if paths else "")
        mid = mj.new_mid()
        row = mj.record(channel, "owner", key=br._ext(f"m:{ident}"), text=text, files=paths, modori_id=ident, origin="modori")
        if row is not None:          # 채널이 있으면 디코에도 올린다(채널 없는 방은 queue 가 거른다)
            mj.annotate(row, mid=mid, post=(reply.TELL_MARK + body)[:2000])
            mj.bind_mid(mid, row)
            mj.queue(row)
        return ms.new_task_first_prompt(body, channel=channel, mid=mid)

    with _new_lock, ms.launch_env_scope(None):
        slug = ms.unique_slug(project, ms.suggest_slug(text))
        r = ms.cmd_new(project, slug, ms.extract_base(project, text), start=False, title=ms.task_title(text),
                       first=first, codex=engine == "codex", gemini=engine == "gemini", discord="auto", **picked)
    e["channelId"] = f"room-{r['channelId']}"
    notes = [f"{project}/{slug} 방을 만들었어"]
    if r.get("noChannel"):
        notes.append("디코 채널 없이 만들었어")
    if lost:
        notes.append(f"첨부를 못 받았어: {', '.join(lost)}")
    return " · ".join(notes)


# ── 조작 ──
def _execute(e: dict[str, Any], ident: str) -> str:
    if _age(e) > MAX_AGE:
        raise Refused("너무 늦게 도착해서 안 했어")
    import marina_modori_bridge
    ch = str(e.get("channelId") or "")[len("room-"):]
    rec = marina_modori_bridge._rooms().get(ch)
    if not rec:
        raise Refused("이 방은 모도리 대화가 꺼져 있어")
    op, value = str(e.get("op") or ""), str(e.get("value") or "")
    alive = ms.tmux_alive(str(rec.get("tmux") or ""))
    if op not in ops(rec, alive):
        why = "이미 켜져 있어" if op == "wake" and alive else None
        if not alive:
            why = {"compact": "자는 방은 압축할 게 없어", "sleep": "이미 자고 있어"}.get(op)
        raise Refused(why or "이 방에서는 안 돼")
    if op in ("model", "effort"):
        return _pick(rec, ch, ident, op, value, alive)
    if op == "account":
        return _account(rec, value, alive)
    ref = f"{rec.get('project')}/{rec.get('task')}"
    if op == "compact":
        deadline = time.time() + MAX_AGE - _age(e)
        if not mds.run_slash(str(rec.get("tmux")), "/compact", ch, "", guard=lambda: time.time() < deadline):
            raise Refused("방이 안 쉬어서 압축을 못 했어")
        return "압축했어"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    with ms.room_lock(sd, wait=ms.ROOM_LOCK_WAIT) as got:
        if not got:
            raise Refused("방이 켜지거나 다시 뜨는 중이야 — 잠시 뒤에")
        if op == "sleep":
            why = mdr.restart_blockers(rec)
            if why:
                raise Refused("일하는 중이라 안 재웠어: " + ", ".join(why))
            mrl.cli_stop(types.SimpleNamespace(ref=ref))
            return "재웠어"
        started = ms.start_with_launch_env(ref, sd) if ms.launched_by() == "daemon" else ms.cmd_start(ref)
        if started[1]:
            raise Refused("못 깨웠어: " + "; ".join(started[1]))
        return "깨웠어"


def _pick(rec: dict[str, Any], ch: str, ident: str, op: str, value: str, alive: bool) -> str:
    known = [x["id"] for x in _catalog(_engine(rec), wait=20.0)[op + "s"]]
    if value not in known:
        raise Refused("이 방에서 고를 수 없는 값이야" if known else "고를 목록을 못 읽었어 — 잠시 뒤에")
    mr._update_session(rec, **{op: value})
    word = "모델" if op == "model" else "에포트"
    if not alive:
        return f"{word}: {value} — 다음에 깨어날 때부터"
    with _apply_lock:
        _save_pending(dict(_pending(), **{ch: ident}))
    return f"{word}: {value} — 쉬는 대로 다시 띄워서 적용할게(대화는 이어져)"


def _account(rec: dict[str, Any], value: str, alive: bool) -> str:
    if value not in ms.accounts():
        raise Refused("없는 계정이야")
    waiting = alive and mdr.restart_status()
    mds.account_cmd(rec, value)
    label = ms.account_label(value)
    if not alive:
        return f"계정: {label} — 다음에 깨어날 때부터"
    if waiting:
        return f"계정: {label} — 다른 재시작이 돌고 있어서 다음에 뜰 때부터"
    return f"계정: {label} — 쉬는 대로 다시 띄울게"


# ── 미룬 다시 띄우기 ──
def _pending() -> dict[str, str]:
    try:
        return json.loads(mj.meta_get(APPLY, "") or "{}")
    except ValueError:
        return {}


def _save_pending(items: dict[str, str]) -> None:
    mj.meta_set(APPLY, json.dumps(items))


def apply_pending(bridge: Any) -> None:
    """쉬는 방만 이어서 다시 띄운다. 그새 잠든 방은 다음 기동에 저절로 적용된다."""
    if not _pending():
        return
    import marina_modori_bridge
    rooms = marina_modori_bridge._rooms()
    for ch, ident in _pending().items():
        rec = rooms.get(ch)
        if rec and ms.tmux_alive(str(rec.get("tmux") or "")):
            if mdr.restart_blockers(rec):
                continue
            try:
                _, failed = mdr.force_restart([f"{rec.get('project')}/{rec.get('task')}"])
            except mst.SessionError:
                continue                                      # 다른 재시작이 도는 중
            if failed:
                bridge._note(ch, ident + ":a", "⚠️ " + "; ".join(failed))
        with _apply_lock:
            _save_pending({k: v for k, v in _pending().items() if (k, v) != (ch, ident)})


# ── 고를 목록 ──
TITLES = {"claude": "클로드", "codex": "코덱스", "gemini": "제미나이"}
CACHE_S = 600.0
_cache: dict[str, tuple[float, dict[str, list]]] = {}
_reading: dict[str, threading.Thread] = {}


def _tool(*argv: str) -> str:
    exe = shutil.which(argv[0])
    if not exe:
        return ""
    r = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    return r.stdout if r.returncode == 0 else ""


def _items(pairs: Any) -> list[dict[str, str]]:
    return [{"id": i, "title": t} for i, t in pairs]


def _read_claude() -> dict[str, list]:
    text = " ".join(_tool("claude", "--help").split())
    model = re.search(r"--model <model> .*?\(e\.g\. (.*?)\)", text)
    effort = re.search(r"--effort <level> [^(]*\(([^)]*)\)", text)
    names = re.findall(r"'([\w.\-]+)'", model.group(1)) if model else []
    levels = [w.strip() for w in effort.group(1).split(",")] if effort else []
    return {"models": _items((n, n.capitalize()) for n in names), "efforts": _items((w, w) for w in levels)}


def _read_codex() -> dict[str, list]:
    cache = marina_codex.codex_home(marina_codex.DEFAULT_ACCOUNT) / "models_cache.json"
    rows = [m for m in json.loads(cache.read_text(encoding="utf-8"))["models"] if m.get("visibility") == "list"]
    levels = [[x["effort"] for x in m.get("supported_reasoning_levels") or []] for m in rows]
    common = [w for w in levels[0] if all(w in other for other in levels)] if levels else []   # 어느 모델에서나 되는 값만
    return {"models": _items((m["slug"], m.get("display_name") or m["slug"]) for m in rows),
            "efforts": _items((w, w) for w in common)}


def _read_gemini() -> dict[str, list]:
    pairs = [line.split("\t", 1) for line in _tool("agy", "models").splitlines() if "\t" in line]
    return {"models": _items((i.strip(), t.strip()) for i, t in pairs), "efforts": []}     # 에포트는 모델 이름에 들어 있다


_READERS: dict[str, Callable[[], dict[str, list]]] = {"claude": _read_claude, "codex": _read_codex, "gemini": _read_gemini}


def _catalog(engine: str, wait: float = 0.0) -> dict[str, list]:
    """도구가 실제로 받는 값. 뒤에서 읽어 두고 옛 것을 바로 돌려준다 — 처음만 wait 까지 기다린다. 못 읽으면 빈 목록."""
    at, value = _cache.get(engine, (0.0, None))
    if value is None or time.time() - at > CACHE_S:
        t = _reading.get(engine)
        if t is None or not t.is_alive():
            def read() -> None:
                try:
                    got = _READERS[engine]()
                except Exception as exc:
                    print(f"modori options {engine}: {exc!r}")
                    return
                if got["models"]:
                    _cache[engine] = (time.time(), got)
            t = _reading[engine] = threading.Thread(target=read, daemon=True)
            t.start()
        if value is None:
            t.join(wait)
            value = _cache.get(engine, (0.0, None))[1]
    return value or {"models": [], "efforts": []}


def warm() -> None:
    for name in _READERS:
        _catalog(name, wait=20.0)


def _engine(rec: dict[str, Any]) -> str:
    return marina_engine.hub_engine(rec).NAME     # 한 지시만 코덱스로 도는 클로드 방도 클로드 방


def ops(rec: dict[str, Any], alive: bool, wait: float = 20.0) -> list[str]:
    engine = _engine(rec)
    have = _catalog(engine, wait)
    out = [op for op in ("model", "effort") if have[op + "s"]]
    if engine == "claude":
        out.append("account")
    if alive and engine != "gemini":
        out.append("compact")
    if rec.get("tmux"):
        out.append("sleep" if alive else "wake")
    return out


def _room_row(ch: str, rec: dict[str, Any]) -> dict[str, Any]:
    engine = _engine(rec)
    alive = ms.tmux_alive(str(rec.get("tmux") or ""))
    try:
        answered = marina_engine.hub_engine(rec).answered_by(rec)
    except Exception:
        answered = {}
    model = str(rec.get("model") or answered.get("model") or "")
    ids = [x["id"] for x in _catalog(engine)["models"]]
    if model not in ids:                                     # 기록의 전체 이름(claude-opus-5-6) → 목록의 id(opus)
        model = next((i for i in ids if i in model.split("-")), model)
    ref = f"{rec.get('project')}/{rec.get('task')}"
    return {"id": f"room-{ch}", "ref": ref, "title": str(rec.get("title") or ref), "project": str(rec.get("project") or ""),
            "engine": engine, "model": model, "effort": str(rec.get("effort") or answered.get("effort") or ""),
            "account": ms.account_of(Path(str(rec.get("stateDir") or "/nonexistent"))) if engine == "claude" else "",
            "alive": alive, "ops": ops(rec, alive, wait=0.0)}


def options() -> dict[str, Any]:
    import marina_modori_bridge
    try:
        projects = json.loads((mst.marina_home() / "projects.json").read_text(encoding="utf-8")).get("projects") or []
    except (OSError, ValueError):
        projects = []
    for name in _READERS:
        _catalog(name)                                       # 셋을 함께 읽기 시작
    deadline = time.time() + 0.6                             # 처음 한 번만 — 앱은 1초 안에 답을 기다린다
    engines = []
    for name in _READERS:
        have = _catalog(name, wait=max(0.0, deadline - time.time()))
        engines.append({"id": name, "title": TITLES[name], **have})
    return {"projects": [{"id": p["id"], "title": p["id"]} for p in projects if isinstance(p, dict) and p.get("id")],
            "engines": engines,
            "accounts": [{"id": a, "label": ms.account_label(a)} for a in ms.accounts()],
            "rooms": [_room_row(ch, rec) for ch, rec in marina_modori_bridge._rooms().items() if not rec.get("archived")]}
