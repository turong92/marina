#!/usr/bin/env bash
# 유휴 워크트리 판정 + 삭제 전 안전 가드 (marina_worktree_gc) + CLI `marina worktree gc`.
#
# 유휴 = 붙은 세션 0 + cwd 프로세스 0(기존 liveness 규칙) + 커밋·파일 mtime 모두 K일 초과.
# 가드 = (a) detached HEAD 임시 브랜치 (b) 서브레포의 원격에 없는 커밋 → 메인 클론 backup/ 브랜치
#        (c) 서브레포 밖 진짜 untracked/미커밋 → 대상 제외 + 사유.
# 진짜 git 저장소(+bare 원격)로 확인한다 — "원격에 없는 커밋"은 git 이 답해야 한다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 ~/.marina 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"
SH="$SCR/marina.sh"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

OLD="$(date -v-30d '+%Y-%m-%dT%H:%M:%S' 2>/dev/null || date -d '30 days ago' '+%Y-%m-%dT%H:%M:%S')"
export GIT_AUTHOR_DATE="$OLD" GIT_COMMITTER_DATE="$OLD"    # 모든 커밋은 30일 전(활성 워크트리만 나중에 최신 커밋)
gi() { mkdir -p "$1"; git -C "$1" init -q -b main; git -C "$1" config user.email t@t.invalid; git -C "$1" config user.name T; echo ok>"$1/r"; git -C "$1" add r; git -C "$1" commit -qm i; }

# 메인 클론: 루트 레포 + 중첩 서브레포 sub(원격 bare 있음, main 은 push 됨) — mdc-main 과 같은 구조
SRC="$TMP/proj"; gi "$SRC"
git init -q --bare "$TMP/remote-sub.git"
gi "$SRC/sub"; git -C "$SRC/sub" remote add origin "$TMP/remote-sub.git"; git -C "$SRC/sub" push -q -u origin main
printf 'node_modules/\n' > "$SRC/.gitignore"; git -C "$SRC" add .gitignore; git -C "$SRC" commit -qm ignore
mkdir -p "$SRC/.claude/worktrees"
mkwt() {   # 루트 detached 워크트리 + 서브레포 워크트리(브랜치 codex/<name>)
  git -C "$SRC" worktree add -q --detach "$SRC/.claude/worktrees/$1" HEAD
  git -C "$SRC/sub" worktree add -q -b "codex/$1" "$SRC/.claude/worktrees/$1/sub" main
}
mkwt wt-idle; mkwt wt-active; mkwt wt-untracked; mkwt wt-nested-dirty
# wt-idle: 루트에 detached 새 커밋(어느 ref 도 못 닿음) + 서브레포에 원격 없는 커밋
echo detached > "$SRC/.claude/worktrees/wt-idle/d.txt"; git -C "$SRC/.claude/worktrees/wt-idle" add d.txt; git -C "$SRC/.claude/worktrees/wt-idle" commit -qm detached-work
echo unpushed > "$SRC/.claude/worktrees/wt-idle/sub/u.txt"; git -C "$SRC/.claude/worktrees/wt-idle/sub" add u.txt; git -C "$SRC/.claude/worktrees/wt-idle/sub" commit -qm unpushed
# ignore 된 node_modules 의 최신 파일은 활동이 아니다
mkdir -p "$SRC/.claude/worktrees/wt-idle/node_modules"; echo x > "$SRC/.claude/worktrees/wt-idle/node_modules/fresh.js"
# wt-untracked: 서브레포 밖 진짜 untracked 파일
echo notes > "$SRC/.claude/worktrees/wt-untracked/notes.txt"
# wt-nested-dirty: 서브레포 안 미커밋 수정(remove 는 서브레포를 --force 로 지운다 — 잃는다)
echo dirty > "$SRC/.claude/worktrees/wt-nested-dirty/sub/r"
# wt-active: 최근 커밋
unset GIT_AUTHOR_DATE GIT_COMMITTER_DATE
echo now > "$SRC/.claude/worktrees/wt-active/n.txt"; git -C "$SRC/.claude/worktrees/wt-active" add n.txt; git -C "$SRC/.claude/worktrees/wt-active" commit -qm recent
# 파일 mtime 을 전부 30일 전으로(활성 워크트리 제외) — node_modules/fresh.js 만 지금
find "$SRC/.claude/worktrees" -path '*/wt-active' -prune -o -not -path '*/node_modules/*' -print0 | xargs -0 touch -t "$(date -v-30d '+%Y%m%d%H%M' 2>/dev/null || date -d '30 days ago' '+%Y%m%d%H%M')"

cat > "$MARINA_HOME/projects.json" <<JSON
{"projects":[{"id":"proj","root":"$SRC","subrepos":["sub"],"worktreeGlobs":[".claude/worktrees/*"],"kind":"compose","composeFile":"docker-compose.yml"}]}
JSON
mkdir -p "$MARINA_HOME/proj"; printf 'services: {}\n' > "$MARINA_HOME/proj/docker-compose.yml"

PYTHONPATH="$SCR" python3 - "$SRC" "$TMP" <<'PY'
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

src, tmp = Path(sys.argv[1]), Path(sys.argv[2])
import marina_sessions as ms
import marina_worktree_gc as gc
from marina_registry import discover_all_roots

ms._du_info = __import__("marina_worktrees")._du_info = lambda root, is_main, refresh: (10, {}, 20, {})     # du·docker 는 여기 관심사가 아니다
discover_all_roots(refresh=True)
W = lambda n: src / ".claude/worktrees" / n
def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True).stdout.strip()

fails = []
def check(cond, msg):
    if not cond:
        fails.append(msg)

# ── 판정 ──────────────────────────────────────────────────────────
info_idle = ms.worktree_info(W("wt-idle"), refresh=True)
v = gc.idle_verdict(W("wt-idle"), info_idle, [], set(), days=14)
check(v["gcIdle"] is True and v["gcIdleDays"] and v["gcIdleDays"] > 14, f"30일 전 커밋·mtime 이면 유휴여야 한다: {v}")
# node_modules(ignored)의 최신 파일은 활동으로 안 본다 — 위에서 이미 유휴로 판정됐다는 게 그 증거. 명시적으로도:
check(gc.latest_file_mtime(W("wt-idle"), refresh=True) < time.time() - 20 * 86400, "ignored 파일의 mtime 이 활동으로 잡혔다")
# ① 붙은 세션이 있으면 유휴 아님 (작업중/대기/차단·reachable), 끝난 세션은 무시
for agents in ([{"status": "working"}], [{"status": "waiting"}], [{"status": "completed", "reachable": True}]):
    v2 = gc.idle_verdict(W("wt-idle"), info_idle, agents, set(), days=14)
    check(v2["gcIdle"] is False and v2["gcAgents"] == 1, f"붙은 세션이 있으면 유휴가 아니다: {agents} → {v2}")
