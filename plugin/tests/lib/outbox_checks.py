"""디코 내보내기 통 + 형의 글·새 세션 기록 먼저(모도리 이사 S13) — test-session-say.sh 가 부른다(시험 파일 수 상한)."""
import json
import os
import socket
import sqlite3
import sys
import time
from pathlib import Path

import marina_session as ms
import marina_discord_ask as ask
import marina_discord_outbox as mo
import marina_discord_renew as mrn
import marina_discord_wake as mw
import marina_guards as mg
import marina_modori_reply as mr
import marina_journal as mj

home = Path(os.environ["MARINA_HOME"])
fd = Path(sys.argv[1])
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def sql(q, *a):
    c = sqlite3.connect(str(home / "journal.sqlite"))
    try:
        out = c.execute(q, a).fetchall()
        c.commit()
    finally:
        c.close()
    return out


def due():
    sql("UPDATE outbox SET next_at=0")


def posted(cid):
    f = fd / "posted.json"
    return json.loads(f.read_text()).get(str(cid), []) if f.exists() else []


def texts(cid):
    return [m.get("content") or json.dumps(m.get("components"), ensure_ascii=False) for m in posted(cid)]


def count(needle, cid):
    return sum(needle in t for t in texts(cid))


rec = ms.find_session("proj/feat/a")
sd, ch = Path(rec["stateDir"]), str(rec["channelId"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
for f in list(sd.glob("perm-*")) + [sd / "question.json", sd / "question-done-at", sd / "interrupted", sd / "threads.json"]:
    f.unlink(missing_ok=True)
for suffix in ("", "-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())
cfg["view"] = {"port": 3905, "publicBase": "https://box.example.ts.net:10000"}
cfg["modoriRooms"] = ["proj/feat/a"]
cfg_path.write_text(json.dumps(cfg))
(fd / "unique_ids").write_text("1")
(fd / "posted.json").unlink(missing_ok=True)
tr = sd / "t-outbox.jsonl"
tr.write_text(json.dumps({"type": "user", "message": {"role": "user", "content":
    f'<channel source="plugin:discord:discord" chat_id="{ch}" message_id="70" user="su" user_id="U1">\n시작\n</channel>'}}) + "\n")

up = os.environ["MARINA_DISCORD_API"]
s = socket.socket()
s.bind(("127.0.0.1", 0))
down = f"http://127.0.0.1:{s.getsockname()[1]}"
s.close()

# ── 옛 DB: 이미 디코에 나간(또는 S12 때 못 나간) 줄은 통이 건드리지 않는다
mj.record(ch, "progress", key="p:1/", text="옛 진행", reply_to="1", data={"instruction": "1"})
mj.record(ch, "question", key="q:999:1", text="옛 질문", discord_id="999", data={"card": "999", "n": 1})
mo.drain()
check(posted(ch) == [], f"옛 줄을 다시 올림: {texts(ch)}")

# ── 디코가 꺼진 동안: 형의 글 → 진행 → 터미널 → 권한
os.environ["MARINA_DISCORD_API"] = down
sent_tags = []
real_put = mr._put
mr._put = lambda r, name, text: sent_tags.append(text) or "delivered"
os.environ.pop("DISCORD_STATE_DIR")                 # tell 은 방 밖에서
try:
    mr.tell("proj/feat/a", "디코 없이 지시")
except Exception as exc:
    check(False, f"디코 없이 tell: {exc!r}")
os.environ["DISCORD_STATE_DIR"] = str(sd)
tag = sent_tags[-1] if sent_tags else ""
mid = tag.split('message_id="', 1)[-1].split('"', 1)[0] if tag else ""
check(mid.isdigit() and abs(mw.snowflake_ts(mid) - time.time()) < 60, f"시간순 숫자 id: {mid!r}")
ms.chat_tool("progress", {"message_id": mid or "1", "text": "꺼진 동안 진행"})
ms.chat_tool("ask_terminal", {"command": "gh auth login", "why": "로그인"})
req = {"tool_name": "Bash", "session_id": "s3", "transcript_path": str(tr), "tool_input": {"command": "ls", "description": "목록"}}
ms.hook_permission(req, wait=0.2, poll=0.05)
Q = {"question": "어느 쪽?", "options": [{"label": "A"}, {"label": "B"}]}
check(ask.post_question(str(sd), ch, {"questions": [Q]}, started=time.time(), hook_pid=os.getpid()), "디코 없이 질문")

# reply_to: 아직 디코 글이 없으면 답장 표시 없이
hook = lambda m: mg.hook_reply_to({"tool_name": "mcp__plugin_discord_discord__reply", "transcript_path": str(tr),
                                   "tool_input": {"chat_id": ch, "text": "끝", "reply_to": m}})
check(mj.real_id(mid) == "", f"아직 디코 글 없음: {mj.real_id(mid)!r}")
out = hook(mid) or {}
check(not out.get("hookSpecificOutput", {}).get("updatedInput", {"reply_to": "x"}).get("reply_to"), f"없는 id 는 뺀다: {out}")

# 새 세션: 디코를 안 읽고 판단·본문
(sd / "stopped-at").write_text("0")
why = mrn._same_session_reason(rec, {"id": mid, "chat_id": ch, "content": "x", "reply": None}, False,
                               ms.Discord("test-token"))
check("답장" not in str(why), f"답장 여부를 디코에서 읽으려 함: {why}")
got = {}
real_locked = mrn._renew_locked
mrn._renew_locked = lambda *a, **k: got.update(first=a[7], msgs=a[4]) or "renewed"
res = mrn.cmd_renew("proj/feat/a", mid)
mrn._renew_locked = real_locked
check("디코 없이 지시" in str(got.get("first")) and got.get("msgs") == [], f"새 세션 본문: {res} {got}")

mo.drain()
check(posted(ch) == [], "꺼진 동안 올라간 게 있음")

# ── 켜면 순서대로 한 번씩
os.environ["MARINA_DISCORD_API"] = up
due()
mo.drain()
t = texts(ch)
order = [next((i for i, x in enumerate(t) if n in x), None) for n in ("📱 형(모도리): 디코 없이 지시", "gh auth login", "권한 요청")]
check(None not in order and order == sorted(order), f"순서: {order} {t}")
real = mj.real_id(mid)
check(bool(real) and real == posted(ch)[order[0] or 0]["id"], f"디코 id 잇기: {real!r}")
threads = [e for e in (json.loads(x) for x in (fd / "log.jsonl").read_text().splitlines())
           if "꺼진 동안 진행" in str((e.get("b") or {}).get("content") or "")]
check(len(threads) >= 1, "진행이 안 올라감")
perm_row = next((m for m in posted(ch) if "권한" in str(m.get("content"))), {})
check(not perm_row.get("components"), f"닫힌 권한은 결과 한 줄: {perm_row}")
out = hook(mid) or {}
check(out.get("hookSpecificOutput", {}).get("updatedInput", {}).get("reply_to") == real, f"디코 id 로 바꿔 씀: {out}")
check(real in mj.echo_ids(), "통이 올린 형의 글은 놓친 글이 아니다")
n = len(posted(ch))
due()
mo.drain()
mo.Outbox().drain()          # 봇 재시작
check(len(posted(ch)) == n, f"두 번 감: {texts(ch)}")

# 늦게 뜬 카드의 버튼이 '지난 질문'이 되지 않는다
cards = [m for m in posted(ch) if "어느 쪽?" in json.dumps(m.get("components"), ensure_ascii=False)]
check(len(cards) == 1, f"질문 카드 하나: {texts(ch)}")
if cards:
    out = ask.answer(ch, "U1", 0, [1], None, cards[0]["id"])
    check("지난 질문" not in out and "권한" not in out, f"늦은 카드 답: {out}")
(sd / "question.json").unlink(missing_ok=True)

# ── 직접 보낸 것은 통이 다시 안 보낸다
ms.chat_tool("ask_terminal", {"command": "echo direct", "why": "x"})
due()
mo.drain()
check(count("echo direct", ch) == 1, f"직접 전송 중복: {texts(ch)}")

# ── 늦은 성공(응답을 잃음) 뒤 중복 없음 — 창 안은 nonce, 창 밖은 최근 글 확인
for label, age, no_nonce in (("nonce", 0, False), ("최근 글", 600, True)):
    (fd / "lose_reply").write_text("1")
    ms.chat_tool("ask_terminal", {"command": f"echo lost-{age}", "why": "x"})
    (fd / "lose_reply").unlink()
    if age:
        sql("UPDATE lines SET at=at-? WHERE text LIKE ?", age, f"%lost-{age}%")
    if no_nonce:
        (fd / "no_nonce").write_text("1")
    due()
    mo.drain()
    (fd / "no_nonce").unlink(missing_ok=True)
    check(count(f"echo lost-{age}", ch) == 1, f"{label}: 중복 {count(f'echo lost-{age}', ch)}")
    check(not sql("SELECT 1 FROM outbox o JOIN lines l ON l.id=o.line WHERE o.outlet='discord' AND o.done_rev=0"
                  " AND l.text LIKE ?", f"%lost-{age}%"), f"{label}: 안 닫힘")

# ── 방 답(S14 가 쓸 길): reply 줄 + queue
line = mj.record(ch, "reply", key="r:test", text="방의 답", reply_to=mid)
mj.queue(line)
mo.drain()
m = next((m for m in posted(ch) if m.get("content") == "방의 답"), {})
check((m.get("message_reference") or {}).get("message_id") == real, f"답 줄: {m}")

# ── 4xx 는 멈추고 이유를 남긴다
line = mj.record(ch, "reply", key="r:403", text="못 갈 답")
mj.queue(line)
(fd / "fail_post").write_text("403")
mo.drain()
(fd / "fail_post").unlink()
r = sql("SELECT done_rev, error FROM outbox WHERE outlet='discord' AND line=?", line)
check(r and r[0][0] > 0 and "403" in str(r[0][1]), f"403 포기: {r}")

# ── 전달 실패: 형의 글에 표시
mr._put = lambda *a: (_ for _ in ()).throw(RuntimeError("창 없음"))
os.environ.pop("DISCORD_STATE_DIR")
try:
    mr.tell("proj/feat/a", "실패할 지시")
    check(False, "전달 실패인데 성공")
except ms.SessionError:
    pass
mr._put = real_put
due()
mo.drain()
check(count("전달 못 함", ch) == 1 or any("전달 못 함" in str((json.loads(x).get("b") or {}).get("content"))
                                         for x in (fd / "log.jsonl").read_text().splitlines()), f"실패 표시: {texts(ch)}")

(fd / "unique_ids").unlink()
cfg.pop("modoriRooms")
cfg_path.write_text(json.dumps(cfg))
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
