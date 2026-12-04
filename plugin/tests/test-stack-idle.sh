#!/usr/bin/env bash
# 유휴 스택 자동 내림(2026-12-04 사고: 서브에이전트 워크트리 13개가 박스 메모리 16GB 를 다 먹어 두 번 멈춤).
#  - 방이 살아 있으면 건드리지 않는다(방 유휴 내림 몫). 아니면 마지막 활동(marina 명령·스택 시작·git·파일)이 기준보다 오래면 내린다.
#  - 박스 메모리 압박(MemAvailable<20%)이면 그 박스는 기준을 30분으로.
#  - 원칙: 모르면 안 내린다 — 조회 실패·시각 못 읽음·방 기록 깨짐·프로세스 조회 실패는 전부 유지.
#  - 테스트는 실 도커·실 ssh·실 프로세스를 안 건드린다 — 도커·tmux·lsof·메모리·내리기는 전부 가짜 이음매로.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 ~/.marina 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"

PYTHONPATH="$HERE/../scripts" python3 - <<'PY'
import json
from pathlib import Path
import marina_docker_gc as dgc
import marina_stack_idle as si

NOW = 1_800_000_000.0
M = 60.0
H = 3600.0

# ── 정책 키 ──
pol = dgc.load_policy()
assert pol["stack_idle_minutes"] == 120 and pol["stack_idle_pressure_minutes"] == 30, pol
assert dgc.set_policy("stack_idle_minutes", "0")["stack_idle_minutes"] == 0
dgc.set_policy("stack_idle_minutes", "120")

# ── 도커 조회(가짜 docker): 박스당 2번, 프로젝트·working_dir·시작 시각 ──
calls = []
def fake_docker(host, args):
    calls.append((host, args))
    if args[0] == "ps":
        return "id1\nid2\nid3\nid4\n" if host == "ssh://box" else ""
    if args[0] == "inspect":
        fmt = args[2]
        assert "com.docker.compose.project.working_dir" in fmt, "working_dir 라벨로 짝짓는다"
        return ("p-a\t/wt/a\t2026-12-04T01:00:00.000000000Z\n"
                "p-a\t/wt/a\t2026-12-04T02:00:00.000000000Z\n"
                "p-b\t/other/b\t2026-12-04T00:30:00Z\n"
                "p-bad\t/wt/bad\tnot-a-time\n")
    raise AssertionError(args)
si._docker = fake_docker
got = si.running_stacks(["ssh://box", ""])
assert set(got["ssh://box"]) == {"p-a", "p-b", "p-bad"}, got
assert got["ssh://box"]["p-a"] == (dgc.parse_docker_time("2026-12-04T02:00:00Z"), {"/wt/a"}), "시작 = 컨테이너 중 가장 늦은 것"
assert got["ssh://box"]["p-b"][1] == {"/other/b"}
assert got["ssh://box"]["p-bad"] == (0.0, {"/wt/bad"}), "시작 시각을 못 읽으면 0(= 모름)"
assert got[""] == {}, "컨테이너 0개면 inspect 를 안 묻는다"
assert [c for c in calls if c[0] == "" and c[1][0] == "inspect"] == []
assert sum(1 for c in calls if c[0] == "ssh://box") == 2, "박스당 docker 호출 2번(ps, inspect)"
def boom(host, args): raise RuntimeError("ssh 안 닿음")
si._docker = boom
assert si.running_stacks(["ssh://box"]) == {"ssh://box": None}, "조회 실패는 None(모름)"

# ── 방 기록·프로세스 조회 이음매: 못 읽으면 None(모름) ──
sess = si.MARINA_HOME / "sessions.json"
sess.parent.mkdir(parents=True, exist_ok=True)
if sess.exists():
    sess.unlink()
assert si._room_roots() == set(), "sessions.json 이 아예 없으면 방 0"
sess.write_text("{ 깨진 json", encoding="utf-8")
assert si._room_roots() is None, "깨진 sessions.json 은 모름"
sess.write_text(json.dumps({"sessions": "엉뚱"}), encoding="utf-8")
assert si._room_roots() is None, "모양이 틀린 sessions.json 도 모름"
sess.write_text(json.dumps({"sessions": [{"root": "/wt/a", "tmux": "t-a"}, {"root": "/wt/z", "tmux": "t-z"}]}), encoding="utf-8")
runs = []
def fake_run_tmux(argv, timeout, cwd=None, env=None):
    runs.append(argv)
    return 0, "t-a\nother\n", ""
