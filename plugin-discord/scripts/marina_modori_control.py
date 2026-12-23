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
SLEEP = "modori:sleep"           # task.move 로 비운 새 방 — 쉬는 대로 재운다(채널 id → 그 전에는 안 재우는 시각)
SLEEP_AFTER_S = 60.0             # 알림 글을 읽기 시작할 틈
ROUTE_OPS = ("task.route", "task.move")
MAX_AGE = 600.0
_live: set[str] = set()          # 이 프로세스에서 지금 돌고 있는 것
_threads: list[threading.Thread] = []
_apply_lock = threading.Lock()
_new_lock = threading.Lock()     # 새 방 이름이 겹치지 않게 한 번에 하나씩
_unsaved: dict[str, str] = {}    # DB 에 못 적은 결과(cid → json) — 앱에는 이것을 보이고 나중에 다시 적는다
READ_TRIES = 3


class Refused(Exception):
    """안 하는 이유 — 그대로 앱에 보인다."""


# ── 결과 저장 ──
def stored(cid: str) -> Optional[dict[str, Any]]:
    """저장한 결과. 모르는 id·못 읽음은 None."""
    try:
        return json.loads(_unsaved.get(cid) or mj.meta_get(KEY + cid, "") or "null")
    except ValueError:
        return None


def _save(cid: str, value: str) -> bool:
    mj.meta_set(KEY + cid, value)                      # 실패를 삼키므로 다시 읽어 확인
    if mj.meta_get(KEY + cid, "") != value:
        _unsaved[cid] = value
        return False
    _unsaved.pop(cid, None)
    return True


def _put(cid: str, state: str, message: str, room: Optional[str], route: Optional[dict] = None) -> bool:
    return _save(cid, json.dumps(dict({"state": state, "message": message, "room": room},
                                      **({"route": route} if route else {})), ensure_ascii=False))


def _room_id(e: dict[str, Any]) -> Optional[str]:
    room = str(e.get("channelId") or "")
    return room if room.startswith("room-") else None


def accept(e: dict[str, Any], ident: str) -> Optional[bool]:
    """받자마자 'queued' 로 적는다. True = 처리 줄에 세워라, False = 이미 끝난 것, None = 기록을 못 읽어 나중에."""
    raw = mj.meta_get(KEY + ident, None)
    if raw == "":
        return None
    if raw is None:
        if _put(ident, "queued", "곧 할게", _room_id(e)):
            return True
        _unsaved.pop(ident, None)                      # 다리가 이 글을 다시 받는다
        return None
    state = (stored(ident) or {}).get("state")
    if state == "running" and ident not in _live:          # 하던 중에 봇이 죽었다 — 다시 하지 않는다
        _put(ident, "unknown", "하다가 마리나 봇이 다시 켜졌어 — 됐는지 확인해 줘", _room_id(e))
        return False
    return state == "queued"


def _finish(bridge: Any, e: dict[str, Any], ident: str, ok: bool, message: str) -> None:
    _put(ident, "ok" if ok else "failed", message, _room_id(e), e.get("_route"))
    _live.discard(ident)
    with bridge.lock:
        bridge.inflight.discard(int(e.get("seq") or 0))
    room = _room_id(e)
    if room and e.get("op") != "seen":
        bridge._note(room[len("room-"):], ident, ("⚙️ " if ok else "⚠️ ") + message)


def _age(e: dict[str, Any]) -> float:
    try:
        at = datetime.datetime.fromisoformat(str(e.get("timestamp")).replace("Z", "+00:00"))
        return time.time() - at.timestamp()
    except ValueError:
        return 0.0


