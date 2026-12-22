"""방 전부 켜기(modoriRooms 묶음) — test-session-say.sh 가 tasknew_checks.py 뒤에 부른다(시험 파일 수 상한)."""
import contextlib
import io
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

import marina_session as ms
import marina_journal as mj
import marina_room_store as mst
import marina_tmux as mt
import marina_modori_reply as mr
import marina_modori_bridge as br
import marina_discord_wake as mw
import marina_gemini_hook as gh

home = Path(os.environ["MARINA_HOME"])
os.environ.pop("DISCORD_STATE_DIR", None)
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


saved = {p: (home / p).read_bytes() if (home / p).exists() else None for p in ("sessions.json", "discord.json", "projects.json")}
OWNER, OTHER = "111", "999"


def room(ref, ch, kind="", allow=None, top=None, **extra):
    project, task = ref.split("/")
    sd = home / "s17" / f"{project}-{task}"
    (sd / "inbox").mkdir(parents=True, exist_ok=True)
    (sd / "access.json").write_text(json.dumps({"groups": {ch: {"requireMention": False, "allowFrom": [OWNER] if allow is None else allow}},
                                                "allowFrom": top or []}))
    rec = {"project": project, "task": task, "channelId": ch, "tmux": f"s17-{project}-{task}", "stateDir": str(sd)}
    if kind:
        rec["kind"] = kind
    return dict(rec, **extra)


recs = [room("p/a", "7001"), room("p/empty", "7011", allow=[]), room("p/guest", "7012", allow=[OWNER, OTHER]),
        room("p/top", "7013", top=[OTHER]), room("p/local", "7014", allow=[], noChannel=True), room("p/cx", "7002", "codex"), room("p/gm", "7003", "gemini"),
        room("p/arch", "7004", archived={"at": 1}), room("p/lobby", "7005", "dev-lobby"),
        room("chat/mine", "7006", "chat"), room("chat/open", "7010", "chat", allow=[]), room("chat/shared", "7007", "chat", allow=[OTHER]),
        room("chat/lobby", "7008", "chat-lobby"), room("sec/daeun", "7009", "chat")]
ms.save_sessions(recs)
by = {f"{r['project']}/{r['task']}": r for r in recs}
(home / "projects.json").write_text(json.dumps({"projects": [{"id": "sec", "profile": "chat", "root": str(home / "sec")}]}))
base_cfg = {"guildId": "g", "projects": {"p": {"allow": [OWNER]}, "chat": {"allow": []}, "sec": {"allow": []}}}


def enable(spec):
    (home / "discord.json").write_text(json.dumps(dict(base_cfg, modoriRooms=spec)))


def on(spec):
    enable(spec)
    return set(mj.enabled_rooms())


# ── 1. 묶음
check(on(["*"]) == {"p/a", "p/cx", "p/gm", "p/local"}, f"*: {on(['*'])}")
check(on(["p/*"]) == {"p/a", "p/cx", "p/gm", "p/local"}, f"p/*: {on(['p/*'])}")
check(on(["chat/*"]) == {"chat/mine"}, f"chat/*: {on(['chat/*'])}")
check(on(["*", "chat/*", "!p/a", "!p/cx"]) == {"p/gm", "p/local", "chat/mine"}, f"빼기: {on(['*', 'chat/*', '!p/a', '!p/cx'])}")
check(on(["sec/*"]) == set(), f"sec/*: {on(['sec/*'])}")
mj._refused.clear()
err = io.StringIO()
with contextlib.redirect_stderr(err):
    got = on(["sec/daeun", "chat/shared", "chat/open", "chat/lobby", "p/lobby", "ghost/x", "p/arch"])
check(got == {"p/lobby", "p/arch"}, f"정확한 이름: {got}")
check(all(n in err.getvalue() for n in ("sec/daeun", "chat/shared", "chat/lobby")), f"거절 로그: {err.getvalue()!r}")

# 개발 방·개발 로비도 허용 목록을 본다(채널 없는 방만 예외, 기록에 없는 이름은 안 켠다)
for ref in ("p/empty", "p/guest", "p/top", "ghost/x"):
    check(on([ref]) == set(), f"{ref} 가 켜짐")