si._run = fake_run_tmux
assert si._room_roots() == {Path("/wt/a").resolve()}, "산 tmux 만"
si._run = lambda argv, timeout, cwd=None, env=None: (1, "", "error connecting to /tmp/tmux-1/default (No such file or directory)")
assert si._room_roots() == set(), "tmux 서버가 없으면 산 방 0"
si._run = lambda argv, timeout, cwd=None, env=None: (1, "", "뭔가 이상함")
assert si._room_roots() is None, "tmux 가 그 밖의 이유로 실패하면 모름"
def run_raises(argv, timeout, cwd=None, env=None): raise OSError("tmux 없음")
si._run = run_raises
assert si._room_roots() is None
sess.unlink()

si._run = lambda argv, timeout, cwd=None, env=None: (0, "p10\nn/wt/b/sub\np11\nn/Users/x\n", "")
assert si._busy_cwds() == {Path("/wt/b/sub"), Path("/Users/x")}, "cwd 전부(프로세스 종류 무관)"
si._run = run_raises
assert si._busy_cwds() is None, "lsof 못 돌리면 모름"
si._run = lambda argv, timeout, cwd=None, env=None: (1, "", "lsof: 오류")
assert si._busy_cwds() is None, "lsof 가 아무것도 못 읽으면 모름"

# ── 파일 스캔은 캐시를 안 쓴다(refresh=True) ──
import marina_worktree_gc as wgc
seen_scan = []
def fake_latest(root, refresh=False):
    seen_scan.append((str(root), refresh))
    return 123
orig_latest = wgc.latest_file_mtime
wgc.latest_file_mtime = fake_latest
try:
    assert si._file_ts(Path("/wt/q")) == 123.0
finally:
    wgc.latest_file_mtime = orig_latest
assert seen_scan == [("/wt/q", True)], seen_scan

# ── 판정 ──
R = {n: Path(f"/wt/{n}") for n in "abcdefghijklmno"}
ROOTS = list(R.values())
STACK = {  # root → (compose 프로젝트, 도커 호스트)
    R["a"]: ("p-a", ""), R["b"]: ("p-b", ""), R["c"]: ("p-c", ""), R["d"]: ("p-d", ""), R["e"]: ("p-e", ""),
    R["f"]: ("p-f", ""), R["g"]: ("p-g", "ssh://box"), R["h"]: ("p-h", "ssh://box"),
    R["i"]: ("p-i", "ssh://down"), R["j"]: ("p-j", ""), R["k"]: ("p-k", ""), R["l"]: ("p-l", ""),
    R["m"]: ("p-m", ""), R["n"]: ("p-n", ""), R["o"]: ("p-o", ""),
}
def up(root, start): return (start, {str(root)})
RUNNING = {  # 도커 호스트 → {프로젝트: (시작 시각, working_dir 들)}
    "": {"p-a": up(R["a"], NOW - 5 * H), "p-b": up(R["b"], NOW - 5 * H), "p-c": up(R["c"], NOW - 5 * H),
         "p-d": up(R["d"], NOW - 10 * M), "p-e": up(R["e"], NOW - 5 * H), "p-f": up(R["f"], NOW - 5 * H),
         "p-j": up(R["j"], NOW - 5 * H), "p-k": up(R["k"], NOW - 5 * H),
         "p-l": (NOW - 5 * H, {"/somebody/else/l"}),            # 같은 이름이지만 다른 사람의 working_dir
         "p-m": up(R["m"], 0.0),                                # 시작 시각을 못 읽음
         "p-n": up(R["n"], NOW - 5 * H), "p-o": up(R["o"], NOW - 5 * H)},
    "ssh://box": {"p-g": up(R["g"], NOW - 5 * H), "p-h": up(R["h"], NOW - 5 * H)},
    "ssh://down": None,
}
LASTCMD = {R["c"]: NOW - 10 * M}
GIT = {R["e"]: NOW - 20 * M}
FILES = {R["b"]: NOW - 6 * H, R["f"]: NOW - 40 * M, R["g"]: NOW - 45 * M, R["h"]: NOW - 45 * M, R["k"]: NOW - 3 * H, R["o"]: NOW - 4 * H}
file_scans = []
si._list_roots = lambda: ROOTS
si._stack_of = lambda r: STACK[r]
si._is_source = lambda r: r == R["j"]
si._room_roots = lambda: {Path("/wt/a")}                 # 방이 살아 있는 워크트리
BUSY = {"cwds": set()}
si._busy_cwds = lambda: BUSY["cwds"]
si._last_command_ts = lambda r: LASTCMD.get(r, 0.0)
si._git_ts = lambda r: GIT.get(r, 0.0)
def file_ts(r):
    file_scans.append(r)
    return FILES.get(r, 0.0)                              # n 은 0 = 스캔이 아무것도 못 읽음