def run(bridge: Any, e: dict[str, Any], ident: str) -> None:
    """방 줄에서 부른다. 압축은 쉬기를 기다리므로 따로 띄워 같은 방의 다음 조작을 막지 않는다."""
    import marina_modori_bridge
    for _ in range(READ_TRIES):
        cur = stored(ident)
        if cur or bridge.stopping.wait(marina_modori_bridge.RETRY_S):
            break
    if cur and cur.get("state") != "queued":
        return
    _live.add(ident)
    if not cur or not _put(ident, "running", "하는 중", _room_id(e)):     # 못 읽거나 못 적으면 안 한다(두 번 하기를 막는 자리)
        _finish(bridge, e, ident, False, "기록 DB 를 못 써서 안 했어 — 다시 눌러 줘")
        return

    new = e.get("kind") == "task.new" or e.get("op") == "task.new"
    routed = str(e.get("op")) if e.get("op") in ROUTE_OPS else ""

    def go() -> None:
        try:
            if routed:
                import marina_modori_route as mrt
                message = (mrt.route if routed == "task.route" else mrt.move)(bridge, e, ident)
            else:
                message = _new_task(bridge, e, ident) if new else _execute(e, ident)
            _finish(bridge, e, ident, True, message)
        except (Refused, mst.SessionError) as exc:
            _finish(bridge, e, ident, False, str(exc)[:300])
        except Exception as exc:
            print(f"modori control {ident}: {exc!r}")
            _finish(bridge, e, ident, False, f"못 했어 — {exc}"[:300])

    if new or routed or e.get("op") == "compact":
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
        paths, lost = bridge._files(Path(str(rec.get("stateDir") or "/nonexistent")), e, rec)
        reply.tell(br._name(rec), text or "(첨부를 보냈어)", long=True, origin=mj.APP, files=paths, tail=f" [첨부: {', '.join(paths)}]" if paths else "")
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
    import marina_local_model as mlm
    picked = {k: str(e.get(k) or "") for k in ("model", "effort")}
    cat = _catalog(engine, wait=20.0) if any(picked.values()) else {}
    for k, v in picked.items():
        allowed = [x["id"] for x in cat.get("models" if k == "model" else "efforts", [])]
        if v and v not in allowed:
            raise Refused(f"모르는 {'모델' if k == 'model' else '에포트'}야: {v}")
    lost: list[str] = []

    def first(channel: str) -> str:
        sd = mst.state_dir(project, slug)
        paths, missing = bridge._files(sd, e, {"stateDir": str(sd), "model": picked["model"]})
        lost.extend(missing)
        body = (text or "(첨부를 보냈어)") + (f" [첨부: {', '.join(paths)}]" if paths else "")
        mid = mj.new_mid()
        row = mj.record(channel, "owner", key=br._ext(f"m:{ident}"), text=text, files=paths, modori_id=ident, origin=mj.APP)
        if row is not None:          # 채널이 있으면 디코에도 올린다(채널 없는 방은 queue 가 거른다)
            mj.annotate(row, mid=mid, post=(reply.TELL_MARK + body)[:2000])
            mj.bind_mid(mid, row)
            mj.queue(row)
        return ms.new_task_first_prompt(body, channel=channel, mid=mid)

    with _new_lock:
        if picked["model"] in mlm.MODELS:
            # 로컬 모델은 지시를 밖에 보내지 않는다(slug 도 LLM 없이). 터널이 안 되면 워크트리를 만들기 전에 멈춘다
            try:
                mlm.ensure_tunnel(picked["model"])
            except mst.SessionError as exc:
                raise Refused(str(exc))
            slug = ms.unique_slug(project, time.strftime("task-%m%d-%H%M"))
        else:
            slug = ms.unique_slug(project, ms.suggest_slug(text))
        r = ms.cmd_new(project, slug, ms.extract_base(project, text), start=False, title=ms.task_title(text),
                       first=first, codex=engine == "codex", gemini=engine == "gemini", discord="auto",
                       scope=lambda: ms.launch_env_scope(None), **picked)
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
    if op == "seen":                     # 자는 방도 되고 대화에 줄을 안 남긴다
        return _seen(ch, value)
    alive = ms.tmux_alive(str(rec.get("tmux") or ""))
    if op not in ops(rec, alive):
        why = "이미 켜져 있어" if op == "wake" and alive else None
        if not alive:
            why = {"compact": "자는 방은 압축할 게 없어", "sleep": "이미 자고 있어"}.get(op)
        raise Refused(why or "이 방에서는 안 돼")
    if op in ("model", "effort"):
        return _pick(rec, ch, ident, op, value, alive)
    if op == "account":
        return _account(rec, ch, ident, value, alive)
    ref = f"{rec.get('project')}/{rec.get('task')}"
    if op == "compact":
        left = MAX_AGE - _age(e)
        deadline, tmux = time.time() + left, str(rec.get("tmux"))
        done = mds.run_slash(tmux, "/compact", ch, "", guard=lambda: time.time() < deadline, timeout=left,
                             free_while_waiting=True)
        up = ms.tmux_alive(tmux)
        if not done:
            raise Refused("방이 안 쉬어서 압축을 못 했어" if up else "방이 꺼져서 압축을 못 했어")
        if not up:
            raise Refused("압축하는 중에 방이 꺼졌어 — 됐는지 확인해 줘")
        return "압축했어"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    with ms.room_lock(sd, wait=ms.ROOM_LOCK_WAIT) as got:
        if not got:
            raise Refused("방이 켜지거나 다시 뜨는 중이야 — 잠시 뒤에")
        if op == "sleep":
            why = mdr.restart_blockers(rec)
            if why:
                raise Refused("일하는 중이라 안 재웠어: " + ", ".join(why))
            _stop(rec)
            return "재웠어"
        started = ms.start_with_launch_env(ref, sd) if ms.launched_by() == "daemon" else ms.cmd_start(ref)
        if started[1]:
            raise Refused("못 깨웠어: " + "; ".join(started[1]))
        return "깨웠어"


