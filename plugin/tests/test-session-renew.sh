#!/usr/bin/env bash
# 지시 하나 = 세션 하나(docs/handoff/2026-12-18-session-per-task-spec.md):
#  - starts_new_session 규칙 표 — 같은 세션이 되는 경우 한 줄씩, 다 아니면 새 세션
#  - 훅(hook_gate)이 막고 renew 를 띄움(켜진 방은 실제로 내리고 다시 띄운다) · /compact·표식 길은 그대로
#  - 갈아타기: 새 uuid(--session-id 만), pastSessions, room-events, 인계 원문(12,000/2,000자·최근 우선·허용 목록·태그 무력화)
#  - 실패(busy·설정·인계·기동) → 표식을 반드시 지우고, 글은 옛 세션이 받고(settle 이 넘김), 못 받았으면 사실대로 알린다
#  - 옛 지시의 포럼 글 → 그 세션 resume(최신 대화로 바뀌지 않게) · 잠든 방 wake 앞뒤 처리(⏰·typing·도커 안내·⚠️)
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
printf '{"projects":{}}\n' > "$MARINA_CLAUDE_JSON"
msess new proj feat/a --no-start >/dev/null 2>&1 || fail "new"
export FD FAKE_OUT
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import fcntl, json, os, re, subprocess, sys, time, types
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_board_agents
import marina_discord_wake as mw
import marina_discord_renew as mr
fails = []
def check(c, m):
    if not c: fails.append(m)
FD, OUT = Path(os.environ["FD"]), Path(os.environ["FAKE_OUT"])
rec = ms.find_session("proj/feat/a"); sd = Path(rec["stateDir"]); ch = rec["channelId"]; tmux = rec["tmux"]
sid0 = "abcdabcd-0000-1111-2222-333344445555"
sid1 = "11111111-0000-1111-2222-333344445555"
root = Path(rec["root"])
now = time.time()
RENEW = mw.RENEWING
SW = ms.marina_home() / "session-per-task.json"
def switch(v):
    if v is None: SW.unlink(missing_ok=True)
    else: SW.write_text(v if isinstance(v, str) else json.dumps(v))
switch({"rooms": ["*"]})
os.environ["MARINA_FRESH_SESSION_S"] = "0"      # 갓 뜬 세션 보호(I-G)는 그 시험에서만 켠다
acc = json.loads((sd / "access.json").read_text())
acc["groups"][ch].update(requireMention=False, allowFrom=["U1"]); (sd / "access.json").write_text(json.dumps(acc))
def snow(t): return str((int(t * 1000) - 1420070400000) << 22)
def msg(t, text, user="U1", bot=False, typ=0, ref=False, chan=None):
    m = {"id": snow(t), "type": typ, "content": text, "channel_id": chan or ch,
         "author": {"id": "BOT1" if bot else user, "username": "sumin", "bot": bot}, "attachments": []}
    if ref: m["message_reference"] = {"message_id": "1"}
    return m
def seed(*rows, extra=None):
    d = {ch: list(rows)}; d.update(extra or {})
    (FD / "messages.json").write_text(json.dumps(d))
def tag(m): return f'<channel source="plugin:discord:discord" chat_id="{m["channel_id"]}" message_id="{m["id"]}" user="sumin" user_id="U1" ts="x">\n{m["content"]}\n</channel>'
def argvs():
    return [f.read_bytes().decode().split("\0")[:-1] for f in sorted(OUT.glob("*/argv"), key=lambda p: p.stat().st_mtime)]
def cur(): return ms.find_session("proj/feat/a")
def events():
    p = ms.marina_home() / "room-events.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []
def log(): return [json.loads(l) for l in (FD / "log.jsonl").read_text().splitlines()] if (FD / "log.jsonl").exists() else []
def posted(): return [str(x["b"]) for x in log() if x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages"]
def wait(cond, secs=20.0):
    end = time.time() + secs
    while time.time() < end:
        if cond(): return True
        time.sleep(0.2)
    return False
def pane_pid(): return ms._tmux("display-message", "-p", "-t", f"={tmux}:", "#{pane_pid}").stdout.strip()
def kill_settles():           # 갈아타기가 떼어 낸 settle(45초 자는 프로세스) — 이 시험 채널 것만 끈다
    for ln in subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout.splitlines():
        if f"marina_discord_wake.py settle {ch} " in ln:
            try: os.kill(int(ln.split(None, 1)[0]), 15)
            except OSError: pass
def cwdline(): return json.dumps({"type": "user", "cwd": os.path.realpath(str(root)), "message": {"role": "user", "content": "x"}}) + "\n"
tr0 = ms.transcript_path(root, sid0); tr0.parent.mkdir(parents=True, exist_ok=True)
tr1 = ms.transcript_path(root, sid1)
tr0.write_text(cwdline()); tr1.write_text(cwdline())
check(ms.conversation_home(tr0) == os.path.realpath(str(root)), "준비: 대화 기록에 cwd 줄이 있다")
typed, settles, settles3 = [], [], []
real_type, real_settle, real_start = mb._spawn_type, mw._spawn_settle, mw._start_with_launch_env
def patch_in_process():
    mb._spawn_type = lambda t, text, c, m, button="": typed.append((t, text, c, m))
    mw._spawn_settle = lambda c, s, e=0.0: (settles.append((c, s)), settles3.append((c, s, e)))
def fresh(alive=False):
    ms.tmux_stop(tmux)
    for n in ("turn-at", "question.json", RENEW, "woke.json", "wake-busy-at"): (sd / n).unlink(missing_ok=True)
    for f in sd.glob("perm-*"): f.unlink()
    (sd / "stopped-at").write_text(str(time.time() - 1000))
    items = ms.load_sessions()
    for x in items:
        if x.get("stateDir") == str(sd):
            x["sessionId"] = sid0
            for k in ("pastSessions", "forkedFrom"): x.pop(k, None)
    ms.save_sessions(items)
    os.utime(tr1, (now - 500, now - 500)); os.utime(tr0, (now - 100, now - 100))
    typed.clear(); settles.clear(); settles3.clear()
    if alive:
        st, _ = mw._start_with_launch_env("proj/feat/a", sd, "")
        check(bool(st) and ms.tmux_alive(tmux), "준비: 켜진 방")
    return cur()
dc = mb._dc(ms.load_config())
import atexit
atexit.register(lambda: (kill_settles(), ms.tmux_stop(tmux)))

hist = [msg(now - 900 + i, f"{'형' if i % 2 == 0 else '방'} 이전 대화 {i}", bot=bool(i % 2)) for i in range(6)]
trig = msg(now - 5, "새 지시: 로그인 고쳐줘")
seed(*hist, trig)
M = lambda m, **k: dict({"chat_id": m["channel_id"], "id": m["id"]}, **k)

# ── 규칙 표 ──
rec = fresh()
check(mw.starts_new_session(rec, M(trig), dc=dc) == "", "쉬는 방 맨 위 글(답장 아님) → 새 세션")
check(mw.starts_new_session(rec, M(trig, chat_id="T9"), dc=dc), "스레드 글 → 같은 세션")
check(mw.starts_new_session(dict(rec, kind="chat"), M(trig), dc=dc) and mw.starts_new_session(dict(rec, kind="codex"), M(trig), dc=dc), "개발 방이 아니면 같은 세션")
(sd / "turn-at").write_text(str(now - 10)); (sd / "stopped-at").write_text(str(now - 500))
check(mw.starts_new_session(rec, M(trig), dc=dc), "턴이 도는 중 → 같은 세션")
check(mw.starts_new_session(rec, M(trig), awake=False, dc=dc) == "", "잠든 방은 턴 조건이 해당 없다")
(sd / "turn-at").write_text(str(now - 600)); (sd / "stopped-at").write_text(str(now + 5))
check(mw.starts_new_session(rec, M(trig), dc=dc), "마지막 턴 끝보다 이르게 쓴 글(줄 서 있던 글) → 같은 세션")
(sd / "stopped-at").write_text(str(now - 500))
real_agents = marina_board_agents._agents_running
marina_board_agents._agents_running = lambda r: [{"id": "x"}]
check(mw.starts_new_session(rec, M(trig), dc=dc), "하위 에이전트가 도는 중 → 같은 세션")
marina_board_agents._agents_running = real_agents
(sd / "question.json").write_text("{}")
check(mw.starts_new_session(rec, M(trig), dc=dc), "질문 카드가 떠 있음 → 같은 세션")
(sd / "question.json").unlink()
(sd / "perm-t1.json").write_text("{}")
check(mw.starts_new_session(rec, M(trig), dc=dc), "답 없는 권한 요청 → 같은 세션")
(sd / "perm-t1.answer").write_text("y")
check(mw.starts_new_session(rec, M(trig), dc=dc) == "", "답이 달린 권한 요청은 해당 없다")
(sd / "perm-t1.json").unlink(); (sd / "perm-t1.answer").unlink()
check(mw.starts_new_session(rec, M(trig, reply=True), dc=dc), "Discord 답장 → 같은 세션")
rep = msg(now - 4, "그거 말고", ref=True, typ=19)
seed(*hist, trig, rep)
check(mw.starts_new_session(rec, M(rep), dc=dc) == "답장", "REST 로 읽은 답장 → 같은 세션")
class Broken:
    def get_message(self, c, m): raise ms.SessionError("Discord 가 안 돼")
check(mw.starts_new_session(rec, M(trig), dc=Broken()), "판정 정보를 못 읽음(REST 실패) → 같은 세션")
check(mw.starts_new_session(rec, M(trig)), "답장 여부를 알 길이 없음 → 같은 세션")
check(mw.starts_new_session(dict(rec, sessionId="", root="/nonexistent/x"), M(trig), dc=dc), "이어 갈 옛 대화가 없으면 같은 세션")
check(mw.starts_new_session(rec, {"chat_id": ch, "id": "abc"}, dc=dc), "글 id 를 못 읽으면 같은 세션")
check(mw.starts_new_session(dict(rec, forkedFrom="zzz", sessionId="nope-0000"), M(trig), dc=dc), "옮겨 온(adopt) 방의 첫 글(포크 기록 아직 없음) → 같은 세션")
check(mw.starts_new_session(dict(rec, forkedFrom="zzz"), M(trig), dc=dc) == "", "옮겨 온 방도 포크 기록이 생긴 뒤의 글은 새 세션")
(sd / "stopped-at").unlink()
check(mw.starts_new_session(rec, M(trig), dc=dc), "턴이 한 번도 안 끝난 방(stopped-at 없음) → 같은 세션")
check(mw.starts_new_session(rec, M(trig), awake=False, dc=dc), "잠든 방도 stopped-at 이 없으면 같은 세션")
seed(*hist, trig)

# ── 앞 일이 방금(15분 안) 끝난 짧은(12만 토큰 미만) 대화는 이어 간다 ──
rec = fresh()
def iso(t): return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))
def ago(gap): (sd / "turn-at").write_text(str(mw.snowflake_ts(trig["id"]) - gap - 60)); (sd / "stopped-at").write_text(str(mw.snowflake_ts(trig["id"]) - gap))
def size(*uses, back=100):
    tr0.write_text(cwdline() + "".join(json.dumps({"type": "assistant", "timestamp": iso(mw.snowflake_ts(trig["id"]) - back), "message": {"model": "claude-opus-5-6", "usage": {"input_tokens": 1, "cache_read_input_tokens": u - 1}}}) + "\n" for u in uses))
