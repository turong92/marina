#!/usr/bin/env bash
# 제미나이 방 인바운드 — 방은 tmux 안 agy 라 그 채널 글은 wake 가 입력창에 넣는다(코덱스와 같은 경로).
# 헤드리스(멘션 봇이 글마다 agy -p) 경로는 없다. 가짜 agy 는 입력줄을 파일에 남기고 쉼/바쁨 줄을 그린다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
export FD TMPROOT MARINA_GEMINI_BOOT_WAIT=3 MARINA_GEMINI_CONFIRM_TIMEOUT=4 MARINA_ENTER_DELAY=0.3
export MARINA_AGY_BRAIN="$TMPROOT/agy-brain"                    # 실 ~/.gemini 를 읽지 않는다
mkdir -p "$MARINA_AGY_BRAIN"

# 가짜 agy — 입력창 줄(────/>/────)과 쉼(? for shortcuts)·바쁨(esc to cancel, $TMPROOT/agy-busy 가 있으면) 줄을 그리고, 받은 줄을 agy-in 에 적는다
cat > "$TMPROOT/bin/agy" <<SH
#!/bin/sh
draw() { printf '────\n> \n────\n'; if [ -e "$TMPROOT/agy-busy" ]; then echo 'esc to cancel'; else echo '? for shortcuts'; fi; }
draw
while IFS= read -r line; do
  printf '%s\n' "\$line" >> "$TMPROOT/agy-in"
  draw
done
SH
chmod +x "$TMPROOT/bin/agy"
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
touch "$TMPROOT/agy-in"
msess new proj feat/groom --gemini --no-start >/dev/null 2>&1 || fail "제미나이 방 만들기 실패"

cat > "$TMPROOT/prelude.py" <<'PY'
import json, os, sys, time
from pathlib import Path
import marina_session as ms
import marina_discord_wake as mw
FD = Path(os.environ["FD"]); T = Path(os.environ["TMPROOT"])
fails = []
def check(c, m):
    if not c: fails.append(m)
def finish():
    if fails:
        print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
rec = ms.find_session("proj/feat/groom"); sd = Path(rec["stateDir"]); ch = rec["channelId"]
now = time.time()
def snow(t): return str((int(t * 1000) - 1420070400000) << 22)
def msg(t, text, user="U1"):
    return {"id": snow(t), "type": 0, "content": text, "channel_id": ch, "author": {"id": user, "username": "sumin", "bot": False}, "attachments": []}