v3 = gc.idle_verdict(W("wt-idle"), info_idle, [{"status": "completed"}, {"status": "idle"}], set(), days=14)
check(v3["gcIdle"] is True and v3["gcAgents"] == 0, f"끝난/idle 트랜스크립트는 붙은 세션이 아니다: {v3}")
# ② cwd 프로세스 — 기존 liveness 규칙(root 자신·하위 = live, 부모·중첩 워크트리 = 아님)
v4 = gc.idle_verdict(W("wt-idle"), info_idle, [], {W("wt-idle") / "sub"}, days=14)
check(v4["gcIdle"] is False and v4["gcLiveProcess"], f"하위 폴더 cwd 프로세스가 있으면 유휴 아님: {v4}")
v5 = gc.idle_verdict(W("wt-idle"), info_idle, [], {src}, days=14)
check(v5["gcIdle"] is True, f"부모(main) cwd 는 이 워크트리의 프로세스가 아니다: {v5}")
# ③ 최근 커밋이면 활성(스캔 없이)
v6 = gc.idle_verdict(W("wt-active"), ms.worktree_info(W("wt-active"), refresh=True), [], set(), days=14)
check(v6["gcIdle"] is False and v6["gcIdleDays"] < 1, f"최근 커밋 워크트리가 유휴로 잡혔다: {v6}")
# 커밋은 옛날인데 파일만 최근 수정 → 활성(둘 다 넘겨야 유휴)
(W("wt-nested-dirty") / "touched.md").write_text("recent", encoding="utf-8")
v7 = gc.idle_verdict(W("wt-nested-dirty"), ms.worktree_info(W("wt-nested-dirty"), refresh=True), [], set(), days=14)
check(v7["gcIdle"] is False, f"파일 mtime 이 최근이면 유휴 아님: {v7}")
(W("wt-nested-dirty") / "touched.md").unlink(); gc._mtime_cache.clear()
# ④ git 잠금(분리 A) — 쓰는 중이라는 표준 신호. Discord 세션이 잠근 건 정리 안 하고, 죽은 Claude 가 남긴 잠금은 무시
def lock(reason):
    subprocess.run(["git", "-C", str(src), "worktree", "lock", "--reason", reason, str(W("wt-idle"))], check=True)
def unlock():
    subprocess.run(["git", "-C", str(src), "worktree", "unlock", str(W("wt-idle"))], check=True)
# 잠든 방(잠금 주인 marina-session + 살아있는 에이전트·tmux 창 없음)은 잠금을 활동 신호로 안 친다 — 기한만 14일로 늘린다(형 2026-12-17)
lock("marina-session proj/x")
v8 = gc.idle_verdict(W("wt-idle"), info_idle, [], set(), days=7)
check(v8["gcIdle"] is True and v8.get("gcSleepingRoom") is True and "gcLocked" not in v8 and v8["gcDays"] == 14,
      f"30일 쉰 잠든 방은 유휴(기한 14일): {v8}")
v8b = gc.idle_verdict(W("wt-idle"), {**info_idle, "lastCommitTs": time.time() - 10 * 86400}, [], set(), days=7)
check(v8b["gcIdle"] is False and v8b.get("gcSleepingRoom") is True, f"10일 쉰 잠든 방은 7일은 넘었어도 14일 안 됐으니 유휴 아님: {v8b}")
v8c = gc.idle_verdict(W("wt-idle"), info_idle, [], {W("wt-idle")}, days=7)
check(v8c["gcIdle"] is False and not v8c.get("gcSleepingRoom"), f"살아있는 에이전트가 있으면 잠든 방이 아니다: {v8c}")
unlock(); lock("other-tool build 1")
v8d = gc.idle_verdict(W("wt-idle"), info_idle, [], set(), days=7)
check(v8d["gcIdle"] is False and "other-tool" in (v8d.get("gcLocked") or "") and not v8d.get("gcSleepingRoom"), f"다른 주인 잠금은 지금처럼 존중: {v8d}")
unlock(); lock("marina-session proj/x")
if shutil.which("tmux"):
    sock = f"marina-gc-test-{os.getpid()}"
    tm = lambda *a: subprocess.run(["tmux", "-L", sock, *a], capture_output=True, text=True)
    os.environ["MARINA_TMUX_SOCKET"] = sock
    try:
        tm("new-session", "-d", "-s", "t", "-c", str(W("wt-idle") / "sub"), "sleep 60")
        for _ in range(30):     # pane_current_path 는 창이 뜬 직후엔 비어 있을 수 있다
            if tm("list-panes", "-a", "-F", "#{pane_current_path}").stdout.strip(): break
            time.sleep(0.1)
        v8e = gc.idle_verdict(W("wt-idle"), info_idle, [], set(), days=7)
        check(v8e["gcIdle"] is False and not v8e.get("gcSleepingRoom") and v8e.get("gcLocked"), f"tmux 창이 그 폴더(하위)에 있으면 사용 중: {v8e}")
    finally:
        tm("kill-server")
    v8f = gc.idle_verdict(W("wt-idle"), info_idle, [], set(), days=7)
    check(v8f["gcIdle"] is True and v8f.get("gcSleepingRoom") is True, f"tmux 서버가 없으면 잠든 방: {v8f}")
    del os.environ["MARINA_TMUX_SOCKET"]
else:
    print("SKIP: tmux 없음 — tmux pane 사용 중 단언 생략")
unlock(); lock("claude session x (pid 999999 start y)")
v9 = gc.idle_verdict(W("wt-idle"), info_idle, [], set(), days=14)
check(v9["gcIdle"] is True, f"죽은 Claude 잠금은 무시: {v9}")
unlock()
gsrc = Path(gc.__file__).read_text()
check("marina_session" not in gsrc and "agents_payload" not in gsrc and "marina_sessions" not in gsrc,
      "GC 는 discord·대시보드 코드를 안 부른다")

# ── 가드 (dry) ─────────────────────────────────────────────────────
date = "20260914"
r = gc.guard_report(W("wt-idle"), apply=False, date=date)
check(r["eligible"] is True and r["reasons"] == [], f"wt-idle 은 적격이어야: {r}")
kinds = {(b.get("subrepo") or "root"): b for b in r["backups"]}
check(set(kinds) == {"root", "sub"}, f"루트 detached + 서브레포 미푸시 둘 다 계획돼야: {r['backups']}")
check(all(not b["created"] for b in r["backups"]), "dry 인데 created 가 True")
check(kinds["root"]["branch"] == f"backup/worktree-wt-idle-{date}", kinds["root"]["branch"])
check(not git(src, "branch", "--list", "backup/*"), "dry 인데 루트에 브랜치가 생겼다")
check(not git(src / "sub", "branch", "--list", "backup/*"), "dry 인데 서브레포에 브랜치가 생겼다")
# (c) untracked → 부적격 + 사유
r2 = gc.guard_report(W("wt-untracked"), apply=False, date=date)
check(r2["eligible"] is False and any("untracked" in x and "notes.txt" in x for x in r2["reasons"]), f"untracked 사유가 없다: {r2}")
# 서브레포 안 미커밋 → 부적격(--force 로 지워지면 잃는다)
r3 = gc.guard_report(W("wt-nested-dirty"), apply=False, date=date)
check(r3["eligible"] is False and any(x.startswith("sub:") for x in r3["reasons"]), f"서브레포 미커밋 사유가 없다: {r3}")
# 원격 확인 자체가 실패하면(git 락·타임아웃) "안전"이 아니라 "모름" — 제외 + 사유(fail-closed, 리뷰 지적)
_orig_unpushed = gc._unpushed_count
gc._unpushed_count = lambda repo: None
r_unknown = gc.guard_report(W("wt-idle"), apply=False, date=date)
check(r_unknown["eligible"] is False and any("원격 확인 불가" in x for x in r_unknown["reasons"]), f"원격 확인 실패를 안전으로 읽었다: {r_unknown}")
gc._unpushed_count = _orig_unpushed
# main 은 절대 대상 아님
check(gc.guard_report(src)["eligible"] is False, "원본 체크아웃이 적격으로 나왔다")

