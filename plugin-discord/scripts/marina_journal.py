"""모도리 대화 기록 — <마리나 홈>/journal.sqlite(600, WAL). 훅·MCP·봇·데몬 여러 프로세스가 같이 쓴다(python3.9 도).
discord.json 의 "modoriRooms": ["<project>/<task>"] 에 있는 방만 적는다. 비었으면 DB 도 안 만든다.
공개 함수는 예외를 밖으로 내지 않는다 — 실패하면 None·[]·False. 내보내는 쪽(다리)은 pending → mark."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import marina_discord_rest as mdr
import marina_room_store as mst

WAIT_S = 0.2                 # DB 잠금을 기다리는 한도(record 전체 0.5초 약속)
HOLD_S = 120.0               # 첨부를 받는 동안 내보내기를 미루는 한도 — 지나면 파일 없이 나간다
FETCH_S = 90.0               # 뒤에서 받는 프로세스의 전체 기한(HOLD_S 보다 짧게)
KEEP_S = 30 * 86400
BACKOFF_MAX = 300
QUICK_S = 5.0                # 켜진 방의 훅·도구가 디코를 기다리는 한도(훅 제한 10~15초 안)
MAX_ATTACH = 25 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS lines(id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT, sid TEXT, at REAL, kind TEXT, text TEXT,
  files TEXT, reply_to TEXT, key TEXT UNIQUE, discord_id TEXT, modori_id TEXT, origin TEXT, data TEXT,
  rev INTEGER NOT NULL DEFAULT 1, hold REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS outbox(outlet TEXT, line INTEGER, claimed_rev INTEGER DEFAULT 0, done_rev INTEGER DEFAULT 0,
  tries INTEGER DEFAULT 0, next_at REAL DEFAULT 0, ok INTEGER DEFAULT 0, error TEXT, remote_id TEXT, PRIMARY KEY(outlet, line));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS outbox_todo ON outbox(outlet, line) WHERE done_rev = 0;
"""

_SECRETS = re.compile(
    r"[MNO][A-Za-z0-9_-]{23,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}"      # 디스코드 봇 토큰
    r"|\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bAKIA[0-9A-Z]{16}|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{30,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|(?<=Bearer )[A-Za-z0-9._~+/=-]{16,}")


def _scrub(v: Any) -> Any:
    if isinstance(v, str):
        return _SECRETS.sub("[가림]", v)
    if isinstance(v, dict):
        return {k: _scrub(x) for k, x in v.items()}
    return [_scrub(x) for x in v] if isinstance(v, (list, tuple)) else v


def _safe(default: Any) -> Any:
    def deco(fn: Any) -> Any:
        @functools.wraps(fn)
        def run(*a: Any, **k: Any) -> Any:
            try:
                return fn(*a, **k)
            except Exception as exc:          # 기록 실패가 훅·답·봇을 깨면 안 된다
                try:
                    sys.stderr.write(f"marina_journal {fn.__name__}: {type(exc).__name__}: {exc}\n")
                except (OSError, ValueError):     # 디스크가 차면 로그도 못 쓴다
                    pass
                return default() if callable(default) else default
        return run
    return deco


def db_path() -> Path:
    return mst.marina_home() / "journal.sqlite"


def modori_spec() -> list[str]:
    """설정의 modoriRooms 원문 — load_config 는 guildId 가 없으면 던져서 파일을 직접 읽는다."""
    try:
        raw = json.loads(mst.config_path().read_text(encoding="utf-8")).get("modoriRooms")
    except (OSError, ValueError, AttributeError):
        return []
    return [str(r) for r in raw if r] if isinstance(raw, list) else []


_refused: set[str] = set()      # 거절 이유는 프로세스마다 한 번만 적는다


def _blocked(rec: dict[str, Any]) -> str:
    """형이 아닌 사람이 쓸 수 있는 방이면 그 이유 — 방 종류와 상관없이 본다. 아니면 ''."""
    kind, project = rec.get("kind"), str(rec.get("project") or "")
    if kind == "chat-lobby":
        return "채팅 로비는 누구나 써"
    import marina_room_threads as mth
    if mth.chat_project_items() is None:
        return "projects.json 을 못 읽었어"
    if project != "chat" if kind == "chat" else mth.is_chat_project(project):
        return "형이 아닌 사람이 쓰는 채팅 프로젝트"
    if rec.get("noChannel"):
        return ""                                       # 디코 채널이 없어 디코로는 아무도 못 들어온다
    try:
        projects = dict(json.loads(mst.config_path().read_text(encoding="utf-8")).get("projects") or {})
        people = list((projects.get(project) or {}).get("allow") or [])
    except (OSError, ValueError, AttributeError, TypeError):
        return "설정을 못 읽었어"
    try:
        acc = json.loads((Path(str(rec.get("stateDir"))) / "access.json").read_text(encoding="utf-8"))
        listed = (acc["groups"].get(str(rec.get("channelId"))) or {}).get("allowFrom") or []
        if not listed:                                  # 디코에서 빈 목록 = 채널에 있는 누구나
            return "허용 목록이 비어 있어 누구나 쓸 수 있어"
        people += listed + list(acc.get("allowFrom") or [])
    except FileNotFoundError:
        pass                                            # 아직 안 만든 방
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "access.json 을 못 읽었어"
    if not people:
        return "허용 목록이 비어 있어 누구나 쓸 수 있어"
    owners = owner_ids()
    return "형이 아닌 사람이 허용돼 있어" if any(str(u) not in owners for u in people) else ""


