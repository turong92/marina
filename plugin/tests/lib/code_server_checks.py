"""code.sock 서버 — 세션 기록 → 폴더, 소켓 파일 다루기, 동시 요청, 봇 연결."""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.environ["DSCRIPTS"])
sys.path.insert(0, str(Path(__file__).resolve().parent))
import marina_code_server as cs                # noqa: E402
from code_fixture import HOME, commit, project, put   # noqa: E402

HUB = Path(tempfile.mkdtemp(prefix="mc-", dir="/tmp"))     # 소켓 경로는 104자 제한
os.environ["MARINA_MODORI_SOCKET"] = str(HUB / "engine.sock")
SOCK = HUB / "code.sock"


def tearDownModule():
    shutil.rmtree(str(HUB), ignore_errors=True)


def request(target: str, method: str = "GET") -> "tuple[int, dict]":
    conn = http.client.HTTPConnection("localhost", timeout=20)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(20)
    s.connect(str(SOCK))
    conn.sock = s
    try:
        conn.request(method, target)
        res = conn.getresponse()
        raw = res.read()
        return res.status, json.loads(raw) if raw.startswith(b"{") else {}
    finally:
        conn.close()


def url(op: str, **query: str) -> str:
    return f"/code/{op}?" + urllib.parse.urlencode(query)