# ── 계획(gc_plan) — 유휴만, main 제외, 부적격은 사유와 함께 ─────────────
plan = {e["id"]: e for e in gc.gc_plan(days=14, apply=False, refresh=True)}
check(set(plan) == {"wt-idle", "wt-untracked", "wt-nested-dirty"}, f"유휴 목록: {sorted(plan)}")
check(plan["wt-idle"]["eligible"] and not plan["wt-untracked"]["eligible"] and not plan["wt-nested-dirty"]["eligible"], "적격 판정 불일치")
check(plan["wt-idle"]["diskMb"] == 10 and plan["wt-idle"]["imageMb"] == 20, f"용량이 계획에 안 실렸다: {plan['wt-idle']}")

# 서브레포 밖 tracked 수정(" M r" — porcelain 첫 레코드 앞 공백) → 미커밋 수정으로 분류
(W("wt-untracked") / "r").write_text("changed", encoding="utf-8")
mod, unt = gc._own_changes(W("wt-untracked"))
check(mod == ["r"] and unt == ["notes.txt"], f"_own_changes 분류 오류: {mod} {unt}")
_old = time.time() - 30 * 86400; os.utime(W("wt-untracked") / "r", (_old, _old)); gc._mtime_cache.clear()   # 방금 쓴 mtime 을 되돌린다(CLI 절이 유휴로 봐야)

# ── 가드 적용 ──────────────────────────────────────────────────────
head_root = git(W("wt-idle"), "rev-parse", "HEAD")
head_sub = git(W("wt-idle") / "sub", "rev-parse", "HEAD")
r = gc.guard_report(W("wt-idle"), apply=True, date=date)
check(all(b["created"] for b in r["backups"]) and r["eligible"], f"apply 결과: {r}")
check(git(src, "rev-parse", f"backup/worktree-wt-idle-{date}") == head_root, "루트 detached 커밋이 메인 클론 backup 브랜치에 없다")
check(git(src / "sub", "rev-parse", f"backup/worktree-wt-idle-{date}") == head_sub, "서브레포 미푸시 커밋이 메인 서브레포 backup 브랜치에 없다")
# 두 번째 적용(멱등) — 루트 detached 는 이제 backup 브랜치에서 닿으니 계획에서 빠지고,
# 서브레포는 여전히 원격에 없으니 다시 잡히되 같은 sha 의 같은 이름을 재사용(existed, created=False)
r_again = gc.guard_report(W("wt-idle"), apply=True, date=date)
again = {(b.get("subrepo") or "root"): b for b in r_again["backups"]}
check(set(again) == {"sub"}, f"두 번째 적용: 루트는 이미 보존됐으니 빠져야: {r_again}")
check(again["sub"]["branch"] == kinds["sub"]["branch"] and again["sub"]["existed"] and not again["sub"]["created"], f"서브레포 백업 멱등 아님: {again}")
check(len(git(src / "sub", "branch", "--list", "backup/*").split()) == 1, "백업 브랜치가 중복 생성됐다")
# 부적격(untracked)엔 백업을 만들지 않는다(가드는 삭제 전 단계 — 삭제 안 할 것에 브랜치를 남기지 않는다)
_old_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(_old))
subprocess.run(["git", "-C", str(W("wt-untracked") / "sub"), "commit", "-qm", "sub-unpushed", "--allow-empty"],
               env={**os.environ, "GIT_AUTHOR_DATE": _old_iso, "GIT_COMMITTER_DATE": _old_iso}, check=True)   # 30일 전 커밋(유휴 유지)
r4 = gc.guard_report(W("wt-untracked"), apply=True, date=date)
check(r4["backups"] and not any(b["created"] for b in r4["backups"]), f"부적격인데 백업을 만들었다: {r4}")

# ── gc_remove(auto) — 잠든 방은 잠금을 풀고 지우며 보관 표식을 남긴다. 수동 삭제는 표식 없음 ──
import json
import marina_lifecycle as lc
import marina_liveness as lv
real_remove_worktree = lc.remove_worktree     # 아래에서 스텁으로 덮기 전에 진짜를 붙잡는다(리뷰 C1: 스텁이 force 문제를 가렸다)
os.environ["MARINA_TMUX_SOCKET"] = f"marina-gc-test-none-{os.getpid()}"     # 실 tmux 서버와 섞이지 않게(서버 없음)
import hashlib
adir = gc.ARCHIVE_DIR
check(adir == Path(os.environ["MARINA_HOME"]) / "worktree-archive", f"표식 폴더 경로: {adir}")
mark_of = lambda r: adir / (hashlib.sha1(os.path.realpath(r).encode()).hexdigest() + ".json")
seen = {}
def fake_remove(root, force=False, volumes="all", root_guard=None):
    seen["locked"] = lv.worktree_lock(root)
    seen["force"] = force
    return {"root": {"removed": True}}
lc.remove_worktree = fake_remove
rw = W("wt-idle")
head_full = git(rw, "rev-parse", "HEAD")
real_root = os.path.realpath(rw)
lock_sleep = lambda: subprocess.run(["git", "-C", str(src), "worktree", "lock", "--reason", "marina-session proj/x", str(rw)], check=True)
adir.mkdir(parents=True, exist_ok=True)
other_mark = adir / "other.json"
other_mark.write_text(json.dumps({"root": "/other/gone", "branch": "x", "head": "a" * 40, "backup": None, "at": 1, "reason": "auto-gc"}))
lock_sleep()
res = gc.gc_remove([rw], days=7, volumes="cache", strict=True, auto=True)
check(res[0]["removed"] is True and seen["locked"] is None and seen["force"] is False, f"잠든 방은 삭제 직전 잠금을 풀고 force 없이 지운다: {res} {seen}")
ent = json.loads(mark_of(rw).read_text()) if mark_of(rw).exists() else None
check(ent and ent["root"] == real_root and ent["head"] == head_full and ent["branch"] is None and ent["reason"] == "auto-gc" and isinstance(ent["at"], int) and "backup" in ent,
      f"표식 항목: {ent}")