def _owner() -> "tuple[set[str], int]":
    """(형 id 하나 또는 빈 집합, 개발 allow 합집합 인원). discord.json 의 modoriOwner 가 먼저,
    없으면 합집합(봇의 owner_ids 규칙)이 정확히 한 명일 때 그 사람 — 동료를 넣었다고 형이 되지 않게."""
    import marina_discord_bot as mb
    try:
        raw = json.loads(mst.config_path().read_text(encoding="utf-8"))
        union = set(mb.owner_ids({"projects": dict(raw.get("projects") or {})}))
        one = str(raw.get("modoriOwner") or "")
    except (OSError, ValueError, AttributeError, TypeError):
        return set(), 0
    if one:
        return {one}, len(union)
    return (union if len(union) == 1 else set()), len(union)


def owner_ids() -> set[str]:
    return _owner()[0]


def _resolve(spec: list[str], sessions: list[dict[str, Any]]) -> list[str]:
    """묶음을 펼친 project/task. "*"·"<프로젝트>/*" 는 개발 방(chat/* 만 채팅방), "!<방>" 은 빼기, 나머지는 정확한 이름."""
    recs = {f"{r.get('project')}/{r.get('task')}": r for r in sessions}
    skip = {s[1:] for s in spec if s.startswith("!")}
    globs = {s for s in spec if s == "*" or s.endswith("/*")}
    out: list[str] = []
    owners, many = _owner()
    if not owners and many > 1:
        if "owner" not in _refused:
            _refused.add("owner")
            sys.stderr.write(f"marina_journal: 형이 누구인지 몰라 모도리에 아무 방도 안 켜 — allow 에 {many}명, "
                             "discord.json 에 modoriOwner 를 적어\n")
        return out

    def take(ref: str) -> None:
        rec = recs.get(ref)
        if rec is None:                                 # 기록에 없는 이름 — 누가 쓸 방인지 모른다
            return
        why = _blocked(rec)
        if why:
            if ref not in _refused:
                _refused.add(ref)
                sys.stderr.write(f"marina_journal: {ref} 는 모도리에 안 켜 — {why}\n")
        elif ref not in skip and ref not in out:
            out.append(ref)

    for name in spec:
        if name not in globs and not name.startswith("!"):
            take(name)
    for ref, rec in recs.items():
        if not globs or rec.get("archived"):
            continue
        project = rec.get("project")
        if rec.get("kind") == "chat":
            hit = project == "chat" and "chat/*" in globs
        else:
            hit = mst._is_dev_room(rec) and ("*" in globs or f"{project}/*" in globs)
        if hit:
            take(ref)
    return out


@_safe(list)
def enabled_rooms() -> list[str]:
    """모도리에 켜진 project/task — modoriRooms 를 읽는 곳은 모두 이걸 거친다."""
    spec = modori_spec()
    return _resolve(spec, mst.load_sessions()) if spec else []


@_safe(False)
def active() -> bool:
    """기록·다리를 돌리나 — 켜진 방이 있거나, 아직 기록이 없는 이름이 적혀 있을 때(앱이 첫 방을 만드는 길)."""
    if enabled_rooms():
        return True
    names = [s for s in modori_spec() if s != "*" and not s.endswith("/*") and not s.startswith("!")]
    return bool(names) and bool(set(names) - {f"{r.get('project')}/{r.get('task')}" for r in mst.load_sessions()})


@_safe(False)
def is_on(project: str, task: str) -> bool:
    """이 방이 켜지나 — 아직 기록을 안 남긴(만드는 중인) 방도 답한다."""
    spec = modori_spec()
    if not spec:
        return False
    ref, sessions = f"{project}/{task}", mst.load_sessions()
    if not any(f"{r.get('project')}/{r.get('task')}" == ref for r in sessions):
        import marina_room_rules as mru
        import marina_room_threads as mth
        lobby = task == mru.LOBBY_TASK
        kind = ("chat-lobby" if lobby else "chat") if mth.is_chat_project(project) else ("dev-lobby" if lobby else None)
        sessions = sessions + [{"project": project, "task": task, "kind": kind}]
    return ref in _resolve(spec, sessions)


@_safe(False)
def owner_chat(rec: dict[str, Any]) -> bool:
    """모도리에 켜진, 형 혼자 쓰는 채팅방 — tell 을 받는다."""
    return rec.get("kind") == "chat" and is_on(str(rec.get("project")), str(rec.get("task")))


def _channels() -> set[str]:
    """켜진 방의 채널 id."""
    on = set(enabled_rooms())
    if not on:
        return set()
    return {str(r.get("channelId")) for r in mst.load_sessions()
            if f"{r.get('project')}/{r.get('task')}" in on and r.get("channelId")}


@_safe(False)
def enabled(room: str) -> bool:
    """이 채널(방)이 켜져 있나 — 적는 자리가 값을 만들기 전에 먼저 본다."""
    return str(room) in _channels()


def quick(dc: Any, room: str) -> Any:
    """켜진 방의 훅·도구·버튼이 쓰는 디코 객체 — 짧은 제한. 꺼진 방은 그대로."""
    if enabled(room):
        dc.quick = QUICK_S
    return dc