class Serving(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("srv")
        put(cls.wt, "a.txt", "changed\n")
        commit(cls.wt, "일", at="2026-02-01T00:00:00+09:00")
        rec = {"project": "srv", "task": "feature/x", "root": str(cls.wt), "channelId": "1",
               "stateDir": str(HOME / "st"), "sessionId": "11111111-1111-1111-1111-111111111111",
               "createdAt": 1767225600}
        gone = {"project": "srv", "task": "old", "root": str(HOME / "srv" / "nowhere"), "channelId": "2",
                "archived": {"branch": "feat"}}
        (HOME / "sessions.json").write_text(json.dumps({"sessions": [rec, gone]}))
        cls.server = cs.ensure(None)

    @classmethod
    def tearDownClass(cls):
        if cls.server:
            cls.server.stop()

    def test_socket_is_owner_only(self):
        self.assertEqual(stat.S_IMODE(SOCK.stat().st_mode), 0o600)

    def test_reads_the_room_folder_from_the_record(self):
        status, b = request(url("file", session="srv/feature/x", path="a.txt"))
        self.assertEqual((status, b["lines"]), (200, ["changed"]))
        status, b = request(url("info", session="srv/feature/x"))
        self.assertEqual((status, b["exists"], b["repos"][0]["branch"]), (200, True, "feat"))

    def test_archived_room_uses_remaining_branch(self):
        status, b = request(url("log", session="srv/old"))
        self.assertEqual((status, b["commits"][0]["subject"]), (200, "일"))

    def test_story_is_read_from_the_record_state_dir(self):
        self.assertEqual(cs.context_of("srv/feature/x")["state"], str(HOME / "st"))

    def test_folder_in_query_is_ignored(self):
        status, b = request(url("file", session="srv/feature/x", path="a.txt", root="/etc", main="/etc"))
        self.assertEqual((status, b["lines"]), (200, ["changed"]))

    def test_hub_percent_encodes_everything_but_alnum(self):
        def enc(text: str) -> str:
            return "".join(chr(b) if chr(b).isascii() and chr(b).isalnum() else f"%{b:02X}" for b in text.encode())

        put(self.wt, "한 글+&=.txt", "ok\n")
        query = "&".join(f"{enc(k)}={enc(v)}" for k, v in
                         (("session", "srv/feature/x"), ("repo", "."), ("path", "한 글+&=.txt")))
        status, b = request(f"/code/file?{query}")
        self.assertEqual((status, b.get("lines")), (200, ["ok"]))

    def test_probe_connections_are_silent_and_hold_no_slot(self):
        err = io.StringIO()
        old, sys.stderr = sys.stderr, err
        idle = []
        try:
            for _ in range(cs.MAX_ACTIVE * 3):             # 붙었다 바로 끊기 — 허브의 생존 확인
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(SOCK))
                s.close()
            for _ in range(cs.MAX_ACTIVE + 2):             # 붙어만 있는 연결도 요청 자리를 안 잡는다
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(SOCK))
                idle.append(s)
            self.assertEqual(request(url("info", session="srv/feature/x"))[0], 200)
        finally:
            for s in idle:
                s.close()
            time.sleep(0.3)
            sys.stderr = old
        self.assertEqual(err.getvalue(), "")

    def test_body_over_one_mebibyte_is_502(self):
        old = cs.run_code
        try:
            cs.run_code = lambda *a: (200, {"x": "a" * (1 << 20)})
            status, b = request(url("info", session="srv/feature/x"))
            self.assertEqual((status, b["error"]), (502, "too_large"))
            cs.run_code = lambda *a: (200, {"x": "a" * ((1 << 20) - 100)})
            self.assertEqual(request(url("info", session="srv/feature/x"))[0], 200)
        finally:
            cs.run_code = old

    def test_errors(self):
        for target, want in ((url("file", session="srv/none", path="a.txt"), 404), (url("info"), 400),
                             (url("push", session="srv/feature/x"), 404), ("/nope", 404),
                             (url("file", session="srv/feature/x", path="../x"), 400)):
            status, b = request(target)
            self.assertEqual(status, want, target)
            self.assertTrue(b["error"] and b["message"], target)
        self.assertNotEqual(request(url("info", session="srv/feature/x"), method="POST")[0], 200)

    def test_broken_request_does_not_kill_server(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(SOCK))
        s.sendall(b"\xff\xfe garbage\r\n\r\n")
        s.close()
        old = cs.run_code
        cs.run_code = lambda *a: (_ for _ in ()).throw(ValueError("boom"))
        try:
            self.assertEqual(request(url("info", session="srv/feature/x"))[0], 500)
        finally:
            cs.run_code = old
        self.assertEqual(request(url("info", session="srv/feature/x"))[0], 200)

    def test_extra_requests_wait_for_a_seat(self):
        release, old = threading.Event(), cs.run_code
        cs.run_code = lambda *a: (release.wait(10), (200, {}))[1]
        results: list = []
        ts = [threading.Thread(target=lambda: results.append(request(url("info", session="srv/feature/x"))[0]))
              for _ in range(cs.MAX_ACTIVE + 3)]
        try:
            for t in ts:
                t.start()
            time.sleep(0.5)
            self.assertEqual(results, [])
        finally:
            release.set()
            for t in ts:
                t.join(15)
            cs.run_code = old
        self.assertEqual(results, [200] * (cs.MAX_ACTIVE + 3))

    def test_waiting_shortens_the_read_budget(self):
        seen, old = [], cs.run_code
        cs.run_code = lambda op, q, ctx: (seen.append(ctx["budget"]), (200, {}))[1]
        try:
            request(url("info", session="srv/feature/x"))
        finally:
            cs.run_code = old
        self.assertTrue(10 < seen[0] <= cs.RUN_TIMEOUT - 2, seen)

    def test_concurrency_is_bounded(self):
        release, old = threading.Event(), cs.run_code
        wait, cs.QUEUE_WAIT = cs.QUEUE_WAIT, 0.2
        cs.run_code = lambda *a: (release.wait(10), (200, {}))[1]
        results: list = []
        ts = [threading.Thread(target=lambda: results.append(request(url("info", session="srv/feature/x"))[0]))
              for _ in range(cs.MAX_ACTIVE + 3)]
        try:
            for t in ts:
                t.start()
            deadline = time.time() + 5
            while len(results) < 3 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(sorted(results), [503, 503, 503])
        finally:
            release.set()
            for t in ts:
                t.join(15)
            cs.run_code, cs.QUEUE_WAIT = old, wait
        self.assertEqual(results.count(200), cs.MAX_ACTIVE)

    def test_live_socket_is_not_taken(self):
        self.assertIsNone(cs.ensure(None))
        self.assertEqual(request(url("info", session="srv/feature/x"))[0], 200)