def seed(*rows): (FD / "messages.json").write_text(json.dumps({ch: list(rows)}))
def typed(): return (T / "agy-in").read_text()
PY
run() { PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$@"; }

# 1) 헤드리스 경로는 없다 — 멘션 봇이 제미나이 방 글을 따로 받지 않는다
run <<'PY'
import os; exec(open(os.environ["TMPROOT"] + "/prelude.py").read())
import marina_mention as mm
check(not hasattr(mm, "handle_room") and not hasattr(mm, "run_room"), "handle_room·run_room 이 남아 있다")
check(rec.get("tmux") and ms.tmux_alive(rec["tmux"]), "방은 tmux 로 떠 있다")
finish()
PY

# 2) 떠 있는 방에 온 글 — 깨우기를 건너뛰지 않고 입력창에 넣어 전달(delivered), 같은 글은 두 번 안 넣는다
run <<'PY'
import os; exec(open(os.environ["TMPROOT"] + "/prelude.py").read())
m1 = msg(now - 5, "README 고쳐 줘")
seed(m1)
r = mw.wake(ch, "U1", m1["id"])
check(r == "delivered", f"wake 결과: {r}")
check(typed().count(f'message_id="{m1["id"]}"') == 1 and "README 고쳐 줘" in typed(), f"입력창에 글이 들어갔다: {typed()!r}")
r2 = mw.wake(ch, "U1", m1["id"])
check(r2 == "nothing" and typed().count(m1["id"]) == 1, f"같은 글 두 번째: {r2}")
finish()
PY

# 3) 바쁜 방(esc to cancel)에도 글은 사라지지 않고 입력창에 들어간다
touch "$TMPROOT/agy-busy"
run <<'PY'
import os; exec(open(os.environ["TMPROOT"] + "/prelude.py").read())
m2 = msg(now - 3, "테스트도 돌려 줘")
seed(m2)
r = mw.wake(ch, "U1", m2["id"])
check(r == "delivered", f"바쁠 때 wake 결과: {r}")
check(typed().count(f'message_id="{m2["id"]}"') == 1, f"바쁠 때도 입력창에 들어갔다: {typed()!r}")
finish()
PY
rm -f "${TMPROOT:?}/agy-busy"

# 4) 방끼리 글(room-send)도 제미나이 방에 간다
out="$(msess room-send proj/feat/groom "다른 방에서 온 말" 2>&1)" || fail "room-send 실패: $out"
grep -q "다른 방에서 온 말" "$TMPROOT/agy-in" || fail "room-send 글이 입력창에 안 들어갔다: $(cat "$TMPROOT/agy-in")"

# 5) stop 뒤 start --all 은 제미나이 방을 agy 로만 띄우고 claude 는 안 띄운다
msess stop proj/feat/groom >/dev/null 2>&1 || fail "stop 실패"
msess start --all >/dev/null 2>&1 || fail "start --all 실패"
tmux -L "$MARINA_TMUX_SOCKET" has-session -t "=proj-feat-groom" 2>/dev/null || fail "start --all 뒤 방이 없다"
[ -z "$(ls "$FAKE_OUT" 2>/dev/null)" ] || fail "제미나이 방을 claude 로 띄웠다"
msess stop proj/feat/groom >/dev/null 2>&1

# 6) 옛 헤드리스 기록(tmux·stateDir 없음 — 2026-12-04 이전)도 wake 한 번에 tmux 방으로 승격되고 그 글이 전달된다(리뷰 C1)
run <<'PY'
import os, shutil; exec(open(os.environ["TMPROOT"] + "/prelude.py").read())
items = ms.load_sessions()
for it in items:
    if it.get("task") == "feat/groom":
        it.pop("tmux", None); it.pop("stateDir", None)
ms.save_sessions(items)
shutil.rmtree(str(sd))
m3 = msg(now - 2, "옛 방에서 온 글")
seed(m3)
r = mw.wake(ch, "U1", m3["id"])
check(r == "woke", f"헤드리스 기록 wake 결과: {r}")
new = ms.find_session("proj/feat/groom")
check(new.get("tmux") and new.get("stateDir") and Path(new["stateDir"]).is_dir(), f"승격되지 않았다: {new}")
check(ms.tmux_alive(new.get("tmux") or ""), "승격 뒤 tmux 방이 안 떠 있다")
finish()
PY
msess stop proj/feat/groom >/dev/null 2>&1
# 6b) room-send 도 같은 승격 — 헤드리스 기록 하나로 받은 글이 보관·전달된다
run <<'PY'
import os, shutil; exec(open(os.environ["TMPROOT"] + "/prelude.py").read())
items = ms.load_sessions()
for it in items:
    if it.get("task") == "feat/groom":
        it.pop("tmux", None); it.pop("stateDir", None)
ms.save_sessions(items)
shutil.rmtree(str(sd))
finish()
PY
out="$(msess room-send proj/feat/groom "헤드리스 방으로 보낸 말" 2>&1)" || fail "헤드리스 기록에 room-send 실패: $out"
grep -rq "헤드리스 방으로 보낸 말" "$MARINA_HOME" 2>/dev/null || fail "헤드리스 기록 room-send 글이 보관되지 않았다: $out"
grep -q '"stateDir"' "$MARINA_HOME/sessions.json" || fail "헤드리스 기록이 승격되지 않았다"
msess stop proj/feat/groom >/dev/null 2>&1

echo "PASS: test-gemini-room"