check(other_mark.exists(), "기존 다른 표식 파일은 보존")
# 삭제가 실패하면 표식 항목을 지운다
mark_of(rw).unlink()
lc.remove_worktree = lambda root, force=False, volumes="all", root_guard=None: {"root": {"error": "boom"}}
lock_sleep() if lv.worktree_lock(rw) is None else None
res = gc.gc_remove([rw], days=7, volumes="cache", strict=True, auto=True)
check(res[0]["removed"] is False and not mark_of(rw).exists() and other_mark.exists(), f"실패하면 그 표식만 거둔다: {res}")
# M6: 수동(auto=False)은 잠든 방을 아무것도 손대기 전에 건너뛴다(표식·백업·삭제 없음)
lc.remove_worktree = fake_remove
if lv.worktree_lock(rw) is not None: subprocess.run(["git", "-C", str(src), "worktree", "unlock", str(rw)], check=True)
lock_sleep()
seen.clear(); res = gc.gc_remove([rw], days=7, volumes="all", strict=False)
check(not seen and res[0]["removed"] is False and res[0]["backups"] == [] and not mark_of(rw).exists(), f"수동 삭제는 잠든 방을 건너뛴다: {res}")
# I1: 판정 뒤(삭제 직전) 방이 깨어났다 — live_agent_cwds 를 두 번째 호출부터 그 폴더로 바꿔 흉내 → 표식·잠금 해제·삭제 없이 건너뛴다
calls = []
real_live = lv.live_agent_cwds
def late_live(refresh=False):
    calls.append(1)
    return set() if len(calls) == 1 else {Path(real_root)}
lv.live_agent_cwds = late_live
seen.clear(); res = gc.gc_remove([rw], days=7, volumes="cache", strict=True, auto=True)
lv.live_agent_cwds = real_live
check(len(calls) >= 2 and not seen and res[0]["removed"] is False and not mark_of(rw).exists() and lv.worktree_lock(rw) is not None,
      f"판정 뒤 깨어난 잠든 방은 잠금·표식·삭제를 건드리지 않는다: {res} {seen}")
subprocess.run(["git", "-C", str(src), "worktree", "unlock", str(rw)], check=True)
subprocess.run(["git", "-C", str(src), "worktree", "lock", "--reason", "other-tool build 1", str(rw)], check=True)
seen.clear(); res = gc.gc_remove([rw], days=7, volumes="cache", strict=True, auto=True)
check(not seen and res[0]["removed"] is False and lv.worktree_lock(rw)["owner"] == "other-tool", f"다른 주인 잠금은 안 풀고 지우지도 않는다: {res}")
subprocess.run(["git", "-C", str(src), "worktree", "unlock", str(rw)], check=True)
# 마리나가 건 .workspace 심링크(판정에선 빠지는 마리나 자기 것)는 삭제 직전 치워야 force 없이 지워진다(2026-12-17 qwen-st-gemini-compare)
ws_target = Path(tmp_ws := os.path.join(os.environ["MARINA_HOME"], "ws-shared")); ws_target.mkdir(parents=True, exist_ok=True)
(rw / ".workspace").symlink_to(ws_target)
def ws_remove(root, force=False, volumes="all", root_guard=None):
    seen["ws"] = os.path.lexists(Path(root) / ".workspace")
    return {"root": {"removed": True}}
lc.remove_worktree = ws_remove
seen.clear(); res = gc.gc_remove([rw], days=7, volumes="cache", strict=True, auto=True)
check(res[0]["removed"] is True and seen.get("ws") is False and ws_target.is_dir(),
      f".workspace 심링크는 지우기 전에 치우고 링크 대상은 남긴다: {res} {seen}")

# ── 형(2026-12-17): 자동 삭제는 미커밋·untracked·다시 못 만드는 ignored 가 있어도 막지 않고 cleanup-archive 에 묶어 둔 뒤 지운다 ──
# 비자동(사람이 고를 때)은 그대로 막는다. 보관이 실패하면 지우지 않는다.
import tarfile
with open(src / ".git/info/exclude", "a") as fh:
    fh.write("tasks/\n")
wa = W("wt-arch")
subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(wa), "HEAD"], check=True)
(wa / "r").write_text("edited-by-me\n")                     # 미커밋 수정
(wa / "notes.txt").write_text("mine\n")                      # untracked
(wa / "tasks").mkdir(); (wa / "tasks/n.md").write_text("ignored note\n")   # 다시 못 만드는 ignored
(wa / "node_modules").mkdir(); (wa / "node_modules/x.js").write_text("regen\n")   # 다시 만들 수 있는 ignored — 보관 안 함
for p in [wa, *wa.rglob("*")]:
    os.utime(p, (_old, _old), follow_symlinks=False)
gc._mtime_cache.clear()
g_hand = gc.guard_report(wa, apply=False, strict=True)
check(g_hand["eligible"] is False, f"비자동 가드는 그대로 막아야: {g_hand}")
g_auto = gc.guard_report(wa, apply=False, strict=True, archive=True)
check(g_auto["eligible"] is True and g_auto.get("archive") == {"modified": ["r"], "untracked": ["notes.txt"], "ignored": ["tasks/"]},
      f"자동 가드는 막지 않고 보관 대상을 싣는다: {g_auto}")
reclaim_hook = []
lc.reclaim_worktree_docker = lambda root, volumes="all": ([h(root) for h in reclaim_hook], {"freedMb": 0, "errors": []})[1]   # docker 는 여기 관심사가 아니다 — 훅은 "회수로 걸리는 수 분" 흉내
lc._stop_all_if_any = lambda root: None
def real_remove(root, force=False, volumes="all", root_guard=None):     # 진짜 remove_worktree 를 그대로 탄다(리뷰 C1: 스텁이 force 문제를 가렸다)
    seen["force"] = force
    return real_remove_worktree(root, force=force, volumes=volumes, root_guard=root_guard)
lc.remove_worktree = real_remove
cdir = Path(os.environ["MARINA_HOME"]) / "cleanup-archive"
check(gc.CLEANUP_ARCHIVE_DIR == cdir, f"보관 폴더 경로: {gc.CLEANUP_ARCHIVE_DIR}")
seen.clear(); res = gc.gc_remove([wa], days=7, volumes="cache", strict=True)
check(res[0]["removed"] is False and wa.exists() and not cdir.exists(), f"비자동 삭제는 미커밋이 있으면 안 지우고 보관도 안 한다: {res}")
cdir.write_text("막힌 자리")                                    # 보관 폴더를 못 만들게 — 보관 실패
seen.clear(); res = gc.gc_remove([wa], days=7, volumes="cache", strict=True, auto=True)
check(res[0]["removed"] is False and wa.exists() and not seen and "보관 실패" in (res[0].get("reason") or ""),
      f"보관이 실패하면 지우지 않는다: {res} {seen}")
cdir.unlink()
seen.clear(); res = gc.gc_remove([wa], days=7, volumes="cache", strict=True, auto=True)
check(res[0]["removed"] is True and not wa.exists() and seen.get("force") is False, f"자동은 보관 뒤 실제 remove_worktree 로(force 없이) 지운다: {res} {seen}")
arch = Path(res[0].get("archived") or "/nonexistent")
check(arch.parent.parent.parent == cdir and arch.parent.parent.name.isdigit() and len(arch.parent.parent.name) == 8
      and arch.parent.name == "proj" and arch.name == "wt-arch", f"보관 경로 <날짜>/<projectId>/<폴더>: {arch}")
