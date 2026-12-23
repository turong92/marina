"""marina_code_server.py — 모도리 허브가 코드를 읽어 가는 유닉스 소켓(code.sock). 봇 안의 스레드.

약속: docs/handoff/2026-12-23-modori-code-view-contract.md. 여기서는 session ref(<프로젝트>/<방>) → 방 폴더만 정하고,
읽기는 런타임의 `marina code` 가 한다(플러그인 경계 — 디스코드 모듈은 marina CLI 로만). 폴더는 요청에서 받지 않는다.
허브 자료 폴더(engine.sock 옆)가 없으면 안 뜬다. 무엇이 터져도 봇으로 예외를 올리지 않는다.
"""
from __future__ import annotations

import datetime
import json
import os
import socket
import socketserver
import stat
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import marina_engine
import marina_modori_bridge
import marina_modori_control
import marina_modori_home
import marina_room_life
import marina_room_store as mst
from marina_room_launch import runtime_bin

OPS = ("info", "changes", "diff", "tree", "file", "log", "commit")
MAX_ACTIVE = 4              # 동시에 깃을 읽는 요청
QUEUE_WAIT = 8.0            # 자리가 없으면 이만큼 기다렸다 503
MAX_CONNECTIONS = 32        # 붙어만 있는 연결(허브의 생존 확인 등)까지
MAX_BODY = 1 << 20
IDLE_TIMEOUT = 2.0
RUN_TIMEOUT = 14.0          # 허브는 15초에 끊는다


def socket_path() -> Path:
    return Path(marina_modori_bridge.socket_path()).parent / "code.sock"


def _log(message: str) -> None:
    marina_modori_bridge._log(f"코드 보기: {message}")


def _error(status: int, error: str, message: str) -> "tuple[int, dict[str, Any]]":
    return status, {"error": error, "message": message}


# ── 방 기록 → 폴더 ──
def session_start(transcript: "str | Path | None", created: Any) -> "float | None":
    """지금 세션이 시작한 때 — 기록의 첫 timestamp(방이 생기기 전이면 방이 생긴 때). 모르면 None."""
    if not transcript:
        return None
    try:
        with open(str(transcript), encoding="utf-8", errors="replace") as f:
            for _ in range(200):
                line = f.readline(1 << 20)
                if not line:
                    break
                try:
                    at = json.loads(line).get("timestamp")
                    first = datetime.datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
                except (ValueError, AttributeError):
                    continue
                return max(first, float(created or 0))
    except OSError:
        pass
    return None


def context_of(ref: str) -> "dict[str, Any] | None":
    """marina code 에 넘길 {root, main, refs, head, since, state}. 모르는 방이면 None."""
    records = [s for s in mst.load_sessions() if f"{s.get('project')}/{s.get('task')}" == ref and s.get("root")]
    if not records:
        return None
    rec = max(records, key=lambda s: (bool(s.get("channelId")), float(s.get("createdAt") or 0)))
    try:
        main = mst.project_root(str(rec.get("project")))
    except mst.SessionError:
        return None
    root = str(rec["root"])
    refs: "list[str]" = []
    head = None
    since = None
    if not os.path.isdir(root):
        # 지워진 방에 남은 브랜치 — 방 기록, 아직 안 적혔으면 보관 표식
        for mark in (rec.get("archived"), marina_room_life._read_mark(marina_room_life.archive_mark_file(root))):
            if isinstance(mark, dict):
                refs += [str(mark[k]) for k in ("branch", "backup") if mark.get(k)]
                head = head or mark.get("head")
        refs.append(str(rec.get("task") or ""))
    try:
        started = session_start(marina_engine.engine_of(rec).transcript_of(rec), rec.get("createdAt"))
    except Exception as exc:
        _log(f"세션 시작 시각 모름 {ref}: {exc!r}")
        started = None
    if started is not None:
        since = datetime.datetime.fromtimestamp(started, datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
    return {"root": root, "main": str(main), "refs": refs, "head": head, "since": since,
            "state": str(rec.get("stateDir") or "")}      # 방이 쓴 설명(code-story.json)이 있는 곳


def run_code(op: str, query: "dict[str, str]", ctx: "dict[str, Any]") -> "tuple[int, dict[str, Any]]":
    binary = runtime_bin()
    if not binary:
        return _error(502, "no_runtime", "marina 를 못 찾았어")
    try:
        done = subprocess.run([binary, "code"], input=json.dumps({"op": op, "query": query, **ctx}),
                              capture_output=True, text=True, timeout=ctx.get("budget", RUN_TIMEOUT - 2) + 2,
                              env={**os.environ, "MARINA_HOME": str(mst.marina_home())})
    except subprocess.TimeoutExpired:
        return _error(504, "timeout", "시간이 너무 오래 걸려")
    try:
        out = json.loads(done.stdout)
        return int(out["status"]), out["body"]
    except (ValueError, KeyError, TypeError):
        _log(f"marina code 실패({done.returncode}): {done.stderr.strip()[-300:]}")
        return _error(502, "runtime_failed", "marina 가 답을 못 했어")


def control_state(cid: str) -> "tuple[int, dict[str, Any]]":
    """방 조작 결과. 모르는 id 는 queued — 앱은 허브가 접수한 것만 묻는다. unknown 은 하다가 죽은 것뿐(저장한 값)."""
    if not cid:
        return _error(400, "bad_request", "id 가 필요해")
    return 200, {"route": None, **(marina_modori_control.stored(cid) or {"state": "queued", "message": "곧 할게", "room": None})}


def answer(target: str, started: "float | None" = None) -> "tuple[int, dict[str, Any]]":
    url = urllib.parse.urlsplit(target)
    op = url.path[len("/code/"):] if url.path.startswith("/code/") else ""
    if op == "options":
        return 200, marina_modori_control.options()
    if op == "home":
        return 200, marina_modori_home.home()
    if op == "control":
        return control_state(dict(urllib.parse.parse_qsl(url.query)).get("id", ""))
    if op not in OPS:
        return _error(404, "not_found", "없는 요청이야")
    query = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True, errors="replace"))
    ref = query.pop("session", "")
    if not ref:
        return _error(400, "bad_request", "session 이 필요해")
    ctx = context_of(ref)
    if ctx is None:
        return _error(404, "not_found", "모르는 방이야")
    waited = time.monotonic() - started if started is not None else 0.0
    ctx["budget"] = max(1.0, RUN_TIMEOUT - 2 - waited)          # 기다린 것까지 합쳐 허브의 15초 안
    return run_code(op, {k: v for k, v in query.items() if k in ("repo", "path", "scope", "commit", "before", "from")}, ctx)