class SocketFile(unittest.TestCase):
    def tearDown(self):
        if SOCK.exists() or SOCK.is_symlink():
            SOCK.unlink()

    def test_stale_socket_is_replaced_and_removed_on_stop(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(SOCK))
        s.close()                                     # 파일만 남음
        server = cs.ensure(None)
        self.assertIsNotNone(server)
        self.assertIs(cs.ensure(server), server)
        server.stop()
        self.assertFalse(SOCK.exists())

    def test_rebinds_when_file_disappears(self):
        first = cs.ensure(None)
        SOCK.unlink()
        second = cs.ensure(first)
        self.assertIsNot(second, first)
        self.assertTrue(SOCK.exists())
        second.stop()

    def test_socket_swapped_during_probe_is_not_removed(self):
        SOCK.write_text("")
        real_lstat = os.lstat

        class Probe:
            def settimeout(self, t):
                pass

            def connect(self, path):
                os.unlink(path)                      # 그 사이 다른 서버가 새로 열었다
                Path(HUB / "keep").write_text("")    # inode 재사용을 막는다
                Path(path).write_text("new")
                raise ConnectionRefusedError

            def close(self):
                pass

        class Sock:
            st_mode = stat.S_IFSOCK
            def __init__(self, st): self.st_ino, self.st_dev = st.st_ino, st.st_dev

        with patch.object(cs.os, "lstat", lambda p: Sock(real_lstat(p))), patch.object(cs.socket, "socket", lambda *a: Probe()):
            self.assertFalse(cs._clear_stale(SOCK))
        self.assertEqual(SOCK.read_text(), "new")

    def test_ordinary_file_is_left_alone(self):
        SOCK.write_text("mine")
        self.assertIsNone(cs.ensure(None))
        self.assertEqual(SOCK.read_text(), "mine")

    def test_no_hub_folder_no_server(self):
        old = os.environ["MARINA_MODORI_SOCKET"]
        os.environ["MARINA_MODORI_SOCKET"] = str(HUB / "nohub" / "engine.sock")
        try:
            self.assertIsNone(cs.ensure(None))
            self.assertFalse((HUB / "nohub").exists())
        finally:
            os.environ["MARINA_MODORI_SOCKET"] = old


class Since(unittest.TestCase):
    def test_first_timestamp_not_before_room(self):
        p = HOME / "t.jsonl"
        p.write_text('{"type":"summary"}\nbroken\n{"timestamp":"2026-03-01T00:00:00.500Z"}\n{"timestamp":"2026-04-01T00:00:00Z"}\n')
        t = 1772323200.5
        self.assertAlmostEqual(cs.session_start(p, 0), t, places=2)
        self.assertEqual(cs.session_start(p, t + 100), t + 100)
        self.assertIsNone(cs.session_start(None, 0))
        self.assertIsNone(cs.session_start(HOME / "none.jsonl", 0))


class BotWiring(unittest.TestCase):
    def test_run_forever_opens_and_closes_socket(self):
        import marina_discord_bot as mb

        seen = []

        class FakeLoop:
            def step(self, now):
                return True

        old_loop, old_sleep = mb.Loop, mb.time.sleep
        mb.Loop = FakeLoop
        mb.time.sleep = lambda s: seen.append(SOCK.exists())
        try:
            mb.run_forever(max_steps=2)
        finally:
            mb.Loop, mb.time.sleep = old_loop, old_sleep
        self.assertIn(True, seen)
        self.assertFalse(SOCK.exists())


if __name__ == "__main__":
    unittest.main()