check("edited-by-me" in (arch / "diff.patch").read_text(), "diff.patch 에 미커밋 수정이 없다")
with tarfile.open(arch / "untracked.tgz") as tf:
    names = sorted(m.name for m in tf.getmembers() if m.isfile())
check(names == ["notes.txt", "tasks/n.md"], f"untracked.tgz 내용(regenerable 은 뺀다): {names}")
meta = json.loads((arch / "meta.json").read_text())
check(set(meta) == {"root", "branch", "head", "backup", "modified", "kept"} and meta["modified"] == ["r"]
      and meta["kept"] == ["notes.txt", "tasks/"] and meta["head"] == git(src, "rev-parse", "HEAD"), f"meta.json: {meta}")

# ══ 코드 리뷰 지적(2026-12-17) — 실제 remove_worktree 경로·중첩 레포·크기 상한·diff 옵션·순서 ══
def use_real_remove():
    lc.remove_worktree = real_remove_worktree
def age(w):
    for p in [w, *w.rglob("*")]:
        os.utime(p, (_old, _old), follow_symlinks=False)
    gc._mtime_cache.clear()
def mk_dirty(name):
    w = W(name)
    subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(w), "HEAD"], check=True)
    (w / "r").write_text(f"edited-{name}\n")
    (w / "notes.txt").write_text("mine\n")
    age(w)
    return w
auto_rm = lambda w: gc.gc_remove([w], days=7, volumes="cache", strict=True, auto=True)
use_real_remove()

# C1: 보관~삭제 사이(도커 회수 등 수 분)에 방이 열려 파일을 고치면, 보관에 없는 변경이라 지우지 않는다(force 가 미커밋 검사를 끄면 안 된다)
wc1 = mk_dirty("wt-c1")
reclaim_hook.append(lambda root: (Path(root) / "r").write_text("changed-after-archive\n"))
res = auto_rm(wc1)
check(res[0]["removed"] is False and wc1.exists() and (wc1 / "r").read_text() == "changed-after-archive\n",
      f"C1: 보관 뒤 바뀐 파일이 있으면 실제 remove_worktree 가 지우면 안 된다: {res}")
reclaim_hook.clear()
# 같은 경로에서 아무도 안 건드렸으면 지워지고 보관에 담겨 있다(실제 remove_worktree 로 끝까지)
wc2 = mk_dirty("wt-c2")
res = auto_rm(wc2)
check(res[0]["removed"] is True and not wc2.exists() and "edited-wt-c2" in (Path(res[0]["archived"]) / "diff.patch").read_text(),
      f"C1: 변화 없으면 실제 경로로 지워진다: {res}")
# 남의 잠금은 root_guard 로 미커밋 검사를 건너뛰어도 여전히 막는다
wc3 = W("wt-c3")
subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(wc3), "HEAD"], check=True)
subprocess.run(["git", "-C", str(src), "worktree", "lock", "--reason", "other-tool build 1", str(wc3)], check=True)
try:
    real_remove_worktree(wc3, root_guard=lambda last=True: None)
    c3 = "지웠다"
except Exception as exc:
    c3 = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
check(wc3.exists() and "잠김" in c3, f"C1: 남의 잠금 검사는 유지: {c3}")
subprocess.run(["git", "-C", str(src), "worktree", "unlock", str(wc3)], check=True)
# 서브레포 안 미커밋은 보관할 수 없다 — force 로 서브레포째 지우지 않는다
try:
    gc._archive_losable(W("wt-nested-dirty"), "proj", None, "h", None)
    c4 = "보관됐다"
except RuntimeError as exc:
    c4 = "raised"
check(c4 == "raised", f"C1: 서브레포 미커밋은 보관 불가여야: {c4}")
# 최종 리뷰 Minor: 서브레포의 status.showUntrackedFiles=no 설정이 untracked 를 가려도 보관 불가여야 한다(-unormal 로 설정을 덮는다)
wsu = W("wt-sub-untr")
subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(wsu), "HEAD"], check=True)
subprocess.run(["git", "-C", str(src / "sub"), "worktree", "add", "-q", "-b", "codex/wt-sub-untr", str(wsu / "sub"), "main"], check=True)
(wsu / "sub" / "only-untracked.txt").write_text("u\n")
subprocess.run(["git", "-C", str(wsu / "sub"), "config", "status.showUntrackedFiles", "no"], check=True)
try:
    gc._archive_losable(wsu, "proj", None, "h", None); c5s = False
except RuntimeError:
    c5s = True
subprocess.run(["git", "-C", str(wsu / "sub"), "config", "--unset", "status.showUntrackedFiles"], check=True)
check(c5s, "Minor: showUntrackedFiles=no 인 서브레포의 untracked 를 놓쳐 보관을 허용했다")

# C2: 어느 깊이·이름이든 status 에서 빠진 중첩 레포, gitlink 변경은 보관 불가(=지우지 않음)
wn = W("wt-c2n")
subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(wn), "HEAD"], check=True)
(wn / "apps").mkdir(); (wn / "apps/a.txt").write_text("a\n")
subprocess.run(["git", "-C", str(wn), "add", "apps/a.txt"], check=True)
subprocess.run(["git", "-C", str(wn), "commit", "-qm", "apps"], check=True)
def nested_repo(path):
    path.mkdir(parents=True)
    for a in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t.invalid"], ["config", "user.name", "T"]):
        subprocess.run(["git", "-C", str(path), *a], check=True)
    (path / "x").write_text("x"); subprocess.run(["git", "-C", str(path), "add", "x"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "i"], check=True)
def archive_raises(w):
    try:
        gc._archive_losable(w, "proj", None, "h", None); return False
    except RuntimeError:
        return True
nested_repo(wn / "apps/sub")
check(archive_raises(wn), "C2: apps/sub/.git (깊이 2 중첩 레포)가 보관에 안 걸렸다")
shutil.rmtree(wn / "apps/sub")
nested_repo(wn / ".hid")
check(archive_raises(wn), "C2: .hid/.git (점 이름 중첩 레포)가 보관에 안 걸렸다")
shutil.rmtree(wn / ".hid")
nested_repo(wn / "apps/sub2"); subprocess.run(["git", "-C", str(wn), "add", "apps/sub2"], check=True)   # gitlink(160000) 추가
check(archive_raises(wn), "C2: gitlink 변경이 보관에 안 걸렸다")
subprocess.run(["git", "-C", str(wn), "reset", "-q"], check=True); shutil.rmtree(wn / "apps/sub2")
check(not archive_raises(wn), "C2: 중첩 레포를 치우면 다시 보관 가능해야")   # 깨끗해서 보관할 것 없음 = 성공

# I1: 보관은 파일 단위 — untracked 폴더 안의 ignored 생성물(pkg/target)은 안 담고, 합산 크기가 상한을 넘으면 보관 실패(=지우지 않음)
with open(src / ".git/info/exclude", "a") as fh:
    fh.write("target/\n")
