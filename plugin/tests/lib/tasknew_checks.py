"""새 할 일(task.new)과 디코 없는 방(S16) — test-session-say.sh 가 control_checks.py 뒤에 부른다(시험 파일 수 상한)."""
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import marina_session as ms
import marina_room_store as mst
import marina_room_rules as mru
import marina_journal as mj
import marina_modori_bridge as br
import marina_modori_control as mc
import marina_modori_reply as mr
import marina_discord_bot as mb

home = Path(os.environ["MARINA_HOME"])
fake = Path(sys.argv[1])
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def raises(fn):
    try:
        fn()
    except ms.SessionError as exc:
        return exc
    return None


def config():
    return json.loads(mst.config_path().read_text(encoding="utf-8"))


def outbox_rows(ch):
    with mj._Tx() as c:
        return c.execute("SELECT COUNT(*) FROM outbox o JOIN lines l ON l.id=o.line WHERE l.room=?", (ch,)).fetchone()[0]


class Bridge(br.Bridge):
    def call(self, *a, **k):
        return {}


bridge = Bridge()


def send(cid, **fields):
    e = {"seq": 900 + len(cid), "kind": "task.new", "op": "task.new", "clientId": cid, "channelId": "rooms",
         "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "project": "proj", "folder": "new",
         "engine": "auto", "model": None, "effort": None, "text": "", **fields}
    mc.accept(e, cid)
    mc.run(bridge, e, cid)
    mc.join()
    return mc.stored(cid) or {}


def rec_of(result):
    ch = str(result.get("room") or "")[len("room-"):]
    return next((s for s in ms.load_sessions() if str(s.get("channelId")) == ch), {})


ms.suggest_slug = lambda text: "new-job"
mc._cache["claude"] = (time.time(), {"models": [{"id": "opus"}, {"id": "sonnet"}], "efforts": [{"id": "low"}, {"id": "high"}]})   # 가짜 claude 는 --help 를 모른다
original = mst.config_path().read_text(encoding="utf-8")
api = os.environ["MARINA_DISCORD_API"]

# ── 설정: guildId·토큰이 둘 다 없고 modoriRooms 만 있으면 쓸 수 있다. 나머지 오류는 그대로
mst.config_path().write_text("{}", encoding="utf-8")
check(raises(mst.load_config), "빈 설정은 여전히 오류여야")
mst.config_path().write_text(json.dumps({"guildId": "G1", "modoriRooms": []}), encoding="utf-8")
check(raises(mst.load_config), "반쪽 설정은 여전히 오류여야")
mst.config_path().write_text(json.dumps({"modoriRooms": []}), encoding="utf-8")
check(not raises(mst.load_config), "디코 없는 설정이 안 읽힘")
if not raises(mst.load_config):
    cfg = mst.load_config()
    check(mst.read_token(cfg) == "", "디코 없는 설정의 토큰은 빈 값")
    check(raises(lambda: ms.Discord("")._req("GET", "/users/@me")), "토큰 없이 디코를 부르면 안 됨")
    loop = mb.Loop()
    loop.own = lambda: True
    supervised = []
    loop.supervise = lambda *a: supervised.append(1)
    loop.view_server = loop.sweep_view = loop.sweep_term = loop.watch_term = loop.view = lambda *a: None
    check(loop.step(1e9) is True and not supervised, "디코 없으면 데몬은 돌고 봇 프로세스만 쉼")
mst.config_path().write_text(original, encoding="utf-8")

# ── task.new: 디코가 되면 채널도 만든다
mst.set_modori_room("proj/seed", True)       # 다리는 켜진 방이 있을 때만 돈다(그때 기록 DB 가 생긴다)
got = send("t1", text="결제 버그 고쳐", model="opus", effort="high",
           attachments=[{"id": "a1", "filename": "s.txt", "path": str(home / "token.env")}])
rec = rec_of(got)
check(got.get("state") == "ok" and rec and not rec.get("noChannel"), f"task.new 실패: {got} {rec}")
check(rec.get("model") == "opus" and rec.get("effort") == "high", f"모델·에포트: {rec}")
check("proj/new-job" in config().get("modoriRooms", []), "새 방이 모도리에 안 켜짐")
with mj._Tx() as c:
    owner = [r[0] for r in c.execute("SELECT text FROM lines WHERE room=? AND kind='owner'", (str(rec.get("channelId")),))]
check(owner == ["결제 버그 고쳐"], f"첫 지시가 기록에 없음: {owner}")
check(rec and any((Path(rec["stateDir"]) / "inbox").glob("modori-a1-*")), "첨부가 inbox 에 없음")

# ── 새로 만든 켜진 방의 설정에 marina reply 가 들어간다(기록 저장 전에 쓰는 보통 생성도)
def has_reply(r):
    return bool(r) and json.dumps(mru._REPLY_MATCHER) in (Path(r["stateDir"]) / "settings.json").read_text(encoding="utf-8")


check(has_reply(rec), "task.new 방 설정에 marina reply 가 없음")
mst.set_modori_room("proj/pre", True)
ms.cmd_new("proj", "pre", start=False)
check(has_reply(next(s for s in ms.load_sessions() if s.get("task") == "pre")), "미리 켠 방 설정에 marina reply 가 없음")

# ── 잘못 고른 것은 만들기 전에 거절
before = len(ms.load_sessions())
for cid, fields in (("t2", {"project": "nope"}), ("t3", {"model": "zzz"}), ("t4", {"folder": "room-123"})):
    got = send(cid, text="x", **fields)
    check(got.get("state") == "failed" and got.get("message"), f"{fields}: {got}")
check(len(ms.load_sessions()) == before, "거절했는데 방이 생김")