KEPT = "앞 일이 방금 끝난 짧은 대화"
def why(awake=True): return mw.starts_new_session(rec, M(trig), awake=awake, dc=dc)
ago(880); size(150_000, 119_999, back=885)
check(why() == KEPT and why(awake=False) == KEPT, f"15분 안 + 12만 미만 → 같은 세션(켜진 방·잠든 방): {why()!r}")
check(mw.starts_new_session(rec, M(trig), dc=Broken()) == KEPT, "이어 갈 글은 Discord 를 안 읽는다")
size(50_000, 120_000); check(why() == "", "12만에 닿으면 새 세션 — 15분 안에 계속 말해도 끝없이 이어지지 않는다")
ago(910); size(50_000); check(why() == "", "15분이 지나면 짧아도 새 세션")
ago(100); size(50_000, 1); tr0.write_text(tr0.read_text().replace('"input_tokens": 1, "cache_read_input_tokens": 0', '"input_tokens": 0, "cache_read_input_tokens": 0'))
check(why() == "", "마지막 usage 가 0(오류 줄)이면 크기를 모름 → 새 세션")
tr0.write_text(cwdline()); check(why() == "", "usage 가 없으면 새 세션")
size(50_000, back=300); check(why() == "", "마지막 턴을 다른 대화(코덱스·로컬 모델)가 했으면 새 세션")
size(50_000, back=5000); (sd / "turn-at").unlink(); check(why() == "", "오래 쉰 방을 막 껐어도(stopped-at 만 새것) 새 세션")
ago(100); size(50_000)
real_popen, mr.subprocess = mr.subprocess, types.SimpleNamespace(Popen=lambda *a, **k: fails.append("이어 갈 글인데 갈아타기를 띄움"), DEVNULL=subprocess.DEVNULL)
check(mw.hook_gate(rec, tag(trig)) is None and not (sd / RENEW).exists(), "훅도 이어 갈 글은 안 막는다")
mr.subprocess = real_popen
check(events()[-1].get("type") == "same-session" and events()[-1].get("why") == KEPT, f"이유를 기록에 남긴다: {events()[-1]}")
tr0.write_text(cwdline())

# ── 훅: 켜진 방을 실제로 내리고 새 세션으로 다시 띄운다 ──
rec = fresh(alive=True); pid0 = pane_pid()
os.environ["DISCORD_STATE_DIR"] = str(sd)
check(mw.hook_gate(rec, tag(msg(now - 5, "스레드", chan="T9"))) is None, "스레드 글은 훅이 안 막는다")
check(mw.hook_gate(rec, "그냥 터미널에서 친 글") is None, "태그 없는 입력(포럼 덧붙임·터미널)은 안 막는다")
check(mw.hook_gate(rec, tag(msg(now - 5, "/compact"))) is None, "/compact 길은 그대로")
check(mw.hook_gate(rec, "[마리나] 이 방 세션이 꺼져 있는 동안 온 Discord 메시지야.\n" + tag(trig)) is None, "마리나가 만든 첫 지시는 다시 갈아타지 않는다")
check(not (sd / RENEW).exists(), "안 막았으면 표식도 없다")
(sd / RENEW).write_text(f"{time.time() - 700}\n")
n0 = len(argvs())
out = ms.hook_prompt({"prompt": tag(trig)})
check(out and out.get("decision") == "block", f"새 지시는 훅이 막는다(낡은 표식은 지우고 계속): {out}")
check(wait(lambda: cur().get("sessionId") != sid0 and len(argvs()) > n0 and not (sd / RENEW).exists() and ms.tmux_alive(tmux)), "renew 가 새 세션을 띄운다")
r1 = cur(); new1 = r1.get("sessionId")
check(pane_pid() != pid0, "켜져 있던 옛 세션을 내리고 새로 띄웠다(pane 이 바뀜)")
av = argvs()[-1]
check(av.count("--session-id") == 1 and av[av.index("--session-id") + 1] == new1 and not ({"--resume", "--continue", "--fork-session"} & set(av)),
      f"새 uuid 를 --session-id 로만: {av[:8]}")
first = av[-1]
check("새 지시: 로그인 고쳐줘" in first and "이전 대화 5" in first and "이전 대화 0" in first, f"첫 지시 = 인계 + 이번 글: {first[:300]}")
check([m.group(2) for m in ms._CHANNEL_TAG.finditer(first)] == [trig["id"]], "인계 줄은 <channel> 태그가 아니다 — 태그는 이번 글 하나")
check([x["sessionId"] for x in r1.get("pastSessions") or []] == [sid0] and r1.get("forkedFrom") in ("", None), f"pastSessions 에 옛 것: {r1.get('pastSessions')}")
ev = [e for e in events() if e.get("type") == "new-session"]
check(len(ev) == 1 and ev[0]["old"] == sid0 and ev[0]["new"] == new1 and ev[0]["mid"] == trig["id"] and ev[0].get("why"), f"room-events 한 줄: {ev}")
check(len(list((sd / "handoff").glob("*.jsonl"))) == 1, "인계 원본 파일")
check(mw._woke(r1).get("delivered") == [trig["id"]], f"settle 이 다시 넘기지 않게 전달 기록: {mw._woke(r1)}")
(sd / RENEW).write_text(f"{time.time()}\n")
out = mw.hook_gate(r1, tag(msg(now - 3, "또 다른 글")))
check(out and out["decision"] == "block", "표식이 있는 동안 온 글은 막힌다(settle 이 넘긴다)")
(sd / RENEW).unlink()
kill_settles()
patch_in_process()

# ── 훅 게이트: 글 여러 개는 id 전부, Popen 이 죽어도 표식을 남기지 않는다 ──
rec = fresh()
m1, m2 = msg(now - 8, "첫째 글"), msg(now - 6, "둘째 글")
seed(*hist, m1, m2)
spawned = []
class P:
    def __init__(self, argv, **kw): spawned.append(argv)
real_sub = mr.subprocess
mr.subprocess = types.SimpleNamespace(Popen=P, DEVNULL=subprocess.DEVNULL)
out = mw.hook_gate(rec, tag(m1) + "\n" + tag(m2))
check(out and out["decision"] == "block" and spawned and spawned[-1][-1] == f"{m1['id']},{m2['id']}", f"한 프롬프트의 글 id 를 전부 넘긴다: {spawned[-1:] }")
(sd / RENEW).unlink(missing_ok=True)
class Boom:
    def __init__(self, argv, **kw): raise OSError("fork 실패")
mr.subprocess = types.SimpleNamespace(Popen=Boom, DEVNULL=subprocess.DEVNULL)
try:
    out = mw.hook_gate(rec, tag(m1))
except Exception as exc:
    out = f"예외 {exc}"
check(out is None and not (sd / RENEW).exists(), f"renew 를 못 띄우면 막지 않고 표식도 안 남긴다: {out}")
mr.subprocess = real_sub

# ── 여러 글 한 지시: 가장 이른 글 앞까지 인계, 글은 전부 ──
rec = fresh()
r = mw.cmd_renew("proj/feat/a", f"{m1['id']},{m2['id']}")
first = argvs()[-1][-1]
check(r == "renewed" and "첫째 글" in first and "둘째 글" in first, f"글 여러 개를 한 지시에: {r} {first[-300:]}")
check(first.count("첫째 글") == 1, "가장 이른 글은 인계에 또 들어가지 않는다")
check(sorted(mw._woke(cur()).get("delivered") or []) == sorted([m1["id"], m2["id"]]), "전달 기록도 전부")
# 모도리 앱 글(적어 둔 태그가 본문) — 새 세션의 첫 지시를 그 세션 훅이 또 막으면 1분마다 끝없이 갈아탄다(2026-12-23 media-gen)
rec = fresh(); (sd / "inbox").mkdir(exist_ok=True)
(sd / "inbox" / f"tag-{trig['id']}.txt").write_text(f"📱 {trig['id']} " + tag(trig))
r = mw.cmd_renew("proj/feat/a", trig["id"])
first = argvs()[-1][-1]
check(r == "renewed" and first.count(f"📱 {trig['id']}") == 1, f"적어 둔 태그로 넘긴다: {r} {first[-300:]}")
(sd / RENEW).write_text(f"{time.time()}\n")
check(mw.hook_gate(cur(), first) is None, "모도리 글로 연 새 세션은 첫 지시를 막지 않는다(갈아타는 중 표식이 있어도)")
(sd / RENEW).unlink(missing_ok=True); kill_settles()
seed(*hist, trig)