si._file_ts = file_ts
si.running_stacks = lambda hosts: {h: RUNNING[h] for h in hosts}
MEM = {"ssh://box": 12}                                   # 박스 여유 12% — 압박
mem_calls = []
def mem_pct(host):
    mem_calls.append(host)
    return MEM.get(host)
si._mem_pct = mem_pct

def run_plan():
    return {p["root"]: p for p in si.plan(dgc.load_policy(), NOW)}
def verdict(n): return plan[str(R[n])]
plan = run_plan()
assert verdict("a")["action"] == "keep" and "방" in verdict("a")["why"], verdict("a")
assert verdict("b")["action"] == "stop", "활동 신호가 5시간 전 스택 시작뿐이면 내린다"
assert verdict("b")["lastSource"] == "stack-start" and round(verdict("b")["idleMin"]) == 300, verdict("b")
assert verdict("c")["action"] == "keep" and verdict("c")["lastSource"] == "marina-command", "10분 전 marina 명령"
assert verdict("d")["action"] == "keep" and verdict("d")["lastSource"] == "stack-start", "10분 전에 띄운 스택"
assert verdict("e")["action"] == "keep" and verdict("e")["lastSource"] == "git", "20분 전 커밋·인덱스"
assert verdict("f")["action"] == "keep" and verdict("f")["lastSource"] == "file", "40분 전 파일 수정(스캔으로 발견)"
assert R["c"] not in file_scans and R["e"] not in file_scans and R["d"] not in file_scans, "싼 신호로 활성이면 파일 스캔을 안 한다"
assert R["a"] not in file_scans, "방 살아 있으면 아무것도 안 본다"
assert verdict("g")["action"] == "stop" and verdict("g")["limitMin"] == 30 and verdict("g")["pressure"] == 12, "압박 박스: 45분 쉼 > 30분"
assert mem_calls.count("ssh://box") == 1, ("박스 메모리는 호스트당 한 번만", mem_calls)
assert verdict("i")["action"] == "keep" and "조회" in verdict("i")["why"], "박스가 안 닿으면(모름) 안 내린다"
assert verdict("j")["action"] == "keep" and "메인" in verdict("j")["why"], "원본 체크아웃은 안 건드린다"
assert verdict("k")["action"] == "stop" and verdict("k")["lastSource"] == "file" and round(verdict("k")["idleMin"]) == 180, verdict("k")
assert str(R["l"]) not in plan, "working_dir 가 다른 스택(남의 스택)은 이 워크트리 것으로 안 센다"
assert verdict("m")["action"] == "keep" and "시작" in verdict("m")["why"], "스택 시작 시각을 못 읽으면 유지"
assert verdict("n")["action"] == "keep" and "mtime" in verdict("n")["why"], "파일 스캔이 아무것도 못 읽으면(0) 유지 — 5시간 쉰 것처럼 보여도"
assert verdict("o")["action"] == "stop" and round(verdict("o")["idleMin"]) == 240

MEM["ssh://box"] = 55
plan = run_plan()
assert verdict("h")["action"] == "keep" and verdict("h")["limitMin"] == 120, "여유 있는 박스는 2시간 기준: 45분 쉼은 유지"
MEM["ssh://box"] = None
plan = run_plan()
assert verdict("h")["action"] == "keep" and verdict("h")["limitMin"] == 120, "메모리를 못 읽으면 압박으로 치지 않는다"
MEM["ssh://box"] = 12