wi1 = mk_dirty("wt-i1")
(wi1 / "pkg/target").mkdir(parents=True); (wi1 / "pkg/real.txt").write_text("real\n"); (wi1 / "pkg/target/big.bin").write_bytes(b"x" * 3000)
kept = gc._archive_losable(wi1, "proj", None, "h", None)
with tarfile.open(Path(kept["path"]) / "untracked.tgz") as tf:
    names = sorted(m.name for m in tf.getmembers() if m.isfile())
check(names == ["notes.txt", "pkg/real.txt"], f"I1: untracked 폴더 안 ignored 생성물까지 통째로 담았다: {names}")
old_max = gc.ARCHIVE_MAX_BYTES
gc.ARCHIVE_MAX_BYTES = 100
(wi1 / "big.txt").write_bytes(b"y" * 500)
try:
    gc._archive_losable(wi1, "proj", None, "h", None); c5 = "보관됐다"
except RuntimeError as exc:
    c5 = str(exc)
gc.ARCHIVE_MAX_BYTES = old_max
check("상한" in c5, f"I1: 크기 상한을 넘으면 보관 실패여야: {c5}")
# I1: cleanup-archive 날짜 폴더는 30일 지나면 지운다(최근 것·날짜 아닌 이름은 둔다)
for d in ("20200101", time.strftime("%Y%m%d"), "notes"):
    (cdir / d / "p" / "w").mkdir(parents=True, exist_ok=True)
gone = gc.prune_cleanup_archive(now=time.time())
check(not (cdir / "20200101").exists() and (cdir / time.strftime("%Y%m%d")).exists() and (cdir / "notes").exists() and gone == ["20200101"],
      f"I1: 30일 지난 날짜 폴더만 지운다: {gone} {sorted(p.name for p in cdir.iterdir())}")

# I2·I4: diff 는 사용자 git 설정(noprefix·textconv·ext diff)에 흔들리지 않게, staged.patch 도 따로 남긴다
wd = mk_dirty("wt-i2")
(wd / "staged.txt").write_text("staged-add\n"); subprocess.run(["git", "-C", str(wd), "add", "staged.txt"], check=True)
(wd / "r").write_text("unstaged-edit\n"); age(wd)
os.environ.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "diff.noprefix", "GIT_CONFIG_VALUE_0": "true"})
try:
    kept = gc._archive_losable(wd, "proj", None, "h", None)
finally:
    for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        del os.environ[k]
dp = (Path(kept["path"]) / "diff.patch").read_text()
sp_path = Path(kept["path"]) / "staged.patch"
check("--- a/r" in dp and "+++ b/r" in dp, f"I2: diff 접두사 옵션이 안 먹었다: {dp[:120]}")
check(sp_path.exists() and "staged-add" in sp_path.read_text() and "unstaged-edit" not in sp_path.read_text(), "I4: staged.patch 에 index 변경만 있어야")

# I3: 보관이 실패하면(=지우지 않으면) 워크트리가 원상태로 남는다 — regenerable·.workspace 링크를 보관 성공 뒤에야 치운다
wi3 = mk_dirty("wt-i3")
(wi3 / ".generated").mkdir(); (wi3 / ".generated/x.json").write_text("{}")
(wi3 / ".workspace").symlink_to(ws_target)
age(wi3)
cdir_hold = cdir.rename(cdir.with_name("cleanup-archive-held"))
cdir.write_text("막힌 자리")
res = auto_rm(wi3)
cdir.unlink(); cdir_hold.rename(cdir)
check(res[0]["removed"] is False and "보관 실패" in (res[0].get("reason") or "") and (wi3 / ".generated/x.json").exists() and (wi3 / ".workspace").is_symlink(),
      f"I3: 보관 실패인데 regenerable·.workspace 링크를 먼저 치웠다: {res}")

# Minor: 보관 폴더 이름은 session_id(root) — root.name 이 아니다. stray 처럼 없는 파일은 mtime 계산에서 건너뛴다(없으면 '지금'이 아니다)
orig_sid = gc.session_id
gc.session_id = lambda r: "sid-from-session"
wm = mk_dirty("wt-minor")
kept = gc._archive_losable(wm, "proj", None, "h", None)
gc.session_id = orig_sid
check(Path(kept["path"]).name == "sid-from-session", f"Minor: 보관 폴더 이름은 session_id: {kept['path']}")
check(gc._newest_mtime(wm, ["gone.txt"], 123.0) == 0.0, "Minor: 삭제된 파일 때문에 time.time() 을 돌려주면 영영 안 지워진다")
# ══ 2차 리뷰 지적(2026-12-17) ══
# R1(Critical): 서브레포 삭제가 하나라도 실패하면 루트를 지우지 않는다 — 루트 --force 가 남은 중첩 레포째 지운다
wr1 = mk_dirty("wt-r1")
subprocess.run(["git", "-C", str(src / "sub"), "worktree", "add", "-q", "-b", "codex/wt-r1", str(wr1 / "sub"), "main"], check=True)
(wr1 / "sub" / "junk.txt").write_text("sub 안 untracked — force 없는 서브레포 삭제가 막힌다\n")
res_r1 = real_remove_worktree(wr1, root_guard=lambda last=True: None)
check(wr1.exists() and (wr1 / "sub" / "junk.txt").exists() and "error" in (res_r1.get("root") or {}),
      f"R1: 서브레포 삭제가 실패했는데 루트를 지웠다: {res_r1}")
# R2(Critical): 등록 안 된 깊이 1 중첩 클론·.workspace/external 은 보관 불가
wr2 = mk_dirty("wt-r2")
nested_repo(wr2 / "other")
check(archive_raises(wr2), "R2: 등록 안 된 깊이 1 중첩 클론이 보관에 안 걸렸다")
shutil.rmtree(wr2 / "other")
(wr2 / ".workspace" / "external" / "x").mkdir(parents=True)
check(archive_raises(wr2), "R2: .workspace/external/* 가 보관에 안 걸렸다")
shutil.rmtree(wr2 / ".workspace")
# R3(Important): root_guard 가 취소하면 이미 한 일(잠든 방 잠금 해제·.workspace 링크 끊기)을 되돌린다
wr3 = mk_dirty("wt-r3")
(wr3 / ".workspace").symlink_to(ws_target)
subprocess.run(["git", "-C", str(src), "worktree", "lock", "--reason", "marina-session proj/x", str(wr3)], check=True)
age(wr3)
reclaim_hook.append(lambda root: (Path(root) / "r").write_text("changed-after-archive\n"))
res_r3 = auto_rm(wr3)
reclaim_hook.clear()
lk3 = lv.worktree_lock(wr3)
check(res_r3[0]["removed"] is False and (wr3 / ".workspace").is_symlink() and lk3 and lk3["reason"] == "marina-session proj/x",
      f"R3: 취소됐는데 링크·잠금이 안 돌아왔다: {res_r3} {lk3} link={(wr3 / '.workspace').is_symlink()}")
