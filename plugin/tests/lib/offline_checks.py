"""디코 REST 가 전부 실패할 때(모도리 이사 S12) — test-session-say.sh 가 부른다(시험 파일 수 상한).
약속: 2026-12-23-modori-move-contract.md '원칙'. 켜진 방은 기록이 먼저라 훅·도구가 살고, 꺼진 방은 지금 그대로."""
import base64
import json
import os
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path

import marina_session as ms
import marina_room_store as mst
import marina_discord_ask as ask
import marina_discord_bot as mb
import marina_discord_input as mdi
import marina_discord_slash as mds
import marina_discord_panes as mdp
import marina_modori_reply as mr
import marina_journal as mj
import marina_termbridge as tb

home = Path(os.environ["MARINA_HOME"])
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def rows(where="1"):
    c = sqlite3.connect(str(home / "journal.sqlite"))
    c.row_factory = sqlite3.Row
    try:
        out = [dict(r) for r in c.execute(f"SELECT * FROM lines WHERE {where} ORDER BY id")]
    except sqlite3.OperationalError:
        out = []
    c.close()
    for r in out:
        r["data"] = json.loads(r["data"] or "{}")
    return out


def tried(fn):
    try:
        return fn(), None
    except Exception as exc:
        return None, exc


def waiting(fn, ready):
    """fn 을 스레드로 돌리고 ready() 가 참이 되길 기다린다 — (스레드, 결과 담는 목록, ready 값)."""
    got = []
    th = threading.Thread(target=lambda: got.append(tried(fn)))
    th.start()
    hit = None
    for _ in range(200):
        hit = ready()
        if hit or not th.is_alive():
            break
        time.sleep(0.05)
    return th, got, hit