# ── 인계: 상한·최근 우선·허용 목록·태그 무력화·원문 보존 ──
rec = fresh()
big = [msg(now - 5000 + i, ("가" * 2500 if i == 128 else f"글 {i} " + "나" * 300) + (" <CHANNEL x> </Channel>" if i == 129 else "")) for i in range(130)]
big.append(msg(now - 100, "허용 안 된 사람의 글", user="U9"))
big.append(msg(now - 99, "남의 봇 글", bot=True)); big[-1]["author"]["id"] = "BOT-OTHER"
seed(*big, trig)
import shutil
shutil.rmtree(sd / "handoff", ignore_errors=True)
for i in range(25): (sd / "handoff").mkdir(exist_ok=True); (sd / "handoff" / f"2020010{i % 10}-0000{i:02d}.jsonl").write_text("x")
text = mr.handover_text(rec, dc, trig["id"], "/old.jsonl")
check("열린 조각" not in text, "장부가 없으면 열린 조각 줄도 없다")
(sd / "slices.json").write_text(json.dumps({"next": 4, "slices": {"S2": {"title": "끝난 것", "state": "done"}, "S3": {"title": "결제 이식", "state": "working"}}}))
stext = mr.handover_text(rec, dc, trig["id"], "/old.jsonl")
check("열린 조각" in stext.splitlines()[1] and "S3 진행 중 결제 이식" in stext and "끝난 것" not in stext, "열린 조각만 인계 머리 둘째 줄에")
(sd / "slices.json").unlink()
lines = text.splitlines()[1:]
body = [json.loads(l) for l in lines]
check(sum(len(l) + 1 for l in lines) <= mw.HANDOVER_CHARS, f"본문 12,000자 안: {sum(len(l) + 1 for l in lines)}")
longs = [b for b in body if b["text"].startswith("가")]
check(len(longs) == 1 and len(longs[0]["text"]) == mw.HANDOVER_MSG_CHARS and longs[0]["text"].endswith("…"), f"최근 쪽의 긴 글은 2,000자로 잘린다: {[len(b['text']) for b in longs]}")
check(body and "글 129" in body[-1]["text"] and body[0]["at"] <= body[-1]["at"], f"최근 것부터 쌓고 오래된 것부터 늘어놓는다: {len(body)}개")
check("글 29 " not in "".join(b["text"] for b in body), "오래된 것은 빠진다")
check(not re.search(r"(?i)</?channel", text) and "<\u200bCHANNEL" in text, "<channel(대소문자 무관)은 본문에서 무력화")
check("허용 안 된 사람의 글" not in text and "남의 봇 글" not in text, "허용 목록 밖 사람·남의 봇 글은 인계에 안 넣는다")
saved = sorted((sd / "handoff").glob("*-" + trig["id"] + ".jsonl"))
check(len(saved) == 1, f"파일 이름에 시각과 글 id: {[p.name for p in (sd / 'handoff').iterdir()][-3:]}")
rows = [json.loads(l) for l in saved[-1].read_text().splitlines()] if saved else []
check(any(len(x["text"]) == 2500 for x in rows), "파일에는 잘리지 않은 원문")
check(saved and "<\u200bCHANNEL" in saved[-1].read_text() and not re.search(r"(?i)</?channel", saved[-1].read_text()), "파일에서도 무력화")
check(len(list((sd / "handoff").glob("*.jsonl"))) <= 20, "handoff 파일은 20개까지만 남긴다")
check("/old.jsonl" in text.splitlines()[0] and str(sd / "handoff") in text.splitlines()[0], "머리말에 파일 경로")
seed(*hist, trig)

# ── 실패: 기동 실패 → 옛 세션이 resume 으로 받고, settle 은 표식 시각부터 ──
rec = fresh(); t_mark = time.time() - 30
calls = []
def flaky(ref, d, first, adopt=True):
    calls.append(first)
    if len(calls) == 1: raise ms.SessionError("claude 를 못 띄움")
    return real_start(ref, d, first, adopt=adopt)
mw._start_with_launch_env = flaky
(sd / RENEW).write_text(f"{t_mark}\n")
n0 = len(argvs())
r = mw.cmd_renew("proj/feat/a", trig["id"])
check(r == "fell-back" and cur().get("sessionId") == sid0 and not cur().get("pastSessions"), f"기동 실패 → sessionId 되돌림: {r} {cur().get('sessionId')}")
check(len(calls) == 2 and "로그인 고쳐줘" in calls[1] and "이전 대화" not in calls[1], "옛 세션이 그 글을 그대로 받는다(인계 없이)")
av = argvs()[-1] if len(argvs()) > n0 else []
check("--resume" in av and sid0 in av, f"폴백은 옛 세션 resume: {av[:8]}")
check(not (sd / RENEW).exists(), "표식 정리")
check(any("새 세션을 못 열어 이어서 받았어" in x for x in posted()), "채널에 한 줄")
check(settles == [(ch, t_mark)], f"폴백 뒤에도 settle(시작 = 표식 시각): {settles}")
check(mw._woke(cur()).get("ok") is True and mw._woke(cur()).get("delivered") == [trig["id"]], f"전달 기록: {mw._woke(cur())}")

# 폴백 기동도 못 했으면 사실대로 — "이어서 받았어" 거짓 알림 금지
rec = fresh(); (sd / RENEW).write_text(f"{time.time()}\n"); calls.clear()
mw._start_with_launch_env = lambda ref, d, first, adopt=True: ([], [f"{ref}: 워크트리가 없어"])
before = len(posted())
r = mw.cmd_renew("proj/feat/a", trig["id"])
new = posted()[before:]
check(r.startswith("failed:") and not (sd / RENEW).exists(), f"둘 다 못 띄우면 failed: {r}")
check(not any("이어서 받았어" in x for x in new) and any(mw.RENEW_LOST_NOTICE in x for x in new), f"거짓 알림 없이 못 넘겼다고: {new}")
check(settles == [], "아무도 못 받았으면 settle 도 안 띄운다")
check(cur().get("sessionId") == sid0, "sessionId 되돌림")
mw._start_with_launch_env = real_start

# 켜진 방 + 인계 실패 → 옛 세션 입력창에 한 줄(_pointer_line), 방은 안 내린다
rec = fresh(alive=True); pid0 = pane_pid()
(sd / RENEW).write_text(f"{time.time()}\n")
class NoHist:
    def __init__(s, d): s.d = d
    def _req(s, m, p, b=None):
        if "before=" in p: raise ms.SessionError("읽기 실패")
        return s.d._req(m, p, b)
    def __getattr__(s, k): return getattr(s.d, k)
real_dc = mb._dc
mb._dc = lambda cfg: NoHist(real_dc(cfg))
r = mw.cmd_renew("proj/feat/a", trig["id"])
mb._dc = real_dc
check(r == "fell-back" and cur().get("sessionId") == sid0 and pane_pid() == pid0, f"인계 실패 → 방을 안 내리고 옛 세션이 받음: {r}")
check(typed == [(tmux, mw._pointer_line(ch, trig["id"]), ch, "")], f"입력창에 한 줄(mid 는 빈 값): {typed}")
check(settles and settles[0][0] == ch and not (sd / RENEW).exists(), f"settle 이 이어서 본다: {settles}")

# 켜진 방 + 일하는 중(잠금 안에서 다시 확인) → 내리지 않고 한 줄
rec = fresh(alive=True); pid0 = pane_pid()
(sd / "turn-at").write_text(str(time.time()))
r = mw.cmd_renew("proj/feat/a", trig["id"])
check(r == "fell-back" and pane_pid() == pid0 and cur().get("sessionId") == sid0 and typed, f"잠금 안 재확인: 턴이 돌면 안 내린다: {r} {typed}")
(sd / "turn-at").unlink()
typed.clear()
real_agents = marina_board_agents._agents_running
marina_board_agents._agents_running = lambda r: [{"id": "x"}]
r = mw.cmd_renew("proj/feat/a", trig["id"])
marina_board_agents._agents_running = real_agents
check(r == "fell-back" and pane_pid() == pid0 and typed, f"하위 에이전트가 돌면 안 내린다: {r}")

# 내린 줄 알았는데 안 내려진 방(tmux_stop 이 안 먹음)을 새 세션으로 치지 않는다(탄생 시각 확인)
rec = fresh(alive=True); pid0 = pane_pid(); typed.clear()
real_stop = ms.tmux_stop
ms.tmux_stop = lambda name: None
time.sleep(1.1)
r = mw.cmd_renew("proj/feat/a", trig["id"])
ms.tmux_stop = real_stop
check(r != "renewed" and cur().get("sessionId") == sid0, f"안 내려졌으면 성공이 아니다: {r} {cur().get('sessionId')}")

# busy(방 잠금을 남이 쥠) → 잠깐 기다린 뒤 표식을 지우고 한 줄 + 재시작 대기자용 표식
rec = fresh(alive=True); (sd / RENEW).write_text(f"{time.time()}\n")
mr.RENEW_LOCK_WAIT_S = 0.3
lk = open(sd / "wake.lock", "w"); fcntl.flock(lk, fcntl.LOCK_EX)
r = mw.cmd_renew("proj/feat/a", trig["id"])
lk.close()
check(r == "busy" and not (sd / RENEW).exists() and (sd / "wake-busy-at").exists(), f"busy: 표식 정리·wake-busy-at: {r}")
check(typed == [(tmux, mw._pointer_line(ch, trig["id"]), ch, "")], f"busy 여도 글은 옛 세션에 한 줄로 간다: {typed}")
check(settles and settles[0][0] == ch, f"busy 길도 settle: {settles}")
check(mw._woke(cur()).get("delivered") == [trig["id"]], "한 줄로 넘긴 글은 전달 기록(settle 이 또 보채지 않게)")
# 잠금을 잠깐 쥐다 놓으면 기다렸다 진행한다
rec = fresh(); (sd / RENEW).write_text(f"{time.time()}\n")
mr.RENEW_LOCK_WAIT_S = 5.0
import threading
lk = open(sd / "wake.lock", "w"); fcntl.flock(lk, fcntl.LOCK_EX)
threading.Timer(0.6, lk.close).start()
r = mw.cmd_renew("proj/feat/a", trig["id"])
check(r == "renewed", f"잠깐 busy 면 기다렸다 갈아탄다: {r}")
mr.RENEW_LOCK_WAIT_S = 0.3

# 예상 밖 예외·설정 못 읽음 → 표식은 반드시 지운다(그 방 글이 600초 막히지 않게)
rec = fresh(alive=True); (sd / RENEW).write_text(f"{time.time()}\n"); b0 = len(posted())
real_locked = mr._renew_locked
def boom(*a, **k): raise RuntimeError("예상 밖")
mr._renew_locked = boom
r = mw.cmd_renew("proj/feat/a", trig["id"])
mr._renew_locked = real_locked
check(r.startswith("failed:") and not (sd / RENEW).exists(), f"예외여도 표식 정리: {r}")
check(typed == [(tmux, mw._pointer_line(ch, trig["id"]), ch, "")], f"예상 밖 예외여도 옛 세션에 한 줄: {typed}")
check(any(mw.RENEW_LOST_NOTICE in x or mw.RENEW_FAIL_NOTICE in x for x in posted()[b0:]), "예상 밖 예외여도 알린다")
rec = fresh(alive=True); (sd / RENEW).write_text(f"{time.time()}\n"); typed.clear()
real_cfg = ms.load_config
def nocfg(): raise ms.SessionError("설정 없음")
ms.load_config = nocfg
r = mw.cmd_renew("proj/feat/a", trig["id"])
ms.load_config = real_cfg
check(r.startswith("failed:") and not (sd / RENEW).exists() and typed, f"설정 못 읽어도 표식 정리 + 글은 한 줄로: {r} {typed}")
check(settles and settles[0][0] == ch, f"설정 실패 길도 settle: {settles}")

