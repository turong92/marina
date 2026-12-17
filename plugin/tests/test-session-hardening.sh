#!/usr/bin/env bash
# marina session — 최종 리뷰가 잡은 결함 재발 방지.
#  C1 데몬 PATH(/usr/bin:/bin)에도 tmux 를 찾는다(못 찾으면 워크트리를 지워도 claude 가 계속 돈다)
#  I1 DM 허용 목록은 비운다(같은 봇을 쓰는 모든 세션이 DM 을 동시에 받는다)
#  I2 Stop 훅은 실패해도 exit 0(버전 캐시가 지워지면 exit 2 로 claude 종료를 막는다), start 가 설정을 다시 쓴다
#  I3 Discord 응답 대기 중 타임아웃도 SessionError, 정리는 끝까지 간다
#  I4 첫 실행(카테고리 없음)에도 토큰을 워크트리 만들기 전에 확인한다
#  I5 SSH_AUTH_SOCK 은 넘긴다(채널 세션에서 git push)
#  끝 블록: 자동 GC 로 폴더만 지워진 방은 채널을 남기고 보관(표식 worktree-archive/<sha1>.json) — reconcile_gone 의 보관 분기
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }

# I4 — 잘못된 토큰이면 워크트리도 안 만든다(카테고리 ID 가 아직 없는 첫 실행)
cp "$MARINA_HOME/token.env" "$TMPROOT/token.bak"; printf 'DISCORD_BOT_TOKEN=wrong\n' > "$MARINA_HOME/token.env"
out="$(msess new proj feat/early --no-start 2>&1)" && fail "잘못된 토큰이 성공함"
echo "$out" | grep -q "401" || fail "401 안내 없음: $out"
[ ! -e "$SRC/.claude/worktrees/feat-early" ] || fail "토큰 확인 전에 워크트리를 만듦"
cp "$TMPROOT/token.bak" "$MARINA_HOME/token.env"

