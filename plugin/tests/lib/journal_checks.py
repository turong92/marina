"""마리나 대화 기록(marina_journal) — test-session-say.sh 가 부른다(시험 파일 수 상한 때문에 lib 에 둔다).
약속: 2026-12-22-modori-card-chat-contract.md '마리나 약속'. 사용: python3 journal_checks.py <fake discord dir>"""
import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import marina_session as ms
import marina_discord_ask as ask
import marina_discord_slash as mds
import marina_discord_panes as mdp
import marina_discord_tools as mdt
import marina_discord_wake as mw
import marina_modori_reply as mr
import marina_journal as mj

fd = Path(sys.argv[1])
home = Path(os.environ["MARINA_HOME"])
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def rows(where="1"):
    c = sqlite3.connect(str(home / "journal.sqlite"))
    c.row_factory = sqlite3.Row
    out = [dict(r) for r in c.execute(f"SELECT * FROM lines WHERE {where} ORDER BY id")]
    c.close()
    for r in out:
        r["data"] = json.loads(r["data"] or "{}")
        r["files"] = json.loads(r["files"] or "[]")
    return out


def one(key):
    hit = rows(f"key='{key}'")
    return hit[0] if hit else None


rec = ms.find_session("proj/feat/a")
sd, ch = Path(rec["stateDir"]), str(rec["channelId"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
for f in sd.glob("perm-*"):
    f.unlink()
(sd / "question.json").unlink(missing_ok=True)


def tag(mid, body, extra="", chat=ch, user="su"):
    return (f'<channel source="plugin:discord:discord" chat_id="{chat}" message_id="{mid}" user="{user}" user_id="U1" '
            f'ts="2026-12-22T00:00:00.000Z"{extra}>\n{body}\n</channel>')


tr = sd / "t-journal.jsonl"
tr.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": tag("50", "시작")}}) + "\n")

# ── 꺼져 있으면(modoriRooms 없음) 아무것도 안 하고 DB 도 안 만든다
check(mj.enabled_rooms() == [], "설정이 없으면 켜진 방 없음")
check(mj.record(ch, "note", key="x:1", text="가") is None, "꺼진 방은 안 적는다")
ms.hook_prompt({"prompt": tag("100", "안녕"), "session_id": "s1"})
ms.hook_reply_done({"tool_name": ms._REPLY_TOOL, "transcript_path": str(tr), "tool_input": {"chat_id": ch, "text": "네"},
                    "tool_response": "sent (id: 101)"})
check(mj.pending("modori", 10) == [] and mj.find(key="x:1") is None and not mj.update("x:1", text="y"), "꺼진 상태의 읽기는 빈 값")
check(not (home / "journal.sqlite").exists(), "꺼져 있으면 DB 파일을 안 만든다")

cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())
cfg["modoriRooms"] = ["proj/feat/a"]
cfg_path.write_text(json.dumps(cfg))
check(mj.enabled_rooms() == ["proj/feat/a"], "켜진 방 읽기")

# ── 기본: record·중복 열쇠·권한·WAL
a = mj.record(ch, "note", key="n:1", text="가", sid="s1", data={"x": 1})
check(isinstance(a, int) and mj.record(ch, "note", key="n:1", text="다른 글") == a and one("n:1")["text"] == "가", "같은 key 는 원래 번호")
check(mj.record("999999", "note", key="n:2", text="남의 방") is None, "켜지지 않은 방은 안 적는다")
check(stat.S_IMODE((home / "journal.sqlite").stat().st_mode) == 0o600, "권한 600")
c = sqlite3.connect(str(home / "journal.sqlite"))
check(c.execute("PRAGMA journal_mode").fetchone()[0] == "wal", "WAL")
c.close()

# ── 토큰·비밀값은 기록에 안 남는다
secret = ".".join(["MTAxMjM0NTY3ODkwMTIzNDU2", "GaBcDe", "abcdefghijklmnopqrstuvwxyz0123456789AB"])     # 지어낸 값 — 한 덩어리로 쓰면 깃허브가 토큰으로 본다
mj.record(ch, "note", key="n:secret", text=f"토큰 {secret} 와 sk-" + "a1b2" * 8 + "", data={"d": "ghp_abcdefghijklmnopqrstuvwxyz0123"})
dumped = json.dumps(one("n:secret"), ensure_ascii=False)
check(secret not in dumped and "sk-" + "a1b2" * 8 + "" not in dumped and "ghp_abcd" not in dumped, f"비밀값: {dumped}")

# ── pending·mark: 순서, 실패 뒤 간격, 방 안 순서 지키기
b = mj.record(ch, "note", key="n:3", text="나")
p = mj.pending("modori", 100)
check([x["key"] for x in p] == ["n:1", "n:secret", "n:3"] and p[0]["data"] == {"x": 1} and p[0]["sent"] is False, f"pending: {p}")
check([x["key"] for x in mj.pending("modori", 1)] == ["n:1"], "limit")
mj.mark("modori", a, True, remote_id="hub-1")
check(mj.find(modori_id="hub-1")["id"] == a, "모도리 id 를 잇는다")
mj.mark("modori", one("n:secret")["id"], False, error="hub down")
check(mj.pending("modori", 100) == [], "앞 줄이 실패해 기다리는 동안 뒤 줄은 안 나간다")
c = sqlite3.connect(str(home / "journal.sqlite"))
first = c.execute("SELECT next_at-? FROM outbox WHERE line=?", (time.time(), one("n:secret")["id"])).fetchone()[0]
c.close()
mj.mark("modori", one("n:secret")["id"], False, error="hub down")
c = sqlite3.connect(str(home / "journal.sqlite"))
second = c.execute("SELECT next_at-? FROM outbox WHERE line=?", (time.time(), one("n:secret")["id"])).fetchone()[0]
c.execute("UPDATE outbox SET next_at=0")
c.commit()
c.close()
check(second > first > 0, f"간격을 늘린다: {first} {second}")
p = mj.pending("modori", 100)
check([x["key"] for x in p] == ["n:secret", "n:3"], f"다시 보낸다: {p}")
for x in p:
    mj.mark("modori", x["id"], True)
check(mj.pending("modori", 100) == [], "보낸 줄은 다시 안 나온다")

# ── update: 보낸 줄을 고치면 다시 나온다(sent=True). 보내는 사이 고친 것도 안 잃는다
check(mj.update("n:1", text="가2", data={"y": 2}), "update")
p = mj.pending("modori", 100)
check(len(p) == 1 and p[0]["text"] == "가2" and p[0]["sent"] and p[0]["data"] == {"x": 1, "y": 2} and p[0]["remote_id"] == "hub-1", f"고친 줄: {p}")
mj.update("n:1", text="가3")                 # pending 과 mark 사이
mj.mark("modori", a, True)
p = mj.pending("modori", 100)
check(len(p) == 1 and p[0]["text"] == "가3", f"보내는 사이 고친 것: {p}")
mj.mark("modori", a, True)
check(not mj.update("n:1", text="가3"), "그대로면 안 고친다")

# ── origin 이 그 outlet 이면 안 나간다 · link/find
m = mj.record(ch, "owner", key="m:abc", text="모도리에서", origin="modori", modori_id="hub-9")
check(mj.pending("modori", 100) == [], "모도리에서 온 줄은 모도리로 안 되돌린다")
check(mj.link(m, discord_id="555") and mj.find(discord_id="555")["key"] == "m:abc" and mj.find(modori_id="hub-9")["id"] == m, "link·find")
mj.meta_set("cursor", "42")
check(mj.meta_get("cursor") == "42" and mj.meta_get("none", "d") == "d", "cursor 저장")

# ── 디코에서 온 형의 글: 태그마다. 봇이 올린 모도리 글·방끼리 글·남의 채널은 안 적는다
prompt = "\n".join([tag("200", "첫 지시"), tag("201", "둘째"), tag("202", "[마리나 · x/y 방에서] 해 줘"),
                    tag("555", "모도리에서", user="su"), tag("203", "모도리 봇 글", user="형(모도리)"), tag("204", "남의 채널", chat="42")])
ms.hook_prompt({"prompt": prompt, "session_id": "s-owner"})
ms.hook_prompt({"prompt": mr._channel_tag(ch, "205", "tell 글"), "session_id": "s-owner"})
check([r["key"] for r in rows("kind='owner' AND origin='discord'")] == ["d:200", "d:201"], f"owner: {[r['key'] for r in rows()]}")
r = one("d:200")
check(r and r["text"] == "첫 지시" and r["sid"] == "s-owner" and r["discord_id"] == "200" and r["room"] == ch, f"owner 줄: {r}")
ms.hook_prompt({"prompt": prompt, "session_id": "s-next"})
check(len(rows("kind='owner' AND origin='discord'")) == 2, "다시 받아도 한 번")

# ── 첨부: 줄은 바로, 파일은 뒤에서. 받는 동안은 안 나가고, 안 끝나도 시간이 지나면 나간다
for x in mj.pending("modori", 100):
    mj.mark("modori", x["id"], True)
(fd / "attachments").mkdir(exist_ok=True)
(fd / "attachments" / "a1").write_bytes(b"PNGDATA")
port = (fd / "port").read_text().strip()
(fd / "messages.json").write_text(json.dumps({ch: [
    {"id": "300", "content": "그림", "attachments": [{"id": "a1", "filename": "shot one.png", "size": 7, "url": f"http://127.0.0.1:{port}/attachments/a1"}]}]}))
spawned = []
real_spawn = mj._spawn_fetch
mj._spawn_fetch = lambda *a: spawned.append(a)
att = ' attachment_count="1" attachments="shot one.png (image/png, 0KB)"'
ms.hook_prompt({"prompt": tag("300", "그림", att), "session_id": "s1"})
r = one("d:300")
check(r and r["files"] == [] and r["data"].get("attachments") == ["shot one.png"] and len(spawned) == 1, f"첨부 줄: {r} {spawned}")
mj.record(ch, "note", key="n:after", text="뒤 글")
check(mj.pending("modori", 100) == [], "받는 중인 줄과 그 뒤는 잠깐 안 나간다")
real_spawn(*spawned[0])                      # 진짜로 떼어 낸 프로세스로 받는다
for _ in range(100):
    if one("d:300")["files"]:
        break
    time.sleep(0.05)
r = one("d:300")
check(len(r["files"]) == 1 and Path(r["files"][0]).read_bytes() == b"PNGDATA" and Path(r["files"][0]).name == "shot one.png", f"받은 파일: {r}")
check([x["key"] for x in mj.pending("modori", 100)] == ["d:300", "n:after"], "받으면 나간다")
mj._spawn_fetch = lambda *a: None
ms.hook_prompt({"prompt": tag("301", "못 받는 그림", att), "session_id": "s1"})
c = sqlite3.connect(str(home / "journal.sqlite"))
c.execute("UPDATE lines SET hold=1 WHERE key='d:301'")
c.commit()
c.close()
check("d:301" in [x["key"] for x in mj.pending("modori", 100)], "영영 안 끝나면 파일 없이 나간다")
# 이미 나간 뒤에 파일이 오면 새 줄로
mj.attach("d:301", [str(fd / "attachments" / "a1")])
check(one("d:301")["files"] == [] and one("d:301:f") and one("d:301:f")["files"], "늦은 파일은 새 줄")
for x in mj.pending("modori", 100):
    mj.mark("modori", x["id"], True)

# ── 방의 답: 클로드 훅(도구 결과의 글 id) · 코덱스 _reply
ms.hook_reply_done({"tool_name": ms._REPLY_TOOL, "session_id": "s2", "transcript_path": str(tr),
                    "tool_input": {"chat_id": ch, "text": "끝냈어", "reply_to": "200", "files": ["/tmp/a.png"]},
                    "tool_response": [{"type": "text", "text": "sent 2 parts (ids: 401, 402)"}]})
r = one("d:401")
check(r and r["kind"] == "reply" and r["text"] == "끝냈어" and r["reply_to"] == "200" and r["files"] == ["/tmp/a.png"] and r["sid"] == "s2", f"답 줄: {r}")
ms.hook_reply_done({"tool_name": ms._REPLY_TOOL, "tool_input": {"chat_id": ch, "text": "실패"}, "tool_response": "error: nope"})
ms.hook_reply_done({"tool_name": ms._REPLY_TOOL, "tool_input": {"chat_id": "42", "text": "딴 채널"}, "tool_response": "sent (id: 403)"})
check(len(rows("kind='reply'")) == 1, "실패한 답·남의 채널은 안 적는다")
out = mdt._reply(rec, ms.Discord("test-token"), "test-token", {"chat_id": ch, "text": "코덱스 답", "reply_to": "201"})
r = next(iter(rows("kind='reply' AND discord_id='m-sent'")), None)        # 기록 먼저 — 열쇠는 r:…
check("sent (id: m-sent)" == out and r and r["kind"] == "reply" and r["text"] == "코덱스 답" and r["reply_to"] == "201", f"코덱스 답: {out} {r}")

# ── 진행
ms._progress(rec, {"message_id": "200", "text": "보는 중"})
time.sleep(0.01)
ms._progress(rec, {"message_id": "200", "text": "고치는 중"})
pr = rows("kind='progress'")
check([x["text"] for x in pr] == ["보는 중", "고치는 중"] and all(x["key"].startswith("p:200:") and x["reply_to"] == "200" for x in pr), f"진행: {pr}")

# ── 질문과 답: 질문마다 한 줄, 답·정리로 고친다
Q1 = {"question": "방향?", "header": "방향", "options": [{"label": "왼", "description": "왼쪽으로"}, {"label": "오"}]}
Q2 = {"question": "범위?", "multiSelect": True, "options": [{"label": "x"}, {"label": "y"}]}
ask._spawn_drive = lambda *a: None
ask.post_question(str(sd), ch, {"questions": [Q1, Q2]}, started=time.time())
card = json.loads((sd / "question.json").read_text())["msg"]
r = one(f"q:{card}:1")
check(r and r["kind"] == "question" and r["text"] == "방향?" and r["data"]["options"] == ["왼", "오"] and r["data"]["details"] == ["왼쪽으로", ""] and r["data"]["multi"] is False
      and r["data"]["other"] is True and not r["data"].get("closed") and one(f"q:{card}:2")["data"]["multi"] is True, f"질문 줄: {r}")
ask.post_question(str(sd), ch, {"questions": [Q1, Q2]}, started=time.time())      # 중복 카드는 거둔다
check(len(rows("kind='question'")) == 2, "중복 카드는 안 적는다")
ask.answer(ch, "U1", 0, picks=[1], message=card)
r = one(f"q:{card}:1")
check(r["data"]["answer"] == "오" and r["data"]["closed"] is True and not one(f"q:{card}:2")["data"].get("closed"), f"답: {r}")
ask.done(sd, ch, "멈춤")
r1, r2 = one(f"q:{card}:1"), one(f"q:{card}:2")
check(r1["data"]["answer"] == "오" and r2["data"]["closed"] is True and r2["data"].get("answer") is None, f"정리: {r1} {r2}")

# ── 권한: 훅 요청·결정
req = {"tool_name": "Bash", "session_id": "s3", "transcript_path": str(tr),
       "tool_input": {"command": "rm -rf /secret --token=abc", "description": "임시 폴더 정리"}}
th = threading.Thread(target=lambda: ms.hook_permission(req, wait=5, poll=0.05))
th.start()
for _ in range(100):
    if rows("kind='perm'"):
        break
    time.sleep(0.05)
pm = rows("kind='perm'")
token = pm[0]["data"]["token"] if pm else ""
check(pm and pm[0]["key"] == f"perm:{token}" and pm[0]["data"]["options"] == ["허용", "거부"] and not pm[0]["data"].get("closed")
      and "임시 폴더 정리" in pm[0]["text"] and "rm -rf" not in pm[0]["text"], f"권한 줄: {pm}")
check(mds.perm(ch, "U1", token, False) == "거부했어", "거부")
check(one(f"perm:{token}")["data"].get("answer") == "거부", "perm 이 결정을 적는다")
th.join()
check(one(f"perm:{token}")["data"]["closed"] is True, "닫힘")
# 화면 권한 창
mdp._pane_prompt = lambda name: ("sig1", ["Bash"], "ls -la", True)
mdp._pane_perm_one(rec, None)
pm = [x for x in rows("kind='perm'") if x["data"]["token"] != token]
check(len(pm) == 1 and "ls -la" in pm[0]["text"] and pm[0]["data"]["options"] == ["허용", "거부"], f"화면 권한 줄: {pm}")
mdp._pane_prompt = lambda name: None
mdp._pane_perm_one(rec, None)
r = one(pm[0]["key"]) if pm else None
check(r and r["data"]["closed"] is True and r["data"].get("answer") is None, f"터미널에서 처리: {r}")
# 멈춤으로 정리(clear_perms)
(sd / "perm-aaaaaaaaaaaa.json").write_text(json.dumps({"token": "aaaaaaaaaaaa", "msg": "1"}))
mj.record(ch, "perm", key="perm:aaaaaaaaaaaa", text="🔐", data={"token": "aaaaaaaaaaaa", "options": ["허용", "거부"]})
mds.clear_perms(sd, ch)
check(one("perm:aaaaaaaaaaaa")["data"].get("closed") is True, "clear_perms 가 닫는다")

# ── tell: 새 줄 없이, 준 줄에 디코 id 만 잇는다
os.environ.pop("DISCORD_STATE_DIR")
line = mj.record(ch, "owner", key="m:tell", text="모도리 지시", origin="modori")
n0 = len(rows())
real_alive, ms.tmux_alive = ms.tmux_alive, lambda t: False
import marina_discord_roomsend as mrs
mrs._deliver = lambda *a, **k: "started"
mr.tell("proj/feat/a", "모도리 지시", journal_id=line)
ms.tmux_alive = real_alive
import marina_discord_outbox as mo
mo.drain()                                          # 디코에는 통이 올린다
check(len(rows()) == n0 and mj.find(key="m:tell")["discord_id"] == "m-sent", f"tell 연결: {mj.find(key='m:tell')}")
os.environ["DISCORD_STATE_DIR"] = str(sd)

# ── 여러 프로세스가 동시에 써도 다 들어간다
code = ("import sys, marina_journal as mj\n"
        "for i in range(20): assert mj.record(sys.argv[1], 'note', key=f'c:{sys.argv[2]}:{i}', text='x')\n")
procs = [subprocess.Popen([sys.executable, "-c", code, ch, str(i)]) for i in range(4)]
check(all(pc.wait(30) == 0 for pc in procs) and len(rows("key LIKE 'c:%'")) == 80, "동시 쓰기")

# ── 30일 지난 줄은 지운다
c = sqlite3.connect(str(home / "journal.sqlite"))
c.execute("UPDATE lines SET at=? WHERE key='n:1'", (time.time() - 31 * 86400,))
c.execute("DELETE FROM meta WHERE key='pruned'")
c.commit()
c.close()
mj.record(ch, "note", key="n:prune", text="x")
check(one("n:1") is None and one("n:3") is not None, "30일 정리")

# ── 잠겨 있거나 깨져도 예외 없이 0.5초 안
lock = sqlite3.connect(str(home / "journal.sqlite"))
lock.execute("BEGIN IMMEDIATE")
t0 = time.time()
got = mj.record(ch, "note", key="n:locked", text="x")
spent = time.time() - t0
lock.rollback()
lock.close()
check(got is None and spent < 0.5, f"잠김: {got} {spent:.2f}s")
for suffix in ("-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
(home / "journal.sqlite").write_bytes(b"not a database" * 100)
try:
    check(mj.record(ch, "note", key="n:broken") is None and mj.pending("modori", 5) == [] and mj.find(key="n:3") is None
          and mj.update("n:3", text="z") is False and mj.link(1, discord_id="1") is False, "깨진 DB 는 빈 값")
    mj.mark("modori", 1, True)
    ms.hook_prompt({"prompt": tag("900", "깨져도"), "session_id": "s1"})
except Exception as exc:
    check(False, f"깨진 DB 에서 예외: {exc!r}")

cfg.pop("modoriRooms")
cfg_path.write_text(json.dumps(cfg))
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