# 모르면 아무것도 안 내린다 — 방 기록 / 프로세스 조회 실패
si._room_roots = lambda: None
plan = run_plan()
assert plan and all(p["action"] == "keep" for p in plan.values()), "방 상태를 모르면 아무것도 안 내린다"
si._room_roots = lambda: {Path("/wt/a")}
BUSY["cwds"] = None
plan = run_plan()
assert plan and all(p["action"] == "keep" for p in plan.values()), "프로세스 조회가 실패하면 아무것도 안 내린다"
# 그 워크트리 아래(서브폴더 포함)에서 아무 프로세스든 cwd 를 쥐고 있으면 활동 중
BUSY["cwds"] = {Path("/wt/b/packages/web"), Path("/elsewhere")}
plan = run_plan()
assert verdict("b")["action"] == "keep" and "프로세스" in verdict("b")["why"], verdict("b")
assert verdict("o")["action"] == "stop", "남의 프로세스는 상관없다"
BUSY["cwds"] = set()
plan = run_plan()
assert verdict("b")["action"] == "stop"

# 꺼짐(0)이면 계획이 비어 있다
dgc.set_policy("stack_idle_minutes", "0")
assert si.plan(dgc.load_policy(), NOW) == [], "stack_idle_minutes=0 이면 판정 안 함"
dgc.set_policy("stack_idle_minutes", "120")

# ── tick: 기록된 데몬만, 근거를 먼저 로그에 남기고 내린다 ──
stopped = []
def stop_fn(root):
    last = dgc.LOG_FILE.read_text().splitlines()[-1]
    assert str(root) in last and "stack" in last and "stopping" in last, ("내리기 전에 근거 로그가 먼저", last)
    stopped.append(str(root))
    return 0 if root != R["k"] else 1
assert si.tick(3900, now=NOW, primary=False, stop_fn=stop_fn) == "skipped:not-primary" and not stopped
dgc.set_policy("enabled", "false")
assert si.tick(3900, now=NOW, primary=True, stop_fn=stop_fn) == "skipped:off" and not stopped
dgc.set_policy("enabled", "true")
r = si.tick(3900, now=NOW, primary=True, stop_fn=stop_fn)
assert sorted(stopped) == sorted(str(R[n]) for n in "bghko"), stopped
assert r == "ran:4/5", r
log = dgc.LOG_FILE.read_text()
assert "idle=300m" in log and "limit=120m" in log and "last=stack-start" in log, log
assert "pressure=12%" in log and "limit=30m" in log, "압박 박스 근거"
assert "stopped" in log and "FAILED" in log, "성공·실패 결과도 남긴다"

# 한 번 내리면 다음 틱엔 도는 스택이 아니라 대상이 아니다
stopped.clear()
for n in "bghko":
    for host in ("", "ssh://box"):
        RUNNING[host].pop(STACK[R[n]][0], None)
assert si.tick(3900, now=NOW + 600, primary=True, stop_fn=stop_fn) == "ran:0/0" and not stopped

# ── 내리기 명령: marina stop --all 과 같은 경로, 프로세스 그룹째 정리, ROOT 환경 제거 ──
seen = {}
def fake_run_stop(argv, timeout, cwd=None, env=None):
    seen.update(argv=argv, timeout=timeout, cwd=cwd, env=env)
    return 0, "", ""
si._run = fake_run_stop
import os
os.environ["ROOT"] = "/some/other/root"
rc = si._stop_stack(Path("/wt/b"))
assert rc == 0 and seen["argv"][0].endswith("marina-entrypoint.sh") and seen["argv"][1:] == ["stop", "--all"], seen
assert seen["cwd"] == "/wt/b" and seen["timeout"] >= 120, seen
assert "ROOT" not in seen["env"], "부모 환경의 ROOT 가 stop 대상을 바꾸면 안 된다"

# ── _run: 타임아웃이면 프로세스 그룹째 죽인다(자식 sleep 까지) ──
import importlib, subprocess, time
importlib.reload(si)
t0 = time.time()
try:
    si._run(["bash", "-c", "sleep 30 & echo $! > " + str(si.MARINA_HOME / "child.pid") + "; wait"], 1)
    raise SystemExit("FAIL: 타임아웃이 안 났다")