export SSH_AUTH_SOCK="$TMPROOT/agent.sock"
msess new proj feat/one --no-start >/dev/null 2>&1 || fail "new"
for _ in $(seq 50); do ls "$FAKE_OUT"/*/argv >/dev/null 2>&1 && break; sleep 0.1; done

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$FAKE_OUT" "$TMPROOT" <<'PY'
import json, os, socket, subprocess, sys, threading
from pathlib import Path
import marina_session as ms
out, tmp = Path(sys.argv[1]), Path(sys.argv[2])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
rec = ms.find_session("proj/feat/one")
sd = Path(rec["stateDir"])

# I1
acc = json.loads((sd / "access.json").read_text())
check(acc["allowFrom"] == [], f"DM 허용 목록은 비어야 함: {acc['allowFrom']}")
check(acc["groups"][rec["channelId"]]["allowFrom"] == ["U1"], "채널 허용자는 유지")

# I5
call = sorted((p for p in out.iterdir() if (p / "env").exists()), key=lambda p: p.stat().st_mtime)[-1]
env = dict(l.split("=", 1) for l in (call / "env").read_text().splitlines() if "=" in l)
check(env.get("SSH_AUTH_SOCK") == str(tmp / "agent.sock"), "SSH_AUTH_SOCK 전달")

# I2 — 훅 명령은 실패해도 0, start 가 설정을 다시 쓴다
cmd = json.loads((sd / "settings.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
broken = cmd.replace("marina_session.py", "no_such_file.py")
check(subprocess.run(["/bin/sh", "-c", broken], input="{}", text=True, capture_output=True).returncode == 0,
      f"훅 대상 파일이 사라져도 exit 0 이어야 함: {cmd}")
ms.tmux_stop(rec["tmux"]); (sd / "settings.json").unlink()
started, failed = ms.cmd_start("proj/feat/one")
check(started and (sd / "settings.json").exists(), f"start 가 settings.json 을 다시 씀: {started} {failed}")

# C1 — 데몬 PATH 에서도 tmux 를 찾는다
real_path = os.environ["PATH"]
os.environ["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
check(ms.tmux_alive(rec["tmux"]), "데몬 PATH 에서 살아 있는 세션을 못 봄")
check(ms.has_live_session(Path(rec["root"])), "데몬 PATH 에서 has_live_session False")
ms.tmux_stop(rec["tmux"])
os.environ["PATH"] = real_path
check(not ms.tmux_alive(rec["tmux"]), "데몬 PATH 에서 tmux_stop 이 못 끔")

# I3 — 연결은 받지만 응답이 없는 서버: 타임아웃도 SessionError, teardown 은 끝까지
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
os.environ["MARINA_DISCORD_API"] = f"http://127.0.0.1:{srv.getsockname()[1]}"
os.environ["MARINA_DISCORD_TIMEOUT"] = "0.5"
try:
    ms.Discord("test-token").list_channels("G1"); check(False, "응답 없음이 성공함")
except ms.SessionError as exc:
    check("Discord" in str(exc), f"타임아웃 안내: {exc}")
except Exception as exc:
    check(False, f"타임아웃이 SessionError 가 아님: {type(exc).__name__}: {exc}")
warnings = ms.teardown(rec)
check(any("채널 삭제 실패" in w for w in warnings), f"채널 삭제 실패가 경고로: {warnings}")
check(not sd.exists(), "Discord 가 죽어도 상태 폴더는 지움")
check(ms.load_sessions() == [], "Discord 가 죽어도 기록은 지움")
srv.close()

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
# ── 자동 GC 로 폴더만 지워진 방은 보관(스펙 ②) — 표식($MARINA_HOME/worktree-archive/)이 있으면 teardown 대신 보관:
#    채널·상태 폴더·기록 유지, 레코드 archived, 토픽 📦. 보관 방은 시간이 지나도 안 지움. 표식 없으면 지금처럼 2분 뒤 삭제.
msess new proj feat/c --no-start >/dev/null 2>&1 || fail "new c"
msess new proj feat/d --no-start >/dev/null 2>&1 || fail "new d"
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$SRC" "$FD" <<'PY'
import json, os, sys, time
from pathlib import Path
src, fd = Path(sys.argv[1]), Path(sys.argv[2])
import marina_session as ms
import marina_lifecycle
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
marina_lifecycle.stop_all = lambda root: {"stoppedAll": True}
marina_lifecycle.cleanup_session = lambda root: {"removed": ""}
marina_lifecycle.bootout_session_dashboard = lambda sid: None

import hashlib
marks_dir = ms.marina_home() / "worktree-archive"
def mark_file(root):
    return marks_dir / (hashlib.sha1(os.path.realpath(str(root)).encode()).hexdigest() + ".json")
def write_marks(roots):
    marks_dir.mkdir(parents=True, exist_ok=True)
    for r, v in roots.items():
        mark_file(r).write_text(json.dumps(dict(v, root=os.path.realpath(r))))
def marks():
    return {json.loads(f.read_text())["root"] for f in marks_dir.glob("*.json")} if marks_dir.exists() else set()
def log():
    return (fd / "log.jsonl").read_text()
def topic_of(cid):
    return ms.Discord(ms.read_token(ms.load_config()))._req("GET", f"/channels/{cid}").get("topic") or ""

a = ms.find_session("proj/feat/c"); b = ms.find_session("proj/feat/d")
ra, rb = Path(a["root"]), Path(b["root"])
t = time.time()

# 1) 표식 있는 root 가 사라지면 — 채널은 남기고 보관
write_marks({
    os.path.realpath(str(ra)): {"branch": "claude/feat-a", "head": "abc123", "backup": "backup/feat-a", "at": int(t) - 5, "reason": "auto-gc"},
    "/nowhere/chat-room": {"branch": None, "head": "d", "backup": None, "at": int(t) - 8 * 86400, "reason": "auto-gc"},      # 8일 묵은 남의 것
    "/nowhere/fresh": {"branch": None, "head": "e", "backup": None, "at": int(t) - 86400, "reason": "auto-gc"},             # 하루 된 남의 것
})
marina_lifecycle.remove_worktree(ra, force=True, keep_images=True)
check(not ra.exists(), "force 삭제")
sd_a = Path(a["stateDir"]); sd_a.mkdir(parents=True, exist_ok=True)
check(ms.reconcile_gone(t) == [], "보관은 teardown 목록(done)에 안 든다")
rec = next((s for s in ms.load_sessions() if s.get("task") == "feat/c"), None)
check(rec is not None, "기록이 남는다")
arch = (rec or {}).get("archived") or {}
check(arch.get("branch") == "claude/feat-a" and arch.get("head") == "abc123" and arch.get("backup") == "backup/feat-a" and arch.get("at"),
      f"archived 에 branch·head·backup·at: {arch}")
check(rec and "goneSince" not in rec, "goneSince 는 지운다")
check(f'"DELETE", "p": "/channels/{a["channelId"]}"' not in log(), "채널 삭제 없음")
check(topic_of(a["channelId"]).startswith("📦 보관됨 · "), f"토픽에 📦: {topic_of(a['channelId'])!r}")
check(sd_a.is_dir(), "상태 폴더 남음")
check(os.path.realpath(str(ra)) not in marks(), "표식 파일 제거")
check("/nowhere/chat-room" not in marks(), "7일 넘은 맞는 방 없는 표식은 청소")
check("/nowhere/fresh" in marks(), "하루 된 표식은 둔다")

# 2) 시간이 한참 지나 여러 번 돌려도 보관 방은 안 지운다(가장 중요한 회귀)
for dt in (60, 121, 400, 86400, 10 * 86400):
    ms.reconcile_gone(t + dt)
check(f'"DELETE", "p": "/channels/{a["channelId"]}"' not in log(), "시간이 지나도 채널 삭제 없음")
rec = next((s for s in ms.load_sessions() if s.get("task") == "feat/c"), None)
check(rec is not None and rec.get("archived"), "시간이 지나도 보관 방 기록 유지")
check(sd_a.is_dir(), "시간이 지나도 상태 폴더 유지")
_saves = []; _orig_save = ms.save_sessions
ms.save_sessions = lambda items: (_saves.append(1), _orig_save(items))
ms.reconcile_gone(t + 12 * 86400)
ms.save_sessions = _orig_save
check(not _saves, "보관 방만 있으면 reconcile 이 sessions.json 을 다시 쓰지 않는다(I2)")
n_patch = log().count('"m": "PATCH"')
ms.reconcile_gone(t + 11 * 86400)
check(log().count('"m": "PATCH"') == n_patch, "이미 보관된 방의 토픽을 다시 쓰지 않는다")

# 깨진 표식 파일은 건너뛰고 지우지 않는다
broken = mark_file(rb); broken.write_text("{nope")
marina_lifecycle.remove_worktree(rb, force=True, keep_images=True)
ms.reconcile_gone(time.time())
check(broken.exists() and ms.find_session("proj/feat/d").get("goneSince"), "깨진 표식은 무시(표식 없는 소멸로 취급), 파일은 남김")
broken.unlink()
# 3) 표식 없는 소멸은 지금처럼 2분 유예 뒤 채널까지
marina_lifecycle.remove_worktree(rb, force=True, keep_images=True)
t2 = time.time()
ms.reconcile_gone(t2)
check(ms.reconcile_gone(t2 + 1) == [], "b 처음 본 순간엔 정리 안 함")
check(ms.reconcile_gone(t2 + 121) == ["proj/feat/d"], "표식 없으면 2분 뒤 정리")
check(f'"DELETE", "p": "/channels/{b["channelId"]}"' in log(), "b 채널 삭제")
check(all(s.get("task") != "feat/d" for s in ms.load_sessions()), "b 기록 삭제")

# 4) rm 은 보관 방도 채널까지 지운다(사람이 명시 삭제)
check(ms.main(["rm", "proj/feat/c"]) == 0, "rm")
check(f'"DELETE", "p": "/channels/{a["channelId"]}"' in log(), "rm → 보관 방 채널 삭제")

# 5) 토픽 접두 — 📦 와 🔑 가 같이 있어도 어느 쪽이 써도 같은 순서
c = ms.compose_topic
check(c("방 설명", archived=True) == "📦 보관됨 · 방 설명", "보관 접두")
check(c("📦 보관됨 · 방 설명", archived=False) == "방 설명", "보관 접두 뗌")
check(c("📦 보관됨 ·", archived=False) == "", "끝 공백 잘린 보관 접두도 뗌")
check(c("🔑 B · 방 설명", archived=True) == "📦 보관됨 · 🔑 B · 방 설명", "🔑 앞에 📦")
check(c("📦 보관됨 · 방 설명", account="B") == "📦 보관됨 · 🔑 B · 방 설명", "account_tick 이 써도 📦 가 앞")
check(c("📦 보관됨 · 🔑 B · 방 설명", account="C") == "📦 보관됨 · 🔑 C · 방 설명", "계정 글자만 바뀜")
check(c("📦 보관됨 · 🔑 B · 방 설명", account="") == "📦 보관됨 · 방 설명", "계정 표시 뗌")
check(c("📦 보관됨 · 🔑 B · 방 설명", archived=False) == "🔑 B · 방 설명", "보관만 뗌")
check(c(c("방", archived=True), archived=True) == "📦 보관됨 · 방", "두 번 붙여도 한 번")
check(len(c("x" * 2000, archived=True)) <= 1024, "1024 자 한도")
import marina_discord_bot as mb
check(mb._TOPIC_ACCOUNT.pattern == ms.TOPIC_ACCOUNT.pattern, "계정 접두 정규식은 하나")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
# ── 보관된 방에 말을 걸면 같은 경로에 작업 폴더를 되살려 띄운다(스펙 ② 되살리기) — cmd_start 가 모든 깨우기의 길목
msess new proj feat/e --no-start >/dev/null 2>&1 || fail "new e"
msess new proj feat/f --no-start >/dev/null 2>&1 || fail "new f"
msess new proj feat/g --no-start >/dev/null 2>&1 || fail "new g"
msess new proj feat/h --no-start >/dev/null 2>&1 || fail "new h"
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$SRC" "$FD" "$FAKE_OUT" <<'PY'
import subprocess, sys, time, uuid
from pathlib import Path
src, fd, fake_out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
import marina_session as ms
import marina_lifecycle
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
marina_lifecycle.stop_all = lambda root: {"stoppedAll": True}
marina_lifecycle.cleanup_session = lambda root: {"removed": ""}
marina_lifecycle.bootout_session_dashboard = lambda sid: None
def git(*a, cwd=src):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True).stdout.strip()
def log():
    return (fd / "log.jsonl").read_text()
def archive(task, drop_branch=False, head=None, branch=None, sid=None):
    """방을 만든 상태에서 커밋 하나 → 보관(레코드에 archived, 폴더 삭제)."""
    s = ms.find_session(f"proj/{task}"); root = Path(s["root"])
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "--allow-empty", "-m", "work", cwd=root)
    h, br = git("rev-parse", "HEAD", cwd=root), git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    ms.tmux_stop(s["tmux"])
    marina_lifecycle.remove_worktree(root, force=True, keep_images=True)
    if drop_branch:
        git("branch", "-D", br)
    items = ms.load_sessions()
    for x in items:
        if x["task"] == task:
            x["archived"] = {"at": int(time.time()), "branch": branch if branch is not None else (None if drop_branch else br),
                             "head": head or h, "backup": None}
            if sid: x["sessionId"] = sid
    ms.save_sessions(items)
    return s, root, h, br

# 1) 브랜치가 있으면 그 브랜치로 — 같은 경로·HEAD 일치·첫 지시·이어받기·보관 표시 해제
sid = str(uuid.uuid4())
s, root, h, br = archive("feat/e", sid=sid)
check(not root.exists(), "보관: 폴더 없음")
tp = ms.transcript_path(root, sid); tp.parent.mkdir(parents=True, exist_ok=True); tp.write_text("{}\n")
ms.Discord(ms.read_token(ms.load_config()))._req("PATCH", f"/channels/{s['channelId']}", {"topic": ms.compose_topic("설명", archived=True)})
started, failed = ms.cmd_start("proj/feat/e", first="되살려서 이어 해줘")
check(started == ["proj/feat/e"] and not failed, f"되살려 띄움: {started} {failed}")
check(root.is_dir() and git("rev-parse", "HEAD", cwd=root) == h, "같은 경로에 HEAD 그대로")
rec = ms.find_session("proj/feat/e")
check("archived" not in rec, "archived 제거")
check(ms.Discord(ms.read_token(ms.load_config()))._req("GET", f"/channels/{s['channelId']}").get("topic") == "설명", "토픽 📦 빠짐")
import json as _j
check(any("되살리는 중" in str((_j.loads(l).get("b") or {}).get("content")) and _j.loads(l)["p"] == f"/channels/{s['channelId']}/messages"
          for l in log().splitlines()), "채널에 되살리는 중 글")
time.sleep(1)
argvs = [p.read_bytes().replace(b"\0", b" ").decode() for p in fake_out.glob("*/argv")]
check(any("되살려서 이어 해줘" in a and "--resume" in a for a in argvs), f"첫 지시 + --resume: {argvs[-1:]}")
ms.tmux_stop(rec["tmux"])

