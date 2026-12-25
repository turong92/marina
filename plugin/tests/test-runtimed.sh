#!/usr/bin/env bash
# 청소 상주 프로그램 marina-runtimed(분리 A, 스펙 5장) — 대시보드 없이도 게이트웨이 갱신·도커/워크트리 GC·리퍼가 돈다.
#  - 게이트웨이는 5초, GC 는 부팅 60초 뒤부터 600초마다. 한 홈에 하나만(flock)
#  - 자동 삭제는 **실제 홈에서만**(MARINA_RUNTIMED_PRIMARY=1 — 격리 프리뷰가 실 도커 9.2GB 를 지운 사고)
#  - 대시보드 데몬은 더 이상 청소 루프를 안 돈다
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd -P)"
fail() { echo "FAIL: $*"; exit 1; }
PYTHONPATH="$SCRIPTS" python3 - <<'PY'
import sys
import marina_runtimed as rd
fails = []
def check(c, m):
    if not c: fails.append(m)
calls = []
lp = rd.Loop(gateway=lambda: calls.append("gw"), docker_gc=lambda primary: calls.append(("dgc", primary)),
             worktree_gc=lambda primary: calls.append(("wgc", primary)), primary=False, gateway_on=True,
             transcript_gc=lambda primary: calls.append(("tgc", primary)),
             update=lambda primary: calls.append(("upd", primary)))
t0 = 1000.0
check(lp.step(t0) is True and calls == ["gw"], f"첫 바퀴는 게이트웨이만(GC 는 부팅 60초 뒤): {calls}")
calls.clear(); lp.step(t0 + 3)
check(calls == [], f"5초 안엔 아무것도: {calls}")
calls.clear(); lp.step(t0 + 61)
check(calls == ["gw", ("upd", False), ("dgc", False), ("wgc", False), ("tgc", False)],
      f"60초 뒤 GC·업데이트 확인 — 격리 홈이면 primary=False 로 넘겨 지우지도 받지도 않게: {calls}")
calls.clear(); lp.step(t0 + 120)
check(("dgc", False) not in calls, f"GC 는 600초마다: {calls}")
calls.clear(); lp.step(t0 + 662)
check(("dgc", False) in calls, f"600초 뒤 다시: {calls}")
off = rd.Loop(gateway=lambda: calls.append("gw2"), docker_gc=lambda p: None, worktree_gc=lambda p: None, primary=False, gateway_on=False)
calls.clear(); off.step(t0)
check("gw2" not in calls, "게이트웨이 꺼져 있으면 안 부름")
other = rd.Loop(gateway=lambda: None, docker_gc=lambda p: None, worktree_gc=lambda p: None, primary=False, gateway_on=True)
check(other.step(t0) is False, "한 홈에 하나만(flock)")
# 업데이트 뒤 옛 코드로 계속 돌면 안 된다 — 설치 경로가 바뀌면 스스로 끝내고(launchd KeepAlive 가 새 코드로 다시 띄움)
from pathlib import Path
check(rd.stale_code(Path("/x/old/scripts"), Path("/x/new/scripts")) is True, "설치 경로가 바뀌면 옛 코드")
check(rd.stale_code(Path("/x/new/scripts"), Path("/x/new/scripts")) is False, "같으면 계속")
check(rd.stale_code(Path("/x/dev/scripts"), None) is False, "설치 기록 없음(개발 실행)이면 계속")
# 대화 기록 GC 는 수 GB 를 압축할 수 있다 — 5초 루프를 막지 않게 따로 스레드(앞선 실행이 돌면 건너뜀)
import threading, time as _t
import marina_transcript_gc as _tg
_gate, _started, _ran = threading.Event(), threading.Event(), []
def _slow(port, primary=None):
    _ran.append(primary); _started.set(); _gate.wait(5)
