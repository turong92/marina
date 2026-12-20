#!/usr/bin/env bash
# 자동 /compact 직전 '메모리 저장' 한 턴(memory flush, 헤르메스·OpenClaw 차용, 형 2026-12-05):
# 압축이 사실을 요약에 묻어 잃지 않게, 마리나가 compact 를 치기 전에 FLUSH_TEXT 를 먼저 친다.
#  ① compact 차례에 먼저 flush  ② flush 뒤 쉬면 quiet 대기 없이 compact  ③ FLUSH_MAX_WAIT 가 지나면 표시를 버리고 평소 로직
#  ④ 같은 대화 구간엔 flush 를 다시 안 친다  ⑤ 채팅·로비·비서 방은 건너뛴다(--restricted 는 메모리를 무시한다)
# 시간은 주입한 now, 입력은 mb._spawn_type 을 가로채 기록만 한다 — 실제 tmux 입력·실 ~/.marina 는 건드리지 않는다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
export FD
fail() { echo "FAIL: $*"; exit 1; }
msess new proj feat/a >/dev/null 2>&1 || fail "new a"
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import json, os, sys, time
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_input
import marina_discord_restart
import marina_engine_claude
import marina_discord_idle as mi
fails = []
def check(c, m):
    if not c: fails.append(m)
assert os.environ["MARINA_TMUX_SOCKET"].startswith("marina-test-")
rec = ms.find_session("proj/feat/a"); sd = Path(rec["stateDir"])
sid = "aaaaaaaa-0000-1111-2222-333344445555"
ms.save_sessions([dict(x, sessionId=sid) for x in ms.load_sessions()])
rec = ms.find_session("proj/feat/a")
tr = ms.transcript_path(Path(rec["root"]), sid); tr.parent.mkdir(parents=True, exist_ok=True)
tr.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}) + "\n")
MIN = 60.0
T0 = time.time() + 100
H0 = T0 + 5
typed = []
mb._spawn_type = lambda tmux, text, channel, mid, button="": typed.append(text)
marina_discord_restart.restart_blockers = lambda r: []
marina_discord_restart.restart_status = lambda: None
mi._work_stale = lambda *a: False
mi._attached = lambda name: False
mi._selecting = lambda n: False
marina_engine_claude._pane_busy = lambda n: (False, False)
mb._ctx_percent = lambda r: 90.0                   # HARD(45%↑): 쉬는 틈에 즉시 압축 — flush 가 끼는 가장 흔한 길
cfg = {}
K = mi.Idler(started=0.0)
def reset_room():
    global K
    (sd / "turn-at").write_text(str(T0)); (sd / "stopped-at").write_text(str(H0))
    (sd / "activity-at").unlink(missing_ok=True); (sd / "keep.json").unlink(missing_ok=True)
    K = mi.Idler(started=0.0)
def ks(t, success=True, c=None):
    typed.clear(); K.keep_tick(t, cfg if c is None else c); got = list(typed)
    if got and success: mi.keep_done(rec)
    return got
def keep_json(): return json.loads((sd / "keep.json").read_text()) if (sd / "keep.json").exists() else {}
def touch(t):                                      # flush 턴이 도구를 쓰면 진행 훅이 activity-at 을 만져 '마지막 활동' 이 늦어진다
    p = sd / "activity-at"; p.write_text("x"); os.utime(p, (t, t))

# ── 문구·허용 ──
check(ms.FLUSH_TEXT.startswith(ms.KEEPALIVE_MARK) and ms.is_keep_prompt(ms.FLUSH_TEXT), "flush 글은 마리나가 친 글(사람 말이 아니다) — turn-at·답장 재촉을 안 건드린다")
check("owner-decisions.md" in ms.FLUSH_TEXT and "Discord" in ms.FLUSH_TEXT, "문구: 형 지시 대조·Discord 로 보내지 않기")
check(marina_discord_input.typeable(ms.FLUSH_TEXT, rec["channelId"]) and not marina_discord_input.typeable(ms.FLUSH_TEXT + " rm", rec["channelId"]), "type 이 flush 문구를 정확 일치로 친다")

# ① compact 차례에 먼저 flush
reset_room()
check(ks(H0 + 10) == [], "마지막 활동 뒤 20초 전엔 아무것도")
K = mi.Idler(started=0.0)
check(ks(H0 + 30) == [ms.FLUSH_TEXT], f"① compact 차례에 먼저 flush: {typed}")
kj = keep_json()
check(kj.get("compactedFor") is None and kj.get("flushAt") is not None and kj.get("flushTurn") is not None, f"① flush 만 적고 compact 는 아직: {kj}")