# ── 옛 지시의 포럼 글 → 그 세션을 resume (최신 대화로 바뀌지 않게) ──
(FD / "channels.json").write_text(json.dumps({"F1": {"id": "F1", "name": "글1"}, "F2": {"id": "F2", "name": "글2"}}))
fp = msg(now - 2, "이거 이어서 해줘", chan="F1")
(FD / "messages.json").write_text(json.dumps({ch: [trig], "F1": [fp], "F2": [fp]}))
ms.remember_forum_post("F1", {"ref": "proj/feat/a", "mid": trig["id"], "channelId": ch, "sessionId": sid1})
ms.remember_forum_post("F2", {"ref": "proj/feat/a", "mid": trig["id"], "channelId": ch, "sessionId": sid0})
# 쉬는 방: 폴더에 더 새 대화(sid0)가 있어도 sid1 로 간다
rec = fresh()
check(os.path.getmtime(tr0) > os.path.getmtime(tr1), "준비: 현재 대화가 더 새 것")
n0 = len(argvs())
r = mw.wake_forum_post("F1", "U1", fp["id"])
av = argvs()[-1] if len(argvs()) > n0 else []
check(r == "renewed" and cur().get("sessionId") == sid1 and "--resume" in av and sid1 in av and sid0 not in av, f"옛 지시의 글 → 그 세션 resume: {r} {av[:8]}")
check("이거 이어서 해줘" in " ".join(av[-1:]) and "이전 대화" not in " ".join(av[-1:]), "덧붙임이 첫 지시, 인계 없음")
check([x["sessionId"] for x in cur().get("pastSessions") or []][-1:] == [sid0], f"지금까지의 세션은 pastSessions 로: {cur().get('pastSessions')}")
ev = [e for e in events() if e.get("type") == "new-session"][-1]
check(ev["old"] == sid0 and ev["new"] == sid1, f"room-events 도 같은 이야기: {ev}")
# 글의 세션 = 지금 세션이면 갈아타지 않는다
rec = fresh()
r = mw.wake_forum_post("F2", "U1", fp["id"])
check(r != "renewed" and cur().get("sessionId") == sid0, f"글의 세션 = 지금 세션이면 갈아타지 않는다: {r}")
# 켜져 있어도 쉬는 방이면 옛 지시의 글은 그 세션으로
rec = fresh(alive=True); pid0 = pane_pid(); n0 = len(argvs())
r = mw.wake_forum_post("F1", "U1", fp["id"])
check(r == "renewed" and cur().get("sessionId") == sid1 and pane_pid() != pid0, f"켜진 쉬는 방도 갈아탄다: {r}")
# 일하는 중이면 덧붙임으로(_deliver — 갈아타지 않는다)
rec = fresh(alive=True); pid0 = pane_pid(); (sd / "turn-at").write_text(str(time.time()))
r = mw.wake_forum_post("F1", "U1", fp["id"])
check(r != "renewed" and cur().get("sessionId") == sid0 and pane_pid() == pid0, f"일하는 방은 그대로: {r}")
(sd / "turn-at").unlink(missing_ok=True)

# 포럼 글을 실제로 만들 때 sessionId 를 적는다
rec = fresh()
mid_new = trig["id"]
seed(trig)
ms._progress(cur(), {"message_id": mid_new, "text": "시작"})
posts = [v for v in ms._forum_posts().values() if isinstance(v, dict) and v.get("mid") == mid_new and v.get("sessionId")]
check(posts and posts[-1]["sessionId"] == sid0, f"_create_forum_post 가 지시를 받은 대화 id 를 적는다: {list(ms._forum_posts().values())[-2:]}")
seed(*hist, trig)

# ── 잠든 방 wake: 맨 위 글 → 새 세션 + 깨울 때의 앞뒤 처리 ──
rec = fresh(); mw._save_woke(sd, at=0)
real_note = ms.idle_docker_note
ms.idle_docker_note = lambda d: "DOCKERNOTE"
a = msg(now - 30, "잠든 사이 지시")
seed(*hist, a)
n0 = len(argvs()); lg0 = len(log())
r = mw.wake(ch, "U1", a["id"])
av = argvs()[-1] if len(argvs()) > n0 else []
check(r == "woke" and cur().get("sessionId") not in (sid0, None) and "--session-id" in av and "--resume" not in av, f"잠든 방의 새 지시 → 새 세션: {r} {av[:8]}")
check("잠든 사이 지시" in av[-1] and "DOCKERNOTE" in av[-1], "첫 지시에 글과 도커 안내")
new = log()[lg0:]
check(any(x["m"] == "PUT" and "/reactions/" in x["p"] and a["id"] in x["p"] and "%E2%8F%B0" in x["p"] for x in new)
      and any(x["m"] == "DELETE" and "/reactions/" in x["p"] and "%E2%8F%B0" in x["p"] for x in new), "⏰ 달았다 뗀다")
check(any(x["m"] == "POST" and x["p"] == f"/channels/{ch}/typing" for x in new), "입력 중 표시")
check(mw._woke(cur()).get("ok") is True, "woke 기록")
# 못 띄우면 ⚠️ + 고정 문구 + ok=False
rec = fresh(); mw._save_woke(sd, at=0)
mw._start_with_launch_env = lambda ref, d, first, adopt=True: ([], [f"{ref}: 워크트리가 없어"])
lg0 = len(log())
r = mw.wake(ch, "U1", a["id"])
mw._start_with_launch_env = real_start
new = log()[lg0:]
check(r.startswith("failed:") and any(x["m"] == "PUT" and "%E2%9A%A0" in x["p"] for x in new), f"실패면 ⚠️ 반응: {r}")
check(mw._woke(cur()).get("ok") is False, f"woke.json ok=False: {mw._woke(cur())}")
ms.idle_docker_note = real_note
# 답장이면 같은 세션(resume)
rec = fresh(); mw._save_woke(sd, at=0)
rp = msg(now - 20, "이어서", ref=True, typ=19)
seed(*hist, rp)
n0 = len(argvs())
r = mw.wake(ch, "U1", rp["id"])
av = argvs()[-1] if len(argvs()) > n0 else []
check(r == "woke" and cur().get("sessionId") == sid0 and "--resume" in av, f"답장은 같은 세션으로 깨운다: {r} {av[:8]}")

# ── settle 이 갈아타는 동안 온 글을 실제로 넘긴다 ──
rec = fresh(); t_mark = time.time() - 42
tnow = time.time()
late = msg(tnow - 40, "갈아타는 동안 온 글")
seed(*hist, trig, late)
mw._save_woke(sd, baseId=snow(tnow - 100))
(sd / RENEW).write_text(f"{t_mark}\n")
r = mw.cmd_renew("proj/feat/a", trig["id"])
check(r == "renewed" and settles == [(ch, t_mark)], f"settle 시작 = 표식 시각: {r} {settles}")
check(settles3 and settles3[0][2] >= tnow, f"settle 에 renew 가 끝난 시각도 넘긴다: {settles3}")
typed.clear()
res = mw.wake_settle(ch, settles[0][1], wait=False)
check(res == "nudged" and typed and typed[-1][1] == mw.WAKE_LATE_TEXT, f"settle 이 늦게 온 글을 넘긴다: {res} {typed}")


# ══ 재리뷰 반영 ══
# I-G 갓 뜬 세션은 바쁨으로
os.environ["MARINA_FRESH_SESSION_S"] = "60"
rec = fresh(alive=True)
check(mw._busy_reason(rec), "방금 뜬 세션(탄생 60초 안)은 바쁨")
ms.tmux_stop(tmux); rec = fresh()
real_born = mb._session_born
mb._session_born = lambda n: 0.0
mw._save_woke(sd, at=time.time() - 5)
check(mw._busy_reason(dict(rec, tmux=tmux)) == "" or not ms.tmux_alive(tmux), "(꺼진 방은 해당 없음)")
rec = fresh(alive=True); mb._session_born = lambda n: 0.0
mw._save_woke(sd, at=time.time() - 5)
check(mw._busy_reason(rec), "woke.json at 가 60초 안이면 바쁨")
mw._save_woke(sd, at=time.time() - 500)
check(mw._busy_reason(rec) == "", "오래된 세션은 쉬는 방")
mb._session_born = real_born
os.environ["MARINA_FRESH_SESSION_S"] = "0"

# I-C(b) settle: 막힌 글(표식~renew 끝)은 15초 안이어도 넘긴다, 조회는 표식부터
rec = fresh(); tnow = time.time(); t_mark = tnow - 20
blocked = msg(tnow - 8, "막혀 있던 글")
seed(*hist, blocked)
mw._save_woke(sd, baseId=snow(tnow - 100))
st, _ = mw._start_with_launch_env("proj/feat/a", sd, "")
mw._save_woke(sd, delivered=[])
typed.clear()
try:
    res = mw.wake_settle(ch, t_mark, wait=False, ended=tnow - 2)
except TypeError as exc:
    res = f"TypeError {exc}"
check(res == "nudged" and typed, f"renew 동안 막힌 글은 15초 안이어도 settle 이 넘긴다: {res}")
typed.clear()
res = mw.wake_settle(ch, t_mark, wait=False)
check(res == "ok", f"ended 없으면 예전대로 15초 규칙: {res}")
ms.tmux_stop(tmux)

# I-D 묶인 글 일부를 못 읽으면 전달 기록엔 읽은 것만
rec = fresh()
m1 = msg(now - 8, "읽히는 글"); gone = str(int(m1["id"]) + 4096)
seed(*hist, m1)
r = mw.cmd_renew("proj/feat/a", f"{m1['id']},{gone}")
check(r == "renewed" and mw._woke(cur()).get("delivered") == [m1["id"]], f"못 읽은 글은 전달로 적지 않는다(settle 이 넘긴다): {r} {mw._woke(cur()).get('delivered')}")