def local_id() -> str:
    """디코 글 id 를 못 받은 카드의 마리나 id — 'L' + 16진수(':' 없음: key q:<id>:<n> 모양 유지)."""
    return "L" + uuid.uuid4().hex[:16]


APP = "app"          # 앱이 시킨 글 중 허브에 아직 없는 것(새 할 일·방 폴더로 보낸 것) — 'modori' 줄과 달리 허브로도 내보낸다


def socket_path() -> str:
    return (os.environ.get("MARINA_MODORI_SOCKET") or os.environ.get("MODORI_SOCKET")
            or str(Path.home() / ".local" / "share" / "modori" / "engine.sock"))


def in_use() -> bool:
    """모도리를 쓰는 설정인가 — modoriRooms 키가 있거나(비었어도) 허브 소켓이 있다. 켜진 방이 0개여도 첫 task.new 는 받아야 한다."""
    if os.path.exists(socket_path()):
        return True
    try:
        return "modoriRooms" in json.loads(mst.config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False


def is_local(msg: Any) -> bool:
    return str(msg).startswith("L")


def _open(create: bool = False) -> sqlite3.Connection | None:
    """켜져 있을 때만 연결. create=False 면 없는 DB 를 만들지 않는다. 호출자가 닫는다."""
    if not in_use():
        return None
    path = db_path()
    if not path.exists():
        if not create:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600))     # -wal·-shm 은 DB 권한을 물려받는다
    deadline = time.monotonic() + WAIT_S
    c = sqlite3.connect(str(path), timeout=0, isolation_level=None)
    c.row_factory = sqlite3.Row

    def _setup() -> None:
        if c.execute("PRAGMA user_version").fetchone()[0] < 2:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA + "PRAGMA user_version=2;")
        c.execute("PRAGMA synchronous=NORMAL")
    try:
        _retry(_setup, deadline)
    except Exception:
        c.close()
        raise
    return c


def _retry(fn: Any, deadline: float) -> None:
    """잠겨 있으면 기한까지 다시. sqlite 의 busy_timeout 은 잔 시간을 명목값으로 세서 맥에서 0.4초가 1.7초가 된다(실측)."""
    while True:
        try:
            fn()
            return
        except sqlite3.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


class _Tx:
    """BEGIN IMMEDIATE 한 덩어리. with 값이 None 이면 꺼져 있거나 DB 가 없는 것."""

    def __init__(self, create: bool = False) -> None:
        self.create = create

    def __enter__(self) -> sqlite3.Connection | None:
        self.c = _open(self.create)
        if self.c is not None:
            try:
                _retry(lambda: self.c.execute("BEGIN IMMEDIATE"), time.monotonic() + WAIT_S)
            except sqlite3.Error:
                self.c.close()
                raise
        return self.c

    def __exit__(self, exc_type: Any, *exc: Any) -> None:
        if self.c is None:
            return
        try:
            self.c.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.c.close()


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["files"] = json.loads(d.get("files") or "[]")
    d["data"] = json.loads(d.get("data") or "{}")
    return d


def _prune(c: sqlite3.Connection, now: float) -> None:
    last = c.execute("SELECT value FROM meta WHERE key='pruned'").fetchone()
    if last and now - float(last[0]) < 86400:
        return
    c.execute("DELETE FROM lines WHERE at < ?", (now - KEEP_S,))
    c.execute("DELETE FROM outbox WHERE line NOT IN (SELECT id FROM lines)")
    c.execute("DELETE FROM meta WHERE key LIKE 'mid:%' AND CAST(value AS INTEGER) NOT IN (SELECT id FROM lines)")
    c.execute("INSERT OR REPLACE INTO meta VALUES('pruned', ?)", (str(now),))


@_safe(None)
def record(room: str, kind: str, *, key: str, text: str = "", sid: str = "", files: list[str] | None = None,
           reply_to: str = "", discord_id: str = "", modori_id: str = "", origin: str = "room",
           data: dict[str, Any] | None = None, hold: float = 0.0) -> int | None:
    """한 줄 적고 번호를 돌려준다. 같은 key 면 원래 번호. 꺼진 방이면 None.
    key 가 '/' 로 끝나면 그 뒤에 다음 번호를 붙인다(지시 하나에 여러 줄인 진행). hold 초 동안은 안 내보낸다(files_done 이 푼다)."""
    if not key or str(room) not in _channels():
        return None
    now = time.time()
    with _Tx(create=True) as c:
        if c is None:
            return None
        if key.endswith("/"):
            base = key[:-1] + ":"
            n = c.execute("SELECT COALESCE(MAX(CAST(substr(key,?) AS INTEGER)),0) FROM lines WHERE substr(key,1,?)=?",
                          (len(base) + 1, len(base), base)).fetchone()[0]
            key = f"{base}{n + 1}"
        hit = c.execute("SELECT id FROM lines WHERE key=?", (key,)).fetchone()
        if hit:
            return int(hit[0])
        cur = c.execute(
            "INSERT INTO lines(room,sid,at,kind,text,files,reply_to,key,discord_id,modori_id,origin,data,hold) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(room), str(sid or ""), now, str(kind), _scrub(str(text or "")), json.dumps([str(f) for f in files or []]),
             str(reply_to or ""), key, str(discord_id or ""), str(modori_id or ""), str(origin),
             json.dumps(_scrub(data or {}), ensure_ascii=False), now + hold if hold else 0))
        _prune(c, now)
        return int(cur.lastrowid)