# ② flush 뒤 쉬면 quiet 대기 없이 compact(+이어서 표시 보존)
reset_room(); ks(H0 + 30)
touch(H0 + 195)                                     # flush 턴이 방금 끝났다 — 마지막 활동 뒤 5초(HARD_QUIET 20초 미만)
check(ks(H0 + 200) == [ms.COMPACT_KEEP_TEXT], f"② flush 직후엔 quiet 대기 없이 compact: {typed}")
check(keep_json().get("continueAfter") is not None, f"② HARD 였으면 이어서 표시도 그대로: {keep_json()}")
check(ks(H0 + 5 * MIN) == [] and ks(H0 + 10 * MIN) == [], "④ 압축까지 한 구간엔 더 안 친다")
# 바쁘면 안 친다 · 터미널로 보면 안 친다
reset_room(); ks(H0 + 30); touch(H0 + 195)
marina_engine_claude._pane_busy = lambda n: (True, True)
check(ks(H0 + 200) == [], "② 방이 아직 돌면 compact 도 안 친다")
marina_engine_claude._pane_busy = lambda n: (False, False); mi._attached = lambda n: True
check(ks(H0 + 270) == [], "② 터미널로 보는 중이면 안 친다")
mi._attached = lambda n: False
check(ks(H0 + 340) == [ms.COMPACT_KEEP_TEXT], "② 비켜 주면 15분 안에 compact")

# ③ FLUSH_MAX_WAIT 가 지나면 표시를 버리고 평소 로직(다시 flush 하지 않는다 — ④)
reset_room(); ks(H0 + 30)
late = H0 + 30 + mi.FLUSH_MAX_WAIT + 60
touch(late - 5)
check(ks(late) == [], "③ 15분 넘게 못 쳤으면 quiet 대기가 다시 걸린다(평소 로직)")
check(ks(late + 60) == [ms.COMPACT_KEEP_TEXT], f"③ 평소 조건이 차면 flush 없이 곧바로 compact: {typed}")

# ④ 같은 구간엔 flush 를 다시 안 친다 · 사람이 새로 말하면 새 구간
reset_room(); check(ks(H0 + 30) == [ms.FLUSH_TEXT], "새 구간 첫 flush")
(sd / "turn-at").write_text(str(H0 + 20 * MIN)); (sd / "stopped-at").write_text(str(H0 + 21 * MIN))      # 형이 말을 걸었다
check(ks(H0 + 25 * MIN) == [ms.FLUSH_TEXT], "④ 형이 새로 말했으면 새 구간 — 다시 flush")

# flush 입력을 못 쳤으면 flush 했다고 적지 않는다
reset_room()
check(ks(H0 + 30, success=False) == [ms.FLUSH_TEXT] and keep_json().get("flushTurn") is None, f"입력 성공 전엔 flush 했다고 적지 않는다: {keep_json()}")

# 끄는 스위치
reset_room()
check(ks(H0 + 30, c={"memoryFlush": False}) == [ms.COMPACT_KEEP_TEXT], "memoryFlush:false 면 예전처럼 곧바로 compact")

# ⑤ 채팅·로비·비서 방은 건너뛴다
real_load = ms.load_sessions
ms.load_sessions = lambda: [dict(r, kind="chat") for r in real_load()]
reset_room()
check(ks(H0 + 30) == [ms.COMPACT_KEEP_TEXT], f"⑤ 채팅·비서 방(--restricted, 메모리 무시)은 flush 없이 compact: {typed}")
ms.load_sessions = real_load

# 압축을 친 뒤엔 flush 표시(flushAt·flushContinue)를 지운다 — turn-at 그대로 last 만 바뀌어도(task-notification 줄 등) 15분 안에 또 압축하지 않는다
reset_room(); mb._ctx_percent = lambda r: 35.0       # SOFT(30%↑) — 이어서 없는 압축
check(ks(H0 + 70) == [ms.FLUSH_TEXT], f"SOFT 도 flush 먼저: {typed}")
touch(H0 + 245)
check(ks(H0 + 250) == [ms.COMPACT_KEEP_TEXT], f"flush 직후 compact: {typed}")
kj = keep_json()
check(kj.get("flushAt") is None and kj.get("flushContinue") is None and kj.get("flushTurn") is not None, f"compact 뒤 flushAt·flushContinue 만 지운다(flushTurn 유지): {kj}")
mb._ctx_percent = lambda r: 10.0                      # 압축으로 컨텍스트가 줄었다
touch(H0 + 390)                                       # 사람 말이 아닌 줄(알림 등)로 last 만 바뀜
check(ks(H0 + 400) == [], f"turn-at 그대로 last 만 바뀌어도 재압축 없음: {typed}")
mb._ctx_percent = lambda r: 90.0

# flush 턴의 Stop 훅이 사람 활동으로 새지 않게 — 표식 유효 시간이 flush 대기(FLUSH_MAX_WAIT)보다 길다
check(ms.KEEPALIVE_FLAG_FRESH >= mi.FLUSH_MAX_WAIT, f"표식 유효 {ms.KEEPALIVE_FLAG_FRESH} < FLUSH_MAX_WAIT {mi.FLUSH_MAX_WAIT}")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-discord-compact-flush"
