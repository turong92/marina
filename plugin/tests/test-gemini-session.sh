#!/usr/bin/env bash
# 제미나이 방 = tmux 안 agy(kind gemini). 만들기·start --all·헤드리스 기록 승격·stop — 가짜 agy(화면 `? for shortcuts`)와 격리 tmux 소켓.
# 클로드 방 경로는 test-session-new 가, 코덱스 방은 test-codex-room-new 가 지킨다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }

# 가짜 agy — 가짜 claude 와 같은 덤프, 화면은 쉬는 줄. $TMPROOT/agy-fail 이 있으면 바로 죽는다.
FAKE_AGY_OUT="$TMPROOT/agy-calls"; mkdir -p "$FAKE_AGY_OUT"
cat > "$TMPROOT/bin/agy" <<SH
#!/bin/sh
d="$FAKE_AGY_OUT/\$\$"; mkdir -p "\$d"
printf '%s\0' "\$@" > "\$d/argv"
env > "\$d/env"
pwd -P > "\$d/cwd"
[ -e "$TMPROOT/agy-fail" ] && exit 1
echo '? for shortcuts'
exec sleep 300
SH
chmod +x "$TMPROOT/bin/agy"
# 제미나이 봇 토큰(첫 안내를 그 이름으로 올린다)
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
export MARINA_GEMINI_BOOT_WAIT=3
export MARINA_AGY_BRAIN="$TMPROOT/agy-brain"      # 실 ~/.gemini 를 읽지 않는다
mkdir -p "$MARINA_AGY_BRAIN"
ncalls() { ls "$FAKE_AGY_OUT" 2>/dev/null | wc -l | tr -d ' '; }
wait_agy() { for _ in $(seq 80); do [ "$(ncalls)" -ge "$1" ] && return 0; sleep 0.1; done; return 1; }
alive() { tmux -L "$MARINA_TMUX_SOCKET" has-session -t "=$1" 2>/dev/null; }

# 1) 만들기 — tmux 방이 생기고 agy 가 상태 폴더 환경으로 뜬다
out="$(msess new proj feat/gs --gemini --no-start 2>&1)" || fail "new --gemini 실패: $out"
wait_agy 1 || fail "가짜 agy 가 안 떴다"
alive proj-feat-gs || fail "tmux 방이 없다"
echo "$out" | grep -q "들여다보기" || fail "attach 안내가 없다: $out"
[ -z "$(ls "$FAKE_OUT" 2>/dev/null)" ] || fail "만들기가 claude 를 띄웠다"
rec="$(PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 -c 'import json,marina_session as ms; print(json.dumps(ms.find_session("proj/feat/gs")))')"
SD="$(printf '%s' "$rec" | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["kind"]=="gemini" and r["tmux"]=="proj-feat-gs", r; print(r["stateDir"])')" || fail "기록: $rec"
[ -f "$SD/access.json" ] || fail "상태 폴더가 안 채워졌다"
[ "$(readlink "$SD/.env")" = "$MARINA_HOME/tok-gemini.env" ] || fail "방 .env 가 @제미나이 봇 토큰이 아니다: $(readlink "$SD/.env")"
call="$(ls -d "$FAKE_AGY_OUT"/*/ | head -1)"
grep -q "DISCORD_STATE_DIR=$SD" "$call/env" || fail "agy 환경에 DISCORD_STATE_DIR 없음"
grep -q "MARINA_ROOM_KIND=gemini" "$call/env" || fail "agy 환경에 MARINA_ROOM_KIND 없음"
tr '\0' '\n' < "$call/argv" | grep -qx -- "--dangerously-skip-permissions" || fail "agy 인자: $(tr '\0' ' ' < "$call/argv")"

# 2) stop — tmux 만 끈다(기록·상태 폴더는 그대로)
msess stop proj/feat/gs >/dev/null 2>&1 || fail "stop 실패"
alive proj-feat-gs && fail "stop 뒤에도 tmux 가 산다"
[ -f "$SD/access.json" ] || fail "stop 이 상태 폴더를 지웠다"

# 3) start --all — 꺼진 제미나이 방을 agy 로 다시 띄우고 claude 는 안 띄운다
before="$(ncalls)"
msess start --all >/dev/null 2>&1 || fail "start --all 실패"
wait_agy $((before + 1)) || fail "start --all 이 agy 를 안 띄웠다"
alive proj-feat-gs || fail "start --all 뒤 tmux 가 없다"
[ -z "$(ls "$FAKE_OUT" 2>/dev/null)" ] || fail "start --all 이 제미나이 방을 claude 로 띄웠다"
[ "$(readlink "$SD/.env")" = "$MARINA_HOME/tok-gemini.env" ] || fail "재시작이 방 .env 를 기본 봇 토큰으로 되돌렸다: $(readlink "$SD/.env")"
msess stop proj/feat/gs >/dev/null 2>&1

# 4) 헤드리스 기록(tmux·stateDir 없음) — 처음 start 때 상태 폴더를 만들어 채우고 agy 로 띄운다
git -C "$SRC" worktree add -q -b old-room "$SRC/.claude/worktrees/old-room" >/dev/null 2>&1
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$SRC/.claude/worktrees/old-room" <<'PY'
import sys
import marina_session as ms
items = ms.load_sessions()
items.append({"project": "proj", "task": "old-room", "root": sys.argv[1], "kind": "gemini", "channelId": "C-OLD", "createdAt": 1})
ms.save_sessions(items)
PY
before="$(ncalls)"
msess start --all >/dev/null 2>&1 || fail "헤드리스 기록 start 실패"
wait_agy $((before + 1)) || fail "승격된 방이 agy 를 안 띄웠다"
[ -z "$(ls "$FAKE_OUT" 2>/dev/null)" ] || fail "헤드리스 기록을 claude 로 띄웠다"
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import json, os
from pathlib import Path
import marina_session as ms
r = ms.find_session("proj/old-room")
assert r.get("tmux") and r.get("stateDir"), f"승격 안 됨: {r}"
sd = Path(r["stateDir"])
assert (sd / "access.json").is_file(), "상태 폴더가 안 채워졌다"
assert os.readlink(str(sd / ".env")).endswith("tok-gemini.env"), "승격된 방 .env: " + os.readlink(str(sd / ".env"))
assert "C-OLD" in json.loads((sd / "access.json").read_text())["groups"], "access.json 에 채널이 없다"
assert ms.tmux_alive(r["tmux"]), "tmux 가 없다"
PY
msess stop proj/old-room >/dev/null 2>&1
alive proj-old-room && fail "승격된 방 stop 실패"

# 5) 뜨자마자 죽으면 claude 가 아니라 agy 라고 말한다
msess stop proj/feat/gs >/dev/null 2>&1      # 4 의 start --all 이 같이 띄웠다
touch "$TMPROOT/agy-fail"
msess start proj/feat/gs >"$TMPROOT/start.out" 2>&1 && { cat "$TMPROOT/start.out"; fail "죽는 agy 인데 start 성공"; }
grep -q "agy" "$TMPROOT/start.out" || { cat "$TMPROOT/start.out"; fail "agy 안내 없음"; }
echo "PASS test-gemini-session"