@_safe(False)
def update(key: str, *, text: str | None = None, data: dict[str, Any] | None = None) -> bool:
    """적은 줄을 고친다(data 는 덮어 합친다). 바뀌었으면 pending 이 sent=True 로 다시 돌려준다."""
    with _Tx() as c:
        if c is None:
            return False
        r = c.execute("SELECT id,text,data FROM lines WHERE key=?", (key,)).fetchone()
        if not r:
            return False
        old = json.loads(r["data"] or "{}")
        new = dict(old, **_scrub(data or {}))
        body = r["text"] if text is None else _scrub(str(text))
        if new == old and body == r["text"]:
            return False
        c.execute("UPDATE lines SET text=?, data=?, rev=rev+1 WHERE id=?", (body, json.dumps(new, ensure_ascii=False), r["id"]))
        return True


@_safe(list)
def pending(outlet: str, limit: int = 50, rooms: "set[str] | None" = None) -> list[dict[str, Any]]:
    """내보낼 줄(오래된 것부터). 줄의 열 전부 + files(list)·data(dict)·sent(이미 한 번 나가 고쳐 보내야 함)·remote_id.
    origin 이 outlet 인 줄과 꺼진 방은 뺀다. 앞 줄이 실패 대기·첨부 대기면 그 방의 뒷줄도 안 준다."""
    chans = _channels()
    read = _open()
    if read is None:
        return []
    try:
        if not _due(read, outlet, chans, limit, rooms):      # 보낼 것이 없으면 쓰기 잠금을 안 잡는다
            return []
    finally:
        read.close()
    out: list[dict[str, Any]] = []
    with _Tx() as c:
        if c is None:
            return out
        for i in _due(c, outlet, chans, limit, rooms):
            r = c.execute("SELECT l.*, o.done_rev, o.next_at, o.remote_id, o.tries FROM lines l "
                          "LEFT JOIN outbox o ON o.outlet=? AND o.line=l.id WHERE l.id=?", (outlet, i)).fetchone()
            c.execute("INSERT OR IGNORE INTO outbox(outlet,line) VALUES(?,?)", (outlet, i))
            c.execute("UPDATE outbox SET claimed_rev=? WHERE outlet=? AND line=?", (r["rev"], outlet, i))
            d = _row(r)
            d["sent"] = bool(d.pop("done_rev"))
            d.pop("next_at")
            out.append(d)
    return out


def _due(c: sqlite3.Connection, outlet: str, chans: set[str], limit: int, rooms: "set[str] | None") -> list[int]:
    """지금 내보낼 줄 번호."""
    now = time.time()
    stuck: set[str] = set()
    out: list[int] = []
    cols = "SELECT l.id, l.room, l.hold, o.next_at FROM lines l "
    if outlet == "discord":          # 디코는 queue() 로 맡긴 줄만 한 번 — 옛 줄·직접 보낸 줄·고친 줄은 안 나간다
        rows = c.execute(cols + "JOIN outbox o ON o.outlet=? AND o.line=l.id WHERE o.done_rev=0 ORDER BY l.id", (outlet,))
    else:
        rows = c.execute(cols + "LEFT JOIN outbox o ON o.outlet=? AND o.line=l.id "
                         "WHERE l.origin != ? AND l.rev > COALESCE(o.done_rev, 0) ORDER BY l.id", (outlet, outlet))
    for r in rows.fetchall():
        if len(out) >= limit:
            break
        if r["room"] not in chans or r["room"] in stuck or (rooms is not None and r["room"] not in rooms):
            continue
        if (r["next_at"] or 0) > now or r["hold"] > now:
            stuck.add(r["room"])
            continue
        out.append(r["id"])
    return out


@_safe(None)
def mark(outlet: str, id: int, ok: bool, error: str = "", remote_id: str = "") -> None:
    """보낸 결과. 실패는 간격을 늘려(2·4·8…, 최대 5분) 다시 준다. 영영 포기하려면 ok=True 에 error 를 담는다."""
    with _Tx() as c:
        if c is None:
            return
        c.execute("INSERT OR IGNORE INTO outbox(outlet,line) VALUES(?,?)", (outlet, id))
        if ok:
            c.execute("UPDATE outbox SET ok=1, done_rev=claimed_rev, tries=0, next_at=0, error=?, "
                      "remote_id=COALESCE(NULLIF(?,''), remote_id) WHERE outlet=? AND line=?",
                      (_scrub(error), str(remote_id or ""), outlet, id))
            if outlet == "modori" and remote_id:
                c.execute("UPDATE lines SET modori_id=? WHERE id=?", (str(remote_id), id))
            return
        tries = c.execute("SELECT tries FROM outbox WHERE outlet=? AND line=?", (outlet, id)).fetchone()[0] + 1
        c.execute("UPDATE outbox SET ok=0, tries=?, next_at=?, error=? WHERE outlet=? AND line=?",
                  (tries, time.time() + min(BACKOFF_MAX, 2 ** min(tries, 20)), _scrub(str(error))[:500], outlet, id))


@_safe(False)
def link(id: int, discord_id: str = "", modori_id: str = "") -> bool:
    with _Tx() as c:
        if c is None:
            return False
        cur = c.execute("UPDATE lines SET discord_id=COALESCE(NULLIF(?,''), discord_id), "
                        "modori_id=COALESCE(NULLIF(?,''), modori_id) WHERE id=?", (str(discord_id), str(modori_id), id))
        return cur.rowcount > 0