_tg.auto_tick = _slow
_t0 = _t.time(); rd._transcript_gc(True)
check(_t.time() - _t0 < 1.0, "transcript GC 가 루프를 막았다(스레드로 안 돌림)")
check(_started.wait(2), "transcript GC 스레드가 안 돈다")
rd._transcript_gc(True)
check(len(_ran) == 1, f"앞선 실행이 도는 중엔 건너뛴다: {_ran}")
rd._transcript_gc(False)
check(len(_ran) == 1, "primary 가 아니면 스레드도 안 띄운다")
_gate.set(); _t.sleep(0.3); _started.clear()
rd._transcript_gc(True)
check(_started.wait(2) and len(_ran) == 2, f"끝난 뒤엔 다시 돈다: {_ran}")
import os
os.environ.pop("MARINA_RUNTIMED_PRIMARY", None)
check(rd.is_primary() is False, "표식 없으면 primary 아님")
os.environ["MARINA_RUNTIMED_PRIMARY"] = "1"
check(rd.is_primary() is True, "표식 있으면 primary")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
! grep -n "_gc_loop\|_gw_loop\|marina_reaper\.run_forever" "$SCRIPTS/marina_handler.py" || fail "대시보드 데몬에 청소 루프가 남아 있다"
grep -q "marina-runtimed.sh" "$SCRIPTS/marina_handler.py" || fail "대시보드가 runtimed 를 띄워 주지 않는다(업데이트만으로 생겨야 함)"
# 시작·상태·정지 — 격리 홈 + nohup(테스트는 launchd 를 건드리지 않음) + 루프는 아무것도 안 함
export MARINA_RUNTIMED_SUPERVISOR=nohup MARINA_RUNTIMED_NOOP=1
bash "$SCRIPTS/marina-runtimed.sh" start >/dev/null
for _ in $(seq 30); do bash "$SCRIPTS/marina-runtimed.sh" status | grep -q running && break; sleep 0.2; done
bash "$SCRIPTS/marina-runtimed.sh" status | grep -q running || fail "start → running"
bash "$SCRIPTS/marina-runtimed.sh" ensure | grep -q "already" || fail "ensure 는 떠 있으면 그대로"
bash "$SCRIPTS/marina-runtimed.sh" stop >/dev/null
bash "$SCRIPTS/marina-runtimed.sh" status | grep -q stopped || fail "stop → stopped"
LA="$HOME/Library/LaunchAgents/marina.runtimed.plist"
if [ -f "$LA" ] && grep -q "$MARINA_HOME" "$LA"; then fail "테스트가 실제 로그인 항목을 건드렸다"; fi
# 리뷰 I3: 업데이트 감지로 0 종료 → systemd 도 다시 띄워야(on-failure 는 0 이면 안 띄움)
grep -q "Restart=always" "$SCRIPTS/marina-runtimed.sh" || fail "I3: systemd 유닛이 Restart=always 가 아니다"
# 리뷰 M8: 다른 인스턴스가 잠금을 쥐면 끝내지 말고 기다린다(끝내면 launchd 가 10초마다 다시 띄워 로그가 쌓인다)
PYTHONPATH="$SCRIPTS" python3 - <<'PY2'
import threading, time
import marina_runtimed as rd
a = rd.Loop(gateway=lambda: None, docker_gc=lambda p: None, worktree_gc=lambda p: None, primary=False, gateway_on=False)
assert a.own()
b = rd.Loop(gateway=lambda: None, docker_gc=lambda p: None, worktree_gc=lambda p: None, primary=False, gateway_on=False)
got = []
t = threading.Thread(target=lambda: got.append(b.own(wait=True)), daemon=True); t.start()
time.sleep(0.5); assert not got, "쥔 동안엔 기다린다"
a.lockf.close(); a.lockf = None
t.join(5); assert got == [True], "풀리면 이어받는다"

# 새 버전 받기는 따로 스레드에서(루프를 안 막는다) · 겹쳐 돌지 않는다 · 개발 실행은 받지 않는다
import marina_selfupdate as su
gate, ran = threading.Event(), []
def slow_tick(primary):
    ran.append(primary); gate.wait(5); return "installed"
su.tick = slow_tick
assert rd._is_dev(), "이 테스트는 레포에서 돈다"
rd._update(True); time.sleep(0.2)
assert ran == [] and not rd._updating.locked(), "개발 실행은 설치본을 받아 오지 않는다"
rd._is_dev = lambda: False
t0 = time.time(); rd._update(True); took = time.time() - t0
time.sleep(0.2)
assert took < 1 and ran == [True] and rd._updating.locked(), f"바로 돌아오고 뒤에서 돈다: {took} {ran}"
rd._update(True); time.sleep(0.2)
assert ran == [True], "받는 중엔 또 띄우지 않는다"
gate.set(); time.sleep(0.3)
assert not rd._updating.locked(), "끝나면 풀린다"
def boom(primary): raise RuntimeError("x")
su.tick = boom; rd._update(True); time.sleep(0.3)
assert not rd._updating.locked(), "tick 이 터져도 풀린다"
# 갈아타기 전 검증 — 안 뜨는 설치본은 한 시간, 검증을 못 돌린 건 10분 뒤 다시
from pathlib import Path
su.preflight = lambda d: (True, "")
assert rd._new_code_ok(Path("/x")) [0] is True
su.preflight = lambda d: (False, "SyntaxError")
assert rd._new_code_ok(Path("/x")) == (False, rd.RECHECK_BAD_S)
su.preflight = lambda d: (False, su.UNAVAILABLE + "timeout")
assert rd._new_code_ok(Path("/x")) == (False, rd.RECHECK_UNAVAILABLE_S)
PY2

