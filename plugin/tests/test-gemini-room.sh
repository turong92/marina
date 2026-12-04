#!/usr/bin/env bash
# 제미나이 작업 방(형 2026-12-04) — `session new --gemini` 는 tmux 없이 워크트리+채널+기록(kind gemini)만 만들고,
# 그 채널 글은 멘션 없이 @제미나이 봇이 받아(handle_room) 워크트리에서 쓰기 가능으로 돌려 답한다. 깨우기는 건너뛴다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
export FD TMPROOT
mkdir -p "$TMPROOT/fakebin"
printf '#!/bin/sh\nexit 0\n' > "$TMPROOT/fakebin/agy"; chmod +x "$TMPROOT/fakebin/agy"
export PATH="$TMPROOT/fakebin:$PATH"
printf 'DISCORD_BOT_TOKEN=tok-gemini\n' > "$MARINA_HOME/tok-gemini.env"
printf 'tok-gemini\n' > "$FD/extra_tokens"
python3 - <<'PY'
import json, os
from pathlib import Path
H = Path(os.environ["MARINA_HOME"])
cfg = json.loads((H / "discord.json").read_text())
cfg["mentionBots"] = {"gemini": {"tokenFile": str(H / "tok-gemini.env")}}
(H / "discord.json").write_text(json.dumps(cfg))
PY

out=$(msess new proj feat/groom --gemini --no-start 2>&1) || { echo "FAIL: 제미나이 방 만들기: $out"; exit 1; }
case "$out" in *"들여다보기"*) echo "FAIL: tmux 없는 방에 attach 안내: $out"; exit 1 ;; esac

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import json, os
from pathlib import Path
import marina_session as ms
import marina_mention as mm
import marina_discord_wake as wk
FD, H = Path(os.environ["FD"]), Path(os.environ["MARINA_HOME"])
fails = []
def check(c, m):
    if not c: fails.append(m)
def log():
    f = FD / "log.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