# I-1 앞 글을 못 읽고 뒤 글만 읽으면 못 읽은 id 를 새 세션 첫 지시에 포인터로 붙인다(base 가 뒤 글로 올라가 settle 도 못 본다)
rec = fresh()
early = str(int(m1["id"]) - 4096)
r = mw.cmd_renew("proj/feat/a", f"{early},{m1['id']}")
first = argvs()[-1][-1]
check(r == "renewed" and "읽히는 글" in first and early in first and "fetch_messages" in first, f"못 읽은 앞 글 id 는 포인터로 첨부: {r} {first[-300:]}")

# I-E 바쁨 재확인은 tmux_stop 바로 앞 — 인계 읽는 동안 일이 시작돼도 내리지 않는다
rec = fresh(alive=True); pid0 = pane_pid(); typed.clear()
real_hand = mr.handover_text
def hand_busy(*a, **k):
    (sd / "turn-at").write_text(f"{time.time()}\n"); return real_hand(*a, **k)
mr.handover_text = hand_busy
r = mw.cmd_renew("proj/feat/a", trig["id"])
mr.handover_text = real_hand
check(r == "fell-back" and pane_pid() == pid0 and cur().get("sessionId") == sid0, f"인계 읽는 사이 일이 시작되면 안 내린다: {r}")
(sd / "turn-at").unlink(missing_ok=True)
seed(*hist, trig)

# I-F 프로젝트 봇(token_file)이 한 말도 '방' 글
rec = fresh()
bp = msg(now - 700, "프로젝트 봇이 한 말", bot=True); bp["author"]["id"] = "BOTP"
bo = msg(now - 699, "남의 봇", bot=True); bo["author"]["id"] = "BOT-OTHER"
seed(bp, bo, trig)
tokp = sd / "projtok.txt"; tokp.write_text("DISCORD_BOT_TOKEN=projtok\n")
real_tf, real_me = ms.token_file, ms.Discord.me
ms.token_file = lambda cfg, project="": tokp
ms.Discord.me = lambda self: "BOTP" if self.token == "projtok" else "BOT1"
text = mr.handover_text(rec, dc, trig["id"], "")
ms.token_file, ms.Discord.me = real_tf, real_me
check("프로젝트 봇이 한 말" in text and "남의 봇" not in text, f"프로젝트 봇 글은 포함, 남의 봇은 제외: {text[-200:]}")

# S-E 허용 목록이 비면(채널을 보는 모두) 사람 글도 넣는다
acc = json.loads((sd / "access.json").read_text()); acc["groups"][ch]["allowFrom"] = []; (sd / "access.json").write_text(json.dumps(acc))
hu = msg(now - 700, "누구든 쓴 글", user="U9")
seed(hu, trig)
text = mr.handover_text(rec, dc, trig["id"], "")
check("누구든 쓴 글" in text, "허용 목록이 비면 사람 글 포함")
acc["groups"][ch]["allowFrom"] = ["U1"]; (sd / "access.json").write_text(json.dumps(acc))
seed(*hist, trig)

# S-A 알림을 못 보냈으면 noticeAt 을 갱신하지 않는다
rec = fresh()
class NoSend:
    def __init__(s, d): s.d = d
    def send_message(s, *a, **k): raise ms.SessionError("전송 실패")
    def __getattr__(s, k): return getattr(s.d, k)
mb._dc = lambda cfg: NoSend(real_dc(cfg))
mw._start_with_launch_env = lambda ref, d, first, adopt=True: ([], [f"{ref}: 안 떠"])
r = mw.cmd_renew("proj/feat/a", trig["id"])
mb._dc = real_dc; mw._start_with_launch_env = real_start
check(r.startswith("failed:") and not mw._woke(cur()).get("noticeAt"), f"알림이 안 갔으면 noticeAt 도 안 적는다: {mw._woke(cur())}")

# S-C 낡은 renewing 표식(600초 넘음)은 시작 시각으로 안 쓴다
rec = fresh(); (sd / RENEW).write_text(f"{time.time() - 700}\n")
r = mw.cmd_renew("proj/feat/a", trig["id"])
check(r == "renewed" and settles and settles[0][1] > time.time() - 100, f"낡은 표식은 무시하고 지금부터: {settles}")

# I-B adopt 방 두 번째 글(포크 기록 생긴 뒤)은 새 세션
rec = fresh()
items = ms.load_sessions()
for x in items:
    if x.get("stateDir") == str(sd): x["forkedFrom"] = "src-0000"
ms.save_sessions(items)
rec = cur()
check(mw.starts_new_session(rec, M(trig), dc=dc) == "", "adopt 방도 포크 대화 기록이 있으면 두 번째 글은 새 세션")

# I-A 잠든 방의 옛 포럼 글 덧붙임이 renew busy/failed 여도 사라지지 않는다(포럼 글에 ⚠️)
(FD / "channels.json").write_text(json.dumps({"F1": {"id": "F1", "name": "글1"}}))
fp = msg(now - 2, "이거 이어서 해줘", chan="F1")
(FD / "messages.json").write_text(json.dumps({ch: [trig], "F1": [fp]}))
ms.remember_forum_post("F1", {"ref": "proj/feat/a", "mid": trig["id"], "channelId": ch, "sessionId": sid1})
rec = fresh(); mr.RENEW_LOCK_WAIT_S = 0.3
b0 = len(posted()); f0 = len([x for x in log() if x["m"] == "POST" and x["p"] == "/channels/F1/messages"])
lk = open(sd / "wake.lock", "w"); fcntl.flock(lk, fcntl.LOCK_EX)
r = mw.wake_forum_post("F1", "U1", fp["id"])
lk.close()
fw = [x for x in log() if x["m"] == "POST" and x["p"] == "/channels/F1/messages"][f0:]
check(r.startswith("failed") and any("⚠️" in str(x["b"]) for x in fw), f"방이 바빠 renew 가 busy 여도 포럼 글에 ⚠️: {r} {fw}")
rec = fresh(); f0 = len([x for x in log() if x["m"] == "POST" and x["p"] == "/channels/F1/messages"])
mw._start_with_launch_env = lambda ref, d, first, adopt=True: ([], [f"{ref}: 안 떠"])
r = mw.wake_forum_post("F1", "U1", fp["id"])
mw._start_with_launch_env = real_start
fw = [x for x in log() if x["m"] == "POST" and x["p"] == "/channels/F1/messages"][f0:]
check(r.startswith("failed") and any("⚠️" in str(x["b"]) for x in fw), f"renew 가 failed 여도 포럼 글에 ⚠️: {r} {fw}")

# ══ 방별 스위치(~/.marina/session-per-task.json) ══
rec = fresh(); seed(*hist, trig)
for label, v, expect_new in (("목록 안 방", {"rooms": ["proj/feat/a"]}, True), ("목록 밖 방", {"rooms": ["other/x"]}, False), ("파일 없음", None, False),
                             ("깨진 JSON", "{not json", False), ("rooms 가 목록 아님", {"rooms": "proj/feat/a"}, False), ('"*"', {"rooms": ["*"]}, True)):
    switch(v)
    check((mw.starts_new_session(rec, M(trig), dc=dc) == "") == expect_new, f"스위치 {label} → 새 세션={expect_new}")
switch({"rooms": ["other/x"]})
spawned = []
mr.subprocess = types.SimpleNamespace(Popen=P, DEVNULL=subprocess.DEVNULL)
os.environ["DISCORD_STATE_DIR"] = str(sd)
check(ms.hook_prompt({"prompt": tag(trig)}) is None and not spawned and not (sd / RENEW).exists(), "꺼진 방은 훅이 안 막는다(import·표식 없이)")
mr.subprocess = real_sub
rec = fresh(); n0 = len(argvs()); mw._save_woke(sd, at=0)
a2 = msg(now - 30, "잠든 사이 지시 2"); seed(*hist, a2)
r = mw.wake(ch, "U1", a2["id"])
av = argvs()[-1] if len(argvs()) > n0 else []
check("--resume" in av and "--session-id" not in av and cur().get("sessionId") == sid0, f"꺼진 방의 잠든 wake 는 예전처럼 같은 세션: {r} {av[:6]}")
rec = fresh(); (FD / "messages.json").write_text(json.dumps({ch: [trig], "F1": [fp]}))
r = mw.wake_forum_post("F1", "U1", fp["id"])
check(cur().get("sessionId") == sid0 and r != "renewed", f"꺼진 방의 옛 포럼 글은 갈아타지 않는다: {r}")
switch({"rooms": ["*"]})

# ══ 구독 고르기 연결(세션 라우팅 T2b) — 새 세션·새 방 첫 기동에서만 pick_account ══
import contextlib, io
import marina_accounts as mac
accd = ms.accounts_dir(); accd.mkdir(parents=True, exist_ok=True)
(accd / "b.token").write_text("sk-ant-oat-TEST-B\n"); (accd / "b.token").chmod(0o600)
def usage(a_wk, b_wk):
    t = time.time()
    w = lambda wk: [{"key": "fiveHour", "usedPercent": 10.0, "resetsAt": t + 3600}, {"key": "weekly", "usedPercent": wk, "resetsAt": t + 3 * 86400}]
    (accd / "state.json").write_text(json.dumps({"at": t, "freeAt": {}, "windows": {"a": w(a_wk), "b": w(b_wk)}}))
def rd(n):
    p = sd / n
    return p.read_text().strip() if p.exists() else None
mw._start_with_launch_env = real_start
# 1) 새 세션: 여유 있는 b 로 뜨고 account-last·running 에만 적힌다 — account·account-origin 은 그대로
rec = fresh(); usage(80.0, 20.0)
for n in ("account", "account-origin", "account-last", "account-running"): (sd / n).unlink(missing_ok=True)
before = len(events())
r = mw.cmd_renew("proj/feat/a", trig["id"])
check(r == "renewed" and rd("account-last") == "b" and rd("account-running") == "b", f"headroom b: {r} {rd('account-last')} {rd('account-running')}")
check(rd("account") is None and rd("account-origin") is None, "고정·origin 은 안 만든다")
e = [x for x in events() if x.get("type") == "new-session"][-1]
check(len(events()) == before + 1 and e.get("engine") == "claude" and e.get("account") == "B" and e.get("routeWhy") == "headroom" and e.get("why"), f"new-session 필드: {e}")
check(e.get("text") == "새 지시: 로그인 고쳐줘" and e.get("ch") == ch, f"new-session text·ch(Plane 지시 카드용): {e.get('text')!r} {e.get('ch')!r}")
kill_settles()
# 2) 고정 방은 그대로(pinned)
rec = fresh(); usage(80.0, 20.0); ms.set_account(sd, "a"); (sd / "account-running").unlink(missing_ok=True)
r = mw.cmd_renew("proj/feat/a", trig["id"])
e = [x for x in events() if x.get("type") == "new-session"][-1]
check(r == "renewed" and rd("account-running") == "a" and rd("account") == "a" and e.get("routeWhy") == "pinned", f"고정 방: {r} {rd('account-running')} {e}")
kill_settles(); ms.clear_account(sd)
# 3) 사용량 모름(no-usage)이면 지금 규칙 그대로 — 파일을 미리 쓰지 않는다
rec = fresh(); (accd / "state.json").unlink(); (sd / "account-last").unlink(missing_ok=True)
seen = []
def spy(ref, d, first, adopt=True):
    seen.append(rd("account-last")); return real_start(ref, d, first, adopt=adopt)
