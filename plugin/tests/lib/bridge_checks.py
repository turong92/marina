"""모도리 다리(marina_modori_bridge) — test-session-say.sh 가 journal_checks.py 뒤에 부른다(시험 파일 수 상한).
가짜 허브(유닉스 소켓 HTTP)로 본다. 사용: python3 bridge_checks.py <fake discord dir>"""
import json
import os
import queue
import shutil
import socketserver
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import marina_session as ms
import marina_board as mbd
import marina_discord_ask as ask
import marina_journal as mj
import marina_modori_reply as mr
import marina_modori_bridge as br

fd = Path(sys.argv[1])
home = Path(os.environ["MARINA_HOME"])
os.environ.pop("DISCORD_STATE_DIR", None)
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


class Hub:
    def __init__(self):
        self.calls, self.events, self.posts, self.end, self.down = [], [], {}, 0, 0
        self.reject_room, self.refuse = "", None

    def add(self, **e):
        self.end += 1
        self.events.append(dict(e, seq=self.end))

    def handle(self, method, path, raw, ctype):
        body, files = {}, []
        if ctype.startswith("multipart/"):
            mark = b"--" + ctype.split("boundary=")[1].encode()
            for part in raw.split(mark)[1:-1]:
                head, _, data = part[2:-2].partition(b"\r\n\r\n")
                if b'name="body"' in head:
                    body = json.loads(data)
                else:
                    files.append((head.decode().split('filename="')[1].split('"')[0], data))
        elif raw:
            body = json.loads(raw)
        self.calls.append((method, path, body, files))
        if self.down:
            return self.down, {}
        if path == "/relay/rooms" and body.get("id") == self.reject_room:
            return 409, {}
        if path.endswith("/post") and self.refuse and self.refuse(body, files):
            return 400, {}
        route, _, query = path.partition("?")
        if route == "/relay/deliveries":
            if "since=" not in query:
                return 200, {"events": [], "cursor": self.end}
            since = int(query.split("since=")[1].split("&")[0])
            got = [e for e in self.events if e["seq"] > since]
            if not got:
                time.sleep(0.02)
            return 200, {"events": got, "cursor": got[-1]["seq"] if got else since}
        if route.endswith("/post"):
            ext = body["externalId"]
            existing = ext in self.posts
            self.posts.setdefault(ext, {"id": f"h-{len(self.posts) + 1}", "body": body})
            return 200, {"id": self.posts[ext]["id"], "seq": 1, "existing": existing}
        if route.endswith("/update"):
            if body.get("externalId") not in self.posts:
                return 404, {}
        return 200, {}


hub = Hub()


