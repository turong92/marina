"""모도리 다리(marina_modori_bridge) — test-session-say.sh 가 journal_checks.py 뒤에 부른다(시험 파일 수 상한).
가짜 허브(유닉스 소켓 HTTP)로 본다. 사용: python3 bridge_checks.py <fake discord dir>"""
import json
import os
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
mr.answer = lambda ref, n, pick="", text=None, msg="": done.append(("answer", ref, n, pick, text, msg)) or "골랐어"
br.mds.perm = lambda c, u, token, allow, pick=0: done.append(("perm", c, u, token, allow)) or "허용했어"
br.mdi.interrupt = lambda c, u, m: done.append(("stop", c, u)) or "멈췄어"

# ── 켜진 방이 없으면 스레드도 DB 도 없다
enable([])
check(br.ensure(None) is None, "꺼졌는데 다리가 뜸")
check(not (home / "journal.sqlite").exists(), "꺼졌는데 DB 가 생김")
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
mj.record(ch, "question", key="q:200:1", text="방향?", data={"options": ["A", "B"], "multi": False, "other": True})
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
check(p["q:200:1"]["question"] == {"key": "q:200:1", "options": ["A", "B"], "multi": False, "other": True}, f"질문: {p['q:200:1']}")
check("question" not in p["perm:abc123abc123"], "선택지 없는 권한 창")
n = len(hub.calls)
mj.update("q:200:1", data={"answer": "A", "closed": True})
b.out_step()
check([c[2] for c in sent("/update", n)] == [{"externalId": "q:200:1", "text": "방향?", "answer": "A", "closed": True}], f"디코에서 답한 질문 닫기: {sent('/update', n)}")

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

# 봇에 연결 — 켜지면 뜨고, 꺼지면 내려간다
live = br.ensure(None)
check(live is not None and br.ensure(live) is live, "ensure 가 안 뜨거나 새로 만듦")
enable([])
check(br.ensure(live) is None and not any(t.is_alive() for t in live.threads), "꺼도 스레드가 남음")

server.shutdown()
shutil.rmtree(sockdir, ignore_errors=True)
if fails:
    print("\n".join("FAIL " + f for f in fails))
    sys.exit(1)