check(on(["p/local"]) == {"p/local"}, "채널 없는 방")
keep = (home / "projects.json").read_bytes()
(home / "projects.json").write_text("{깨짐")
check(on(["*", "p/a", "chat/mine"]) == set(), f"projects.json 못 읽으면 거절: {on(['*', 'p/a', 'chat/mine'])}")
(home / "projects.json").write_bytes(keep)

# 형은 한 사람 — 합집합이 둘 이상이면 modoriOwner 가 있어야 한다
keep_cfg = dict(base_cfg["projects"])
base_cfg["projects"]["q"] = {"allow": [OTHER]}
mj._refused.clear()
err = io.StringIO()
with contextlib.redirect_stderr(err):
    check(on(["*", "p/a", "p/local"]) == set() and mj.owner_ids() == set(), f"형이 둘: {on(['*'])}")
check("modoriOwner" in err.getvalue(), f"이유 로그: {err.getvalue()!r}")
base_cfg["modoriOwner"] = OWNER
check("p/a" in on(["*"]) and mj.owner_ids() == {OWNER}, "modoriOwner")
base_cfg["modoriOwner"] = OTHER
check(on(["p/a", "chat/mine"]) == set(), "modoriOwner 가 아닌 사람의 방")
del base_cfg["modoriOwner"]
base_cfg["projects"] = keep_cfg

# 저장 전 방
enable(["chat/*"])
check(not mj.is_on("chat", "fresh") and not mj.is_on("sec", "fresh") and not mj.is_on("chat", "lobby") and not mj.is_on("p", "fresh"), "저장 전 chat")
enable(["*"])
check(mj.is_on("p", "fresh") and not mj.is_on("chat", "fresh") and not mj.is_on("p", "lobby"), "저장 전 개발")


def spec_after(spec, ref, turn):
    enable(spec)
    mst.set_modori_room(ref, turn)
    return json.loads((home / "discord.json").read_text())["modoriRooms"]


check(spec_after(["*"], "p/a", True) == ["*"], "이미 덮이면 안 더한다")
check(spec_after(["*", "!p/a"], "p/a", True) == ["*"], "빼기를 푼다")
check(spec_after(["*"], "p/a", False) == ["*", "!p/a"], "묶음 안의 방 끄기")
check(spec_after(["*", "p/new"], "p/new", False) == ["*"], "기록 없는 방 끄기는 빼기를 안 남긴다")
check(spec_after([], "p/a", True) == ["p/a"], "이름 켜기")

# ── 3. 다른 사람 글·방끼리 글
enable(["*"])


def tag(mid, uid, who, body):
    return (f'<channel source="plugin:discord:discord" chat_id="7001" message_id="{mid}" user="{who}" user_id="{uid}" ts="t">\n'
            f'{body}\n</channel>')


mj.record_prompt(by["p/a"], tag("300", OWNER, "su", "형 지시"), "sid")
mj.record_prompt(by["p/a"], tag("301", OTHER, "guest", "남 지시"), "sid")
mj.record_prompt(by["p/a"], "[마리나 · 터미널] 이것 좀", "sid")
mj.record_prompt(by["p/a"], "[마리나 · 터미널] 이것 좀", "sid")
mj.record_prompt(by["p/a"], tag("303", OWNER, "su", "id 없는 글").replace(f' user_id="{OWNER}"', ""), "sid")
app_mid = mj.new_mid()                  # 앱이 만든 방의 첫 지시 — 이미 모도리에 있다
mj.bind_mid(app_mid, mj.record("7001", "owner", key="m:app", text="앱 첫 지시", origin="modori"))
mj.record_prompt(by["p/a"], ms.new_task_first_prompt("앱 첫 지시", channel="7001", mid=app_mid), "sid")
mj.record_prompt(by["p/a"], ms.new_task_first_prompt("버튼 지시", "su", "7001", "304", OWNER), "sid")
# 포럼 글에 덧붙인 말
for mid, uid, body in (("305", OWNER, "덧붙임"), ("306", OTHER, "남 덧붙임")):
    mj.record_forum(by["p/a"], mid, uid, "su" if uid == OWNER else "guest", body)
    mj.record_prompt(by["p/a"], f"[마리나 · 포럼 글에서] 제목 에 su(이)가 덧붙임: {body}", "sid")