mw._start_with_launch_env = spy
r = mw.cmd_renew("proj/feat/a", trig["id"])
e = [x for x in events() if x.get("type") == "new-session"][-1]
check(seen == [None] and e.get("routeWhy") == "no-usage" and e.get("account") == "A", f"no-usage: {seen} {e}")
kill_settles()
# 4) resume(--target-sid)에선 안 부른다
rec = fresh(); usage(80.0, 20.0); (sd / "account-last").unlink(missing_ok=True); seen.clear()
r = mw.cmd_renew("proj/feat/a", trig["id"], target_sid=sid1)
e = [x for x in events() if x.get("type") == "new-session"][-1]
check(seen == [None] and "routeWhy" not in e, f"resume 은 안 고른다: {seen} {e}")
kill_settles()
# 5) 고른 계정(b)으로 못 뜨면 지금 규칙(a)으로 한 번 더 — 실패 경로(옛 세션 resume)는 그 뒤에만
rec = fresh(); usage(80.0, 20.0); (sd / "account-last").unlink(missing_ok=True); seen.clear()
def flaky_b(ref, d, first, adopt=True):
    seen.append(rd("account-last"))
    if len(seen) == 1: raise ms.SessionError("b 로 못 띄움")
    return real_start(ref, d, first, adopt=adopt)
mw._start_with_launch_env = flaky_b
r = mw.cmd_renew("proj/feat/a", trig["id"])
e = [x for x in events() if x.get("type") == "new-session"][-1]
check(r == "renewed" and seen == ["b", None] and rd("account-running") == "a" and e.get("account") == "A" and e.get("routeWhy") == "headroom-retry",
      f"고른 계정 실패 → 지금 규칙으로 재기동: {r} {seen} {e}")
kill_settles()
mw._start_with_launch_env = real_start
# 6) route dry-run — 계정·라벨·why 한 줄, 아무 파일도 안 쓴다
rec = fresh(); usage(80.0, 20.0)
for n in ("account", "account-origin", "account-last", "account-running"): (sd / n).unlink(missing_ok=True)
snap = lambda: {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in list(sd.iterdir()) + list(accd.iterdir()) if p.is_file()}
s0 = snap(); buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = ms.main(["route", "proj/feat/a"])
check(rc == 0 and buf.getvalue().split() == ["b", "B", "headroom"] and snap() == s0, f"route: {rc} {buf.getvalue()!r}")
# 6b) 잠든 방 wake — 새 지시(새 세션)는 고르고, 답장(옛 세션 resume)은 안 고른다
rec = fresh(); usage(80.0, 20.0); mw._save_woke(sd, at=0)
for n in ("account", "account-origin", "account-last", "account-running"): (sd / n).unlink(missing_ok=True)
w1 = msg(now - 30, "깨우는 새 지시"); seed(*hist, w1)
r = mw.wake(ch, "U1", w1["id"])
e = [x for x in events() if x.get("type") == "new-session"][-1]
check(r == "woke" and rd("account-running") == "b" and e.get("routeWhy") == "headroom" and e.get("account") == "B", f"wake 새 지시도 b: {r} {rd('account-running')} {e}")
kill_settles()
rec = fresh(); usage(80.0, 20.0); mw._save_woke(sd, at=0)
for n in ("account", "account-origin", "account-last", "account-running"): (sd / n).unlink(missing_ok=True)
n_ev = len([x for x in events() if x.get("type") == "new-session"]); w2 = msg(now - 20, "이어서", ref=True, typ=19); seed(*hist, w2)
r = mw.wake(ch, "U1", w2["id"])
check(r == "woke" and cur().get("sessionId") == sid0 and rd("account-running") == "a" and len([x for x in events() if x.get("type") == "new-session"]) == n_ev, f"wake 답장(resume)은 안 고른다: {r} {rd('account-running')}")
kill_settles()
# 7) 새 방 첫 기동(cmd_new) — 고른 b 로, 실패하면 지금 규칙으로 한 번 더
import marina_room_new as mrn
real_tmux_start, real_marina_start = ms.tmux_start, mrn.mla.marina_start
mrn.mla.marina_start = lambda wt: ""
calls7 = []
def fake_tmux_start(name, cwd, argv, env, notify_ref="", account="", boom=[True]):
    s = Path(env["DISCORD_STATE_DIR"])
    calls7.append(((s / "account-last").read_text().strip() if (s / "account-last").exists() else None, env.get(ms.ACCOUNT_TOKEN_ENV)))
    if len(calls7) == 1 and FAIL_FIRST[0]: raise ms.SessionError("tmux 실패")
ms.tmux_start = fake_tmux_start
FAIL_FIRST = [False]
usage(80.0, 20.0)
rn = ms.cmd_new("proj", "feat/c1", start=False)
check(len(calls7) == 1 and calls7[0][0] == "b" and calls7[0][1] and calls7[0][1].endswith("b.token"), f"새 방은 b 로: {calls7}")
check(not (Path(rn["stateDir"]) / "account").exists() and not (Path(rn["stateDir"]) / "account-origin").exists(), "새 방도 고정·origin 은 안 만든다")
calls7.clear(); FAIL_FIRST[0] = True
rn = ms.cmd_new("proj", "feat/c2", start=False)
check(len(calls7) == 2 and calls7[0][0] == "b" and calls7[1] == (None, None), f"새 방 b 실패 → 지금 규칙(a)으로 한 번 더: {calls7}")
calls7.clear(); FAIL_FIRST[0] = False; switch({"rooms": ["other/x"]})
rn = ms.cmd_new("proj", "feat/c4", start=False)
check(len(calls7) == 1 and calls7[0] == (None, None), f"스위치 밖 새 방은 안 고른다(이 방만 먼저): {calls7}")
switch({"rooms": ["*"]})
ms.tmux_start = real_tmux_start; mrn.mla.marina_start = real_marina_start

# ══ 코덱스로 할까? 버튼(세션 라우팅 B3) — 진짜 all-busy 일 때만, 방마다 한 번 ══
import marina_discord_ask as ask
def usage_full(a_wk, b_wk, a_five=10.0, b_five=10.0, drop_b=False):
    t = time.time()
    w = lambda five, wk, r5, rw: [{"key": "fiveHour", "usedPercent": five, "resetsAt": r5}, {"key": "weekly", "usedPercent": wk, "resetsAt": rw}]
    ws = {"a": w(a_five, a_wk, t + 7200, t + 3 * 86400)}
    if not drop_b: ws["b"] = w(b_five, b_wk, t + 3600, t + 2 * 86400)
    (accd / "state.json").write_text(json.dumps({"at": t, "freeAt": {}, "windows": ws}))
    return t