@_safe(None)
def find(discord_id: str = "", modori_id: str = "", key: str = "") -> dict[str, Any] | None:
    for col, val in (("discord_id", discord_id), ("modori_id", modori_id), ("key", key)):
        if val:
            c = _open()
            if c is None:
                return None
            try:
                r = c.execute(f"SELECT * FROM lines WHERE {col}=? ORDER BY id LIMIT 1", (str(val),)).fetchone()
                return _row(r) if r else None
            finally:
                c.close()
    return None


# ── 디코 내보내기 통(S13) — 적은 줄을 queue 하면 봇의 통(marina_discord_outbox)이 순서대로 한 번 올린다
OUT_HOLD_S = 90.0          # 직접 보내는 동안 통이 손대지 않는 시간(첨부 업로드 제한 60초보다 길게). 프로세스가 죽으면 지난 뒤 통이 보낸다


def _no_channel(c: Any, line: int) -> bool:
    """채널 없이 만든 방의 줄 — 디코 통에 안 넣는다(끝없이 다시 보내지 않게)."""
    import marina_room_store as mst
    row = c.execute("SELECT room FROM lines WHERE id=?", (line,)).fetchone()
    return bool(row) and mst.no_channel(row[0])


@_safe(None)
def queue(line: int, wait: float = 0.0) -> None:
    """S14 의 답도 이것: record(...) 한 뒤 queue(줄). 이미 나간 줄은 그대로."""
    with _Tx() as c:
        if c is None or line is None or _no_channel(c, line):
            return
        c.execute("INSERT OR IGNORE INTO outbox(outlet,line) VALUES('discord',?)", (line,))
        c.execute("UPDATE outbox SET next_at=? WHERE outlet='discord' AND line=? AND done_rev=0",
                  (time.time() + wait if wait else 0, line))


def retry(line: int | None) -> None:
    """직접 전송이 실패(또는 끝) — 통에 바로 넘긴다."""
    if line is not None:
        queue(line)


@_safe(True)
def claim(line: int | None) -> bool:
    """직접 보내기 전에. False = 같은 방에 먼저 못 나간 줄이 있다 — 순서를 지켜 통에 맡겼으니 보내지 말 것.
    line 이 None(꺼진 방)이면 그냥 True."""
    if line is None:
        return True
    queue(line, OUT_HOLD_S)
    with _Tx() as c:
        if c is None:
            return True
        if _no_channel(c, line):
            return False
        behind = c.execute(
            "SELECT 1 FROM outbox o JOIN lines l ON l.id=o.line WHERE o.outlet='discord' AND o.done_rev=0 AND l.id<? "
            "AND l.room=(SELECT room FROM lines WHERE id=?) LIMIT 1", (line, line)).fetchone()
    if behind:
        retry(line)
    return not behind


@_safe(False)
def backlog(room: str) -> bool:
    """이 방에 아직 디코에 못 나간 줄이 있나 — 있으면 새 글은 뒤에 세운다(줄을 적기 전에 보내는 카드용)."""
    c = _open()
    if c is None:
        return False
    try:
        return bool(c.execute("SELECT 1 FROM outbox o JOIN lines l ON l.id=o.line WHERE o.outlet='discord' AND o.done_rev=0 "
                              "AND l.room=? LIMIT 1", (str(room),)).fetchone())
    finally:
        c.close()


def alias(msg: str) -> str:
    """통이 올린 형의 글의 디코 id → 방이 받은 message_id(진행 스레드·완료 표시의 열쇠). 그 밖은 그대로."""
    row = find(discord_id=msg) if msg else None
    return str((row or {}).get("data", {}).get("mid") or msg)


@_safe(None)
def sent(line: int | None, discord_id: str = "") -> None:
    if line is None:
        return
    with _Tx() as c:
        if c is None:
            return
        c.execute("INSERT OR IGNORE INTO outbox(outlet,line) VALUES('discord',?)", (line,))
        c.execute("UPDATE outbox SET ok=1, next_at=0, done_rev=(SELECT rev FROM lines WHERE id=?) "
                  "WHERE outlet='discord' AND line=?", (line, line))
        c.execute("UPDATE lines SET discord_id=COALESCE(NULLIF(?,''), discord_id) WHERE id=?", (str(discord_id or ""), line))


@_safe(dict)
def stamp(line: int | None) -> dict[str, Any]:
    """메시지 만들기 본문에 섞는 nonce — 늦게 성공한 첫 전송과 다시 보내기를 디코가 하나로 본다. 꺼진 방은 빈 dict."""
    if line is None:
        return {}
    c = _open()
    if c is None:
        return {}
    try:
        r = c.execute("SELECT room,key,data FROM lines WHERE id=?", (line,)).fetchone()
    finally:
        c.close()
    if not r:
        return {}
    own = json.loads(r["data"] or "{}").get("nonce")      # 카드는 줄보다 먼저 올라가서 nonce 를 미리 정해 둔다
    return {"nonce": own or "m" + hashlib.sha1(f"{r['room']}:{r['key']}".encode()).hexdigest()[:22], "enforce_nonce": True}


