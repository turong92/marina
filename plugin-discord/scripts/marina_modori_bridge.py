"""모도리 ↔ 마리나 다리 — 봇 프로세스 안의 스레드. 약속: 2026-12-22-modori-card-chat-contract.md.

나가는 쪽: 대화 기록(journal)의 pending("modori") → 모도리 허브의 /relay/…  (externalId = 기록 key 라 다시 보내도 한 번)
들어오는 쪽: /relay/deliveries → 방에 넣기(tell)·질문 답·권한·멈추기. 넣기 직전에 'doing' 을 남겨, 도중에 죽으면 다시 넣지 않고 알린다.
모도리를 안 쓰는 설정(modoriRooms 키도 허브 소켓도 없음)이면 스레드도 DB 도 안 생긴다. 허브가 없거나 옛 허브면 간격만 늘려 다시 본다.
"""
from __future__ import annotations

import http.client
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import marina_session as ms
import marina_tmux
import marina_room_store as mst
import marina_journal as mj
import marina_modori_reply as mr
import marina_discord_ask as ask
import marina_discord_input as mdi
import marina_discord_slash as mds
import marina_hooks_activity as mha
import marina_modori_control as mc

CURSOR = "modori:cursor"
STATE = "modori:ev:"            # 받은 일마다 doing | done
OUT_EVERY_S = 1.0
APPLY_EVERY_S = 3.0
IN_EVERY_S = 0.2                # 받는 쪽은 허브가 wait=1 로 붙잡아 준다
BACKOFF_MAX_S = 60.0
STATUS_EVERY_S = 3.0
CHECK_END_S = 60.0              # 허브 번호가 뒤로 갔나 보는 간격
MAX_TEXT = 100000
MAX_FILES = 10
MAX_BODY = 110 * 1024 * 1024    # 첨부 합계 — 허브는 112MB 를 넘기면 연결을 끊는다
STATUS_AGAIN_S = 240.0          # 허브는 진행 줄을 10분 뒤 지운다
READ_GRACE_S = 8.0
RETRY_S = 2.0                   # 기록 DB 를 못 읽고 못 쓸 때 다시 해 보는 간격(3번)


class Unavailable(Exception):
    """허브가 없거나 relay 를 모른다 — 간격을 늘려 다시."""


def _verified_user(rec: dict[str, Any]) -> str:
    """허브가 이미 확인한 형 — 디코 설정이 있으면 그 id, 없으면 빈 값."""
    try:
        return mr._owner(rec)
    except mst.SessionError:
        return ""


socket_path = mj.socket_path


def _log(msg: str) -> None:
    try:
        sys.stderr.write(f"modori: {msg}\n")
    except (OSError, ValueError):               # 디스크가 차면 로그도 못 쓴다 — 그 예외로 보내기 스레드가 죽었다(2026-12-23)
        pass


