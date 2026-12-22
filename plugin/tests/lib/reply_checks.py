"""marina reply 도구와 훅(모도리 이사 S14) — test-session-say.sh 가 부른다(시험 파일 수 상한)."""
import json
import os
import socket
import sqlite3
import sys
from pathlib import Path

import marina_session as ms
import marina_discord_outbox as mo
import marina_guards as mg
import marina_hooks_stop as mhs
import marina_hooks_turn as mht
import marina_engine_claude_transcript as ect
import marina_forum as mfo
import marina_modori_reply as mr
import marina_room_mcp as mmc
import marina_journal as mj

home = Path(os.environ["MARINA_HOME"])
fd = Path(sys.argv[1])
fails = []
MINE, PLUGIN = "mcp__marina__reply", "mcp__plugin_discord_discord__reply"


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


def posted(cid):
    f = fd / "posted.json"
    return json.loads(f.read_text()).get(str(cid), []) if f.exists() else []


def count(needle, cid):
    return sum(needle in str(m.get("content")) for m in posted(cid))


def rows(needle):
    return sql("SELECT reply_to FROM lines WHERE kind='reply' AND text LIKE ?", f"%{needle}%")


def drain():
    try:
        sql("UPDATE outbox SET next_at=0")
    except sqlite3.OperationalError:      # 아직 아무 줄도 없다
        pass
    mo.drain()


def names():
    return [t["name"] for t in mmc.chat_tools_for(rec)]


def send(text, **kw):
    try:
        return ms.chat_tool("reply", {"chat_id": ch, "text": text, **kw})
    except Exception as exc:
        return f"ERR {exc}"