@_safe(None)
def annotate(line: int, **data: Any) -> None:
    """data 에 덧적는다 — rev 를 올리지 않는다(모도리에 고침으로 안 나간다)."""
    with _Tx() as c:
        if c is None:
            return
        r = c.execute("SELECT data FROM lines WHERE id=?", (line,)).fetchone()
        if r:
            c.execute("UPDATE lines SET data=? WHERE id=?",
                      (json.dumps(dict(json.loads(r[0] or "{}"), **_scrub(data)), ensure_ascii=False), line))


@_safe(list)
def parts(line: int | None) -> list[str]:
    """여러 조각 답에서 이미 올라간 조각의 디코 id — 다시 보낼 때 그다음부터."""
    if line is None:
        return []
    c = _open()
    if c is None:
        return []
    try:
        r = c.execute("SELECT data FROM lines WHERE id=?", (line,)).fetchone()
        return list(json.loads(r[0] or "{}").get("parts") or []) if r else []
    finally:
        c.close()


def save_part(line: int | None, discord_id: str) -> None:
    """조각 하나가 올라갈 때마다 바로 적고 잡는 시간을 다시 잰다."""
    if line is None:
        return
    annotate(line, parts=parts(line) + [str(discord_id)])
    queue(line, OUT_HOLD_S)


def new_mid() -> str:
    """디코 글이 아직 없는 지시의 message_id — snowflake 꼴(시각이 읽히고, 아래 22비트는 난수)."""
    return str(((int(time.time() * 1000) - 1420070400000) << 22) | random.getrandbits(22))


def bind_mid(mid: str, line: int) -> None:
    meta_set(f"mid:{mid}", str(line))


@_safe(None)
def mid_line(mid: Any) -> dict[str, Any] | None:
    """new_mid 로 만든 id 의 줄. 디코 id 면 None."""
    n = meta_get(f"mid:{mid}")
    if not n:
        return None
    c = _open()
    if c is None:
        return None
    try:
        r = c.execute("SELECT * FROM lines WHERE id=?", (int(n),)).fetchone()
        return _row(r) if r else None
    finally:
        c.close()


def real_id(mid: Any) -> str | None:
    """None = 디코 id 그대로 써라. "" = 아직 디코 글이 없다(답장 표시를 빼라). 그 밖 = 바꿔 쓸 디코 id."""
    line = mid_line(mid)
    return None if line is None else str(line.get("discord_id") or "")


def dc_id(mid: Any) -> str:
    """디코 API 에 쓸 글 id — 앱에서 온 지시의 가짜 id 는 통이 올린 글의 id("" = 아직 글이 없다)."""
    real = real_id(mid)
    return str(mid) if real is None else real


@_safe(list)
def history(room: str, before_mid: str, limit: int) -> list[dict[str, Any]]:
    """디코를 못 읽을 때의 이력 — 형의 글·방 답을 디코 메시지 모양으로. before_mid 는 snowflake 꼴."""
    c = _open()
    if c is None:
        return []
    try:
        before = (int(before_mid) >> 22) / 1000 + 1420070400
        got = c.execute("SELECT kind,at,text,origin FROM lines WHERE room=? AND kind IN ('owner','reply') AND at<? "
                        "ORDER BY id DESC LIMIT ?", (str(room), before - 0.5, int(limit))).fetchall()
    finally:
        c.close()
    return [{"id": str((int(r["at"] * 1000) - 1420070400000) << 22), "type": 0, "book": True,
             "content": r["text"], "author": {"id": "journal" if r["kind"] == "reply" else "owner", "bot": r["kind"] == "reply"}}
            for r in got]


@_safe(dict)
def echo_ids() -> dict[str, str]:
    """통이 올린 '📱 형(모도리)' 글 — 디코 id → 방에 넣을 때 쓴 message_id(없으면 "").
    방 기록에 그 id 가 있으면 이미 들어간 글이라 놓친 글로 다시 넣지 않는다(marina_discord_wake.missed)."""
    c = _open()
    if c is None:
        return {}
    try:
        return {r[0]: str(json.loads(r[1] or "{}").get("mid") or "") for r in
                c.execute("SELECT discord_id,data FROM lines WHERE kind='owner' AND origin IN ('modori','app') AND discord_id!=''")}
    finally:
        c.close()


def post_id(msg: Any, key: str) -> str:
    """카드의 디코 글 id. 'L' 카드면 통이 늦게 올린 글의 id(없으면 "")."""
    if not is_local(msg):
        return str(msg or "")
    return str((find(key=key) or {}).get("discord_id") or "")


@_safe(None)
def meta_set(key: str, value: str) -> None:
    """다리가 cursor 같은 자기 값을 둔다."""
    with _Tx(create=True) as c:
        if c is not None:
            c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))


@_safe("")
def meta_get(key: str, default: str = "") -> str:
    c = _open()
    if c is None:
        return default
    try:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else default
    finally:
        c.close()


# ── 홈 화면(marina_modori_home)
SEEN = "modori:seen:"      # + 채널 id → 형이 '확인했어요' 한 답의 줄 번호