rows = {r["text"]: r for r in mj.pending("modori", rooms={"7001"})}
check(rows.get("형 지시", {}).get("kind") == "owner", f"형 글: {list(rows)}")
check(rows.get("guest: 남 지시", {}).get("kind") == "progress", f"남 글: {list(rows)}")
check(rows.get("su: id 없는 글", {}).get("kind") == "progress", f"id 없는 글: {list(rows)}")
check(rows.get("버튼 지시", {}).get("kind") == "owner", f"새 작업 버튼: {list(rows)}")
check(rows.get("덧붙임", {}).get("kind") == "owner" and rows.get("guest: 남 덧붙임", {}).get("kind") == "progress", f"포럼: {list(rows)}")
check(rows.get("[마리나 · 터미널] 이것 좀", {}).get("kind") == "progress" and len(rows) == 7, f"방끼리 글: {list(rows)}")

# ── 4. 제미나이: 턴 중간에 들어온 글

gm = by["p/gm"]
text = tag("302", OWNER, "su", "중간 지시").replace('chat_id="7001"', 'chat_id="7003"')
gh._pre_invocation(gm, {"invocationNum": 3, "conversationId": "11111111-1111-1111-1111-111111111111", "lastUserInput": text})
check(mj.find(discord_id="302") is not None, "제미나이 중간 글")

# 코덱스·제미나이: 형 글(훅)·진행·답
enable(["*"])
for ref, mid in (("p/cx", "400"), ("p/gm", "410")):
    rec = by[ref]
    ch = rec["channelId"]
    said = tag(mid, OWNER, "su", ref).replace('chat_id="7001"', f'chat_id="{ch}"')
    if ref == "p/cx":            # 코덱스 UserPromptSubmit → hook-prompt
        os.environ["DISCORD_STATE_DIR"] = rec["stateDir"]
        ms.hook_prompt({"prompt": said, "session_id": "cx"})
        os.environ.pop("DISCORD_STATE_DIR")
    else:
        gh._pre_invocation(rec, {"invocationNum": 0, "conversationId": "22222222-2222-2222-2222-222222222222", "lastUserInput": said})
    mj.record(ch, "progress", key=f"p:{mid}/", text="하는 중", reply_to=mid)
    mj.record_reply(rec, ch, mid + "9", "다 했어")
    got = [(r["kind"], r["text"]) for r in mj.pending("modori", rooms={ch}) if r["text"] != "중간 지시"]
    check(got == [("owner", ref), ("progress", "하는 중"), ("reply", "다 했어")], f"{ref} 오가기: {got}")

# ── 2. 채팅방 tell
put = []
real_put, mr._put = mr._put, lambda rec, name, text: put.append((name, text)) or "delivered"
enable(["chat/*"])
try:
    mr.tell("chat/mine", "안녕", journal_id=mj.record("7006", "owner", key="m:s17", text="안녕", origin="modori"))
except Exception as exc:
    check(False, f"채팅방 tell: {exc}")
for ref, spec in (("chat/shared", ["chat/shared"]), ("chat/lobby", ["chat/lobby"]), ("sec/daeun", ["sec/daeun"]), ("chat/mine", ["*"])):
    enable(spec)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            mr.tell(ref, "x")
        check(False, f"{ref} tell 이 성공함")
    except mst.SessionError as exc:
        check("개발 방이 아니야" in str(exc), f"{ref}: {exc}")
check([n for n, _ in put] == ["chat/mine"], f"넣은 방: {put}")
mr._put = real_put


class Dc:
    def me(self):
        return "bot1"


enable(["chat/*"])
check("bot1" in mw.room_bots(by["chat/mine"], Dc()), "채팅방 깨우기가 모도리 tell 봇 글을 형 글로")
enable([])
check(not mw.room_bots(by["chat/mine"], Dc()), "꺼진 채팅방은 그대로")

# ── 5. 빠르기
enable(["*"])
for r in mj.pending("modori"):
    mj.mark("modori", r["id"], True)
lock = sqlite3.connect(str(mj.db_path()), isolation_level=None)
lock.execute("BEGIN IMMEDIATE")
err = io.StringIO()
started = time.time()
with contextlib.redirect_stderr(err):
    got = mj.pending("modori")