# Minor: 지우지 못했으면 방금 만든 보관 폴더도 지운다(쓸모없는 사본이 30일 남지 않게)
check(not res_r3[0].get("archived") and not any(Path(cdir).rglob("wt-r3*")), f"Minor: 안 지웠는데 보관 폴더가 남았다: {res_r3[0].get('archived')}")
subprocess.run(["git", "-C", str(src), "worktree", "unlock", str(wr3)], capture_output=True)
# Minor: 사용자 git 설정(status.showUntrackedFiles=no·diff.context=0)에 흔들리지 않는다 / diff·staged 크기도 상한에 센다
wm2 = mk_dirty("wt-m2")
os.environ.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "status.showUntrackedFiles", "GIT_CONFIG_VALUE_0": "no",
                   "GIT_CONFIG_KEY_1": "diff.context", "GIT_CONFIG_VALUE_1": "0"})
try:
    (wm2 / "ctx.txt").write_text("".join(f"line{i}\n" for i in range(10)))
    subprocess.run(["git", "-C", str(wm2), "add", "ctx.txt"], check=True)
    subprocess.run(["git", "-C", str(wm2), "commit", "-qm", "ctx"], check=True)
    (wm2 / "ctx.txt").write_text("".join(f"line{i}\n" if i != 5 else "CHANGED\n" for i in range(10)))
    age(wm2)
    kept2 = gc._archive_losable(wm2, "proj", None, "h", None)
finally:
    for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1"):
        os.environ.pop(k, None)
os.environ.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "status.showUntrackedFiles", "GIT_CONFIG_VALUE_0": "no"})
try:
    nested_repo(wm2 / "deep" / "inner")          # 깊이 2 중첩 레포 — untracked 를 숨기는 설정이면 status 에서 사라진다
    c7 = archive_raises(wm2)
finally:
    for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        os.environ.pop(k, None)
shutil.rmtree(wm2 / "deep")
check(c7, "Minor: status.showUntrackedFiles=no 설정이 중첩 레포를 가렸다")
check(" line4\n" in (Path(kept2["path"]) / "diff.patch").read_text(), "Minor: diff 에 문맥(-U3)이 없어 git apply 가 어렵다")
gc.ARCHIVE_MAX_BYTES = 50
try:
    gc._archive_losable(wm2, "proj", None, "h", None); c6 = "보관됐다"
except RuntimeError as exc:
    c6 = str(exc)
gc.ARCHIVE_MAX_BYTES = old_max
check("상한" in c6, f"Minor: diff 크기도 상한에 세어야: {c6}")
# ══ 3차 리뷰 지적(2026-12-17) ══
# C1(Critical): 보관 여부는 _own_changes 가 아니라 스냅샷의 files·diff·staged 로 정한다 — _own_changes 가 [],[] 여도 untracked 를 담는다
wt1 = mk_dirty("wt-t1"); (wt1 / "r").write_text("ok\n"); age(wt1)         # 수정은 되돌리고 untracked(notes.txt)만 남긴다
_orig_own = gc._own_changes
gc._own_changes = lambda repo: ([], [])
try:
    kept_t1 = gc._archive_losable(wt1, "proj", None, "h", None)
finally:
    gc._own_changes = _orig_own
check(kept_t1["path"], f"T1: _own_changes 가 비어도 untracked 가 있으면 보관해야: {kept_t1}")
if kept_t1["path"]:
    with tarfile.open(Path(kept_t1["path"]) / "untracked.tgz") as tf:
        check("notes.txt" in [m.name for m in tf.getmembers()], "T1: untracked.tgz 에 notes.txt 가 없다")
# C1: git 이 실패하면 [],[] 가 아니라 예외(보관 불가=안 지움)
try:
    gc._own_changes(Path("/nonexistent-marina-gc-test")); t1e = "빈 값"
except Exception:
    t1e = "raised"
check(t1e == "raised", f"T1: git status 실패는 예외여야: {t1e}")
# C1: status.showUntrackedFiles=no 여도 _own_changes 는 untracked 를 본다
os.environ.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "status.showUntrackedFiles", "GIT_CONFIG_VALUE_0": "no"})
try:
    t1m, t1u = gc._own_changes(wt1)
finally:
    for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        os.environ.pop(k, None)
check("notes.txt" in t1u, f"T1: showUntrackedFiles=no 가 untracked 를 가렸다: {t1m} {t1u}")

# C2(Critical): remove_worktree 에 들어간 뒤(보관·재확인 통과 뒤) 일부만 지우고 실패하면 보관본이 유일한 사본 — 지우지 않는다
wt2 = mk_dirty("wt-t2")
_orig_rgw = lc.remove_git_worktree
lc.remove_git_worktree = lambda source_repo, target, force=False, rmtree_fallback=None: {"error": "boom", "path": str(target)}
try:
    res_t2 = auto_rm(wt2)
finally:
    lc.remove_git_worktree = _orig_rgw
arch_t2 = res_t2[0].get("archived")
check(res_t2[0]["removed"] is False and wt2.exists() and arch_t2 and (Path(arch_t2) / "diff.patch").exists(),
      f"T2: 삭제에 들어간 뒤 실패했는데 보관본을 지웠다: {res_t2}")

# I5: 쉴 때마다 cleanup_session 이 지우는 방 별칭(meta.json)·overrides.env 를 보관 폴더에 같이 담는다 — 보관할 다른 게 없어도
import marina_paths as mp
wt3 = W("wt-t3")
subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(wt3), "HEAD"], check=True)
sd3 = mp.session_dir(wt3); sd3.mkdir(parents=True)
(sd3 / "meta.json").write_text('{"alias": "내 방"}'); (sd3 / "overrides.env").write_text("A=1\n"); age(wt3)
kept_t3 = gc._archive_losable(wt3, "proj", None, "h", None)
wm3 = Path(kept_t3["path"] or "/nonexistent") / "workspace-meta"
check(kept_t3["path"] and (wm3 / "meta.json").read_text() == '{"alias": "내 방"}' and (wm3 / "overrides.env").read_text() == "A=1\n",
      f"T3: 방 별칭·overrides 가 보관에 안 담겼다: {kept_t3}")

# 보관본 만료(30일): 방이 아직 보관 상태(sessions.json 의 archived 레코드·worktree-archive 표식이 그 root)면 지우지 않는다
def mk_old_arch(name, root):
    d = cdir / "20200102" / "proj" / name; d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"root": root})); return d
a_keep, a_mark, a_drop = mk_old_arch("keep", "/gone/keep"), mk_old_arch("marked", "/gone/marked"), mk_old_arch("drop", "/gone/drop")
(Path(os.environ["MARINA_HOME"]) / "sessions.json").write_text(json.dumps({"sessions": [
    {"root": "/gone/keep", "archived": {"at": 1, "cleanupArchive": str(a_keep)}}, {"root": "/gone/drop"}]}))
adir.mkdir(parents=True, exist_ok=True)
(adir / "t6.json").write_text(json.dumps({"root": "/gone/marked", "at": 1}))
gone6 = gc.prune_cleanup_archive(now=time.time())
check(a_keep.exists() and a_mark.exists() and not a_drop.exists() and "20200102" not in gone6,
      f"T6: 보관 상태인 방의 보관본은 둬야 한다: keep={a_keep.exists()} marked={a_mark.exists()} drop={a_drop.exists()} {gone6}")