# ── folder:room-<id> 는 그 방에 새 할 일로
told = []
mr.tell, real_tell = (lambda ref, text, **k: told.append((ref, text)) or "started"), mr.tell
got = send("t5", text="이어서 해", folder=f"room-{rec.get('channelId')}")
check(got.get("state") == "ok" and told == [("proj/new-job", "이어서 해")], f"room 폴더: {got} {told}")
mr.tell = real_tell

# ── 디코 불통 → 채널 없이
os.environ["MARINA_DISCORD_API"] = "http://127.0.0.1:1"
ms.suggest_slug = lambda text: "offline-job"
got = send("t6", text="오프라인 일")
os.environ["MARINA_DISCORD_API"] = api
rec = rec_of(got)
ch = str(rec.get("channelId") or "")
check(got.get("state") == "ok" and rec.get("noChannel") and ch.isdigit(), f"채널 없는 방: {got} {rec}")
if rec.get("noChannel"):
    check("proj/offline-job" in config().get("modoriRooms", []) and mj.enabled(ch), "채널 없는 방이 안 켜짐")
    lid = mj.record(ch, "note", key="k1", text="hi")
    mj.queue(lid)
    check(outbox_rows(ch) == 0 and mj.claim(lid) is False, "채널 없는 방 줄이 디코 통에 들어감")
    exc = raises(lambda: ms.Discord("t")._req("GET", f"/channels/{ch}/messages"))
    check(getattr(exc, "code", 0) == 404, f"채널 없는 방 호출은 404 여야: {exc!r}")
    sent = []
    import marina_discord_wake as mw
    mw.wake, real_wake = (lambda c, **k: sent.append(c) or "nothing"), mw.wake
    ms.tmux_kill(rec["tmux"]) if hasattr(ms, "tmux_kill") else subprocess.run(
        ["tmux", "-L", os.environ["MARINA_TMUX_SOCKET"], "kill-session", "-t", rec["tmux"]], capture_output=True)
    mw.sweep(0, limit=99)
    mw.wake = real_wake
    check(ch not in sent, "채널 없는 방을 디코 훑기가 건드림")
    got = send("t8", text="자는 방에 새 할 일", folder=f"room-{ch}")
    check(got.get("state") == "ok" and ms.tmux_alive(rec["tmux"]), f"자는 채널 없는 방이 안 깸: {got}")

# ── 띄우다 실패하면 먼저 적어 둔 방 기록·modoriRooms 를 되돌리고, 남긴 워크트리를 말한다
boom = Path(os.environ["MARINA_CLAUDE_JSON"]).parent / "claude-fail"
boom.touch()
ms.suggest_slug = lambda text: "boom-job"
got = send("t9", text="안 뜨는 일")
boom.unlink()
check(got.get("state") == "failed" and "워크트리" in got.get("message", ""), f"실패 안내: {got}")
check(not [x for x in ms.load_sessions() if x.get("task") == "boom-job"], "실패한 방 기록이 남음")
check("proj/boom-job" not in config().get("modoriRooms", []), "실패한 방이 켜진 채 남음")

# ── 그 방의 reply 도구는 성공(모도리에만), 설정 파일이 아예 없어도 만들어진다
def reply_in(r):
    import marina_discord_tools as mdt
    try:
        token = mst.read_token_file(Path(r["stateDir"]) / ".env")
        return mdt._reply(r, ms.Discord(token), token, {"chat_id": str(r.get("channelId")), "text": "했어"}, close=False)
    except Exception as exc:
        return f"오류 {exc!r}"


check("모도리" in reply_in(rec), f"채널 없는 방 reply: {reply_in(rec)}")
mst.config_path().unlink()
mst.set_modori_room("proj/seed", True)       # 디코 항목이 하나도 없는 설정
ms.suggest_slug = lambda text: "bare-job"
got = send("t7", text="설정 없이")
rec = rec_of(got)
check(got.get("state") == "ok" and rec.get("noChannel") and not raises(mst.load_config), f"설정 없음: {got} {rec}")
check(rec and "모도리" in reply_in(rec), f"설정 없는 방 reply: {reply_in(rec) if rec else rec}")
mst.config_path().write_text(json.dumps(dict(json.loads(original), modoriRooms=["proj/seed"])), encoding="utf-8")

# ── save_config 가 그새 켠 방을 지우지 않는다
stale = mst.load_config()
mst.set_modori_room("proj/zzz", True) if hasattr(mst, "set_modori_room") else None
mst.save_config(stale)
check("proj/zzz" in config().get("modoriRooms", []), "save_config 가 modoriRooms 를 덮음")

# ── CLI: --no-discord --model --effort --first-file (설정 파일이 아예 없어도)
mst.config_path().unlink()
(home / "first.txt").write_text("CLI 첫 지시", encoding="utf-8")
r = subprocess.run(["bash", os.environ["MARINA_SESSION_BIN"], "new", "proj", "cli-job", "--no-start", "--no-discord",
                    "--model", "sonnet", "--effort", "low", "--first-file", str(home / "first.txt")],
                   capture_output=True, text=True, timeout=120, cwd=str(home))
rec = next((s for s in ms.load_sessions() if s.get("task") == "cli-job"), {})
check(r.returncode == 0 and rec.get("noChannel") and rec.get("model") == "sonnet" and rec.get("effort") == "low",
      f"CLI: {r.returncode} {r.stdout} {r.stderr} {rec}")

mst.config_path().write_text(original, encoding="utf-8")
exec((Path(__file__).parent / "review2_checks.py").read_text(encoding="utf-8"))
mst.config_path().write_text(original, encoding="utf-8")
if fails:
    print("\n".join("FAIL tasknew: " + f for f in fails))
    sys.exit(1)
print("PASS tasknew")