def _stop(rec: dict[str, Any]) -> None:
    mrl.cli_stop(types.SimpleNamespace(ref=f"{rec.get('project')}/{rec.get('task')}"))


def _seen(ch: str, value: str) -> str:
    """홈의 '확인했어요' — 본 답의 줄 번호. 뒤로 가지 않는다(같은 방 조작은 한 줄로 서서 겹치지 않는다)."""
    if not re.fullmatch(r"[0-9]{1,18}", value):
        raise Refused("확인할 줄 번호가 아니야")
    n = max(int(value), int(mj.meta_get(mj.SEEN + ch, "") or 0))
    mj.meta_set(mj.SEEN + ch, str(n))
    if mj.meta_get(mj.SEEN + ch, "") != str(n):          # 쓰기 실패를 삼키므로 다시 읽어 확인
        raise Refused("기록 DB 를 못 써서 확인 못 했어 — 다시 눌러 줘")
    return "확인했어"


def _pick(rec: dict[str, Any], ch: str, ident: str, op: str, value: str, alive: bool) -> str:
    known = [x["id"] for x in _catalog(_engine(rec), wait=20.0)[op + "s"]]
    if value not in known:
        raise Refused("이 방에서 고를 수 없는 값이야" if known else "고를 목록을 못 읽었어 — 잠시 뒤에")
    if op == "model":
        import marina_local_model as mlm
        if value in mlm.MODELS:
            if rec.get("kind"):
                raise Refused("젬마는 개발 방에서만 고를 수 있어")
            try:
                mlm.ensure_tunnel(value)       # 못 붙으면 지금 세션을 그대로 둔다
            except mst.SessionError as exc:
                raise Refused(str(exc))
    mr._update_session(rec, **{op: value})
    word = "모델" if op == "model" else "에포트"
    if not alive:
        return f"{word}: {value} — 다음에 깨어날 때부터"
    _later(ch, ident)
    return f"{word}: {value} — 쉬는 대로 다시 띄워서 적용할게(대화는 이어져)"


def _account(rec: dict[str, Any], ch: str, ident: str, value: str, alive: bool) -> str:
    """디코 /account 와 달리 하던 일을 끊지 않는다 — 방 고정만 적고 다시 띄우기는 model·effort 처럼 미룬다."""
    if value not in ms.accounts():
        raise Refused("없는 계정이야")
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    ms.set_account(sd, value)
    label = ms.account_label(value)
    if not alive:
        return f"계정: {label} — 다음에 깨어날 때부터"
    if ms.running_account(sd) == value:
        return f"계정: {label} — 이미 이 계정으로 떠 있어"
    _later(ch, ident)
    return f"계정: {label} — 쉬는 대로 다시 띄워서 적용할게(대화는 이어져)"


# ── 쉬는 대로 재우기(task.move 가 비운 방) ──
def _sleeping() -> dict[str, list[float]]:
    """채널 → [이 뒤에 형 글이 있으면 취소, 이 전에는 안 재움]."""
    try:
        return json.loads(mj.meta_get(SLEEP, "") or "{}")
    except ValueError:
        return {}


def sleep_later(ch: str, on: bool = True, since: Optional[float] = None) -> None:
    """on=False 는 그 방에 새 일이 들어가 예약을 푸는 것."""
    with _apply_lock:
        items = _sleeping()
        if on:
            items[ch] = [since or time.time(), time.time() + SLEEP_AFTER_S]
        elif items.pop(ch, None) is None:
            return
        mj.meta_set(SLEEP, json.dumps(items))