def route_cards(): return [x for x in log() if x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages" and "mq:" in json.dumps(x["b"]) and "코덱스" in json.dumps(x["b"], ensure_ascii=False)]
def reset_ask():
    for n in ("route-ask-until", "route-ask.json", "question.json", "question-done-at"): (sd / n).unlink(missing_ok=True)
def renew_once():
    global rec
    rec = fresh(); seed(*hist, trig)
    for n in ("account", "account-origin", "account-last", "account-running"): (sd / n).unlink(missing_ok=True)
    r = mw.cmd_renew("proj/feat/a", trig["id"]); kill_settles(); return r
mw._start_with_launch_env = real_start
# 8) 진짜 all-busy(a·b 모두 주간 ≥90) → 새 세션은 그대로 뜨고, 코덱스 카드 한 번 · 두 번째는 안 묻는다
reset_ask(); t8 = usage_full(95.0, 93.0); n0 = len(route_cards())
r = renew_once()
cards = route_cards()[n0:]
check(r == "renewed" and len(cards) == 1 and "코덱스" in json.dumps(cards[0]["b"], ensure_ascii=False), f"all-busy: 세션 뜨고 카드 한 번: {r} {len(cards)}")
st8 = json.loads((sd / "route-ask.json").read_text()) if (sd / "route-ask.json").exists() else {}
check(st8.get("route") is True and st8.get("msg") == "m-sent" and not (sd / "question.json").exists(), f"전용 파일에만 적힌다(question.json 없음): {st8}")
until = float((sd / "route-ask-until").read_text()) if (sd / "route-ask-until").exists() else 0
check(abs(until - (t8 + 2 * 86400)) < 5, f"가장 먼저 풀리는 창(b 주간)까지: {until - t8}")
# 8a) (M11) 카드가 떠 있는 동안 — 바쁨 판정·질문 정리·UserPromptSubmit 이 건드리지 않고, 진짜 질문과 서로 안 지운다
import marina_discord_panes as mpn
real_ar = marina_board_agents._agents_running; marina_board_agents._agents_running = lambda r: []
check("질문" not in mr._busy_reason({"stateDir": str(sd), "tmux": "nope-tmux"}), "route 카드는 '질문 카드가 떠 있음' 으로 안 잡힌다")
marina_board_agents._agents_running = real_ar
mpn.pane_ask_tick(now=time.time() + 999)
check((sd / "route-ask.json").exists(), "봇 pane_ask_tick 이 route 카드를 안 닫는다")
os.environ["DISCORD_STATE_DIR"] = str(sd)
try: ms.hook_prompt({"prompt": "x"})
except Exception: pass
check((sd / "route-ask.json").exists(), "UserPromptSubmit 훅이 route 카드를 안 닫는다")
ask.post_question(str(sd), ch, {"questions": [{"question": "진짜?", "header": "h", "multiSelect": False, "options": [{"label": "A"}, {"label": "B"}]}]}, started=time.time())
check((sd / "route-ask.json").exists() and (sd / "question.json").exists(), "진짜 질문이 와도 route 카드는 그대로, 둘이 따로")
ask.done(sd, ch, "x")
check((sd / "route-ask.json").exists() and not (sd / "question.json").exists(), "진짜 질문을 닫아도 route 카드는 남는다")
# 8b) 답 '예' — 키를 치지 않고(drive 없음) room-events 한 줄 + "넘기는 중" 즉답, 카드 정리, route-codex 스폰 한 번(R1a)
spawned_drive = []; ask._spawn_drive = lambda *a: spawned_drive.append(a)
spawned_rc = []; real_spawn_rc = ask._spawn_route_codex; ask._spawn_route_codex = lambda ref: spawned_rc.append(ref)
e0 = len(events())
out = ask.answer(ch, "U1", 0, picks=[0], message="m-sent")
ev = [x for x in events()[e0:] if x.get("type") == "route-ask"]
check(len(ev) == 1 and ev[0].get("answer") == "yes" and "넘기는 중" in out and not spawned_drive and not (sd / "question.json").exists()
      and spawned_rc == ["proj/feat/a"] and not (sd / "route-ask.json").exists(), f"예: {out!r} {ev} {spawned_drive} {spawned_rc}")
# 8b-1) (R1a ①) 카드를 올릴 때 지시 원문(클로드 첫 지시와 같은 것)·sid·ts·mid 를 적어 둔다 — 원문은 0600 별도 파일, 카드 json 은 안 키운다
first_txt = (sd / "route-ask-first.txt").read_text() if (sd / "route-ask-first.txt").exists() else ""
check(trig["content"] in first_txt and "[마리나]" in first_txt and oct((sd / "route-ask-first.txt").stat().st_mode & 0o777) == "0o600", f"원문 파일: {first_txt[:80]!r}")
claim8 = json.loads((sd / "route-ask.claim").read_text()) if (sd / "route-ask.claim").exists() else {}
check(claim8.get("sid") == cur().get("sessionId") and claim8.get("mid") == trig["id"] and claim8.get("ts", 0) >= t8 and "route-ask-first" not in json.dumps(claim8), f"claim 파일(R1b 가 읽는다): {claim8}")
check(trig["content"] not in json.dumps(st8, ensure_ascii=False), "카드 json 에 원문이 안 들어간다")
r = renew_once()
check(r == "renewed" and len(route_cards()[n0:]) == 1, "답한 뒤에도 until 전이면 두 번째 새 세션은 안 묻는다")
# 8c) '아니오(기다리기)'
reset_ask()
usage_full(95.0, 93.0); ask.route_ask(sd, ch, "proj/feat/a")
e0 = len(events()); out = ask.answer(ch, "U1", 0, picks=[1], message="m-sent")
ev = [x for x in events()[e0:] if x.get("type") == "route-ask"]
check(len(ev) == 1 and ev[0].get("answer") == "wait" and "기다" in out and not spawned_drive, f"아니오: {out!r} {ev}")
# 9) 데이터 없음(b 창이 없음)·창이 낡음·state 없음 → 안 묻는다
reset_ask(); usage_full(95.0, 93.0, drop_b=True); n0 = len(route_cards()); r = renew_once()
check(r == "renewed" and len(route_cards()) == n0 and not (sd / "route-ask-until").exists(), f"후보에 창 없음 → 안 묻는다: {r}")
(accd / "state.json").unlink(); r = renew_once()
check(r == "renewed" and len(route_cards()) == n0, "state 없음 → 안 묻는다")
# 10) headroom(b 만 여유)·5시간 창만 막힌 경우 — 여유 있으면 안 묻고, 둘 다 5시간 ≥90 이면 묻는다(5시간 창이 풀릴 때까지)
reset_ask(); usage_full(95.0, 20.0); r = renew_once()
check(r == "renewed" and len(route_cards()) == n0, "headroom → 안 묻는다")
reset_ask(); t10 = usage_full(20.0, 20.0, a_five=96.0, b_five=92.0); r = renew_once()
until = float((sd / "route-ask-until").read_text()) if (sd / "route-ask-until").exists() else 0
check(r == "renewed" and len(route_cards()) == n0 + 1 and abs(until - (t10 + 3600)) < 5, f"5시간 창 막힘 → 묻고 b 5시간 리셋까지: {r} {until - t10}")
# 11) 시간이 지나면(until 이 과거) 다시 묻는다 · 고정 방은 안 묻는다
n1 = len(route_cards()); (sd / "route-ask-until").write_text(f"{time.time() - 1}\n"); (sd / "question.json").unlink(missing_ok=True)
r = renew_once()
check(r == "renewed" and len(route_cards()) == n1 + 1, "until 이 지나면 다시 묻는다")
reset_ask(); ms.set_account(sd, "a"); n1 = len(route_cards()); rec = fresh(); seed(*hist, trig); r = mw.cmd_renew("proj/feat/a", trig["id"]); kill_settles(); ms.clear_account(sd)
check(r == "renewed" and len(route_cards()) == n1, "고정 방은 안 묻는다")
# 12) 디스코드 오류여도 세션은 뜬다(로그 한 줄)
reset_ask(); usage_full(95.0, 93.0)
real_dc = ask._dc
def boom(*a, **k): raise ms.SessionError("디스코드 오류")
ask._dc = boom
r = renew_once(); ask._dc = real_dc
check(r == "renewed" and not (sd / "route-ask-until").exists() and not (sd / "route-ask.json").exists(), f"묻기 실패여도 renewed, 게시 못 했으면 until 도 안 적는다(M1): {r}")
n1 = len(route_cards()); r = renew_once()
check(r == "renewed" and len(route_cards()) == n1 + 1, "실패 뒤 다음 새 세션에서 다시 묻는다")
# 13) 새 방 첫 기동(cmd_new)도 같은 길 — 새 채널에 카드
reset_ask(); usage_full(95.0, 93.0)
mrn.mla.marina_start = lambda wt: ""; ms.tmux_start = lambda *a, **k: None
n1 = len([x for x in log() if x["m"] == "POST" and "mq:" in json.dumps(x["b"])])
rn = ms.cmd_new("proj", "feat/c3", start=False)
n2 = len([x for x in log() if x["m"] == "POST" and "mq:" in json.dumps(x["b"])])
check(n2 == n1 + 1 and (Path(rn["stateDir"]) / "route-ask-until").exists(), f"새 방 첫 기동도 묻는다: {n1} {n2}")
ms.tmux_start = real_tmux_start; mrn.mla.marina_start = real_marina_start
# 14) (R1a) '예' 처리 — 두 번 누름은 한 번만 · 낡은 카드는 안 넘기고 정리 · 스폰 인자
R14 = "proj/feat/a"
def card14(sid="S-14", first="지시 원문 14"):
    reset_ask(); usage_full(95.0, 93.0)
    for n in ("route-ask.claim", "route-ask-first.txt", "codex-task.json"): (sd / n).unlink(missing_ok=True)
    (sd / "stopped-at").write_text(str(time.time() - 100))
    rec14 = cur(); items = ms.load_sessions(); [x.update(sessionId="S-14") for x in items if x["stateDir"] == rec14["stateDir"]]; ms.save_sessions(items)
    ask.route_ask(sd, ch, R14, first=first, sid=sid, mid="777")
    return json.loads((sd / "route-ask.json").read_text())
def yes14(st): return ask._route_answer(sd, ch, R14, st, 0, [0], None, "m-sent")
n_sp = len(spawned_rc)
st14 = card14(); o1 = yes14(st14); o2 = yes14(st14)       # 같은 읽기(st)로 두 번 — rename 이 한쪽만 이긴다
check(len(spawned_rc) == n_sp + 1 and "넘기는 중" in o1 and "이미" in o2, f"두 번 누름: {o1!r} {o2!r} {len(spawned_rc) - n_sp}")
def stale14(prep, word, why):
    global n_sp
    st = card14(); prep(); n_sp = len(spawned_rc); o = yes14(st)
    check(len(spawned_rc) == n_sp and word in o and not (sd / "route-ask.json").exists() and not (sd / "route-ask.claim").exists()
          and not (sd / "route-ask-first.txt").exists(), f"낡은 카드({why}): {o!r}")
stale14(lambda: (sd / "stopped-at").write_text(str(time.time() + 5)), "끝났", "지시의 턴이 이미 끝남")
def other_sid():
    items = ms.load_sessions(); [x.update(sessionId="S-OTHER") for x in items if x["stateDir"] == cur()["stateDir"]]; ms.save_sessions(items)
stale14(other_sid, "다른", "다른 세션으로 갈아탐")
stale14(lambda: (sd / "codex-task.json").write_text("{}"), "이미 코덱스", "이미 코덱스 전환")
stale14(lambda: (sd / "route-ask-first.txt").unlink(), "원문", "원문 없음(옛 카드)")
(sd / "codex-task.json").unlink(missing_ok=True)
# 스폰 인자 — marina session route-codex <ref>, 떼어 낸 프로세스
calls14 = []; real_popen = ask.subprocess.Popen
ask.subprocess.Popen = lambda argv, **kw: calls14.append((argv, kw))
real_spawn_rc(R14)
ask.subprocess.Popen = real_popen
check(len(calls14) == 1 and calls14[0][0][1:] == [str(Path(ms.__file__).resolve()), "route-codex", R14]
      and calls14[0][1].get("start_new_session") is True, f"스폰 인자: {calls14}")
# 15) (R1b) swap_to_codex — 바꾸기·사용량 막힘·기동 실패 되돌림·낡은 카드(잠금 안 재확인)·허브
import marina_route_codex as rc, marina_room_life as mrl, marina_codex, marina_engine
real_start, real_stop, real_lim = mrl.cmd_start, ms.tmux_stop, marina_codex.live_rate_limits
starts15, stops15, oks15, lim15 = [], [], [True], [None]
def fake_start(ref, all_=False, first="", adopt=True):
    r = cur(); starts15.append((marina_engine.engine_name(r), r.get("sessionId"), first)); ok = oks15.pop(0) if oks15 else True
    return ([ref], []) if ok else ([], [f"{ref}: 못 뜸"])
mrl.cmd_start = ms.cmd_start = fake_start; ms.tmux_stop = lambda name: stops15.append(name); marina_codex.live_rate_limits = lambda acct: lim15[0]
def card15(first="지시 원문 15"):
    for lst in (starts15, stops15): lst.clear()
    for n in ("codex-task.json",): (sd / n).unlink(missing_ok=True)
    items = ms.load_sessions(); [x.pop("engine", None) or x.pop("codexAccount", None) for x in items if x["stateDir"] == cur()["stateDir"]]; ms.save_sessions(items)
    st = card14(first=first); yes14(st)
    return json.loads((sd / "route-ask.claim").read_text())
# ② 성공 — engine 만 코덱스로, 표식에 되돌릴 값, 머리말+원문으로 한 번 띄움, 클로드 tmux 먼저 내림
oks15[:] = [True]; card15(); r15 = rc.swap_to_codex(R14); c15 = cur(); task15 = json.loads((sd / "codex-task.json").read_text())
check(r15 == "swapped" and len(starts15) == 1 and starts15[0][0] == "codex" and starts15[0][2].startswith(rc.HEADER) and starts15[0][2].endswith("지시 원문 15")
      and stops15 and stops15[0] == c15["tmux"] and c15.get("engine") == "codex" and c15.get("codexAccount") == marina_codex.DEFAULT_ACCOUNT and not c15.get("kind"),
      f"넘김: {r15} {starts15} {stops15} {c15.get('engine')}")
check(task15["back"]["sessionId"] == "S-14" and task15["mid"] == "777" and not (sd / "route-ask.claim").exists() and not (sd / "route-ask-first.txt").exists()
      and any(x.get("type") == "route-codex" and x.get("old") == "S-14" for x in events()) and any(rc.DONE_NOTICE in x for x in posted()), f"표식·정리·기록: {task15}")
# ⑧ 전환 중에도 허브(포럼·자료실)는 클로드 방 것
check(marina_engine.engine_of(c15) is marina_codex and marina_engine.hub_engine(c15) is marina_engine.engine_by_name("claude"), "hub_engine 은 engine 필드를 뺀 기록의 엔진")
# ③ 코덱스 사용량이 90% 이상이면 안 넘긴다 — 클로드 그대로 · 못 읽음(None)은 위 ② 에서 시도했다
lim15[0] = {"primary": {"used_percent": 12.0}, "secondary": {"used_percent": 91.0}}
card15(); r15 = rc.swap_to_codex(R14); lim15[0] = None
check(r15 == "codex-full" and not starts15 and not stops15 and not cur().get("engine") and not (sd / "codex-task.json").exists()
      and not (sd / "route-ask.claim").exists() and any(rc.BUSY_NOTICE in x for x in posted()), f"사용량 막힘: {r15} {starts15}")
# ④ 코덱스 기동 실패 → engine·표식을 지우고 옛 클로드 대화로 한 줄 resume
oks15[:] = [False, True]; card15(); r15 = rc.swap_to_codex(R14); c15 = cur()
check(r15 == "fell-back" and [x[0] for x in starts15] == ["codex", "claude"] and starts15[1][1] == "S-14" and starts15[1][2] == rc.RESUME_LINE
      and not c15.get("engine") and c15.get("sessionId") == "S-14" and not (sd / "codex-task.json").exists() and any(rc.FALLBACK_NOTICE in x for x in posted()),
      f"기동 실패 되돌림: {r15} {starts15} {c15.get('engine')} {c15.get('sessionId')}")
# 클로드도 못 뜨면 사실대로 알린다
oks15[:] = [False, False]; card15(); r15 = rc.swap_to_codex(R14)
check(r15 == "failed" and not cur().get("engine") and any(mr.RENEW_LOST_NOTICE in x for x in posted()), f"둘 다 실패: {r15}")
# R1a 의 확인 뒤 잠금을 기다리는 사이 지시가 끝났다 — 잠금 안에서 다시 확인해 안 넘긴다
card15(); (sd / "stopped-at").write_text(str(time.time() + 5)); r15 = rc.swap_to_codex(R14)
check(r15 == "stale" and not starts15 and not cur().get("engine") and not (sd / "route-ask.claim").exists(), f"잠금 안 재확인: {r15} {starts15}")
# 16) (R1c ⑦) 전환 중 방에 글이 오면 — 새 지시는 클로드로 복귀, 답장·일하는 중 글은 코덱스가 받는다
oks15[:] = [True]; (sd / "turn-at").write_text(str(time.time() - 600)); card15(); (sd / "stopped-at").write_text(str(time.time() - 500))
check(rc.swap_to_codex(R14) == "swapped" and cur().get("engine") == "codex", "⑦ 준비: 코덱스로 넘김")
new16 = msg(time.time() - 1, "새 지시 16: 다음 일"); rep16 = msg(time.time() - 2, "그거 말고", ref=True, typ=19)
seed(new16, rep16)
def end16(m, thread=""): return rc.end_if_new(cur(), ch, m["id"], thread)
check(end16(rep16).get("engine") == "codex" and (sd / "codex-task.json").exists(), "⑦ 답장 → 코덱스가 받는다")
check(end16(new16, thread="T9").get("engine") == "codex", "⑦ 스레드 글 → 코덱스가 받는다")
(sd / "turn-at").write_text(str(time.time() + 1))
check(end16(new16).get("engine") == "codex" and (sd / "codex-task.json").exists(), "⑦ 코덱스가 일하는 중(턴 도는 중)이면 새 글도 코덱스가 받는다")
(sd / "turn-at").write_text(str(time.time() - 600))
real_decide = mr._decide; mr._decide = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("판정 깨짐"))
check(end16(new16).get("engine") == "codex" and (sd / "codex-task.json").exists(), "⑦ 판정 예외면 되돌리지 않는다")
mr._decide = real_decide
stops15.clear(); ev0 = len(events()); back16 = end16(new16)
check(not back16.get("engine") and back16.get("sessionId") == "S-14" and not (sd / "codex-task.json").exists() and stops15 == [back16["tmux"]]
      and any(x.get("type") == "route-codex-end" for x in events()[ev0:]), f"⑦ 새 지시 → 클로드 복귀(back 값·표식 삭제·코덱스 tmux 내림): {back16.get('engine')} {back16.get('sessionId')} {stops15}")