except subprocess.TimeoutExpired:
    pass
assert time.time() - t0 < 10
time.sleep(0.3)
child = int((si.MARINA_HOME / "child.pid").read_text())
try:
    os.kill(child, 0)
    raise SystemExit("FAIL: 자식이 살아 있다")
except ProcessLookupError:
    pass

# ── CLI dry-run: 읽기만, 꺼짐 표시, 모르는 인자는 오류 ──
import marina_docker_gc_cli as cli
import io, contextlib
si._room_roots = lambda: {Path("/wt/a")}
si._busy_cwds = lambda: set()
si._list_roots = lambda: ROOTS
si._stack_of = lambda r: STACK[r]
si._is_source = lambda r: r == R["j"]
si._last_command_ts = lambda r: LASTCMD.get(r, 0.0)
si._git_ts = lambda r: GIT.get(r, 0.0)
si._file_ts = lambda r: FILES.get(r, 0.0)
si._mem_pct = lambda host: MEM.get(host)
RUNNING["ssh://box"]["p-g"] = up(R["g"], NOW - 5 * H)
RUNNING[""]["p-b"] = up(R["b"], NOW - 5 * H)
si.running_stacks = lambda hosts: {h: RUNNING.get(h) for h in hosts}
si._now = lambda: NOW
stopped.clear()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["stacks"])
out = buf.getvalue()
assert rc == 0 and "내림" in out and str(R["b"]) in out and "유지" in out, out
assert not stopped, "dry-run 은 아무것도 안 내린다"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["stacks", "--json"])
data = json.loads(buf.getvalue())
assert any(p["root"] == str(R["b"]) and p["action"] == "stop" for p in data["plan"]), data
err = io.StringIO()
with contextlib.redirect_stderr(err):
    rc = cli.main(["stacks", "--nope"])
assert rc == 2 and "--nope" in err.getvalue(), "모르는 인자는 오류"
dgc.set_policy("stack_idle_minutes", "0")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["stacks"])
first = buf.getvalue().splitlines()[0]
assert rc == 0 and "꺼" in first and "stack_idle_minutes" in first, ("정책이 꺼져 있으면 맨 위에 표시", buf.getvalue())
dgc.set_policy("stack_idle_minutes", "120")
dgc.set_policy("enabled", "false")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["stacks"])
assert "enabled" in buf.getvalue().splitlines()[0], buf.getvalue()
dgc.set_policy("enabled", "true")
print("PASS python")
PY

# ── marina 명령을 칠 때마다 그 워크트리 세션 폴더에 last-command 를 남긴다(활동 신호) ──
TMP="$(mktemp -d)"; trap 'rm -rf "${TMP:?}"' EXIT
export MARINA_HOME="$TMP/home"
export MARINA_GATEWAY=off
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  "compose version --short") echo "2.40.3" ;;
  *"config --format json"*) echo '{"services":{"web":{"image":"nginx"}}}' ;;
  *"ps --format json"*) echo '[]' ;;
  *) exit 0 ;;
esac
EOF
chmod +x "$TMP/bin/docker"
P="$TMP/proj"; mkdir -p "$P"; P="$(cd "$P" && pwd -P)"
printf 'services:\n  web:\n    image: nginx\n' > "$P/docker-compose.yml"
SH="$HERE/../scripts/marina.sh"
PATH="$TMP/bin:$PATH" bash "$SH" project add "$P" --compose "$P/docker-compose.yml" >/dev/null
SD="$P/.workspace/marina/main"
[[ ! -e "$SD/last-command" ]] || { echo "FAIL: 명령 전에 last-command 가 있다"; exit 1; }
(cd "$P" && PATH="$TMP/bin:$PATH" bash "$SH" status >/dev/null 2>&1 || true)
[[ ! -e "$SD/last-command" ]] || { echo "FAIL: status(폴링) 가 활동으로 잡혔다"; exit 1; }
(cd "$P" && PATH="$TMP/bin:$PATH" bash "$SH" start --all >/dev/null 2>&1 || true)
[[ -f "$SD/last-command" ]] || { echo "FAIL: marina start 가 last-command 를 안 남겼다"; ls -la "$SD" 2>&1; exit 1; }
echo "PASS test-stack-idle"