rec = ms.find_session("proj/feat/a")
sd, ch = Path(rec["stateDir"]), str(rec["channelId"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
for suffix in ("", "-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())
on = dict(cfg, modoriRooms=["proj/feat/a"])
(fd / "unique_ids").write_text("1")
(fd / "posted.json").unlink(missing_ok=True)
up = os.environ["MARINA_DISCORD_API"]
s = socket.socket()
s.bind(("127.0.0.1", 0))
down = f"http://127.0.0.1:{s.getsockname()[1]}"
s.close()

# ── 도구는 켜진 방에서만
cfg_path.write_text(json.dumps(dict(cfg, modoriRooms=[])))
check("reply" not in names(), "꺼진 방에 reply 도구")
cfg_path.write_text(json.dumps(on))
check("reply" in names(), f"켜진 방에 reply 도구 없음: {names()}")

# ── 방 설정: 꺼진 방은 전과 같고, 켜진 방만 marina reply 를 허용·훅에 싣는다
import marina_engine_claude as mec
for rooms, want in (([], False), (["proj/feat/a"], True)):
    cfg_path.write_text(json.dumps(dict(cfg, modoriRooms=rooms)))
    check((MINE in mec.write_settings(sd).read_text()) is want, f"방 설정 {rooms}")
cfg_path.write_text(json.dumps(on))

# ── 디코가 살아 있으면 지금 뜨고, 기록 1건
tr = sd / "t-reply.jsonl"
tr.write_text(json.dumps({"type": "user", "message": {"role": "user", "content":
    f'<channel source="plugin:discord:discord" chat_id="{ch}" message_id="70" user="su" user_id="U1">\n해\n</channel>'}}) + "\n")
payload = {"tool_name": MINE, "transcript_path": str(tr), "tool_input": {"chat_id": ch, "text": "바로 답"}}
pre = mg.hook_reply_to(payload) or {}
check(pre.get("hookSpecificOutput", {}).get("updatedInput", {}).get("reply_to") == "70", f"reply_to 채움: {pre}")
out = send("바로 답", reply_to="70")
check(out.startswith("sent (id: "), f"직접 전송: {out}")
mhs.hook_reply_done(dict(payload, tool_response=out))
drain()
check(count("바로 답", ch) == 1 and len(rows("바로 답")) == 1, f"한 번: {count('바로 답', ch)} {rows('바로 답')}")
check((posted(ch)[-1].get("message_reference") or {}).get("message_id") == "70", "답장 표시")

# 긴 답은 조각
out = send("가" * 2000 + "나" * 10)
check(out.startswith("sent 2 parts") and count("나" * 10, ch) == 1, f"조각: {out}")

# ── 디코가 죽어도 성공, 나중에 한 번
os.environ["MARINA_DISCORD_API"] = down
out = send("꺼진 동안 답", reply_to="70")
check(not out.startswith(("ERR", "sent")), f"통에 남김: {out}")
mhs.hook_reply_done(dict(payload, tool_input={"chat_id": ch, "text": "꺼진 동안 답", "reply_to": "70"}, tool_response=out))
check(len(rows("꺼진 동안 답")) == 1, "기록 1건")
check(json.loads((sd / "replied.json").read_text())["mid"] == "70", "답했다 표시")
os.environ["MARINA_DISCORD_API"] = up
drain()
drain()
check(count("꺼진 동안 답", ch) == 1, f"통이 한 번: {count('꺼진 동안 답', ch)}")

# ── 로그인 실패(401)는 버리지 않는다
env = (sd / ".env").resolve()
token = env.read_text()
env.write_text(token.replace("test-token", "bad-token"))
out = send("토큰 죽은 답")
check(not out.startswith("ERR"), f"401 도 남김: {out}")
drain()
env.write_text(token)
drain()
check(count("토큰 죽은 답", ch) == 1, f"401 뒤 복구: {count('토큰 죽은 답', ch)}")

# ── 영영 못 가는 것(403)도 기록에 남았으면 성공(S21 I-3), 꺼진 방은 전처럼 실패
(fd / "fail_post").write_text("403")
out = send("금지된 답")
check("기록에는 남겼고" in out, f"403: {out}")
cfg_path.write_text(json.dumps(dict(cfg, modoriRooms=[])))
out = send("금지된 답 2")
check(out.startswith("ERR"), f"꺼진 방 403 은 실패: {out}")
cfg_path.write_text(json.dumps(on))
(fd / "fail_post").unlink()

# ── 검사는 그대로 — 남의 채널·상태 폴더 파일
check(send("x", files=[str(sd / "access.json")]).startswith("ERR"), "상태 폴더 파일")
try:
    bad = ms.chat_tool("reply", {"chat_id": "123", "text": "x"})
    check(False, f"남의 채널: {bad}")
except Exception:
    pass

# ── 기록까지 실패 + 디코 불통 = 실패
os.environ["MARINA_DISCORD_API"] = down
real_record = mj.record
mj.record = lambda *a, **k: None
check(send("둘 다 실패").startswith("ERR"), "둘 다 못 했는데 성공")
mj.record = real_record
os.environ["MARINA_DISCORD_API"] = up

# ── 실패한 reply 호출은 답이 아니다
def turn(name, error):
    use = {"type": "tool_use", "id": "u1", "name": name, "input": {"chat_id": ch, "text": "t"}}
    res = {"type": "tool_result", "tool_use_id": "u1", "is_error": error, "content": "sent (id: 555)" if not error else "x"}
    tr.write_text("\n".join(json.dumps(r) for r in [
        {"type": "user", "message": {"content": f'<channel source="plugin:discord:discord" chat_id="{ch}" message_id="70">\n해\n</channel>'}},
        {"type": "assistant", "message": {"content": [use]}},
        {"type": "user", "message": {"content": [res]}}]) + "\n")


for name in (MINE, PLUGIN):
    turn(name, False)
    check(not ect.unanswered(tr) and ect.transcript_unanswered_mid(tr, ch) == "", f"{name} 성공 = 답함")
    check(mht.last_reply_id(tr) == "555", f"{name} 마지막 답 id")
    turn(name, True)
    check(ect.unanswered(tr) and ect.transcript_unanswered_mid(tr, ch) == "70", f"{name} 실패 = 미답")

# ── tell 안내는 디코 불통에도 거짓이 아니다
tag = mr._channel_tag(ch, "70", "x")
check("올라가 있어" not in tag, f"tell 안내: {tag}")

# ── 첫 진행 글: 응답을 잃고 다시 보내도 하나
(fd / "no_forum").write_text("1")
(sd / "progress-live.json").unlink(missing_ok=True)
(fd / "lose_reply").write_text("1")
ms.chat_tool("progress", {"message_id": "70", "text": "첫 진행 하나만"})
(fd / "lose_reply").unlink()
drain()
tid = json.loads((sd / "threads.json").read_text()).get("70")
check(count("첫 진행 하나만", tid) == 1, f"진행 중복: {count('첫 진행 하나만', tid)}")
(fd / "no_forum").unlink()

# ── 포럼 글: 응답을 잃고 다시 보내도 하나
(fd / "lose_thread").write_text("1")
ms.chat_tool("progress", {"message_id": "71", "text": "포럼 하나만"})
(fd / "lose_thread").unlink(missing_ok=True)
drain()
made = [e for e in (json.loads(x) for x in (fd / "log.jsonl").read_text().splitlines())
        if e["m"] == "POST" and e["p"].endswith("/threads") and "포럼 하나만" in json.dumps(e.get("b"), ensure_ascii=False)]
check(len(made) == 1, f"포럼 글 중복: {len(made)}")

cfg_path.write_text(json.dumps(cfg))
if fails:
    print("\n".join("reply: " + f for f in fails))
    sys.exit(1)