# 낡은 표식(24시간↑)은 일하는 중이어도 되돌린다 · 표식 없이 engine 만 codex 면 자가 치유
oks15[:] = [True]; card15(); rc.swap_to_codex(R14); (sd / "turn-at").write_text(str(time.time() + 1))
t16 = json.loads((sd / "codex-task.json").read_text()); t16["at"] -= 25 * 3600; (sd / "codex-task.json").write_text(json.dumps(t16))
check(not end16(new16).get("engine"), "⑦ 24시간 넘은 표식은 낡은 것 — 되돌린다")
(sd / "turn-at").write_text(str(time.time() - 600))
items = ms.load_sessions(); [x.update(engine="codex") for x in items if x["stateDir"] == cur()["stateDir"]]; ms.save_sessions(items)
check(not end16(new16).get("engine"), "⑦ 표식 없는 engine=codex(kind 아님)는 자가 치유")
# wake() 연결 — 켜졌나 보기 전에 end_if_new 가 먼저 불린다
calls16 = []; real_ein, real_wl, real_alive = rc.end_if_new, mw._wake_locked, ms.tmux_alive
rc.end_if_new = lambda r, c, m, t="": calls16.append((c, m, t)) or r
mw._wake_locked = lambda *a, **k: "locked-called"; ms.tmux_alive = lambda name: False
w16 = mw.wake(ch, "U1", "123", "")
rc.end_if_new, mw._wake_locked, ms.tmux_alive = real_ein, real_wl, real_alive
check(calls16 == [(ch, "123", "")] and w16 == "locked-called", f"⑦ wake 가 end_if_new 를 부른다: {calls16} {w16}")
# 17) (리뷰 I1·I2) 복귀 때 코덱스 동안 받은 글은 기준을 올려 다시 안 시킨다 · 잠금 안에서 기록을 다시 읽어 판정한다
oks15[:] = [True]; card15(); rc.swap_to_codex(R14); (sd / "turn-at").write_text(str(time.time() - 600))
pre17 = {k: v for k, v in cur().items() if k not in ("engine", "codexAccount")}          # swap 직전 모습(낡은 기록)
rep17 = msg(time.time() - 2, "그거 말고 17", ref=True, typ=19); seed(rep17)
got17 = rc.end_if_new(pre17, ch, rep17["id"], "")
check(got17.get("engine") == "codex" and (sd / "codex-task.json").exists(), f"I2 낡은 기록으로 불러도 잠금 안에서 다시 읽어 코덱스 방으로 판정: {got17.get('engine')}")
m2_17 = msg(time.time() - 3, "코덱스 동안 덧붙인 글 17")["id"]; mw._save_woke(sd, delivered=[m2_17], baseId="1")
new17 = msg(time.time() - 1, "새 지시 17"); seed(new17)
back17 = rc.end_if_new(cur(), ch, new17["id"], "")
check(not back17.get("engine") and mw._woke(back17).get("baseId") == m2_17, f"I1 복귀 때 코덱스 동안 받은 글까지 기준을 올림: {mw._woke(back17).get('baseId')} vs {m2_17}")
# 18) 복귀한 뒤의 두 번째 판정(_wake_locked)도 새 세션 — 코덱스 앞의 짧은 클로드 대화로 잇지 않는다
oks15[:] = [True]; card15(); rc.swap_to_codex(R14)
t18 = time.time(); new18 = msg(t18 - 1, "새 지시 18"); seed(new18)
tr14 = ms.transcript_path(root, "S-14")
tr14.write_text(cwdline() + json.dumps({"type": "assistant", "timestamp": iso(t18 - 400), "message": {"model": "claude-opus-5-6", "usage": {"input_tokens": 50_000}}}) + "\n")
(sd / "turn-at").write_text(str(t18 - 300)); (sd / "stopped-at").write_text(str(t18 - 60))
back18 = rc.end_if_new(cur(), ch, new18["id"], "")
got18 = mr._decide(back18, [M(new18, reply=False)], False, dc)
check(back18.get("sessionId") == "S-14" and got18 == "", f"코덱스에서 돌아온 방의 새 지시는 새 세션: {back18.get('sessionId')} {got18!r}")
(sd / "turn-at").write_text(str(t18 - 500))
check(mr._decide(back18, [M(new18, reply=False)], False, dc) == KEPT, "대조: 그 대화가 마지막 턴을 했으면 이어 간다")
tr14.unlink()
mrl.cmd_start = ms.cmd_start = real_start; ms.tmux_stop, marina_codex.live_rate_limits = real_stop, real_lim
(accd / "state.json").unlink(missing_ok=True); (accd / "b.token").unlink()

ms.tmux_stop(tmux); kill_settles()
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
print("PASS test-session-renew")
PY
