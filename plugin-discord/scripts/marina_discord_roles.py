"""역할 이벤트·에이전트 말 — #상태 위쪽 역할 블록·고정 글·하위 에이전트 한마디(marina_discord_bot 에서 뗌)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import datetime
import json
import marina_board_agents
import marina_session as ms
import os
import re
import time


def _role_events_path() -> Path:
    return Path(os.environ.get("ROLE_EVENTS") or Path.home() / ".local/state/roles/events.jsonl")


def _fmt_secs(x: Any) -> str:
    if not isinstance(x, (int, float)):
        return ""
    x = int(x)
    if x < 60:
        return f"{x}초"
    if x < 3600:
        return f"{x // 60}분"
    return f"{x // 3600}시간 {x % 3600 // 60}분"


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    return f"{round(n / 1000)}k" if n >= 1000 else str(n)


def _agent_tag(agent_id: str, name: str = "") -> str:
    """에이전트 꼬리표 — 줄들이 같은 에이전트 것인지 새로 뜬 것인지 구분(형 2026-10-06). 붙인 이름이 있으면 그것, 없으면 id 끝 4자."""
    import marina_discord_bot as mb
    return mb._clean(name)[:24] if name else agent_id[-4:]


def _fmt_role_event(ev: dict[str, Any]) -> str:
    """역할 이벤트 한 줄(role-hook 형식). 비역할 서브에이전트는 '서브에이전트'. 진행 줄(agent_words_tick)과 같은 꼬리표를 붙인다."""
    import marina_discord_bot as mb
    role = str(ev.get("role") or "-")
    who = role if role != "-" else "서브에이전트"
    if ev.get("agent"):
        who += "#" + _agent_tag(str(ev["agent"]))
    desc = mb._clean(str(ev.get("desc") or ""))[:80]
    kind = ev.get("ev")
    if kind == "override_blocked":
        return f"⚠️ {who} 모델 지정({ev.get('asked')}) 무시 — 역할표대로 {ev.get('model')}"
    if kind == "start":
        parts = [f"🤖 {who} {'이어 씀' if ev.get('resumed') else '시작'}"]
        if role != "-":
            parts.append(f"{ev.get('model')}/{ev.get('effort')}" if ev.get("effort") else str(ev.get("model")))
            sk = [str(x).split(":")[-1] for x in ev.get("skills") or []]
            if sk:
                parts.append(", ".join(sk))
        if desc:
            parts.append(desc)
        return " · ".join(parts)
    if kind == "stop":
        t = ev.get("tokens") if isinstance(ev.get("tokens"), dict) else {}
        n = sum(int(t.get(k) or 0) for k in ("in", "out", "cache_write"))
        return " · ".join([f"✅ {who} 끝"] + [x for x in (_fmt_secs(ev.get("secs")), _fmt_tokens(n)) if x])
    return ""


ROLE_EVENTS_MAX = 20


ROLE_ROWS = 6


def _role_block(rows: list[dict[str, Any]]) -> str:
    w = max([12] + [len(r["role"]) + 1 for r in rows])     # general-purpose 같은 긴 종류 이름에도 줄이 맞게
    return "### 🤖 이번 주 역할별" + "".join(
        f"\n`{r['role']:<{w}}{r['calls']:>3}회  {_fmt_tokens(r['tokens']):>5}`" + (f" {','.join(r['models'])}" if r["models"] and r["role"] != "기타" else "")
        for r in rows)


def role_events_tick() -> None:
    """role-hook 이벤트 파일을 오프셋부터 읽어, Discord 세션이면 에이전트가 고정된 지시 메시지 스레드에 한 줄씩(역할 에이전트 2026-10-04).
    파일이 줄었으면(회전) 처음부터. 깨진 줄·남의 세션·지시 메시지 없는 세션은 건너뛰고 오프셋만 전진.
    새 줄이 없어도 붙잡은 끝 줄이 있는 세션은 때가 됐는지 본다."""
    import marina_discord_bot as mb
    path, off_f = _role_events_path(), ms.marina_home() / "role-events.offset"
    try:
        size = path.stat().st_size
    except OSError:
        return
    if not off_f.exists():                       # 처음(또는 지워짐) — 지난 일을 지금 스레드에 쏟지 않게 끝에서 시작(리뷰 I4)
        off_f.write_text(str(size))
        return
    try:
        off = int(off_f.read_text().strip() or 0)
    except (OSError, ValueError):
        off = size
    if off > size:
        off = 0
    lines: list[bytes] = []
    if off != size:
        with open(path, "rb") as fh:
            fh.seek(off)
            chunk = fh.read(256_000)
        lines = chunk.split(b"\n")[:-1][:ROLE_EVENTS_MAX]      # 끝나지 않은 마지막 줄은 다음 판에
    if not lines and _held_dirs is not None and not _held_dirs:
        return                                    # 새 줄도 붙잡은 것도 없다 — 세션 목록도 안 읽는다
    by_sid = {str(r.get("sessionId")): r for r in ms.load_sessions() if r.get("sessionId") and r.get("channelId")}
    try:
        _role_events_post(lines, off, by_sid, off_f)
    except Exception as exc:                      # 예상 밖 오류여도 오프셋은 보내기 전에 저장됨(리뷰 I5)
        mb._log(f"role event: {exc!r}")


ROLE_STOP_HOLD = 20.0        # 끝 줄을 최소 이만큼 붙잡는다 — 이어 쓰기의 start(또는 리드의 첫 자식 start)가 도착할 여유. 0 = 붙잡지 않고 즉시 게시(테스트 전용)


ROLE_HOLD_MAX = 6 * 3600.0   # 붙잡기 상한 — 자식 stop 이 유실돼도 끝 줄이 영영 안 나가는 일이 없게


ROLE_PIN_TTL = 86400.0       # 마지막 이벤트 후 이만큼 지난 고정 기록은 지운다


_held_dirs: "set[str] | None" = None    # 붙잡은 끝 줄이 있는 세션 상태 폴더(메모리). None = 아직 안 훑음(봇 시작 직후) — 첫 틱에 한 번 훑는다


def _now() -> float:
    return time.time()


def _meta_parent_at(meta_path: Path) -> str:
    """하네스 meta(subagents/agent-<id>.meta.json)의 parentAgentId. 시작 줄엔 부모 칸이 비어 있다. 없으면 빈 문자열."""
    try:
        meta = json.loads(meta_path.read_text())
        return str(meta.get("parentAgentId") or "") if isinstance(meta, dict) else ""
    except (OSError, ValueError):
        return ""


def _meta_parent(rec: dict[str, Any], aid: str) -> str:
    import marina_discord_bot as mb
    tr = mb._session_transcript(rec)
    return _meta_parent_at(tr.parent / tr.stem / "subagents" / f"agent-{aid}.meta.json") if tr else ""


_CHAN_MID = re.compile(r'<channel\b[^>]*?\bchat_id="(\d+)"[^>]*?\bmessage_id="(\d+)"')


_TASK_ID = re.compile(r"<task-id>([^<\s]+)</task-id>")


TURN_SCAN_TAIL = 4_000_000       # 턴 시작을 찾느라 읽는 세션 기록 끝쪽 크기


def _row_text(row: dict[str, Any]) -> str:
    """user 행의 글 — 문자열이거나 text 블록들. tool_result 만 있는 행은 빈 문자열(턴의 시작이 아니다)."""
    c = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _turn_mid(rec: dict[str, Any], pins: dict[str, Any], desc: Any, ts: Any) -> str:
    """부모 없는 에이전트를 띄운 Agent 호출(설명 일치, 시작 직전 가장 가까운 것)의 턴이 무엇으로 시작됐나 → 고정할 지시 메시지.
    채널 메시지 → 그 id(이 방 것만) · 끝난 에이전트의 task-notification → 그 에이전트의 고정 mid, 에이전트가 아니면 더 앞으로 ·
    못 찾거나 읽기 실패 → 빈 문자열(호출자가 지금 mid 로). 새 에이전트를 처음 볼 때 한 번만 부른다."""
    import marina_discord_bot as mb
    try:
        desc = mb._clean(str(desc or ""))
        tr = mb._session_transcript(rec)
        if not desc or not tr:
            return ""
        rows = []
        lines = marina_board_agents._tail_text(tr, TURN_SCAN_TAIL).splitlines()
        for ln in lines[1:] if tr.stat().st_size > TURN_SCAN_TAIL else lines:      # 잘라 읽었으면 첫 줄은 잘렸을 수 있다
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and not r.get("isSidechain"):
                rows.append(r)
        t0 = float(ts) if isinstance(ts, (int, float)) and ts > 1e9 else 0.0
        hit = -1
        for i, r in enumerate(rows):
            if r.get("type") != "assistant" or (t0 and marina_board_agents._row_time(r) > t0 + 30):
                continue
            c = (r.get("message") or {}).get("content") if isinstance(r.get("message"), dict) else None
            for b in c if isinstance(c, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task") \
                        and mb._clean(str((b.get("input") or {}).get("description") or "")) == desc:
                    hit = i
        for r in reversed(rows[:hit] if hit >= 0 else []):
            if r.get("type") != "user":
                continue
            text = _row_text(r)
            if not text.strip():
                continue                                                  # tool_result 등 — 턴의 시작이 아니다
            ch = _CHAN_MID.findall(text)
            if ch:
                chat, mid = ch[-1]
                return mid if chat == str(rec.get("channelId") or "") else ""
            m = _TASK_ID.search(text)
            if m and "<task-notification>" in text:
                pp = pins.get(m.group(1))
                if pp:
                    return str(pp["mid"])
                continue                                                  # 에이전트가 아닌 작업(셸 등) — 더 앞 입력으로
            return ""                                                     # 모르는 입력(터미널 등)
    except Exception as exc:
        mb._log(f"turn mid: {exc!r}")
    return ""


def _pin_mid(pins: dict[str, Any], aid: str, parent: Any, mid_now: str, now: float, turn: Any = None) -> str:
    """에이전트의 줄을 쓸 지시 메시지. 처음 보면 부모의 것(없으면 띄운 턴의 것 turn(), 그것도 없으면 지금 것)에 고정하고, 이후엔 계속 그것.
    parent·turn 은 값 또는 호출 가능. 정할 mid 가 없으면 고정을 만들지 않고 빈 문자열."""
    p = pins.get(aid)
    if not p:
        par = str((parent() if callable(parent) else parent) or "")
        pp = pins.get(par) if par else None
        mid = str(pp["mid"]) if pp else str((turn() if callable(turn) else turn) or "") or mid_now
        if not mid:
            return ""
        p = pins[aid] = {"mid": mid, "ts": now, "parent": par}
    p["ts"] = now
    return str(p["mid"])


def _pin_info(p: dict[str, Any], role: Any, desc: Any) -> bool:
    """스레드 이름의 종류를 정하는 데 쓰는 역할·설명을 고정 기록에 처음 한 번 적는다(role 은 '-'·빈 값이면 역할 없음). 바뀌었으면 True."""
    import marina_discord_bot as mb
    role = "" if str(role or "-") == "-" else str(role)
    desc = mb._clean(str(desc or ""))[:80]
    changed = False
    if "role" not in p:
        p["role"] = role; changed = True
    if desc and not p.get("desc"):
        p["desc"] = desc; changed = True
    return changed


def _save_pins(sd: Path, pins: dict[str, Any], now: float) -> None:
    if sd.is_dir():
        ms._write_json(sd / "agent-threads.json", {k: v for k, v in pins.items() if now - float(v.get("ts") or 0) < ROLE_PIN_TTL})


def _clean_held(raw: dict[str, Any]) -> dict[str, Any]:
    return {a: h for a, h in raw.items() if isinstance(h, dict) and isinstance(h.get("ev"), dict) and isinstance(h.get("at"), (int, float))}


def _rearchive(rec: dict[str, Any], mid: str, restore_tag: str = "") -> None:
    """접혀 있던 스레드에 늦게 나간 줄이 스레드를 다시 열었다 — 그 스레드만 다시 접는다(기존 접기 함수 재사용).
    포럼 글이 완료였다면 그 줄이 진행중으로 되돌린 태그를 완료로 다시 단다(restore_tag)."""
    import marina_discord_bot as mb
    threads = mb._load_json_dict(Path(str(rec["stateDir"])) / "threads.json")
    if not threads.get(mid):                      # 못 읽었거나 없는 스레드 — keep 이 비면 열린 스레드를 몽땅 접는다
        return
    dc = ms.Discord(ms.read_token(ms.load_config()))
    ms.finish_progress(Path(str(rec["stateDir"])), mid)     # 되살아난 ⏳ 를 닫기 전에 ✅ 로(방의 봇 토큰으로)
    if restore_tag and ms.set_post_state(dc, str(threads[mid]), restore_tag, archived=True):    # 닫은 뒤 태그만 고치면 Discord 가 거절한다 — 한 번에
        sd = Path(str(rec["stateDir"]))
        afile = sd / "threads-archived.json"
        ms._write_json(afile, sorted(set(ms._json_list(afile)) | {mid})[-200:])
        return
    ms._archive_threads(rec, dc, keep=set(threads) - {mid})


def _role_events_post(lines: list[bytes], off: int, by_sid: dict[str, Any], off_f: Path) -> None:
    """한 판의 줄들은 스레드마다 메시지 하나로 묶는다 — 서브에이전트가 몰려도 도배 안 함(리뷰 M3).
    줄은 지금 지시가 아니라 에이전트가 처음 시작된 때의 지시 스레드에 쓴다(자식은 부모 것) — 질문을 더 해도 줄이 흩어지지 않게.
    끝 줄은 붙잡는다: 같은 에이전트의 start 가 오면 이어 쓰기라 둘 다 버리고(구조 판정 — 시간과 무관),
    그 에이전트를 부모로 둔 자식이 아직 도는 동안은 계속 붙잡고, 자식이 없으면 ROLE_STOP_HOLD 뒤에 쓴다."""
    import marina_discord_bot as mb
    global _held_dirs
    now = _now()
    groups: dict[tuple[str, str], tuple[dict[str, Any], list[str]]] = {}
    state: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}     # stateDir → (rec, pins, held)
    dirty: set[str] = set()
    mixed: set[tuple[str, str]] = set()                      # 풀려난 끝 줄 말고 다른 줄도 간 그룹 — 재접기 대상 아님

    def sess(rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        sdk = str(rec.get("stateDir") or "")
        if sdk not in state:
            sd = Path(sdk or "/nonexistent")
            raw = mb._load_json_dict(sd / "role-held.json")
            held = _clean_held(raw)
            if len(held) != len(raw):
                dirty.add(sdk)                                # 모양 틀린 항목은 버린다
            state[sdk] = (rec, ms._agent_pins(sd), held)
        return state[sdk]

    def add(rec: dict[str, Any], mid: str, text: str, released: bool = False) -> None:
        if mid and text:
            groups.setdefault((str(rec.get("stateDir")), mid), (rec, []))[1].append(text)
            if not released:
                mixed.add((str(rec.get("stateDir")), mid))

    for raw in lines:
        off += len(raw) + 1
        try:
            ev = json.loads(raw.decode("utf-8", "replace"))
            rec = by_sid.get(str(ev.get("session") or "")) if isinstance(ev, dict) else None
            if not rec:
                continue
            mid_now = str(ms._activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("mid") or "")
            aid = str(ev.get("agent") or "")
            if not aid or ev.get("ev") not in ("start", "stop"):
                add(rec, mid_now, _fmt_role_event(ev))
                continue
            _, pins, held = sess(rec)
            dirty.add(str(rec.get("stateDir") or ""))
            mid = _pin_mid(pins, aid, lambda: str(ev.get("parent") or "") or _meta_parent(rec, aid), mid_now, now,
                           lambda: _turn_mid(rec, pins, ev.get("desc"), ev.get("ts")))
            if not mid:
                continue
            p = pins[aid]
            _pin_info(p, ev.get("role"), ev.get("desc"))
            if not p.get("parent") and ev.get("parent"):
                p["parent"] = str(ev["parent"])
            prev, p["last"] = p.get("last"), ev["ev"]
            if ev["ev"] == "stop":
                if ROLE_STOP_HOLD > 0:
                    held[aid] = {"ev": ev, "at": now}       # 곧 start(이어 쓰기)가 오거나 자식이 도는 중일 수 있다 — 일단 붙잡는다
                else:
                    add(rec, mid, _fmt_role_event(ev))
                continue
            if held.pop(aid, None):                          # 끝 직후 시작 = 한 에이전트가 계속 도는 것 — 둘 다 안 쓴다
                continue
            if prev == "stop":
                ev["resumed"] = True                         # 끝 줄이 이미 나간 뒤의 start — '시작' 대신 '이어 씀'
            add(rec, mid, _fmt_role_event(ev))
        except Exception as exc:                              # 줄 하나가 이후 줄을 막지 않게(오프셋은 이미 전진 중)
            mb._log(f"role event line: {exc!r}")
    for rec in by_sid.values():                              # 새 줄이 없는 세션도 붙잡은 끝 줄의 때가 됐는지 본다(붙잡은 게 있는 세션만)
        if _held_dirs is None or str(rec.get("stateDir") or "") in _held_dirs:
            try:
                sess(rec)
            except Exception as exc:
                mb._log(f"role held load: {exc!r}")
    if _held_dirs is None:
        _held_dirs = set()
    for sdk, (rec, pins, held) in state.items():
        sd = Path(sdk or "/nonexistent")
        try:                                                  # 세션 하나의 모양 틀린 상태가 다른 세션 줄을 막지 않게
            before = set(held)
            if held:
                for k, v in pins.items():                    # 시작 때 meta 가 아직 없어 부모가 빈 채 고정된 자식 — 다시 읽어 채운다(에이전트당 최대 3번)
                    if not v.get("parent") and v.get("last") == "start" and int(v.get("pr") or 0) < 3:
                        v["pr"] = int(v.get("pr") or 0) + 1
                        v["parent"] = _meta_parent(rec, k)
                        dirty.add(sdk)
            for aid in list(held):
                kids = {k: v for k, v in pins.items() if v.get("parent") == aid}
                # 자식이 도는 중 — 마지막 이벤트가 start 이거나, 그 자식의 끝 줄도 아직 붙잡혀 있음(3단 중첩)
                live = any((v.get("last") == "start" and now - float(v.get("ts") or 0) < ROLE_HOLD_MAX) or k in held for k, v in kids.items())
                age = now - float(held[aid]["at"])
                quiet = now - max([float(held[aid]["at"])] + [float(v.get("ts") or 0) for v in kids.values()])   # 마지막 자식 이벤트 뒤에도 start 가 올 여유
                if age >= ROLE_HOLD_MAX or (quiet >= ROLE_STOP_HOLD and not live):
                    h = held.pop(aid)
                    add(rec, str(pins.get(aid, {}).get("mid") or ms._activity_state(sd).get("mid") or ""), _fmt_role_event(h["ev"]), released=True)
        except Exception as exc:
            mb._log(f"role held judge {sdk}: {exc!r}")
        try:
            if sdk in dirty or set(held) != before:
                if sd.is_dir():
                    ms._write_json(sd / "role-held.json", held)
                _save_pins(sd, pins, now)
        except Exception as exc:
            mb._log(f"role held save {sdk}: {exc!r}")
        (_held_dirs.add if held else _held_dirs.discard)(sdk)
    if lines:
        off_f.write_text(str(off))                # 보내기 전에 — 보내다 죽어도 같은 줄을 다시 안 보낸다
    for (_, mid), (rec, texts) in groups.items():
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        was_archived = mid in _load_json_dict_list(sd / "threads-archived.json")
        tid0 = str(mb._load_json_dict(sd / "threads.json").get(mid) or "")
        was_done = (ms._forum_posts().get(tid0) or {}).get("tag") == "완료"       # 완료 글에 늦게 간 줄이 완료를 풀지 않게
        chunks, cur = [], ""
        cap = ms.PROGRESS_LINE_MAX                    # 진행 메시지의 머리 줄 한도 — 넘으면 _progress 가 자른다
        for t in texts:                               # 한도에서 잘리지 않게 줄 경계로 나눈다(리뷰 I1)
            if cur and len(cur) + 1 + len(t) > cap:
                chunks.append(cur); cur = ""
            cur = (cur + "\n" + t) if cur else t[:cap]
        if cur:
            chunks.append(cur)
        for c in chunks:
            try:
                ms._progress(rec, {"message_id": mid, "text": c})
            except Exception as exc:                  # 한 그룹 실패가 나머지를 막지 않게(리뷰 M3)
                mb._log(f"role event: {exc!r}")
        pins = state.get(str(rec.get("stateDir") or ""), (None, {}, {}))[1]
        if was_archived and (str(rec.get("stateDir")), mid) not in mixed and not any(
                v.get("mid") == mid and v.get("last") == "start" for v in pins.values()):
            try:
                _rearchive(rec, mid, "완료" if was_done else "")
            except Exception as exc:
                mb._log(f"role rearchive: {exc!r}")


def _load_json_dict_list(path: Path) -> list[Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return d if isinstance(d, list) else []


AGENT_WORDS_EVERY = 120.0    # 에이전트마다 — 하는 일이 바뀌어도 이보다 자주는 안 올린다(도배 방지)


AGENT_WORDS_MAX = 6          # 한 판에 올리는 줄 수 — 메시지 길이 제한(1900자) 안쪽


def _one_line(text: Any) -> str:
    """첫 줄만 · 코드 펜스가 묶음 메시지를 깨지 않게(리뷰 M8)."""
    import marina_discord_bot as mb
    lines = str(text).strip().splitlines()
    return mb._clean(lines[0] if lines else "").replace("`" * 3, "'")


def _agent_now(path: Path) -> tuple[str, float]:
    """(지금 하는 일 한 줄, 시작 시각). 마지막 assistant 줄의 마지막 조각 — 글이면 첫 줄, 도구면 설명(명령 원문은 안 쓴다)."""
    import marina_discord_bot as mb
    try:
        head, tail = marina_board_agents._agent_ends(path)
    except OSError:
        return "", 0.0
    born = 0.0
    try:
        first = json.loads(head.split(b"\n", 1)[0].decode("utf-8", "replace"))
        born = datetime.datetime.fromisoformat(str(first.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        pass
    doing = ""                                        # 설명 없는 도구 호출(예: '명령 실행 중') — 직전에 한 말을 찾아 붙인다
    for raw in reversed(tail.decode("utf-8", "replace").splitlines()):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "assistant":
            continue
        content = (row.get("message") or {}).get("content")
        for b in reversed(content if isinstance(content, list) else []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and not doing:
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                # 설명은 '하는 일'을 적는 도구 것만 — 다른 도구의 description 은 본문일 수 있다(리뷰 M3)
                desc = str(inp.get("description") or "").strip() if b.get("name") in ("Bash", "Agent", "Task") else ""
                if desc:
                    return _one_line(desc)[:140], born
                _, label, what = ms.tool_activity(str(b.get("name") or ""), inp)
                doing = mb._clean(label + (f" {what}" if what else ""))[:60]
            elif b.get("type") == "text" and str(b.get("text") or "").strip():
                said = _one_line(b["text"])[:140]
                return (f"{said} ({doing})" if doing else said), born
    return doing, born


def agent_words_tick(st: dict[str, tuple[str, float]], now: float) -> set[str]:
    """뒤에서 도는 서브에이전트가 지금 뭘 하는지 지시 스레드에 한 줄씩 쌓는다 — 시작·끝 줄만으론 그 사이가 비었다
    (형 2026-10-06 "작업중인거 안 보이니까 답답"). 하는 일이 바뀐 에이전트만, 에이전트마다 AGENT_WORDS_EVERY 에 한 번.
    돌려주는 것 = 에이전트가 도는 채널들('입력 중…' 을 켤 곳)."""
    import marina_discord_bot as mb
    seen: set[str] = set()
    live: set[str] = set()
    failed = False
    efforts: "dict[str, str] | None" = None           # 올릴 줄이 있을 때만 읽는다
    for rec in ms.load_sessions():
        if not rec.get("channelId") or not rec.get("stateDir"):
            continue
        try:
            agents = marina_board_agents._agents_running(rec)
        except Exception as exc:
            failed = True
            mb._log(f"agent_words {rec.get('tmux')}: {exc!r}")
            continue
        if agents:
            live.add(str(rec["channelId"]))
        seen.update(str(a["id"]) for a in agents)
        sd = Path(str(rec["stateDir"]))
        mid_now = str(ms._activity_state(sd).get("mid") or "")
        if not mid_now:
            continue
        pins = ms._agent_pins(sd)
        pinned_before = set(pins)
        pins_changed = False
        by_mid: dict[str, list[str]] = {}            # 줄은 에이전트가 고정된 지시 스레드로(없으면 지금 지시)
        for a in agents:
            aid = str(a["id"])
            words, born = _agent_now(Path(str(a["path"])))
            old = st.get(aid)
            if not words or (old and (old[0] == words or now - old[1] < AGENT_WORDS_EVERY)):
                continue
            if sum(len(v) for v in by_mid.values()) >= AGENT_WORDS_MAX:     # 넘치는 건 기록하지 않고 다음 판에(리뷰 M5)
                break
            mid = _pin_mid(pins, aid, lambda: _meta_parent_at(Path(str(a["path"])).with_suffix(".meta.json")), mid_now, now,
                           lambda: _turn_mid(rec, pins, a.get("desc"), None))
            if not mid:
                continue
            pins_changed |= _pin_info(pins[aid], a.get("role"), a.get("desc"))
            st[aid] = (words, now)
            age = f" · {_fmt_secs(max(0.0, now - born))}" if born else ""
            if efforts is None:
                efforts = mb._agent_efforts()
            model = "/".join(x for x in (str(a.get("model") or ""), efforts.get(aid, "")) if x)
            who = " · ".join(x for x in ((str(a.get("role") or "") + "#" + _agent_tag(aid, str(a.get("name") or ""))) if a.get("role") else "",
                                         model) if x)
            by_mid.setdefault(mid, []).append(f"🤖 {f'`{mb._clean(who)}` ' if who else ''}{mb._clean(str(a.get('desc') or aid))}{age} — {words}")
        if set(pins) != pinned_before or pins_changed:
            _save_pins(sd, pins, now)
        for mid, lines in by_mid.items():
            try:
                ms._progress(rec, {"message_id": mid, "text": "\n".join(lines)})
            except Exception as exc:
                mb._log(f"agent_words: {exc!r}")
    if not failed:                                    # 한 번 못 읽었다고 지우면 다음 판에 같은 줄을 또 올린다(리뷰 M4)
        for aid in [k for k in st if k not in seen]:
            del st[aid]
    return live