check(got == [] and not err.getvalue() and time.time() - started < 0.3, f"보낼 것 없으면 쓰기 잠금 없이: {err.getvalue()!r}")
lock.execute("ROLLBACK")
idx = {r[0] for r in lock.execute("SELECT name FROM sqlite_master WHERE type='index'")}
check("outbox_todo" in idx, f"색인: {idx}")
lock.close()

posts = []
release = threading.Event()


def call(method, path, body=None, files=None, timeout=10.0):
    if files and "room-7001" in path:
        release.wait(10)
    posts.append((path, body))
    return 200, {"id": f"h{len(posts)}"}


enable(["p/a", "p/cx"])
b = br.Bridge("/nonexistent")
b.call = call
b.out_step()
b.out_step()
made = [p for p, _ in posts if p == "/relay/rooms"]
check(len(made) == 2, f"방 만들기는 바뀐 것만: {len(made)}")
big = home / "s17" / "big.bin"
big.write_bytes(b"0" * (2 * 1024 * 1024))
mj.record("7001", "reply", key="r:big", text="큰 첨부", files=[str(big)])
mj.record("7001", "reply", key="r:after", text="그 뒤")
mj.record("7002", "reply", key="r:other", text="다른 방")
del posts[:]
started = time.time()
b.out_step()
b.out_step()
texts = [(x or {}).get("text") for _, x in posts]
check(time.time() - started < 5 and "다른 방" in texts and "큰 첨부" not in texts and "그 뒤" not in texts, f"큰 첨부가 다른 방을 막음: {texts}")
release.set()
for _ in range(100):
    if not b.uploading:
        break
    time.sleep(0.05)
b.out_step()
texts = [(x or {}).get("text") for p, x in posts if p.endswith("room-7001/post")]
check(texts == ["큰 첨부", "그 뒤"], f"순서: {texts}")

# 화면은 tmux 한 번으로
calls = []
real_run = mt._run_tmux


def fake_run(args):
    calls.append(args)
    out = []
    for i, a in enumerate(args):
        if a == "display-message":
            out.append(args[i + 2])
        if a == "capture-pane":
            out.append("화면 " + args[i + 3])
    return type("R", (), {"returncode": 0, "stdout": "\n".join(out) + "\n", "stderr": ""})()


mt._run_tmux = fake_run
with ms.tmux_tick_cache():
    br._prime_screens(["a", "b"])
    one = ms._tmux("capture-pane", "-p", "-t", "a").stdout
    two = ms._tmux("capture-pane", "-p", "-t", "b").stdout
mt._run_tmux = real_run
check(len(calls) == 1 and one.strip() == "화면 =a:" and two.strip() == "화면 =b:", f"화면 한 번에: {calls} {one!r} {two!r}")

# 새 방은 띄우기 전에 기록한다 — 먼저 뜬 MCP 가 reply 도구를 빼지 않게
import marina_room_new as rn

enable(["*"])
seen = []
fakes = [(ms, "tmux_start", lambda *a, **k: seen.append(any(x.get("task") == "early" for x in ms.load_sessions()))),
         (rn, "_discord", lambda d, p: (dict(base_cfg), None)),
         (rn, "preflight", lambda *a, **k: {"tmux": "s17-early", "stateDir": home / "s17" / "early", "channel": "early"}),
         (rn, "_channel", lambda dc, d, record, make: record.update(channelId="7099") or "7099"),
         (rn.mla, "worktree_create", lambda *a: home / "s17"), (rn.mrl, "lock_root", lambda r: None),
         (rn.mec, "claude_argv", lambda *a, **k: ["claude"]), (rn.mec, "write_settings", lambda *a, **k: None),
         (ms, "token_file", lambda *a: home / "s17" / "token")]
real = [(o, n, getattr(o, n)) for o, n, _ in fakes]
for o, n, f in fakes:
    setattr(o, n, f)
try:
    rn.cmd_new("p", "early", start=False)
except Exception as exc:
    check(False, f"cmd_new: {exc!r}")
for o, n, f in real:
    setattr(o, n, f)
check(seen == [True], f"띄울 때 기록: {seen}")

for name, raw in saved.items():
    (home / name).unlink() if raw is None else (home / name).write_bytes(raw)
if fails:
    print("\n".join(fails))
    sys.exit(1)
print("rooms ok")
