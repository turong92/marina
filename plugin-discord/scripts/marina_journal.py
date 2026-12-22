"""모도리 대화 기록 — <마리나 홈>/journal.sqlite(600, WAL). 훅·MCP·봇·데몬 여러 프로세스가 같이 쓴다(python3.9 도).
discord.json 의 "modoriRooms": ["<project>/<task>"] 에 있는 방만 적는다. 비었으면 DB 도 안 만든다.
공개 함수는 예외를 밖으로 내지 않는다 — 실패하면 None·[]·False. 내보내는 쪽(다리)은 pending → mark."""
from __future__ import annotations

import functools
import json
import os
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
                sys.stderr.write(f"marina_journal {fn.__name__}: {type(exc).__name__}: {exc}\n")
                return default() if callable(default) else default
        return run
    return deco


def db_path() -> Path:
    return mst.marina_home() / "journal.sqlite"


@_safe(list)
def enabled_rooms() -> list[str]:
    """설정의 modoriRooms — load_config 는 guildId 가 없으면 던져서 파일을 직접 읽는다."""
    try:
        raw = json.loads(mst.config_path().read_text(encoding="utf-8")).get("modoriRooms")
    except (OSError, ValueError, AttributeError):
        return []
    return [str(r) for r in raw if r] if isinstance(raw, list) else []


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


def is_local(msg: Any) -> bool:
    return str(msg).startswith("L")


def _open(create: bool = False) -> sqlite3.Connection | None:
    """켜져 있을 때만 연결. create=False 면 없는 DB 를 만들지 않는다. 호출자가 닫는다."""
    if not enabled_rooms():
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
        if c.execute("PRAGMA user_version").fetchone()[0] < 1:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA + "PRAGMA user_version=1;")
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
    out: list[dict[str, Any]] = []
    with _Tx() as c:
        if c is None:
            return out
        now = time.time()
        stuck: set[str] = set()
        rows = c.execute(
            "SELECT l.*, o.done_rev, o.next_at, o.remote_id FROM lines l LEFT JOIN outbox o ON o.outlet=? AND o.line=l.id "
            "WHERE l.origin != ? AND l.rev > COALESCE(o.done_rev, 0) ORDER BY l.id", (outlet, outlet)).fetchall()
        for r in rows:
            if len(out) >= limit:
                break
            if r["room"] not in chans or r["room"] in stuck or (rooms is not None and r["room"] not in rooms):
                continue
            if (r["next_at"] or 0) > now or r["hold"] > now:
                stuck.add(r["room"])
                continue
            c.execute("INSERT OR IGNORE INTO outbox(outlet,line) VALUES(?,?)", (outlet, r["id"]))
            c.execute("UPDATE outbox SET claimed_rev=? WHERE outlet=? AND line=?", (r["rev"], outlet, r["id"]))
            d = _row(r)
            d["sent"] = bool(d.pop("done_rev"))
            d.pop("next_at")
            out.append(d)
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


# ── 형의 글·방의 답
@_safe(None)
def record_prompt(rec: dict[str, Any], prompt: str, sid: str = "") -> None:
    """프롬프트에 든 이 방의 <channel> 태그마다 형의 글 한 줄. 모도리에서 온 글(tell·그 봇 글)과 마리나가 만든 글은 뺀다."""
    room = str(rec.get("channelId") or "")
    if "<channel " not in prompt or not enabled(room):
        return
    head_text = prompt.lstrip()
    if head_text.startswith("[마리나 · "):   # 방끼리 보낸 글 속 태그는 형 글이 아니다. '[마리나] …'(새 세션·되살리기 안내)는 형 글을 담는다
        return
    import marina_room_threads as mth
    chans = mth.room_chans(rec)
    for m in mth._CHANNEL_MSG.finditer(prompt):
        chat, mid, body = m.group(1), m.group(2), m.group(3).strip()
        head = m.group(0).split(">", 1)[0]
        if (chat not in chans or body.startswith("[마리나") or "형(모도리)" in head
                or re.search(r"📱 \S+ $", prompt[:m.start()]) or find(discord_id=mid)):
            continue
        att = re.search(r'attachments="([^"]*)"', head)
        names = [re.sub(r" \([^()]*\)$", "", p) for p in att.group(1).split("; ")] if att else []
        key = f"d:{mid}"
        line = record(room, "owner", key=key, text="" if names and body == "(attachment)" else body, sid=sid,
                      discord_id=mid, origin="discord", data={"attachments": names} if names else None,
                      hold=HOLD_S if names else 0.0)
        if line and names:
            fetch_later(key, chat, mid, str(rec.get("stateDir") or ""))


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
           data={"token": token, "options": list(options), "multi": False, "other": False})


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