# 새 설치본으로 갈아타기 — 60초 확인과 60초 Plane 동기화가 같은 회차에 걸려 "방금 띄운 동기화가 돈다"며 매번 미뤘다(2026-12, 이틀 넘게 옛 코드).
# 진짜 run_forever 를 가짜 시계로 돌린다(1초 자면 1초 흐른다). 뒤에서 도는 일은 잠금을 쥐었다가 정한 시간 뒤 놓는 것으로 흉내 낸다.
env -u MARINA_RUNTIMED_NOOP PYTHONPATH="$SCRIPTS" python3 - <<'PYSWAP'
import types
from pathlib import Path
import marina_runtimed as rd

NEW = Path(rd.MARINA_HOME) / "new" / "scripts"
NEW.mkdir(parents=True); (NEW / "marina_runtimed.py").write_text("")
RealLoop = rd.Loop
rd._is_dev = lambda: False
logs = []
rd._log = logs.append

class Stop(Exception): pass

def run(limit, new_at=0, plane_takes=5, stack_takes=5, ok=True):
    """→ (갈아탄 시각 또는 None, [(시각, 부른 일)], 검증 횟수, 갈아탈 때 도는 일)"""
    clock, calls, held, checks = [0.0], [], {}, []
    def job(name, lock, takes):
        def fn(primary):
            if lock.acquire(blocking=False):
                calls.append((clock[0], name)); held[lock] = clock[0] + takes
        return fn
    def sleep(s):
        clock[0] += s
        for lock, until in list(held.items()):
            if clock[0] >= until:
                lock.release(); del held[lock]
        if clock[0] >= limit:
            raise Stop
    rd.time = types.SimpleNamespace(time=lambda: clock[0], sleep=sleep)
    noop = lambda *a: None
    loops = []
    def make():
        loops.append(RealLoop(gateway=lambda: calls.append((clock[0], "gw")), docker_gc=noop, worktree_gc=noop, transcript_gc=noop,
                              worklog=noop, primary=False, gateway_on=True, update=noop, disk_pressure=noop,
                              stack_idle=job("stack", rd._stack_idling, stack_takes), plane_sync=job("plane", rd._plane_syncing, plane_takes)))
        return loops[-1]
    rd.Loop = make
    rd.installed_scripts_dir = lambda: NEW if clock[0] >= new_at else rd.HERE
    def verify(inst):
        checks.append(clock[0]); return ok, rd.RECHECK_BAD_S
    rd._new_code_ok = verify
    try:
        rd.run_forever(); at = clock[0]
    except Stop:
        at = None
    busy = len(held)
    for lock in held: lock.release()
    loops[0].lockf.close()
    return at, calls, checks, busy

names = lambda calls, name: [t for t, n in calls if n == name]

at, calls, _, busy = run(1000)
assert at is not None and at <= 120 and not busy, f"동기화와 확인이 겹쳐도 곧 갈아탄다: {at}"

at, calls, _, busy = run(2000, new_at=100, stack_takes=200)     # 60초에 뜬 stack 이 260초에 끝난다
assert at == 260 and not busy, f"도는 일이 끝나길 기다렸다가 바로 갈아탄다: {at} busy={busy}"
assert max(names(calls, "plane")) <= 120, f"기다리는 동안 새 일을 시작하지 않는다: {names(calls, 'plane')}"
assert max(names(calls, "gw")) >= 250, "기다리는 동안에도 게이트웨이는 갱신한다"

logs.clear()
at, calls, _, _ = run(4000, new_at=100, stack_takes=1e9)
assert at is None, "안 끝나는 일을 끊지 않는다"
late = [l for l in logs if "stack-idle" in l]
assert len(late) == 1 and "plane" not in late[0], f"무엇이 갈아타기를 잡고 있는지 한 번만 남긴다: {late}"
assert max(names(calls, "plane")) >= 3900, f"안 끝나는 일 하나 때문에 다른 일까지 멈추지 않는다: {names(calls, 'plane')[-3:]}"