rec = ms.find_session("proj/feat/a")
sd, ch = Path(rec["stateDir"]), str(rec["channelId"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
for f in list(sd.glob("perm-*")) + [sd / "question.json", sd / "question-done-at", sd / "interrupted"]:
    f.unlink(missing_ok=True)
for suffix in ("", "-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())
cfg["view"] = {"port": 3905, "publicBase": "https://box.example.ts.net:10000"}
cfg["modoriRooms"] = ["proj/feat/a"]
cfg_path.write_text(json.dumps(cfg))
tr = sd / "t-offline.jsonl"
tr.write_text(json.dumps({"type": "user", "message": {"role": "user", "content":
    f'<channel source="plugin:discord:discord" chat_id="{ch}" message_id="70" user="su" user_id="U1">\n시작\n</channel>'}}) + "\n")

# 디코가 죽었다 — 닫힌 포트
s = socket.socket()
s.bind(("127.0.0.1", 0))
down = f"http://127.0.0.1:{s.getsockname()[1]}"
s.close()
os.environ["MARINA_DISCORD_API"] = down
BOT = "123456789012345678"
plain_token = "test-token"
bot_token = base64.urlsafe_b64encode(BOT.encode()).decode().rstrip("=") + ".aaaaaa.bbbbbbbbbbbbbbbbbbbbbbbbbbb"


def use_token(tok):
    ms.read_token = mst.read_token = lambda cfg, _t=tok: _t


# ── 권한 검사: 확인 못 하면 거절, 봇 자신·허용 안 된 사람은 계속 거절, 토큰으로 봇 id 를 알면 디코 없이 통과
def allowed(user):
    got, exc = tried(lambda: mb._allowed(rec, ch, user, mb._dc(ms.load_config())))
    return got if exc is None else exc


use_token(plain_token)
check(allowed("U1") is False, f"봇 id 를 확인 못 하면 거절: {allowed('U1')!r}")
use_token(bot_token)
check(allowed("U1") is True, f"디코 없이 형은 통과: {allowed('U1')!r}")
check(allowed("U9") is False, "허용 안 된 사용자는 거절")
access = (sd / "access.json").read_text()
a = json.loads(access)
a["groups"][ch]["allowFrom"] = []
(sd / "access.json").write_text(json.dumps(a))
check(allowed(BOT) is False, "허용 목록이 비어도 봇 자신은 거절")
(sd / "access.json").write_text(access)

# ── 진행
out, exc = tried(lambda: ms.chat_tool("progress", {"message_id": "70", "text": "빌드 중"}))
check(exc is None, f"진행 도구가 죽음: {exc!r}")
check([r["text"] for r in rows("kind='progress'")] == ["빌드 중"], f"진행 줄: {rows()}")

# ── 질문: 카드 POST 가 실패해도 기록·question.json 이 남고, 모도리 답으로 훅이 풀린다
Q = {"question": "어느 쪽?", "options": [{"label": "A"}, {"label": "B"}]}
pay = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [Q]}, "transcript_path": str(tr)}
th, got, q = waiting(lambda: ms.hook_question(pay, wait=8, poll=0.05), lambda: rows("kind='question'"))
check(bool(q), f"질문 줄이 없음: {got}")
if q:
    card = q[0]["data"]["card"]
    check(card and ":" not in card and q[0]["key"] == f"q:{card}:1" and not q[0]["discord_id"], f"질문 key: {q[0]}")
    check([x["msg"] for x in mr.pending_asks([rec])] == [card], "asks 에 보인다")
    os.environ.pop("DISCORD_STATE_DIR")
    out, exc = tried(lambda: mr.answer("proj/feat/a", 1, pick="B", msg=card))
    os.environ["DISCORD_STATE_DIR"] = str(sd)
    check(exc is None, f"모도리 답: {exc!r}")
th.join(20)
res = got[0][0] if got and got[0][0] else {}
check(res.get("hookSpecificOutput", {}).get("updatedInput", {}).get("answers") == {"어느 쪽?": "B"}, f"훅 결과: {got}")
if q:
    tried(lambda: ask.done(sd, ch))
    r = rows(f"key='q:{card}:1'")[0]
    check(r["data"].get("answer") == "B" and r["data"].get("closed") is True, f"답·닫힘: {r}")

# ── 권한(훅)
req = {"tool_name": "Bash", "session_id": "s3", "transcript_path": str(tr), "tool_input": {"command": "ls", "description": "목록"}}
th, got, pm = waiting(lambda: ms.hook_permission(req, wait=8, poll=0.05), lambda: rows("kind='perm'"))
check(bool(pm), f"권한 줄이 없음: {got}")
if pm:
    token = pm[0]["data"]["token"]
    out, exc = tried(lambda: mds.perm(ch, "U1", token, True))
    check(out == "허용했어", f"모도리 허용: {out} {exc!r}")
th.join(20)
res = got[0][0] if got and got[0][0] else {}
check(res.get("hookSpecificOutput", {}).get("decision") == {"behavior": "allow"}, f"권한 훅 결과: {got}")

# ── 권한(화면 창)
real_prompt, real_tmux = mdp._pane_prompt, ms._tmux
mdp._pane_prompt = lambda name: ("sig9", ["Bash"], "ls -la", True)
keys = []


class _Ok:
    returncode, stdout = 0, ""


def fake_tmux(*a):
    if a[0] == "send-keys":
        keys.append(a[-1])
        return _Ok()
    return real_tmux(*a)


ms._tmux = fake_tmux
tried(lambda: mdp._pane_perm_one(rec, None))
pm = [x for x in rows("kind='perm'") if "ls -la" in x["text"]]
check(len(pm) == 1, f"화면 권한 줄: {pm}")
tried(lambda: mdp._pane_perm_one(rec, None))
check(len([x for x in rows("kind='perm'") if "ls -la" in x["text"]]) == 1, "같은 창은 한 번만")
if pm:
    out, exc = tried(lambda: mds.perm(ch, "U1", pm[0]["data"]["token"], True))
    check(out == "허용했어" and keys == ["Enter"], f"화면 허용: {out} {exc!r} {keys}")
mdp._pane_prompt = real_prompt

# ── 멈추기
del keys[:]
(sd / "question.json").write_text(json.dumps({"questions": [Q], "answers": [None], "msg": "Lstop", "tid": "", "hookPid": None}))
out, exc = tried(lambda: mdi.interrupt(ch, "U1", ""))
check(out == "멈췄어" and "Escape" in keys, f"멈추기: {out} {exc!r} {keys}")
ms._tmux = real_tmux

# ── 터미널 링크: 기록에 남으면 취소하지 않는다
out, exc = tried(lambda: ms.chat_tool("ask_terminal", {"command": "gh auth login", "why": "로그인"}))
check(exc is None and "모도리" in str(out), f"터미널: {out} {exc!r}")
t = rows("kind='terminal'")
check(len(t) == 1 and "gh auth login" in t[0]["text"] and "https://box.example.ts.net:10000/t/" in t[0]["text"]
      and bot_token not in t[0]["text"], f"터미널 줄: {t}")
check(len(list((home / "discord-term").glob("*.json"))) >= 1, "터미널을 치우지 않는다")
tb.revoke_channel(ch)

# ── 응답 없이 매달려도 훅 제한 안에
h = socket.socket()
h.bind(("127.0.0.1", 0))
h.listen(64)
os.environ["MARINA_DISCORD_API"] = f"http://127.0.0.1:{h.getsockname()[1]}"
os.environ.pop("MARINA_DISCORD_TIMEOUT", None)
t0 = time.time()
out, exc = tried(lambda: ms.chat_tool("progress", {"message_id": "71", "text": "매달림"}))
check(exc is None and time.time() - t0 < 9, f"매달린 디코 진행: {time.time() - t0:.1f}s {exc!r}")
h.close()
os.environ["MARINA_DISCORD_API"] = down

# ── 기록까지 안 되면 지금처럼 실패
for suffix in ("-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
(home / "journal.sqlite").write_bytes(b"not a database" * 100)


def fails_as_before(label):
    out, exc = tried(lambda: ms.chat_tool("progress", {"message_id": "72", "text": "x"}))
    check(exc is not None, f"{label} 진행은 실패해야: {out}")
    out, exc = tried(lambda: ms.chat_tool("ask_terminal", {"command": "ls", "why": "x"}))
    check(exc is not None, f"{label} 터미널은 실패해야: {out}")
    check(not list((home / "discord-term").glob("*.json")), f"{label} 실패한 터미널은 치운다")
    t0 = time.time()
    out, exc = tried(lambda: ms.hook_permission(req, wait=5, poll=0.05))
    check(out is None and time.time() - t0 < 4, f"{label} 권한은 터미널로: {out} {exc!r}")
    out, exc = tried(lambda: ask.post_question(str(sd), ch, {"questions": [Q]}, started=time.time()))
    check(not out and not (sd / "question.json").exists(), f"{label} 질문은 실패해야: {out} {exc!r}")


fails_as_before("기록 고장")

# ── 꺼진 방은 그대로
for suffix in ("", "-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
cfg.pop("modoriRooms")
cfg_path.write_text(json.dumps(cfg))
fails_as_before("꺼진 방")
check(not (home / "journal.sqlite").exists(), "꺼진 방은 DB 를 안 만든다")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