rec = ms.find_session("proj/feat/groom")
check(rec and rec.get("kind") == "gemini" and not rec.get("tmux") and not rec.get("stateDir"), f"기록: {rec}")
check(rec and Path(rec["root"]).is_dir(), "워크트리 생김")
ch = rec["channelId"]
check(any(x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages" and x["a"] == "Bot tok-gemini" for x in log()),
      "첫 안내는 제미나이 봇 명의")
check(mm.room_of(ch) is not None and mm.room_of("nope") is None, "room_of")
check(wk.wake(ch, user="U1", message="1") == "ignored:gemini", "깨우기 건너뜀")

mm.save_bot_id("gemini", "UG"); mm.save_bot_id("claude", "UC")
allow = (json.loads((H / "discord.json").read_text())["projects"]["proj"].get("allow") or ["?"])[0]
calls = []
def fake_run(root, prompt, conv):
    calls.append({"root": str(root), "prompt": prompt, "conv": conv}); return ("끝났어", "conv-room")
def seed(msgs):
    (FD / "messages.json").write_text(json.dumps({ch: msgs}))

# 1) 멘션 없는 형 글 → 워크트리에서 돌리고 그 글에 답장, 대화 id 저장
seed([{"id": "500", "content": "README 고쳐 줘", "author": {"id": allow, "username": "형"}}])
n = len(log())
check(mm.handle_room(ch, "500", run=fake_run) == "ok", "handle_room ok")
check(calls and calls[-1]["root"] == rec["root"] and calls[-1]["conv"] == "", f"워크트리·새 대화: {calls[-1:]}")
check("README 고쳐 줘" in calls[-1]["prompt"] and "owner-decisions.md" in calls[-1]["prompt"] and "커밋은 형이 시킬 때만" in calls[-1]["prompt"],
      calls[-1]["prompt"][:300])
sent = [x for x in log()[n:] if x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages"]
check(sent and sent[0]["a"] == "Bot tok-gemini" and (sent[0]["b"].get("message_reference") or {}).get("message_id") == "500",
      f"그 글에 답장: {sent}")
check(mm.conv_get("gemini", f"room-{ch}") == "conv-room", "대화 id 저장")

# 2) 다음 글은 같은 대화를 잇는다
seed([{"id": "501", "content": "테스트도", "author": {"id": allow, "username": "형"}}])
mm.handle_room(ch, "501", run=fake_run)
check(calls[-1]["conv"] == "conv-room", f"이어쓰기: {calls[-1]['conv']}")

# 3) 거르기 — 허용 안 된 사람·자기 글·다른 봇을 맨 앞에 부른 글·방 아닌 채널
k = len(calls)
seed([{"id": "502", "content": "해 줘", "author": {"id": "STRANGER", "username": "x"}},
      {"id": "503", "content": "답", "author": {"id": "UG", "username": "제미나이", "bot": True}},
      {"id": "504", "content": "<@UC> 리뷰", "author": {"id": allow, "username": "형"}}])
check(mm.handle_room(ch, "502", run=fake_run) == "skip:not-allowed", "허용 목록 밖")
check(mm.handle_room(ch, "503", run=fake_run) == "skip:self", "자기 글")
check(mm.handle_room(ch, "504", run=fake_run) == "skip:other-bot", "다른 봇 몫")
check(mm.handle_room("nope", "504", run=fake_run) == "skip:not-room", "방 아님")
check(len(calls) == k, "거른 글은 안 돌린다")

seed([{"id": "505", "type": 6, "content": "", "author": {"id": allow, "username": "형"}},
      {"id": "506", "content": "  ", "author": {"id": allow, "username": "형"}},
      {"id": "507", "content": "고쳐", "author": {"id": "UC", "username": "클로드", "bot": True}}])
check(mm.handle_room(ch, "505", run=fake_run) == "skip:system", "고정 같은 시스템 글")
check(mm.handle_room(ch, "506", run=fake_run) == "skip:empty", "빈 글")
check(mm.handle_room(ch, "507", run=fake_run) == "skip:not-allowed", "봇 글은 쓰기 실행에 안 넣는다")
check(len(calls) == k, "거른 글은 안 돌린다")

# 4) 실패해도 다시 돌리지 않는다(쓰기 실행 중복 방지)
k = len(calls)
def bad_run(root, prompt, conv):
    calls.append({"conv": conv}); return (mm.FAILED + "(종료 코드 1)", "")
seed([{"id": "508", "content": "또 해", "author": {"id": allow, "username": "형"}}])
mm.handle_room(ch, "508", run=bad_run)
check(len(calls) == k + 1, f"재시도 없음: {len(calls) - k}번")

# 5) start --all·단독 start 가 제미나이 방에 claude 를 띄우지 않는다(리뷰 치명)
started, failed = ms.cmd_start(all_=True)
check("proj/feat/groom" not in started and not any("groom" in f for f in failed), f"start --all 건너뜀: {started} {failed}")
try:
    ms.cmd_start("proj/feat/groom"); check(False, "단독 start 는 거절")
except ms.SessionError:
    pass

# 6) 쓰기 실행 — 읽기 전용 환경 변수를 넘기지 않는다
check("--dangerously-skip-permissions" in mm.room_argv("p", "") and mm.room_argv("p", "c")[-2:] == ["--conversation", "c"], "room_argv")
import subprocess
seen_env = {}
class FakeP:
    returncode = 0; pid = 0
    def communicate(self, timeout=None): return ('{"response": "ok", "conversation_id": "c1"}', "")
orig = subprocess.Popen
subprocess.Popen = lambda argv, **kw: (seen_env.update(kw["env"]), FakeP())[1]
os.environ["MARINA_AGY_READONLY"] = "1"
try:
    check(mm.run_room(Path(rec["root"]), "p", "") == ("ok", "c1"), "run_room 결과")
finally:
    subprocess.Popen = orig
check("MARINA_AGY_READONLY" not in seen_env, "읽기 전용 env 를 넘기지 않는다")

if fails:
    print("FAIL:"); [print(" -", f) for f in fails]; raise SystemExit(1)
print("PASS: test-gemini-room")
PY