@_safe(dict)
def home_rows(rooms: list[str], keys: list[str]) -> dict[str, Any]:
    """홈이 한 번에 읽는 것 — owners(방→형의 마지막 글 줄 번호)·replies(방→마지막 답 줄)·seen(방→번호)·cards(key→줄+허브 글 id)."""
    c = _open()
    if c is None:
        return {}
    try:
        marks = ",".join("?" * len(rooms))
        last = c.execute(f"SELECT room,kind,MAX(id) FROM lines WHERE room IN ({marks}) AND kind IN ('owner','reply') "
                         "AND key NOT LIKE '%:f' GROUP BY room,kind", rooms).fetchall()      # ':f' = 늦게 온 첨부 줄
        ids = [r[2] for r in last if r[1] == "reply"]
        replies = c.execute(f"SELECT id,room,at,text FROM lines WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        cards = c.execute("SELECT l.key,l.at,l.text,l.data,o.remote_id FROM lines l "
                          "LEFT JOIN outbox o ON o.outlet='modori' AND o.line=l.id "
                          f"WHERE l.key IN ({','.join('?' * len(keys))})", keys).fetchall()
        seen = c.execute("SELECT key,value FROM meta WHERE substr(key,1,?)=?", (len(SEEN), SEEN)).fetchall()
    finally:
        c.close()
    return {"owners": {r[0]: r[2] for r in last if r[1] == "owner"},
            "replies": {r["room"]: dict(r) for r in replies},
            "cards": {r["key"]: dict(r, data=json.loads(r["data"] or "{}")) for r in cards},
            "seen": {r[0][len(SEEN):]: int(r[1]) for r in seen}}


@_safe(dict)
def route_rows(rooms: list[str], until: float, skip: str, n: int = 6,
               kinds: tuple[str, ...] = ("owner", "reply")) -> dict[str, list[dict[str, Any]]]:
    """task.route 가 모델에 보일 것 — 방 → until 앞의 형 글·방 답 마지막 n 개 [{kind, at, text}](옛것부터). skip 으로 시작하는 글은 뺀다."""
    c = _open()
    if c is None:
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    try:
        for room in rooms:
            rows = c.execute("SELECT kind,at,text FROM lines WHERE room=? AND kind IN (%s) AND key NOT LIKE '%%:f' AND at<? "
                             "AND substr(text,1,?)!=? ORDER BY id DESC LIMIT ?" % ",".join("?" * len(kinds)),
                             (room, *kinds, until, len(skip), skip, n)).fetchall()
            if rows:
                out[room] = [{"kind": r["kind"], "at": r["at"], "text": r["text"]} for r in reversed(rows)]
    finally:
        c.close()
    return out


# ── 형의 글·방의 답
@_safe(None)
def record_prompt(rec: dict[str, Any], prompt: str, sid: str = "") -> None:
    """프롬프트에 든 이 방의 <channel> 태그마다 형의 글 한 줄. 모도리에서 온 글(tell·그 봇 글)과 마리나가 만든 글은 뺀다."""
    room = str(rec.get("channelId") or "")
    head_text = prompt.lstrip()
    between = head_text.startswith("[마리나 · ")
    if not (between or "<channel " in prompt) or not enabled(room):
        return
    if head_text.startswith("[마리나 · 포럼 글에서]"):     # record_forum 이 글쓴이를 보고 이미 적었다
        return
    if between:     # 방끼리 보낸 글은 형 글이 아니라 조용한 줄. '[마리나] …'(새 세션·되살리기 안내)는 형 글을 담는다
        key = "s:" + hashlib.sha1(f"{room}\0{sid}\0{prompt}".encode("utf-8", "replace")).hexdigest()[:24]
        record(room, "progress", key=key, text=re.sub(r"</?channel\b[^>]*>", "", head_text).strip()[:2000], sid=sid, origin="discord")
        return
    import marina_room_threads as mth
    chans = mth.room_chans(rec)
    for m in mth._CHANNEL_MSG.finditer(prompt):
        chat, mid, body = m.group(1), m.group(2), m.group(3).strip()
        head = m.group(0).split(">", 1)[0]
        if (chat not in chans or body.startswith("[마리나") or "형(모도리)" in head
                or re.search(r"📱 \S+ $", prompt[:m.start()]) or mid_line(mid) or find(discord_id=mid)):
            continue
        att = re.search(r'attachments="([^"]*)"', head)
        names = [re.sub(r" \([^()]*\)$", "", p) for p in att.group(1).split("; ")] if att else []
        key = f"d:{mid}"
        uid = re.search(r'user_id=\\?"([^"\\]+)', head)
        if not uid or uid.group(1) not in owner_ids():   # 형이 아니거나 누군지 모름 — 이름을 앞에 붙인 방 쪽 글
            who = re.search(r'\suser=\\?"([^"\\]+)', head)
            said = "" if names and body == "(attachment)" else body
            extra = f"(첨부: {', '.join(names)})" if names else ""
            record(room, "progress", key=key, text=f"{who.group(1) if who else '다른 사람'}: {said} {extra}".strip(),
                   sid=sid, discord_id=mid, origin="discord")
            continue
        line = record(room, "owner", key=key, text="" if names and body == "(attachment)" else body, sid=sid,
                      discord_id=mid, origin="discord", data={"attachments": names} if names else None,
                      hold=HOLD_S if names else 0.0)
        if line and names:
            fetch_later(key, chat, mid, str(rec.get("stateDir") or ""))


@_safe(None)
def record_forum(rec: dict[str, Any], mid: str, user: str, who: str, body: str) -> None:
    """포럼 글에 덧붙인 말 — 형이면 형 글, 아니면 조용한 줄."""
    room = str(rec.get("channelId") or "")
    if str(user) in owner_ids():
        record(room, "owner", key=f"d:{mid}", text=body, discord_id=mid, origin="discord")
    else:
        record(room, "progress", key=f"d:{mid}", text=f"{who or '다른 사람'}: {body}", discord_id=mid, origin="discord")