# ── 소켓 ──
class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = IDLE_TIMEOUT

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        started = time.monotonic()
        if not self.server.active.acquire(timeout=QUEUE_WAIT):      # type: ignore[attr-defined]
            self._send(*_error(503, "busy", "지금 바빠 — 잠시 뒤에"))
            return
        try:
            try:
                result = answer(self.path, started)
            except Exception as exc:
                _log(f"{self.path.split('?')[0]} 실패: {exc!r}")
                result = _error(500, "internal", "읽다가 실패했어")
            self._send(*result)
        finally:
            self.server.active.release()                            # type: ignore[attr-defined]

    def _send(self, status: int, body: "dict[str, Any]") -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
        if len(data) > MAX_BODY:
            status, body = _error(502, "too_large", "답이 너무 커")
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 32

    def __init__(self, path: Path):
        self.path = path
        self.active = threading.BoundedSemaphore(MAX_ACTIVE)
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(str(path), _Handler)
        self.inode = os.lstat(str(path)).st_ino
        self.thread = threading.Thread(target=self.serve_forever, name="marina-code", daemon=True)
        self.thread.start()

    def server_bind(self) -> None:
        super().server_bind()
        os.chmod(str(self.path), 0o600)          # listen 전에 — 그 전에는 아무도 못 붙는다

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass                                     # 먼저 끊은 연결 — 봇 로그를 채우지 않는다

    def _owns_file(self) -> bool:
        try:
            return os.lstat(str(self.path)).st_ino == self.inode
        except OSError:
            return False

    def healthy(self) -> bool:
        return self.thread.is_alive() and self.path == socket_path() and self._owns_file()

    def stop(self) -> None:
        self.shutdown()
        # 아직 잡고 있는 동안 지운다 — 닫은 뒤에 지우면 그 틈에 새 봇이 연 소켓을 지울 수 있다
        if self._owns_file():
            try:
                os.unlink(str(self.path))
            except OSError:
                pass
        self.server_close()


def _clear_stale(path: Path) -> bool:
    """그 자리에 새로 열어도 되는가 — 죽은 소켓만 치운다. 살아 있는 서버·소켓 아닌 파일은 그대로."""
    try:
        seen = os.lstat(str(path))
    except FileNotFoundError:
        return True
    if not stat.S_ISSOCK(seen.st_mode):
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(str(path))
        return False
    except ConnectionRefusedError:
        try:
            now = os.lstat(str(path))
            if (now.st_ino, now.st_dev) != (seen.st_ino, seen.st_dev):
                return False                     # 그 사이 다른 서버가 새로 열었다
            os.unlink(str(path))
        except FileNotFoundError:
            pass
        return True
    except OSError:
        return False
    finally:
        probe.close()


def ensure(server: "_Server | None") -> "_Server | None":
    """봇이 판마다 부른다 — 떠 있으면 그대로, 소켓 파일이 사라졌으면 다시, 못 열면 None."""
    try:
        if server is not None:
            if server.healthy():
                return server
            server.stop()
        path = socket_path()
        if not path.parent.is_dir() or not _clear_stale(path):
            return None
        return _Server(path)
    except Exception as exc:
        _log(f"소켓을 못 열었어: {exc!r}")
        return None