# 2) 브랜치가 지워졌으면 head sha 로 새 브랜치를 달아 복원
s, root, h, br = archive("feat/f", drop_branch=True)
started, failed = ms.cmd_start("proj/feat/f")
check(started == ["proj/feat/f"] and root.is_dir() and git("rev-parse", "HEAD", cwd=root) == h, f"head 로 복원: {started} {failed}")
check("archived" not in ms.find_session("proj/feat/f"), "복원 뒤 archived 제거")
ms.tmux_stop(ms.find_session("proj/feat/f")["tmux"])

# 4) start --all 은 보관된 방을 되살리지 않는다(I3), 서브레포 프로젝트는 안내 한 줄(I5), #상태 는 보관 방을 깨어날 방으로(I6)
s, root, h, br = archive("feat/h")
_n = []; _orig_restore = ms.restore_archived_worktree
ms.restore_archived_worktree = lambda r: (_n.append(1), _orig_restore(r))
ms.cmd_start("", all_=True)
check(not _n and not root.exists(), f"start --all 은 보관 방을 건너뜀: {_n}")
import marina_discord_bot as mb, marina_discord_wake as mw
mw.enabled = lambda cfg: True
row = next(r for r in mb.snapshot(full=False)["sessions"] if r["ref"] == "proj/feat/h")
check(row["wakeable"], f"보관 방은 깨어날 수 있는 방: {row}")
pj = ms.marina_home() / "projects.json"; _pj = pj.read_text()
d = _j.loads(_pj)
for e in d["projects"]: e["subrepos"] = ["svc"]
pj.write_text(_j.dumps(d))
ms.restore_archived_worktree = _orig_restore
started, failed = ms.cmd_start("proj/feat/h", first="go")
pj.write_text(_pj)
time.sleep(1)
argvs = [p.read_bytes().replace(b"\0", b" ").decode() for p in fake_out.glob("*/argv")]
check(started and any("루트만 되살렸다" in a and "go" in a for a in argvs), "서브레포 프로젝트는 첫 지시 앞에 안내")
check(any("루트만 되살렸다" in str((_j.loads(l).get("b") or {}).get("content")) for l in log().splitlines()), "채널 글에도 안내")
ms.tmux_stop(ms.find_session("proj/feat/h")["tmux"])

# 3) 복원이 안 되면(브랜치·head 모두 없음) archived 그대로 — 실패로 알리고 방은 안 지운다
s, root, h, br = archive("feat/g", drop_branch=True, head="0" * 40)
started, failed = ms.cmd_start("proj/feat/g")
check(not started and failed and not root.exists(), f"복원 실패는 실패로 보고: {started} {failed}")
rec = ms.find_session("proj/feat/g")
check(rec.get("archived") and f'"DELETE", "p": "/channels/{s["channelId"]}"' not in log(), "실패해도 보관 방은 그대로")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-session-hardening"