at, calls, checks, _ = run(3000, ok=False)
assert at is None and len(checks) == 1, f"검증에 떨어진 설치본은 정한 시간 뒤에야 다시 본다: {checks}"
gaps = [b - a for a, b in zip(names(calls, "plane"), names(calls, "plane")[1:])]
assert max(gaps) <= 61, f"그동안 평소처럼 일한다: {gaps}"

assert not rd._busy()
with rd._worklogging:
    assert rd._busy(), "업무일지 도중에는 갈아타지 않는다"
with rd._transcript_gcing:
    assert not rd._busy(), "대화 기록 GC 는 잠금을 무제한 기다릴 수 있고 끊겨도 잃는 게 없다 — 갈아타기를 잡지 않는다"
PYSWAP

# 게이트웨이 부팅 — 대시보드를 영구히 내린 맥에서 재부팅 뒤 caddy(3902)가 안 떴다. refresh_gateway 는 "이미 떠 있을 때만"
# 갱신하므로, runtimed 가 뜰 때(그리고 틱에서) 켜도록 설정돼 있고 caddy 가 있는데 꺼져 있으면 띄운다.
# `marina gateway stop` 으로 일부러 끈 건 표시 파일(gateway/stopped-by-user)로 구분해 존중한다(start 가 지운다).
PYTHONPATH="$SCRIPTS" python3 - <<'PY3'
import sys
from pathlib import Path
import marina_lifecycle as ml
import marina_runtimed as rd

calls = []
ml.ensure_gateway = lambda: calls.append("ensure")
class GW:  # caddy 있음
    @staticmethod
    def caddy_bin(): return "/x/caddy"
ml._gw = lambda: GW
ml._GATEWAY_ON = True
ml._gw_pid_alive = lambda: False
mark = ml._GW_DIR / "stopped-by-user"
mark.unlink(missing_ok=True)

def boot():
    ml._boot_last = float("-inf")           # 간격 제한 초기화
    calls.clear(); ml.boot_gateway(); return list(calls)

assert boot() == ["ensure"], f"꺼져 있고 caddy 있으면 띄운다: {boot()}"
ml._GATEWAY_ON = False
assert boot() == [], "게이트웨이 설정이 꺼져 있으면 안 띄운다"
ml._GATEWAY_ON = True
ml._gw_pid_alive = lambda: True
assert boot() == [], "이미 떠 있으면 부팅 경로는 건드리지 않는다(갱신은 refresh)"
ml._gw_pid_alive = lambda: False
GW.caddy_bin = staticmethod(lambda: None)
assert boot() == [], "caddy 가 없으면 조용히"
GW.caddy_bin = staticmethod(lambda: "/x/caddy")
mark.parent.mkdir(parents=True, exist_ok=True); mark.write_text("")
assert boot() == [], "사용자가 marina gateway stop 으로 끈 건 존중한다"
mark.unlink()
# 간격 제한 — 꺼져 있는 동안 매 틱(5초)마다 스냅샷을 뜨지 않는다
ml._boot_last = float("-inf"); calls.clear()
ml.boot_gateway(); ml.boot_gateway()
assert calls == ["ensure"], f"연속 호출은 한 번만: {calls}"

# runtimed 의 기본 게이트웨이 틱이 갱신과 부팅을 둘 다 부른다
seen = []
ml.refresh_gateway = lambda: seen.append("refresh")
ml.boot_gateway = lambda: seen.append("boot")
rd._refresh_gateway()
assert seen == ["refresh", "boot"], f"runtimed 틱: {seen}"
PY3
# stop 은 표시를 남기고 start 는 지운다(자동 기동이 의도적 정지를 뒤집지 않게)
GWH="$(mktemp -d)"
MARINA_HOME="$GWH" bash "$SCRIPTS/marina-gateway-control.sh" stop >/dev/null
[ -f "$GWH/gateway/stopped-by-user" ] || fail "gateway stop 이 표시 파일을 안 남겼다"
grep -q 'rm -f "\$STOP_MARK"' "$SCRIPTS/marina-gateway-control.sh" || fail "gateway start 가 표시를 안 지운다"
rm -rf "${GWH:?}"
echo "PASS test-runtimed"