class Handler(BaseHTTPRequestHandler):
    def _go(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        code, out = hub.handle(self.command, self.path, raw, self.headers.get("Content-Type") or "")
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _go

    def log_message(self, *a):
        pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        s, _ = super().get_request()
        return s, ("local", 0)


sockdir = tempfile.mkdtemp(prefix="mb", dir="/tmp")
sock = os.path.join(sockdir, "e.sock")
server = Server(sock, Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["MARINA_MODORI_SOCKET"] = sock

rec = ms.find_session("proj/feat/a")
sd, ch = Path(rec["stateDir"]), str(rec["channelId"])
room = f"room-{ch}"
for f in [sd / "question.json", *sd.glob("perm-*")]:
    f.unlink(missing_ok=True)
(home / "journal.sqlite").unlink(missing_ok=True)
cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())


def enable(rooms):
    cfg["modoriRooms"] = rooms
    cfg_path.write_text(json.dumps(cfg))


def unuse():
    """모도리를 안 쓰는 맥 — modoriRooms 키도 허브 소켓도 없다."""
    cfg.pop("modoriRooms", None)
    cfg_path.write_text(json.dumps(cfg))
    os.environ["MARINA_MODORI_SOCKET"] = sock + ".none"


def sent(suffix, start=0):
    return [c for c in hub.calls[start:] if c[1].endswith(suffix)]


real = (mr.tell, mr.answer, br.mds.perm, br.mdi.interrupt)
done = []
gate = threading.Event()
gate.set()


def fake_tell(ref, message, journal_id=0, long=False, tail=""):
    gate.wait(10)
    done.append(("tell", ref, message, journal_id, long, tail))
    if message == "실패":
        raise mr.mst.SessionError("proj/feat/a: 방에 못 넣었어")
    return "delivered"


mr.tell = fake_tell
mr.answer = lambda ref, n, pick="", text=None, msg="", **kw: done.append(("answer", ref, n, pick, text, msg)) or "골랐어"
br.mds.perm = lambda c, u, token, allow, pick=0, **kw: done.append(("perm", c, u, token, allow)) or "허용했어"
br.mdi.interrupt = lambda c, u, m, **kw: done.append(("stop", c, u)) or "멈췄어"

# ── 모도리를 안 쓰면 스레드도 DB 도 없다
unuse()
check(br.ensure(None) is None, "꺼졌는데 다리가 뜸")
check(not (home / "journal.sqlite").exists(), "꺼졌는데 DB 가 생김")
os.environ["MARINA_MODORI_SOCKET"] = sock
enable(["proj/feat/a"])

b = br.Bridge()
hub.add(kind="message", id="owner-old", channelId=room, text="옛 글")
b.in_step()
b.drain()
check(not done, f"첫 기동에 옛 글을 넣음: {done}")
check(mj.meta_get(br.CURSOR) == "1", f"첫 cursor: {mj.meta_get(br.CURSOR)}")

# ── 나가는 쪽
big = home / "big.txt"
big.write_text("파일 내용")
mj.record(ch, "owner", key="d:100", text="디코 글", discord_id="100", origin="discord")
mj.record(ch, "reply", key="d:101", text="답", reply_to="100", files=[str(big)])
mj.record(ch, "progress", key="p:100/", text="읽는 중", reply_to="100", data={"instruction": "100"})
mj.record(ch, "progress", key="p:100/", text="고치는 중", reply_to="100", data={"instruction": "100"})
mj.record(ch, "question", key="q:200:1", text="방향?", data={"options": ["A", "B"], "details": ["가" * 400, ""], "multi": False, "other": True})
mj.record(ch, "perm", key="perm:abc123abc123", text="터미널 창", data={"options": [], "multi": False, "other": False})
b.out_step()
check(len([c for c in hub.calls if c[1] == "/relay/rooms"]) == 1, "방 만들기 횟수")
check(hub.calls[[c[1] for c in hub.calls].index("/relay/rooms")][2] == {"id": room, "forum": "rooms", "title": "proj/feat/a"}, "방 만들기 내용")
p = {k: v["body"] for k, v in hub.posts.items()}
check(p["d:100"]["author"] == "owner" and p["d:101"]["author"] == "engine", f"author: {p}")
check(p["d:101"].get("replyTo") == "d:100", f"replyTo: {p['d:101']}")
check(sent("/post") and any(c[3] == [("big.txt", "파일 내용".encode())] for c in sent("/post")), "파일 업로드")
check(p["p:100"]["quiet"] is True, f"진행 quiet: {p.get('p:100')}")
check([c[2].get("text") for c in sent("/update")] == ["고치는 중"], f"진행은 글 하나를 고침: {sent('/update')}")
check(p["q:200:1"]["question"] == {"key": "q:200:1", "options": ["A", "B"], "details": ["가" * 300, ""], "multi": False, "other": True}, f"질문: {p['q:200:1']}")
check("question" not in p["perm:abc123abc123"], "선택지 없는 권한 창")
n = len(hub.calls)
mj.update("q:200:1", data={"answer": "A", "closed": True})
b.out_step()
check([c[2] for c in sent("/update", n)] == [{"externalId": "q:200:1", "answer": "A", "closed": True}], f"디코에서 답한 질문 닫기: {sent('/update', n)}")

# 옛 허브(404) — 올리지 못하고 줄은 남는다
mj.record(ch, "reply", key="d:102", text="나중 답")
hub.down = 404
b2 = br.Bridge()
try:
    b2.out_step()
    check(False, "404 인데 조용히 성공")
except br.Unavailable:
    pass
hub.down = 0
b2.out_step()
check("d:102" in hub.posts, "허브가 돌아온 뒤 안 보냄")
check(br.Bridge(os.path.join(sockdir, "none.sock")).safe(lambda: br.Bridge(os.path.join(sockdir, "none.sock")).out_step()) is False, "허브 없음이 밖으로 샘")

# ── 들어오는 쪽
def pump():
    b.in_step()
    b.drain()


hub.add(kind="message", id="owner-1", channelId=room, text="해 줘")
hub.add(kind="button", messageId="h-q", channelId=room, key="q:200:2", indices=[1], labels=["B"], text="")
hub.add(kind="modal", messageId="h-q3", channelId=room, key="q:200:3", indices=[], text="직접 쓴 답")
hub.add(kind="button", messageId="h-p", channelId=room, key="perm:abc123abc123", indices=[0], text="")
hub.add(kind="stop", id="s-1", channelId=room)
hub.add(kind="message", id="owner-off", channelId="room-999999", text="남의 방")
pump()
tells = [d for d in done if d[0] == "tell"]
line = mj.find(modori_id="owner-1")
check(tells == [("tell", "proj/feat/a", "해 줘", line["id"], True, "")], f"tell: {tells}")
check(line["origin"] == "modori" and line["kind"] == "owner", f"기록 줄: {line}")
check(("answer", "proj/feat/a", 2, "2", None, "200") in done, f"버튼 답: {done}")
check(("answer", "proj/feat/a", 3, "", "직접 쓴 답", "200") in done, f"글 답: {done}")
check(any(d[0] == "perm" and d[1] == ch and d[3:] == ("abc123abc123", True) and d[2] for d in done), f"권한: {done}")
check(any(d[0] == "stop" and d[1] == ch for d in done), f"멈추기: {done}")
check(len(sent("/1/delivered")) == 0 and len(sent("/2/received")) == 1 and len(sent("/2/delivered")) == 1, "읽음 표시")
check(mj.meta_get(br.CURSOR) == str(hub.end), f"cursor: {mj.meta_get(br.CURSOR)} != {hub.end}")

b.out_step()
check(not any(v["body"]["text"] == "해 줘" for v in hub.posts.values()), "모도리에서 온 글이 되돌아감")

# 같은 글은 두 번 안 간다(cursor 를 옛 값으로 되돌려도)
n = len(done)
mj.meta_set(br.CURSOR, "1")
b = br.Bridge()
pump()
check(len(done) == n, f"두 번 넣음: {done[n:]}")

# 넣는 도중 죽었다 살아남 — 다시 넣지 않고 알린다. 못 넣으면 이유를 올린다
mj.meta_set(br.STATE + "owner-2", "doing")
hub.add(kind="message", id="owner-2", channelId=room, text="죽기 직전")
hub.add(kind="message", id="owner-3", channelId=room, text="실패")
pump()
b.out_step()
check(not any(d[0] == "tell" and d[2] == "죽기 직전" for d in done), "죽은 글을 다시 넣음")
notes = [v["body"]["text"] for k, v in hub.posts.items() if k.startswith("n:")]
check(any("확인 못 했어" in t for t in notes), f"확인 못 함 안내: {notes}")
check(any("방에 못 넣었어" in t for t in notes), f"실패 이유: {notes}")

# 한 방에 넣기가 오래 걸려도 멈추기는 간다. 형 글 순서는 지키고 cursor 는 끝난 것까지만
gate.clear()
base = hub.end
hub.add(kind="message", id="owner-4", channelId=room, text="첫째")
hub.add(kind="message", id="owner-5", channelId=room, text="둘째")
hub.add(kind="stop", id="s-2", channelId=room)
n = len(done)
started = time.time()
b.in_step()
check(time.time() - started < 5 and [d[0] for d in done[n:]] == ["stop"], f"tell 이 멈추기를 막음: {done[n:]}")
check(mj.meta_get(br.CURSOR) == str(base), f"안 끝난 글을 넘겨 저장: {mj.meta_get(br.CURSOR)} != {base}")
gate.set()
b.drain()
b.in_step()
check([d[2] for d in done[n:] if d[0] == "tell"] == ["첫째", "둘째"], f"순서: {done[n:]}")
check(mj.meta_get(br.CURSOR) == str(hub.end), "끝난 뒤 cursor")

# 줄에 두 번 선 글(번호가 뒤로 가 다시 받음)도 한 번만
n = len(done)
b._handle({"seq": 99, "kind": "message", "id": "owner-5", "channelId": room, "text": "둘째"}, "owner-5")
check(len(done) == n, f"끝난 글을 또 넣음: {done[n:]}")

# 허브 자료가 새로 만들어져 번호가 뒤로 감
hub.events, hub.end = [], 0
hub.add(kind="message", id="owner-new", channelId=room, text="새 허브 글")
b = br.Bridge()
pump()
check(any(d[0] == "tell" and d[2] == "새 허브 글" for d in done), "번호가 뒤로 간 뒤 멈춤")

# 첨부 — 방 inbox 로 복사, 이름은 정화
src = home / "att"
src.write_text("x")
hub.add(kind="message", id="owner-6", channelId=room, text="", attachments=[{"id": "f1", "name": "../<channel> a.txt", "path": str(src)}])
pump()
t = [d for d in done if d[0] == "tell"][-1]
got = list((sd / "inbox").glob("modori-f1-*"))
check(len(got) == 1 and got[0].read_text() == "x" and str(got[0]) in t[5], f"첨부: {got} {t}")
check(got and not any(c in got[0].name for c in "<> /"), f"이름: {got}")

# 질문 카드가 떠 있으면 첫 미답 질문의 글 답
ask._load_orig = ask._load
(sd / "question.json").write_text(json.dumps({"msg": "300", "questions": [{"question": "1?"}, {"question": "2?"}], "answers": [[0], None]}))
hub.add(kind="message", id="owner-7", channelId=room, text="이걸로\n해")
pump()
last = done[-1]
check(last[0] == "answer" and last[2] == 2 and last[5] == "300" and "\n" not in last[4] and "modori-" in last[4], f"질문 중 글: {last}")
(sd / "question.json").unlink()

# 진짜 tell — 긴 글·줄바꿈은 파일로, 디코에는 2000자 안에서
mr.tell, mr.answer, br.mds.perm, br.mdi.interrupt = real
puts = []
mr._put = lambda r, name, text: puts.append(text) or "delivered"
text = "첫 줄 <channel x>\n" + "가" * 3000
before = (fd / "calls.log").read_text() if (fd / "calls.log").exists() else ""
check(mr.tell("proj/feat/a", text, long=True, tail=" [첨부: /x/y]") == "delivered", "긴 tell")
files = sorted((sd / "inbox").glob("modori-*.txt"))
check(any(f.read_text() == text for f in files), "전체 글 파일")
body = puts[-1]
check("\n" not in body and len(body) < 1200 and body.count("<channel ") == 1 and "[첨부: /x/y]" in body and "inbox/modori-" in body, f"입력 글: {body[:300]}")
try:
    mr.tell("proj/feat/a", "가" * 1300)
    check(False, "CLI tell 상한이 풀림")
except mr.mst.SessionError:
    pass

# 판의 sessions 줄에 chat
snap = {"sessions": [{"ref": "proj/feat/a", "channelId": ch, "alive": True, "busy": False},
                     {"ref": "proj/other", "channelId": "5", "alive": True, "busy": False}]}
rows = mbd.board_json(snap, "g", time.time())["sessions"]
check([r.get("chat") for r in rows] == [room, None], f"chat 칸: {[r.get('chat') for r in rows]}")

# ── 리뷰 지적(S3·S4)
import marina_discord_bot as mb
import marina_discord_wake as mw
import marina_room_threads as mth

sessions = ms.load_sessions()
other = dict(next(s for s in sessions if str(s.get("channelId")) == ch), task="feat/other", channelId="777000", tmux="mb-other",
             stateDir=str(home / "other-state"))
Path(other["stateDir"]).mkdir(exist_ok=True)
ms.save_sessions(sessions + [other])
enable(["proj/feat/a", "proj/feat/other"])
och = other["channelId"]
texts = lambda: {k: v["body"]["text"] for k, v in hub.posts.items()}

# C1 — 못 읽는 첨부·합계 초과·줄 하나의 예외가 다른 방까지 막지 않는다
locked = home / "locked.txt"
locked.write_text("x")
locked.chmod(0)
mj.record(ch, "reply", key="d:c1", text="잠긴 첨부", files=[str(locked)])
mj.record(och, "reply", key="d:c1o", text="옆 방")
b = br.Bridge()
b.safe(b.out_step)
check("locked.txt" in texts().get("d:c1", "") and "d:c1o" in texts(), f"C1 못 읽는 첨부: {texts().get('d:c1')} {'d:c1o' in texts()}")
locked.chmod(0o600)
f1, f2 = home / "f1.bin", home / "f2.bin"
f1.write_bytes(b"a" * 8)
f2.write_bytes(b"b" * 8)
br.MAX_BODY = 10
n = len(hub.calls)
mj.record(ch, "reply", key="d:c1s", text="두 첨부", files=[str(f1), str(f2)])
b.safe(b.out_step)
check([[x[0] for x in c[3]] for c in sent("/post", n)] == [["f1.bin"]] and "f2.bin" in texts().get("d:c1s", ""), f"C1 합계: {sent('/post', n)}")
br.MAX_BODY = 110 * 1024 * 1024
real_send = b._send


def bad_send(c, row):
    if row["key"] == "d:boom":
        raise RuntimeError("boom")
    return real_send(c, row)


b._send = bad_send
mj.record(ch, "reply", key="d:boom", text="터짐")
mj.record(och, "reply", key="d:boom-o", text="옆 방 2")
b.safe(b.out_step)
check("d:boom-o" in texts(), "C1 한 줄 예외가 다른 방을 막음")
check(not any(r["key"] == "d:boom" for r in mj.pending("modori")), "C1 터진 줄에 간격이 안 붙음")
b._send = real_send
mj.mark("modori", mj.find(key="d:boom")["id"], True)     # 뒤 시험이 이 줄의 재시도 간격에 안 막히게

# I2 — 허브가 거절한 방에 줄이 쌓여도 다른 방은 간다
for i in range(55):
    mj.record(och, "reply", key=f"d:i2-{i}", text="거절 방")
mj.record(ch, "reply", key="d:i2-a", text="내 방")
hub.reject_room = f"room-{och}"
b = br.Bridge()
b.safe(b.out_step)
check("d:i2-a" in texts(), "I2 거절 방이 다른 방을 막음")
hub.reject_room = ""
enable(["proj/feat/a"])

# I3 — 선택지는 UTF-16 80, 빈 선택지도 채우고, 거절되면 글만이라도 올린다
mj.record(ch, "question", key="q:500:1", text="고를래?", data={"options": ["\U0001F600" * 60, "  "], "multi": False, "other": False})
b.safe(b.out_step)
opts = hub.posts.get("q:500:1", {}).get("body", {}).get("question", {}).get("options") or []
check(len(opts) == 2 and all(o.strip() and len(o.encode("utf-16-le")) <= 160 for o in opts), f"I3 선택지: {opts}")
hub.refuse = lambda body, files: bool(files or body.get("question"))
mj.record(ch, "question", key="q:501:1", text="거절 질문", data={"options": ["A"], "multi": False, "other": False})
mj.record(ch, "reply", key="d:i3", text="거절 첨부", files=[str(f1)])
b.safe(b.out_step)
check("거절 질문" in texts().get("q:501:1", "") and "디코에서" in texts().get("q:501:1", ""), f"I3 질문: {texts().get('q:501:1')}")
check("거절 첨부" in texts().get("d:i3", "") and "f1.bin" in texts().get("d:i3", ""), f"I3 첨부: {texts().get('d:i3')}")
hub.refuse = None

# I1 — 허브는 첨부 이름을 filename 으로 준다
hub.add(kind="message", id="owner-8", channelId=room, text="", attachments=[{"id": "f2", "filename": "shot.png", "path": str(src)}])
b = br.Bridge()
mj.meta_set(br.CURSOR, str(hub.end - 1))
pump()
check([p.name for p in (sd / "inbox").glob("modori-f2-*")] == ["modori-f2-shot.png"], f"I1 이름: {list((sd / 'inbox').glob('modori-f2-*'))}")

# M1 — 못 읽음은 '처음 보는 글'이 아니다 / M4 — 못 쓰면 몇 번 뒤 알리고 그만 / M5 — 고친 글 안내
br.RETRY_S = 0.05
mr.tell = fake_tell                      # 넣었는지를 done 으로 본다
real_get, real_set = mj.meta_get, mj.meta_set
left = [1]


def flaky(key, default=""):
    if key.startswith(br.STATE) and left[0]:
        left[0] -= 1
        return ""
    return real_get(key, default)


br.mj.meta_get = flaky
n = len(done)
b._handle({"seq": 500, "kind": "message", "id": "owner-8", "channelId": room, "text": "또"}, "owner-8")
br.mj.meta_get = real_get
check(len(done) == n, f"M1 끝난 글을 또 넣음: {done[n:]}")
br.mj.meta_set = lambda key, value: None
w = threading.Thread(target=b._handle, args=({"seq": 501, "kind": "message", "id": "owner-9", "channelId": room, "text": "못 적음"}, "owner-9"), daemon=True)
w.start()
w.join(3)
stuck_write = w.is_alive()
br.mj.meta_set = real_set
w.join(5)
b.safe(b.out_step)
check(not stuck_write and len(done) == n, f"M4 끝없이 돎: {stuck_write} {done[n:]}")
check(any("못 넣었어" in t for k, t in texts().items() if k.startswith("n:owner-9")), f"M4 안내: {[k for k in texts() if 'owner-9' in k]}")
hub.add(kind="edit", messageId="h-77", channelId=room, text="고친 글")
pump()
b.safe(b.out_step)
check(any("고친 글은" in t for t in texts().values()), "M5 안내 없음")
mr.tell = real[0]

# M7 — 일하는 중 표시는 바뀌지 않아도 가끔 다시
real_busy = (mb._room_busy, mb._hook_asking, br.STATUS_EVERY_S, br.STATUS_AGAIN_S)
mb._room_busy, mb._hook_asking = (lambda r: (True, True)), (lambda r: False)
br.STATUS_EVERY_S = 0.0
b = br.Bridge()
n = len(hub.calls)
b.out_step()
b.out_step()
check(len(sent("/status", n)) == 1, f"M7 매번 보냄: {len(sent('/status', n))}")
br.STATUS_AGAIN_S = 0.0
b.out_step()
check(len(sent("/status", n)) == 2, f"M7 다시 안 보냄: {len(sent('/status', n))}")
# 금방 끝난 턴 — 일하는 중을 못 봤어도 '읽었어요' 를 한 번은 지운다
mb._room_busy = lambda r: (True, False)
b.out_step()
real_handle, b._handle = b._handle, lambda e, ident: None
n = len(hub.calls)
b._take({"seq": 990001, "kind": "message", "id": "quick-1", "channelId": room, "text": "x"})
b.out_step()
check(len(sent("/status", n)) == 0, "받자마자 읽음 줄을 지움")
b.read_at = {k: v - 60 for k, v in b.read_at.items()}
b.out_step()
b.out_step()
check([c for c in sent("/status", n)] and len(sent("/status", n)) == 1, f"읽음 줄이 남음: {sent('/status', n)}")
b.stopping.set()
mb._room_busy, mb._hook_asking, br.STATUS_EVERY_S, br.STATUS_AGAIN_S = real_busy

# C2 — 디코 글 자체에 전체 글 파일·첨부 경로가 남는다(갈아타기·깨우기가 디코를 다시 읽는다)
posted = []
real_req = ms.Discord._req


def spy_req(self, method, path, body=None, *a, **k):
    if method == "POST" and path.endswith("/messages"):
        posted.append(str((body or {}).get("content") or ""))
    return real_req(self, method, path, body, *a, **k)


import marina_discord_outbox
marina_discord_outbox.drain()                       # 앞에서 맡긴 글을 먼저 비운다
ms.Discord._req = spy_req
mr.tell("proj/feat/a", "긴 지시 " + "나" * 3000, long=True, tail=" [첨부: /x/att.png]")
marina_discord_outbox.drain()                       # 디코에는 통이 올린다
ms.Discord._req = real_req
lines = [x for x in posted if x.startswith(mw.MODORI_TELL_MARK)]
check(len(lines) == 1 and len(lines[0]) <= 2000 and "/x/att.png" in lines[0] and "inbox/modori-" in lines[0], f"C2 디코 줄: {[x[-300:] for x in lines]}")
tag = mw._tag({"id": "1400000000000000000", "channel_id": ch, "author": {"bot": True, "id": "1", "username": "bot"}, "content": lines[0] if lines else ""})
check("/x/att.png" in tag and "inbox/modori-" in tag and "형(모도리)" in tag, f"C2 태그: {tag[-300:]}")
mr._put = lambda r, name, text: "started"
mr.tell("proj/feat/a", "깨우며 넣기", long=True)
check(len(mw._woke(rec).get("delivered") or []) >= 1, "C3 첫 지시로 넣은 글이 delivered 에 없음")


# C3 — 이 방 봇이 올린 📱 글만 형 글로, 이미 들어간 것은 빼고
class FakeDc:
    def __init__(self, rows):
        self.rows = rows

    def me(self):
        return "900"

    def get_messages(self, c, after):
        return self.rows if c == ch else []


def row(i, author, content, bot=True):
    return {"id": str(1500000000000000000 + i), "type": 0, "author": {"id": author, "bot": bot}, "content": content}


rows = [row(1, "900", mw.MODORI_TELL_MARK + "내 봇"), row(2, "901", mw.MODORI_TELL_MARK + "남의 봇"), row(3, "900", "그냥 답"),
        row(4, "900", mw.MODORI_TELL_MARK + "이미 들어감")]
seen_tag = mth._CHANNEL_TAG.findall(mr._channel_tag(ch, rows[3]["id"], "x"))
check([g[1] for g in seen_tag] == [rows[3]["id"]], f"C3 seen 정규식: {seen_tag}")
real_w = (mw.base_id, mw.seen_ids)
mw.base_id, mw.seen_ids = (lambda r: "1"), (lambda r: {rows[3]["id"]})
got, _ = mw.missed(rec, FakeDc(rows), since=0.0)
mw.base_id, mw.seen_ids = real_w
check([m["id"] for m in got] == [rows[0]["id"]], f"C3 missed: {[m['content'] for m in got]}")

# M9 — 마리나가 만든 프롬프트 속 태그는 형 글이 아니다(새 세션 인계는 형 글을 담으니 적는다)
tagged = lambda mid: f'<channel source="plugin:discord:discord" chat_id="{ch}" message_id="{mid}" user="h">\n말\n</channel>'
mj.record_prompt(rec, "[마리나 · 포럼 글에서] 덧붙임: " + tagged("8001"), "s")
mj.record_prompt(rec, "[마리나] 새 지시라 새 세션이야. 기록\n\n" + tagged("8002"), "s")
check(mj.find(discord_id="8001") is None and mj.find(discord_id="8002") is not None, "M9 머리말 거르기")

# M13 — 다리에서 진짜 answer·perm 까지
access = sd / "access.json"
saved_access = access.read_text() if access.exists() else None
access.write_text(json.dumps({"groups": {ch: {"allowFrom": [mb.owner_ids(ms.load_config())[0]]}}}))
(sd / "question.json").write_text(json.dumps({"msg": "400", "questions": [{"question": "진짜?", "options": [{"label": "A"}, {"label": "B"}]}], "answers": [None]}))
(sd / "perm-abcabcabcabc.json").write_text("{}")
hub.add(kind="button", messageId="h-r1", channelId=room, key="q:400:1", indices=[1], text="")
hub.add(kind="button", messageId="h-r2", channelId=room, key="perm:abcabcabcabc", indices=[0], text="")
b = br.Bridge()
mj.meta_set(br.CURSOR, str(hub.end - 2))
pump()
check(json.loads((sd / "question.json").read_text())["answers"] == [[1]], f"M13 answer: {(sd / 'question.json').read_text()}")
answer_file = sd / "perm-abcabcabcabc.answer"
check(answer_file.exists() and answer_file.read_text().startswith("allow"), "M13 perm")
for f in [sd / "question.json", *sd.glob("perm-abcabcabcabc*")]:
    f.unlink(missing_ok=True)
if saved_access is not None:
    access.write_text(saved_access)

# 봇에 연결 — 켜지면 뜨고, 꺼지면 내려간다(M3: 본 루프는 안 기다린다)
live = br.ensure(None)
check(live is not None and br.ensure(live) is live, "ensure 가 안 뜨거나 새로 만듦")
# 보내기 스레드 하나만 죽어도 새로 띄운다(2026-12-23 디스크가 찼을 때 방 → 앱만 조용히 끊겼다)
dead = threading.Thread(target=lambda: None)
dead.start(); dead.join()
broken, live.loops[0] = live, dead
for _ in range(100):
    live = br.ensure(live)
    if live is not broken:
        break
    time.sleep(0.05)
check(live is not broken and broken.stopping.is_set() and all(t.is_alive() for t in live.loops), "죽은 스레드를 다시 안 띄움")


class _Full:
    def write(self, *_):
        raise OSError(28, "No space left on device")


kept, sys.stderr = sys.stderr, _Full()
try:
    check(live.safe(lambda: 1 / 0) is False, "로그를 못 써도 스레드는 산다")
    check(mj._safe(None)(lambda: 1 / 0)() is None, "기록 실패를 못 적어도 던지지 않는다")
    real_handle, live._handle = live._handle, lambda e, ident: 1 / 0
    jobs = queue.Queue()
    worker = live._spawn(live._work, jobs)
    jobs.put(({"kind": "message"}, "x")); jobs.join(); time.sleep(0.1)
    check(worker.is_alive(), "글 하나가 터져도 그 방 스레드는 산다")
    live._handle = real_handle
finally:
    sys.stderr = kept
unuse()
started = time.time()
left_over = br.ensure(live)
check(time.time() - started < 0.5 and live.stopping.is_set(), "M3 ensure 가 기다림")
for _ in range(100):
    if left_over is None:
        break
    time.sleep(0.05)
    left_over = br.ensure(left_over)
check(left_over is None and not any(t.is_alive() for t in live.threads), "꺼도 스레드가 남음")

server.shutdown()
shutil.rmtree(sockdir, ignore_errors=True)
if fails:
    print("\n".join("FAIL " + f for f in fails))
    sys.exit(1)