@_safe(None)
def record_reply(rec: dict[str, Any], chat_id: str, first_id: str, text: str, files: list[str] | None = None,
                 reply_to: str = "", sid: str = "") -> None:
    """방이 디코에 답을 올린 뒤. first_id = 첫 조각의 글 id."""
    room = str(rec.get("channelId") or "")
    if not first_id or not enabled(room):
        return
    import marina_room_threads as mth
    if str(chat_id) in mth.room_chans(rec):
        record(room, "reply", key=f"d:{first_id}", text=text, files=files, reply_to=reply_to, sid=sid, discord_id=first_id)


@_safe(None)
def record_reply_hook(rec: dict[str, Any], payload: dict[str, Any], reply_to: str) -> None:
    """클로드 reply 도구의 PostToolUse — 글 id 는 도구 결과 'sent (id: N)'·'sent K parts (ids: …)' 에서."""
    hit = re.search(r"sent (?:\(id: |\d+ parts \(ids: )([\w-]+)", json.dumps(payload.get("tool_response"), ensure_ascii=False))
    inp = payload.get("tool_input") or {}
    if hit:
        record_reply(rec, str(inp.get("chat_id") or ""), hit.group(1), str(inp.get("text") or ""),
                     inp.get("files") or [], reply_to, str(payload.get("session_id") or ""))


# ── 권한 요청·결정(perm:<token>) — 훅·화면 권한 창·버튼이 같이 쓴다
def perm_open(room: str, token: str, text: str, sid: str = "", options: tuple[str, ...] = ("허용", "거부")) -> int | None:
    return record(room, "perm", key=f"perm:{token}", text=text, sid=sid,
           data={"token": token, "options": list(options), "multi": False, "other": False, "nonce": f"p{token}"})


def perm_close(token: str, answer: str = "") -> None:
    """answer 가 비면 결정 없이 닫힘(터미널에서 처리·넘어감) — 먼저 적힌 답은 지우지 않는다."""
    d: dict[str, Any] = {"closed": True}
    if answer:
        d["answer"] = answer
    update(f"perm:{token}", data=d)


# ── 첨부: 줄은 바로, 파일은 떼어 낸 프로세스가 받아 채운다
@_safe(None)
def attach(key: str, files: list[str]) -> None:
    """받은 파일을 줄에 채우고 보류를 푼다. 이미 나간(나가는 중인) 줄이면 `<key>:f` 새 줄로 보낸다."""
    with _Tx() as c:
        if c is None:
            return
        r = c.execute("SELECT * FROM lines WHERE key=?", (key,)).fetchone()
        if not r:
            return
        claimed = c.execute("SELECT 1 FROM outbox WHERE line=? AND claimed_rev>0", (r["id"],)).fetchone()
        paths = json.dumps([str(f) for f in files])
        if not claimed:
            c.execute("UPDATE lines SET files=?, hold=0 WHERE id=?", (paths, r["id"]))
        elif files:
            c.execute("INSERT OR IGNORE INTO lines(room,sid,at,kind,text,files,reply_to,key,discord_id,modori_id,origin,data) "
                      "VALUES(?,?,?,?,'',?,?,?,?,'',?,'{}')",
                      (r["room"], r["sid"], time.time(), r["kind"], paths, r["discord_id"], f"{key}:f", "", r["origin"]))


def _spawn_fetch(key: str, room: str, message_id: str, state_dir: str) -> None:
    """훅은 안 기다린다 — 떼어 낸 프로세스. 토큰은 인자로 안 넘긴다."""
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "fetch", key, room, message_id, state_dir],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


@_safe(None)
def fetch_later(key: str, room: str, message_id: str, state_dir: str) -> None:
    _spawn_fetch(key, str(room), str(message_id), str(state_dir))


def _fetch(key: str, room: str, message_id: str, state_dir: str) -> None:
    """디코에서 첨부를 받아 <state_dir>/inbox 에 둔다(이름 유지). 25MB 넘으면 뺀다. 토큰은 CDN 에 보내지 않는다."""
    deadline = time.time() + FETCH_S
    got: list[str] = []
    try:
        token = mst.read_token(mst.load_config())
        msg = mdr.Discord(token)._req("GET", f"/channels/{room}/messages/{message_id}")
        for a in msg.get("attachments") or []:
            url, left = str(a.get("url") or ""), deadline - time.time()
            if not url or left <= 0 or int(a.get("size") or 0) > MAX_ATTACH:
                continue
            name = re.sub(r"[/\\\x00-\x1f]", "_", str(a.get("filename") or "file"))[-120:].lstrip(".") or "file"
            dest = Path(state_dir) / "inbox" / f"{message_id}-{a.get('id')}" / name
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "marina"}),
                                            timeout=min(60.0, left)) as res:
                    body = res.read(MAX_ATTACH + 1)
                if len(body) <= MAX_ATTACH:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(body)
                    got.append(str(dest))
            except (OSError, ValueError):
                continue
    finally:
        attach(key, got)                  # 하나도 못 받아도 보류는 푼다


if __name__ == "__main__" and len(sys.argv) == 6 and sys.argv[1] == "fetch":
    _fetch(*sys.argv[2:])