def _sleep_idle() -> None:
    due = {ch: since for ch, (since, after) in _sleeping().items() if time.time() >= after}
    if not due:
        return
    import marina_modori_bridge
    import marina_modori_route
    rooms = marina_modori_bridge._rooms()
    for ch, since in due.items():
        said = mj.route_rows([ch], time.time() + 1, marina_modori_route.NOTICE_HEAD, 1, ("owner",)).get(ch) or []
        if any(x["at"] > since for x in said):
            sleep_later(ch, False)          # 예약 뒤에 형이 다시 썼다 — 쓰는 방은 안 재운다
            continue
        rec = rooms.get(ch)
        if rec and ms.tmux_alive(str(rec.get("tmux") or "")):
            with ms.room_lock(Path(str(rec.get("stateDir") or "/nonexistent")), wait=0) as got:
                if not got or mdr.restart_blockers(rec):
                    continue
                try:
                    _stop(rec)
                except mst.SessionError as exc:
                    print(f"modori sleep {ch}: {exc}")
                    continue
        sleep_later(ch, False)


# ── 미룬 다시 띄우기 ──
def _pending() -> dict[str, str]:
    try:
        return json.loads(mj.meta_get(APPLY, "") or "{}")
    except ValueError:
        return {}


def _save_pending(items: dict[str, str]) -> None:
    mj.meta_set(APPLY, json.dumps(items))


def _later(ch: str, ident: str) -> None:
    with _apply_lock:
        _save_pending(dict(_pending(), **{ch: ident}))


def apply_pending(bridge: Any) -> None:
    """쉬는 방만 이어서 다시 띄운다. 그새 잠든 방은 다음 기동에 저절로 적용된다. 못 적은 결과도 여기서 다시 적는다."""
    for cid, value in list(_unsaved.items()):
        _save(cid, value)
    import marina_modori_route
    marina_modori_route.flush()
    _sleep_idle()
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
                done, failed = mdr.force_restart([f"{rec.get('project')}/{rec.get('task')}"], only_if_clear=True)
            except mst.SessionError:
                continue                                      # 다른 재시작이 도는 중
            if not done and not failed:
                continue                                      # 끄기 직전에 일이 생겼다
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
    import marina_local_model as mlm
    models = _items((n, n.capitalize()) for n in names)
    return {"models": models + mlm.catalog_rows(), "efforts": _items((w, w) for w in levels)}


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
                    got = {"models": [], "efforts": []}
                import marina_local_model as mlm
                def partial(v: dict) -> bool:      # 비었거나 로컬 모델뿐 = 도구 목록을 못 읽었다
                    return all(m["id"] in mlm.MODELS for m in v.get("models") or [])
                if not partial(got):
                    _cache[engine] = (time.time(), got)
                elif partial(_cache.get(engine, (0.0, {}))[1]):      # 못 주는 도구를 부를 때마다 기다리지 않게 — 1분 뒤 다시
                    _cache[engine] = (time.time() - CACHE_S + 60, got)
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
    import marina_local_model as mlm
    if mlm.involved(rec):       # 로컬 모델엔 계정·에포트가 없다
        out = [op for op in out if op not in ("account", "effort")]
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


def projects() -> list[str]:
    try:
        rows = json.loads((mst.marina_home() / "projects.json").read_text(encoding="utf-8")).get("projects") or []
    except (OSError, ValueError):
        return []
    return [str(p["id"]) for p in rows if isinstance(p, dict) and p.get("id")]


def options() -> dict[str, Any]:
    import marina_modori_bridge
    for name in _READERS:
        _catalog(name)                                       # 셋을 함께 읽기 시작
    deadline = time.time() + 0.6                             # 처음 한 번만 — 앱은 1초 안에 답을 기다린다
    engines = []
    for name in _READERS:
        have = _catalog(name, wait=max(0.0, deadline - time.time()))
        engines.append({"id": name, "title": TITLES[name], **have})
    import marina_modori_route
    movable = set(marina_modori_route.projects())            # "route" = task.route·task.move 가 보낼 수 있는 곳
    return {"projects": [{"id": p, "title": p, "route": p in movable} for p in projects()],
            "engines": engines,
            "accounts": [{"id": a, "label": ms.account_label(a)} for a in ms.accounts()],
            "rooms": [dict(_room_row(ch, rec), route=bool(mst._is_dev_room(rec)))
                      for ch, rec in marina_modori_bridge._rooms().items() if not rec.get("archived")]}