class _Conn(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(self._path)
        except OSError:
            s.close()
            raise
        self.sock = s


def _multipart(body: dict[str, Any], files: list[tuple[str, bytes]]) -> tuple[bytes, str]:
    mark = uuid.uuid4().hex
    out = [f'--{mark}\r\ncontent-disposition: form-data; name="body"\r\n\r\n'.encode(),
           json.dumps(body, ensure_ascii=False).encode(), b"\r\n"]
    for raw, content in files:
        name = re.sub(r'["\\\x00-\x1f]', "_", raw)
        out += [f'--{mark}\r\ncontent-disposition: form-data; name="file"; filename="{name}"\r\n\r\n'.encode(),
                content, b"\r\n"]
    out.append(f"--{mark}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={mark}"


def _ext(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]", "_", str(key))[:80]


def _cut(text: Any, units: int) -> str:
    """한 줄로, 허브처럼 UTF-16 으로 세어 자른다."""
    return " ".join(str(text).split()).encode("utf-16-le", "replace")[:units * 2].decode("utf-16-le", "ignore").strip()


def _label(option: Any) -> str:
    """허브의 선택지 — UTF-16 80 까지, 비면 안 된다."""
    return _cut(option, 80) or "?"


def _rooms() -> dict[str, dict[str, Any]]:
    """켜진 방 — 채널 id → 방 기록."""
    on = set(mj.enabled_rooms())
    return {str(r["channelId"]): r for r in ms.load_sessions()
            if f"{r.get('project')}/{r.get('task')}" in on and r.get("channelId")} if on else {}


BIG_BYTES = 1024 * 1024


def _heavy(row: dict[str, Any]) -> bool:
    try:
        return sum(os.path.getsize(f) for f in row["files"] if os.path.isfile(f)) > BIG_BYTES
    except OSError:
        return False


def _prime_screens(names: list[str]) -> None:
    """방 화면 여럿을 tmux 한 번으로 읽어 판 캐시에 넣는다. 못 읽은 것은 나중에 하나씩 읽힌다."""
    cache = getattr(ms._TICK, "cache", None)
    if cache is None:
        return
    mark = f"@@screen-{uuid.uuid4().hex}"
    for i in range(0, len(names), 30):              # tmux 명령 길이 상한
        part = names[i:i + 30]
        args: list[str] = []
        for n in part:
            args += ["capture-pane", "-p", "-t", f"={n}:", ";", "display-message", "-p", mark, ";"]
        screens = str(marina_tmux._run_tmux(tuple(args[:-1])).stdout or "").split(mark + "\n")
        for n, screen in zip(part, screens[:-1]):   # 표시가 뒤에 붙은 것만 온전하다
            cache[("capture-pane", "-p", "-t", f"={n}:")] = (time.monotonic(), subprocess.CompletedProcess([], 0, screen, ""))


def _name(rec: dict[str, Any]) -> str:
    return f"{rec.get('project')}/{rec.get('task')}"


def _forum() -> str:
    try:
        return str(ms.load_config().get("modoriForum") or "rooms")
    except mst.SessionError:
        return "rooms"


class Bridge:
    def __init__(self, path: str | None = None):
        self.path = path or socket_path()
        self.stopping = threading.Event()
        self.threads: list[threading.Thread] = []
        self.loops: list[threading.Thread] = []          # 늘 살아 있어야 하는 것 — 하나라도 죽으면 ensure 가 새로 띄운다
        self.known: dict[str, tuple[str, str]] = {}  # 방 → 허브에 만든 (제목, 포럼) — 바뀔 때만 다시 보낸다
        self.uploading: set[str] = set()             # 큰 첨부를 따로 올리는 중인 방
        self.status: dict[str, str | None] = {}
        self.status_at: dict[str, float] = {}     # 화면 읽기(tmux)는 가끔만
        self.status_sent: dict[str, float] = {}
        self.read_at: dict[str, float] = {}       # 앱 글을 받은 때 — 허브가 '읽었어요' 줄을 세운다
        self.queues: dict[str, queue.Queue] = {}   # 방마다 형 글 줄 — 한 방이 오래 걸려도 다른 일은 간다
        self.lock = threading.Lock()
        self.inflight: set[int] = set()
        self.fetched: int | None = None
        self.checked = 0.0
        self.last_error = ""

    # ── 허브
    def call(self, method: str, path: str, body: Any = None, files: list[tuple[str, bytes]] | None = None, timeout: float = 10.0) -> tuple[int, dict[str, Any]]:
        headers, data = {}, None
        if files:
            data, headers["content-type"] = _multipart(body, files)
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
        conn = _Conn(self.path, timeout)
        try:
            conn.request(method, path, data, headers)
            r = conn.getresponse()
            raw, code = r.read(), r.status
        except (OSError, http.client.HTTPException) as exc:
            raise Unavailable(f"허브에 못 붙어: {exc!r}")
        finally:
            conn.close()
        try:
            out = json.loads(raw or b"{}")
        except ValueError:
            out = {}
        return code, out if isinstance(out, dict) else {}

    # ── 나가는 쪽
    def _ensure_room(self, ch: str, rec: dict[str, Any]) -> bool:
        made = ((mst.room_alias_of(rec) or _name(rec))[:120], _forum())
        if self.known.get(ch) == made:              # 허브 자료가 새로 생기면 번호가 뒤로 가거나 404 — 그때 비운다
            return True
        code, _ = self.call("POST", "/relay/rooms", {"id": f"room-{ch}", "forum": made[1], "title": made[0]})
        if code in (403, 404) or code >= 500:
            raise Unavailable(f"허브가 방을 안 받아({code}) — 확장의 relay 채널 설정이나 허브 버전을 확인해")
        if code != 200:
            _log(f"{_name(rec)}: 방 만들기 거절({code})")
            return False
        self.known[ch] = made
        return True

    def out_step(self) -> None:
        rooms = _rooms()
        ready = {ch for ch, rec in rooms.items() if self._ensure_room(ch, rec)}
        stuck: set[str] = set()
        for row in mj.pending("modori", rooms=ready - set(self.uploading)):      # 허브가 거절한 방의 줄이 자리를 다 차지하지 않게
            ch = row["room"]
            if ch in stuck:
                continue
            if _heavy(row):                                 # 큰 첨부는 따로 — 그 방만 기다린다
                stuck.add(ch)
                self.uploading.add(ch)
                self._spawn(self._upload, ch, row)
                continue
            try:
                ok = self._send(ch, row)
            except Unavailable:
                raise
            except Exception as exc:                        # 줄 하나의 문제가 다른 방을 막지 않게
                _log(f"{row['key']}: {exc!r}")
                mj.mark("modori", row["id"], False, error=repr(exc))
                ok = False
            if not ok:
                stuck.add(ch)
        with ms.tmux_tick_cache():                          # 살았나는 list-sessions 한 번, 화면은 capture 를 묶어 한 번
            due = [ch for ch in ready if time.time() - self.status_at.get(ch, 0.0) >= STATUS_EVERY_S]
            names = [str(rooms[ch].get("tmux") or "") for ch in due]
            _prime_screens([n for n in names if ms.tmux_alive(n)])
            for ch in due:
                self._status(ch, rooms[ch])

    def _upload(self, ch: str, row: dict[str, Any]) -> None:
        try:
            self._send(ch, row)
        except Exception as exc:
            _log(f"{row['key']}: {exc!r}")
            mj.mark("modori", row["id"], False, error=repr(exc))
        finally:
            self.uploading.discard(ch)

    def _send(self, ch: str, row: dict[str, Any]) -> bool:
        base = f"/relay/rooms/room-{ch}"
        data, kind = row["data"], row["kind"]
        files, over, total = [], [], 0
        for f in row["files"]:
            p = Path(f)
            try:                                            # 미리 읽는다 — stat 은 돼도 못 여는 파일이 있다
                size = p.stat().st_size if p.is_file() else -1
                if not 0 <= size <= mj.MAX_ATTACH or total + size > MAX_BODY or len(files) >= MAX_FILES:
                    raise OSError("못 싣는 파일")
                files.append((p.name, p.read_bytes()))
                total += size
            except OSError:
                over.append(p.name)
        text = str(row["text"] or "")[:MAX_TEXT]
        if over:
            text = f"{text}\n(첨부 생략: {', '.join(over)})".strip()
        if not text.strip() and not files:
            names = ", ".join(str(n) for n in data.get("attachments") or [])
            text = f"(첨부: {names})" if names else "(내용 없음)"
        ext = _ext(f"p:{data.get('instruction')}" if kind == "progress" and data.get("instruction") else row["key"])
        state = {k: data[k] for k in ("answer", "closed") if data.get(k)}
        if "answer" in state:
            state["answer"] = str(state["answer"])
        post: dict[str, Any] = {"externalId": ext, "author": "owner" if kind == "owner" else "engine", "text": text}
        if kind == "progress":
            post["quiet"] = True
        if kind in ("question", "perm") and data.get("options"):
            post["question"] = {"key": str(row["key"])[:100], "options": [_label(o) for o in data["options"][:25]],
                                "multi": bool(data.get("multi")), "other": bool(data.get("other"))}
            details = [_cut(d, 300) for d in data.get("details") or []][:25]
            if any(details) and len(details) == len(post["question"]["options"]):      # 선택지마다의 설명(디코 카드와 같은 글)
                post["question"]["details"] = details
        if row["reply_to"] and kind != "progress":
            to = mj.mid_line(row["reply_to"]) or mj.find(discord_id=row["reply_to"])
            if to:
                post["replyTo"] = to["modori_id"] if to["origin"] == "modori" else _ext(to["key"])

        def update() -> tuple[int, dict[str, Any]]:
            closing = state and kind in ("question", "perm")     # 닫기만 — 글을 보내면 매번 '고침'이 붙는다
            return self.call("POST", base + "/update", dict({"externalId": ext}, **({} if closing else {"text": text}), **state))

        code, out = 404, {}
        if row["sent"]:
            code, out = update()
        if code == 404:
            code, out = self.call("POST", base + "/post", post, files or None, timeout=60.0)
            if code in (400, 413) and (files or "question" in post or "replyTo" in post):
                plain = {k: v for k, v in post.items() if k not in ("question", "replyTo")}     # 글만이라도 앱에 보이게
                if "question" in post:
                    plain["text"] += "\n(여기서는 못 골라 — 디코에서 답해 줘)"
                if files:
                    plain["text"] += f"\n(첨부 생략: {', '.join(n for n, _ in files)})"
                _log(f"{row['key']}: 허브가 거절({code}) — 글만 다시 올림")
                code, out = self.call("POST", base + "/post", plain)
            if code == 200 and (out.get("existing") or state):
                remote = out.get("id")
                code, _ = update()
                out = {"id": remote}
        if code == 200:
            mj.mark("modori", row["id"], True, remote_id=str(out.get("id") or ""))
            if post["author"] == "engine" and not post.get("quiet"):
                self.status.pop(ch, None)           # 허브는 비서 글이 오면 진행 줄을 지운다 — 일하는 중이면 다시 보낸다
            return True
        if code in (400, 409, 413):
            _log(f"{row['key']}: 허브가 거절({code}) — 버림")
            mj.mark("modori", row["id"], True, error=f"허브 거절 {code}")
            return True
        self.known.pop(ch, None)
        mj.mark("modori", row["id"], False, error=f"허브 {code}")
        return False

    def _status(self, ch: str, rec: dict[str, Any]) -> None:
        if time.time() - self.status_at.get(ch, 0.0) < STATUS_EVERY_S:
            return
        self.status_at[ch] = time.time()
        import marina_discord_bot as mb
        alive, busy = mb._room_busy(rec)
        text = None
        if alive and busy and not mb._hook_asking(rec):
            doing = str(mha._activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("doing") or "")
            text = "".join(c for c in " ".join(doing.split()) if c.isprintable())[:200] or "일하는 중"
        if text is None and time.time() - self.read_at.get(ch, 0.0) < READ_GRACE_S:
            return                                  # 방금 받은 글 — 턴이 막 시작하는 참이면 '읽었어요' 를 두고 본다
        if self.status.get(ch, False) == text and (text is None or time.time() - self.status_sent.get(ch, 0.0) < STATUS_AGAIN_S):
            return
        code = self.call("POST", f"/relay/rooms/room-{ch}/status", {"text": text})[0]
        if code == 404:
            self.known.pop(ch, None)
        if code == 200:
            self.status[ch] = text
            self.status_sent[ch] = time.time()

    # ── 들어오는 쪽
    def _end(self) -> int:
        code, out = self.call("GET", "/relay/deliveries")
        if code != 200:
            raise Unavailable(f"허브가 relay 를 몰라({code})")
        return int(out.get("cursor") or 0)

    def _save(self) -> None:
        with self.lock:
            mj.meta_set(CURSOR, str(min(self.inflight) - 1 if self.inflight else self.fetched))

    def in_step(self) -> None:
        if self.fetched is None:
            saved = mj.meta_get(CURSOR, None)
            if saved == "":                         # 기록 DB 를 못 읽었다 — '없음'과 다르다(끝으로 건너뛰면 글을 잃는다)
                raise Unavailable("기록 DB 를 못 읽어")
            if saved is None:                       # 첫 기동 — 옛 글을 방에 쏟지 않는다
                self.fetched = self._end()
                self._save()
                return
            self.fetched = int(saved)
        if time.time() - self.checked >= CHECK_END_S:
            if self._end() < self.fetched:          # 허브 자료가 새로 생김 — 처음부터(받은 것은 STATE 가 거른다)
                self.fetched = 0
                self._save()
            self.checked = time.time()
        code, out = self.call("GET", f"/relay/deliveries?since={self.fetched}&wait=1", timeout=30.0)
        if code != 200:
            raise Unavailable(f"허브가 relay 를 몰라({code})")
        events = [e for e in out.get("events") or [] if isinstance(e, dict)]
        if not events and int(out.get("cursor") or 0) <= self.fetched:
            return
        for e in events:
            if self.stopping.is_set():
                return
            self._take(e)
            self.fetched = max(self.fetched, int(e.get("seq") or 0))
            self._save()

    def _take(self, e: dict[str, Any]) -> None:
        seq, kind = int(e.get("seq") or 0), e.get("kind")
        ident = str(e.get("id") or e.get("messageId") or "")
        if kind == "edit" and ident:
            ch = str(e.get("channelId") or "")[len("room-"):]
            if ch in _rooms():
                self._note(ch, ident + ":e", "앱에서 고친 글은 방에 안 가 — 고친 내용은 새 글로 보내 줘")
            return
        if kind in mc.KINDS and ident:                  # 방 조작 — 처리 상태는 marina_modori_control 이 따로 적는다
            todo = mc.accept(e, ident)
            if todo is None:
                raise Unavailable("기록 DB 를 못 읽어")
            if todo:
                with self.lock:
                    self.inflight.add(seq)
                self._queue("ctl:" + str(e.get("channelId") or "")).put((e, ident))
            return
        if kind not in ("message", "button", "select", "modal", "stop") or not ident:
            return
        state = mj.meta_get(STATE + ident, None)
        if state == "":
            raise Unavailable("기록 DB 를 못 읽어")     # 이미 넣은 글인지 모르면 안 넣고 다시
        if state == "done":
            return
        with self.lock:
            self.inflight.add(seq)
        if kind != "message":
            self._handle(e, ident)
            return
        self._mark(seq, "received")
        room = str(e.get("channelId") or "")[len("room-"):]
        self.read_at[room] = time.time()
        self.status.pop(room, None)                 # 금방 끝난 턴은 '일하는 중' 을 못 본다 — 그래도 한 번은 지운다
        self._queue(str(e.get("channelId") or "")).put((e, ident))

    def _queue(self, name: str) -> queue.Queue:
        q = self.queues.get(name)
        if q is None:
            q = self.queues[name] = queue.Queue()
            self._spawn(self._work, q)
        return q

    def _work(self, q: queue.Queue) -> None:
        while not self.stopping.is_set():
            try:
                e, ident = q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if not self.stopping.is_set():      # 멈추는 중이면 안 넣는다 — cursor 가 이 글 앞에 남아 다음에 받는다
                    if e.get("kind") in mc.KINDS:
                        mc.run(self, e, ident)
                    else:
                        self._handle(e, ident)
                    self._save()
            except Exception as exc:                # 이 스레드가 죽으면 그 방 글이 봇을 다시 켤 때까지 안 들어간다
                _log(f"글을 처리하다 실패: {exc!r}")
            finally:
                q.task_done()

    def _mark(self, seq: int, stage: str) -> None:
        try:
            self.call("POST", f"/relay/deliveries/{seq}/{stage}")
        except Unavailable:
            pass                                    # 읽음 표시일 뿐

    def _note(self, ch: str, ident: str, text: str) -> None:
        """그 방에 알린다. 켜진 방이면 기록에 적어 허브가 잠깐 없어도 나간다."""
        key = _ext(f"n:{ident}")
        if mj.record(ch, "note", key=key, text=text) is not None:
            return
        try:
            self.call("POST", f"/relay/rooms/room-{ch}/post", {"externalId": key, "author": "engine", "text": text})
        except Unavailable:
            _log(f"안내를 못 올림: {text}")

    def _handle(self, e: dict[str, Any], ident: str) -> None:
        seq, kind = int(e.get("seq") or 0), str(e.get("kind"))
        hit = re.fullmatch(r"room-(\d+|[A-Za-z0-9_-]+)", str(e.get("channelId") or ""))
        ch = hit.group(1) if hit else ""
        key = STATE + ident
        try:
            state = mj.meta_get(key, None)          # "" = 못 읽음, None = 처음 보는 글
            for _ in range(2):
                if state != "":
                    break
                if self.stopping.wait(RETRY_S):
                    return
                state = mj.meta_get(key, None)
            if state == "done":                     # 번호가 뒤로 가 다시 받은 글이 줄에 두 번 설 수 있다
                return
            if state == "doing":                    # 지난번에 넣는 도중 죽었다 — 두 번 시키느니 알린다
                if ch:
                    self._note(ch, ident, "⚠️ 전달됐는지 확인 못 했어 — 넣는 도중에 마리나 봇이 다시 켜졌어. 방이 답하지 않으면 다시 보내 줘")
                return
            for _ in range(3 if state != "" else 0):     # 못 적으면 넣지 않는다(두 번 넣기를 막는 자리)
                mj.meta_set(key, "doing")
                if mj.meta_get(key) == "doing":
                    break
                if self.stopping.wait(RETRY_S):
                    return
            if state == "" or mj.meta_get(key) != "doing":     # 못 읽었던 표식이 이제 'doing' 이어도 처음 보는 글로 치지 않는다
                if ch:
                    self._note(ch, ident, "⚠️ 기록 DB 를 못 써서 방에 못 넣었어 — 잠시 뒤 다시 보내 줘")
                return
            rec = _rooms().get(ch)
            try:
                if not rec:
                    raise mst.SessionError("이 방은 모도리 대화가 꺼져 있어")
                if kind == "message":
                    self._message(e, ident, ch, rec)
                    self._mark(seq, "delivered")
                elif kind == "stop":
                    out = mdi.interrupt(ch, _verified_user(rec), "", verified=True)
                    if out not in ("멈췄어", "이미 멈췄어"):
                        self._note(ch, ident, f"멈추기: {out}")
                else:
                    self._answer(e, ch, rec)
                    self._mark(seq, "received")
                    self._mark(seq, "delivered")
            except Exception as exc:                # 말없이 사라지는 글이 없게
                _log(f"{kind} {ident}: {exc!r}")
                if ch:
                    self._note(ch, ident, f"⚠️ 전달 못 함 — {exc}"[:1000])
        finally:
            if not self.stopping.is_set() or mj.meta_get(key) == "doing":
                mj.meta_set(key, "done")
                with self.lock:
                    self.inflight.discard(seq)

    def _files(self, sd: Path, e: dict[str, Any], rec: "dict[str, Any] | None" = None) -> tuple[list[str], list[str]]:
        """첨부를 방 inbox(로컬 모델 방은 그 작업 폴더)로 — 이름은 그대로 안 믿는다. (복사한 경로, 못 받은 이름)."""
        import marina_local_model as mlm
        keep = bool(rec) and mlm.involved(rec)          # 모델이 고친 파일이 있을 수 있는 폴더 — 덮지 않는다
        into = mlm.files_dir(rec) if keep else sd / "inbox"
        got, lost = [], []
        for a in (e.get("attachments") or [])[:MAX_FILES]:
            name = re.sub(r"[^\w.\-]", "_", str(a.get("filename") or "")).lstrip(".")[-80:] or "file"
            fid = re.sub(r"[^A-Za-z0-9]", "", str(a.get("id") or ""))[:8]
            src = Path(str(a.get("path") or "/nonexistent"))
            dest = into / f"modori-{fid}-{name}"
            try:
                if src.is_symlink() or not src.is_file():
                    raise OSError("없는 파일")
                dest.parent.mkdir(parents=True, exist_ok=True)
                n = 1
                while keep and (dest.exists() or dest.is_symlink()):
                    n += 1
                    dest = into / f"modori-{fid}-{n}-{name}"
                dest.unlink(missing_ok=True)
                shutil.copyfile(src, dest)
                got.append(str(dest))
            except OSError:
                lost.append(name)
        return got, lost

    def _message(self, e: dict[str, Any], ident: str, ch: str, rec: dict[str, Any]) -> None:
        import marina_local_model as mlm
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        paths, lost = self._files(sd, e, rec)
        text = str(e.get("text") or "")
        line = mj.record(ch, "owner", key=_ext(f"m:{ident}"), text=text, files=paths, modori_id=ident, origin="modori") or 0
        if lost:
            self._note(ch, ident + ":f", f"⚠️ 첨부를 못 받았어: {', '.join(lost)}")
        if not text.strip():
            if not paths:
                raise mst.SessionError("보낼 글이 비었어")
            text = "(첨부를 보냈어)"
        tail = f" [첨부: {', '.join(paths)}]" if paths else ""
        st = ask._load(sd)
        answers = list(st.get("answers") or []) if st and st.get("msg") else []
        if None in answers:                         # 질문 카드가 떠 있으면 첫 미답 질문의 글 답
            mr.answer(_name(rec), answers.index(None) + 1, text=mr.compose(sd, _ext(ident), text, tail, mlm.drop_dir(rec)), msg=str(st["msg"]), verified=True)
            return
        if mr.tell(_name(rec), text, journal_id=line, long=True, tail=tail) == "typed":
            self._note(ch, ident + ":t", "⚠️ 입력창에 쳤지만 들어갔는지 확인 못 했어")

    def _answer(self, e: dict[str, Any], ch: str, rec: dict[str, Any]) -> None:
        import marina_local_model as mlm
        key = str(e.get("key") or "")
        typed = str(e.get("text") or "")
        picks = [int(i) for i in e.get("indices") or []]
        q = re.fullmatch(r"q:([^:]+):(\d+)", key)
        p = re.fullmatch(r"perm:([0-9a-f]{12})", key)
        if q:
            sd = Path(str(rec.get("stateDir") or "/nonexistent"))
            if typed:
                mr.answer(_name(rec), int(q.group(2)), text=mr.compose(sd, _ext(f"{key}-a"), typed, into=mlm.drop_dir(rec)), msg=q.group(1), verified=True)
            else:
                mr.answer(_name(rec), int(q.group(2)), pick=",".join(str(i + 1) for i in picks), msg=q.group(1), verified=True)
        elif p and len(picks) == 1:
            out = mds.perm(ch, _verified_user(rec), p.group(1), picks[0] == 0, verified=True)
            if out not in ("허용했어", "거부했어"):
                raise mst.SessionError(out)
        else:
            raise mst.SessionError("모르는 질문이야")

    # ── 돌리기
    def safe(self, step: Callable[[], None]) -> bool:
        try:
            step()
        except Exception as exc:
            if repr(exc) != self.last_error:        # 같은 말은 한 번만
                self.last_error = repr(exc)
                _log(str(exc) if isinstance(exc, Unavailable) else repr(exc))
            self.checked = 0.0
            self.known.clear()
            self.status.clear()
            return False
        return True

    def _loop(self, step: Callable[[], None], every: float) -> None:
        delay = every
        while not self.stopping.is_set():
            delay = every if self.safe(step) else min(BACKOFF_MAX_S, max(1.0, delay * 2))
            self.stopping.wait(delay)

    def _spawn(self, target: Callable[..., None], *args: Any) -> threading.Thread:
        t = threading.Thread(target=target, args=args, daemon=True, name="modori")
        self.threads.append(t)
        t.start()
        return t

    def start(self) -> None:
        self.loops = [self._spawn(self._loop, self.out_step, OUT_EVERY_S),
                      self._spawn(self._loop, self.in_step, IN_EVERY_S),
                      self._spawn(self._loop, lambda: mc.apply_pending(self), APPLY_EVERY_S)]

    def drain(self) -> None:
        for q in list(self.queues.values()):
            q.join()

    def stop(self) -> None:
        """넣는 중인 글은 끝까지 기다린다 — 그 안에 못 끝나면 daemon 스레드라 프로세스와 함께 끝나고, 다음에 '확인 못 했어'로 알린다."""
        self.stopping.set()
        deadline = time.time() + mr.TELL_WAIT_S + 10
        for t in list(self.threads) + list(mc._threads):
            t.join(max(0.1, deadline - time.time()))


_in_use = mj.in_use


def ensure(bridge: "Bridge | None") -> "Bridge | None":
    """봇이 판마다 부른다 — 모도리를 쓰면 띄우고 아니면 내린다(모도리 없는 맥에는 스레드도 DB 도 안 생긴다)."""
    alive = bool(bridge) and any(t.is_alive() for t in bridge.threads)
    if not _in_use():
        if bridge:
            bridge.stopping.set()               # 본 루프는 안 기다린다 — 넣는 중인 글이 끝날 때까지 들고만 있는다
        return bridge if alive else None
    if bridge and not bridge.stopping.is_set() and not all(t.is_alive() for t in bridge.loops):
        _log("멈춘 스레드가 있어 다시 띄운다")
        bridge.stopping.set()                   # 하나만 죽어도 한쪽 길이 조용히 끊긴다 — 남은 것이 끝나면 새로 띄운다
    old = None
    if bridge and bridge.stopping.is_set():
        if alive:
            return bridge                       # 옛 스레드가 끝나기 전에 새로 띄우면 같은 글을 두 곳에서 본다
        old, bridge = bridge, None
    if bridge is None:
        bridge = Bridge()
        if old:     # 아직 도는 조작이 있다 — cursor 가 그 앞에 남아야 그새 봇이 죽어도 '확인 못 함'으로 바뀐다
            bridge.inflight, bridge.lock = old.inflight, old.lock
        bridge.start()
    return bridge