(Path(os.environ["MARINA_HOME"]) / "sessions.json").write_text("{깨짐")
a_x = mk_old_arch("unknown", "/gone/unknown")
gc.prune_cleanup_archive(now=time.time())
check(a_x.exists(), "T6: sessions.json 을 못 읽으면(모름) 아무것도 지우지 않는다")
(Path(os.environ["MARINA_HOME"]) / "sessions.json").unlink()
shutil.rmtree(cdir / "20200102", ignore_errors=True); (adir / "t6.json").unlink()

# 최종 리뷰 Minor: meta.json 하나가 깨져도 나머지는 계속 정리한다(깨진 것은 모르니 둔다) · 심링크 프로젝트 폴더는 건너뛴다(밖을 지우지 않게)
base7 = cdir / "20200103"
for nm, body in (("broken", "{깨짐"), ("dropb", json.dumps({"root": "/gone/dropb"}))):
    d7 = base7 / "proj" / nm; d7.mkdir(parents=True); (d7 / "meta.json").write_text(body)
outside = tmp / "outside-proj"; (outside / "victim").mkdir(parents=True); (outside / "victim" / "meta.json").write_text(json.dumps({"root": "/gone/victim"}))
(base7 / "linkproj").symlink_to(outside)
gc.prune_cleanup_archive(now=time.time())
check(not (base7 / "proj" / "dropb").exists() and (base7 / "proj" / "broken").exists() and (outside / "victim" / "meta.json").exists(),
      f"Minor: 깨진 meta 하나가 나머지 정리를 막았거나 심링크 밖을 지웠다: dropb={(base7 / 'proj' / 'dropb').exists()} broken={(base7 / 'proj' / 'broken').exists()} victim={(outside / 'victim' / 'meta.json').exists()}")
shutil.rmtree(base7, ignore_errors=True)

# 최종 리뷰 Minor: 지우지 못했는데(removed False) 폴더가 이미 없으면 보관 표식을 남긴다 — 지우면 데몬이 방 채널까지 지운다. 폴더가 남았으면 거둔다(기존)
def rm_error_after_wipe(root, force=False, volumes="all", root_guard=None):
    if root_guard: root_guard()
    shutil.rmtree(root, ignore_errors=True)
    return {"root": {"error": "boom"}}
wm = mk_dirty("wt-mark-gone")
lc.remove_worktree = rm_error_after_wipe
res = auto_rm(wm)
use_real_remove()
check(res[0]["removed"] is False and not wm.exists() and mark_of(wm).exists(), f"Minor: 폴더가 이미 없으면 표식을 남겨야: {res} mark={mark_of(wm).exists()}")
mark_of(wm).unlink(missing_ok=True)

# Minor: _contains_git 의 생성물 폴더 걸러내기는 상대경로로 — 절대경로에 node_modules 가 있어도 안쪽 .git 을 놓치지 않는다
cg = tmp / "node_modules" / "pkg"; (cg / "a" / "b" / ".git").mkdir(parents=True)
check(gc._contains_git(cg) is True, "Minor: 절대경로에 node_modules 가 있다고 안쪽 .git 을 놓쳤다")
# Minor: .workspace 가 링크면 external 검사는 링크를 따라가지 않는다(공용 폴더 안 external 은 이 방 것이 아니다)
wt4 = mk_dirty("wt-t4"); ws4 = tmp / "ws4-shared"; (ws4 / "external" / "x").mkdir(parents=True); (wt4 / ".workspace").symlink_to(ws4); age(wt4)
check(not archive_raises(wt4), "Minor: .workspace 링크 너머 external 때문에 보관이 막혔다")

for n in ("wt-t1", "wt-t2", "wt-t3", "wt-t4"):
    subprocess.run(["git", "-C", str(src), "worktree", "remove", "--force", str(W(n))], capture_output=True)
for n in ("wt-r1", "wt-r2", "wt-r3", "wt-m2"):
    for sub_ in (W(n) / "sub",):
        if sub_.exists():
            subprocess.run(["git", "-C", str(src / "sub"), "worktree", "remove", "--force", str(sub_)], capture_output=True)
    subprocess.run(["git", "-C", str(src), "worktree", "remove", "--force", str(W(n))], capture_output=True)
for n in ("wt-c1", "wt-c2n", "wt-i1", "wt-i2", "wt-i3", "wt-minor"):      # 뒤따르는 CLI 절이 워크트리 목록을 세므로 치운다
    subprocess.run(["git", "-C", str(src), "worktree", "remove", "--force", str(W(n))], capture_output=True)

if fails:
    print("FAIL test-worktree-gc"); [print("  -", f) for f in fails]; sys.exit(1)
print("PASS test-worktree-gc(python)")
PY

# ── CLI: marina worktree gc ──────────────────────────────────────────────
cd "$TMP"
out="$(bash "$SH" worktree gc --dry-run --days 14 --json)"
python3 - "$out" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
assert d["dryRun"] is True and d["days"] == 14, d
ids = sorted(e["id"] for e in d["items"])
assert ids == ["wt-idle", "wt-nested-dirty", "wt-untracked"], ids
idle = next(e for e in d["items"] if e["id"] == "wt-idle")
# 루트 detached 는 위 python 절에서 이미 보존됐으니(ref 에서 닿음) 여기선 서브레포 백업만 남는다.
# `existed` 는 보지 않는다 — 위 절은 날짜를 20260914 로 고정해 브랜치를 만들고 CLI 는 오늘 날짜로 이름을 짓는다.
# 그래서 9/15 부터 이 줄이 날짜 때문에 실패했다(가드는 정상). 날짜와 무관한 사실만 확인한다.
assert idle["eligible"] and [b.get("subrepo") for b in idle["backups"]] == ["sub"], idle
assert idle["backups"][0].get("sha") and not idle["backups"][0].get("error"), idle
PY
text="$(bash "$SH" worktree gc --dry-run --days 14)"
grep -q "유휴 워크트리 3개" <<<"$text" || { echo "FAIL: CLI 요약 줄 없음: $text"; exit 1; }
grep -q "✗ wt-untracked" <<<"$text" || { echo "FAIL: 부적격 표시 없음: $text"; exit 1; }
grep -q "untracked 1개: notes.txt" <<<"$text" || { echo "FAIL: 사유 표시 없음: $text"; exit 1; }
grep -q "대시보드" <<<"$text" || { echo "FAIL: 삭제는 대시보드 안내가 없다: $text"; exit 1; }
# --days 를 크게 주면 아무것도 유휴가 아니다
bash "$SH" worktree gc --dry-run --days 90 | grep -q "유휴 워크트리 없음" || { echo "FAIL: --days 90 이면 없음이어야"; exit 1; }
# 워크트리 폴더는 CLI 가 절대 지우지 않는다
[[ -d "$SRC/.claude/worktrees/wt-idle" ]] || { echo "FAIL: CLI 가 워크트리를 지웠다"; exit 1; }
echo "PASS test-worktree-gc"
