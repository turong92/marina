#!/usr/bin/env bash
# 유휴 워크트리 자동 정리(데몬) — 형(2026-09-17): "워크트리 남은 건 까먹을 것 같다, 7일 사용 안 한 거 자동 gc".
# 판정·가드는 대시보드 일괄 정리(gc_plan/gc_remove)와 같고, 자동이라 ① 캐시성 볼륨만 지우고(개발 DB 보존)
# ② 한 번에 N개까지(WORKTREE_AUTO_MAX, 기본 0=무제한 — 이 테스트는 5로 고정해 상한 동작만 본다) ③ 기록된 데몬만·정책 주기대로 돈다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 ~/.marina 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"

PYTHONPATH="$HERE/../scripts" python3 - <<'PY'
import json
from pathlib import Path
import marina_docker_gc as dgc
import marina_worktree_gc as wg
import marina_lifecycle as lc
import marina_cache

NOW = 1_789_700_000.0
assert dgc.load_policy()["worktree_auto_days"] == 7 and wg.GC_DAYS_DEFAULT == 7

def entry(i, idle, eligible=True):
    return {"root": f"/wt/w{i}", "id": f"w{i}", "gcIdleDays": idle, "eligible": eligible}

calls = []
wg.prune_idle_artifacts = lambda *a, **k: []   # 안전핀: 이 블록은 실 워크트리를 발견·정리하지 않는다
wg.AUTO_MAX_PER_RUN = 5          # 상한 동작 검증용(기본값 0=무제한은 아래 별도 확인)
def plan_fn(days, apply, refresh, strict, agent_days=None):
    calls.append(("plan", days, apply, refresh, strict))
    return [entry(1, 8), entry(2, 30), entry(3, 9, eligible=False), entry(4, 12), entry(5, 20), entry(6, 40), entry(7, 10)]
def remove_fn(roots, days, volumes, strict, agent_days=None, auto=False):
    calls.append(("remove", [str(r) for r in roots], days, volumes, strict, auto))
    return [{"id": Path(r).name, "root": str(r), "removed": Path(r).name != "w4", "freedMb": 1000,
             "reason": None if Path(r).name != "w4" else "더는 유휴가 아님",
             "backups": [{"repo": "/repo", "branch": "backup/worktree-w6-20260917"}] if Path(r).name == "w6" else [],
             "result": {"reclaim": {"keptVolumes": ["p-w2_mysql"]}} if Path(r).name == "w2" else {}} for r in roots]

# 기록된 데몬이 아니면 안 돈다(격리 프리뷰가 실 워크트리를 지우면 안 됨)
assert wg.auto_tick(3900, now=NOW, primary=False, plan_fn=plan_fn, remove_fn=remove_fn) == "skipped:not-primary" and not calls
# 끄기
dgc.set_policy("worktree_auto_days", 0)
assert wg.auto_tick(3900, now=NOW, primary=True, plan_fn=plan_fn, remove_fn=remove_fn) == "skipped:off" and not calls
dgc.set_policy("worktree_auto_days", 7)

# 첫 실행은 예고만 — 지우지 않고 다음 주기 대상을 기록(켜자마자 지우지 않는다)
r = wg.auto_tick(3900, now=NOW - 25 * 3600, primary=True, plan_fn=plan_fn, remove_fn=remove_fn)
assert r == "armed:5" and [c[0] for c in calls] == ["plan"], (r, calls)
armed = json.loads(wg.AUTO_STATE_FILE.read_text())
assert armed["armedAt"] and [w["id"] for w in armed["wouldRemove"]] == ["w6", "w2", "w5", "w4", "w7"], armed
assert "worktree  armed" in dgc.LOG_FILE.read_text().splitlines()[-1]
calls.clear()

# 다음 주기: 적격만, 오래 쉰 순, 최대 5개, volumes=cache, strict(gitignore 로컬 파일 보호), 7일 기준
r = wg.auto_tick(3900, now=NOW, primary=True, plan_fn=plan_fn, remove_fn=remove_fn)
assert calls[0] == ("plan", 7, False, True, True), calls[0]
kind, roots, days, volumes, strict, auto = calls[1]
assert kind == "remove" and days == 7 and volumes == "cache" and strict is True and auto is True, calls[1]   # 자동 삭제는 보관 표식을 남긴다
assert roots == ["/wt/w6", "/wt/w2", "/wt/w5", "/wt/w4", "/wt/w7"], ("오래 쉰 순·부적격 제외·5개 제한", roots)
assert r == "ran:4", r
st = json.loads(wg.AUTO_STATE_FILE.read_text())
assert st["armedAt"] == armed["armedAt"], "예고 시각은 유지"
assert st["eligible"] == 6 and st["removed"] == 4 and st["deferred"] == 1 and st["freedMb"] == 4000, st
w2 = next(i for i in st["items"] if i["id"] == "w2"); assert w2["keptVolumes"] == ["p-w2_mysql"], w2
w6 = next(i for i in st["items"] if i["id"] == "w6"); assert w6["backups"] == ["/repo:backup/worktree-w6-20260917"], w6
log = dgc.LOG_FILE.read_text().splitlines()[-1]
assert "worktree  removed 4/6 idle>7d" in log and "backups 1" in log and "deferred 1" in log and "SKIPPED w4" in log, log
assert dgc.status(with_disk=False)["worktreeAuto"]["removed"] == 4, "대시보드 상태에 실린다"

# 주기 안이면 다시 안 돈다
calls.clear()
assert wg.auto_tick(3900, now=NOW + 3600, primary=True, plan_fn=plan_fn, remove_fn=remove_fn) == "skipped:not-due" and not calls
assert wg.auto_tick(3900, now=NOW + 25 * 3600, primary=True, plan_fn=plan_fn, remove_fn=remove_fn) == "ran:4"

# 예외는 밖으로 안 새고 로그에 남는다
def boom(*a, **k): raise RuntimeError("discover broke")
assert wg.auto_tick(3900, now=NOW + 60 * 86400, primary=True, plan_fn=boom, remove_fn=remove_fn).startswith("failed:")
assert "worktree  FAILED discover broke" in dgc.LOG_FILE.read_text().splitlines()[-1]

# ── reclaim_worktree_docker(volumes="cache"): 캐시성 볼륨만 지우고 데이터 볼륨은 남긴다 ──
removed_vols, removed_imgs = [], []
lc.compose_build_image_items = lambda root: [{"imageId": "sha256:img1", "sizeMb": 500}]
lc.compose_project_volume_items = lambda root: [{"volume": "p-w_node_modules", "sizeMb": 300}, {"volume": "p-w_mysql", "sizeMb": 200}]
lc.docker_image_rm = lambda i: removed_imgs.append(i) or True
lc.docker_volume_rm = lambda n: removed_vols.append(n) or True
marina_cache.cache_items_by_category = lambda root: {"node_modules": [{"type": "volume", "volume": "p-w_node_modules"}], "gradle": [{"type": "path", "path": "/x"}]}
out = lc.reclaim_worktree_docker(Path("/wt/w"), volumes="cache")
assert removed_imgs == ["sha256:img1"] and removed_vols == ["p-w_node_modules"], (removed_imgs, removed_vols)
assert out["keptVolumes"] == ["p-w_mysql"] and out["freedMb"] == 800, out
removed_vols.clear()
out = lc.reclaim_worktree_docker(Path("/wt/w"))          # 사람이 고를 때(기본 all) — 기존 동작 그대로
assert removed_vols == ["p-w_node_modules", "p-w_mysql"] and "keptVolumes" not in out, (removed_vols, out)
# 캐시 목록 조회가 실패하면 볼륨을 하나도 안 지운다(모르면 보존)
removed_vols.clear()
def cache_boom(root): raise RuntimeError("compose unreadable")
marina_cache.cache_items_by_category = cache_boom
out = lc.reclaim_worktree_docker(Path("/wt/w"), volumes="cache")
assert removed_vols == [] and out["keptVolumes"] == ["p-w_mysql", "p-w_node_modules"] and any("cache volumes" in e for e in out["errors"]), out
print("ok")
PY

# ── (d) 다시 못 만드는 gitignore 파일 판정 — 실제 git ──
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
SRC="$T/src"; mkdir -p "$SRC" && cd "$SRC" && git init -q && printf 'tasks/\nnode_modules/\n.env.local\n*.log\n.DS_Store\nnotes.txt\n' > .gitignore && git add .gitignore && git -c user.email=t@t -c user.name=t commit -qm init
echo same > "$SRC/.env.local"                                   # 원본에도 있는 파일(links copy 흉내)
git -C "$SRC" worktree add -q "$SRC/.claude/worktrees/wt" -b wt
WT="$SRC/.claude/worktrees/wt"
mkdir -p "$WT/node_modules/x" "$WT/tasks/job" "$WT/sub"; echo js > "$WT/node_modules/x/i.js"; echo run > "$WT/a.log"; echo . > "$WT/.DS_Store"
echo same > "$WT/.env.local"                                    # 원본과 같음 → 다시 만들 수 있음
ln -s /etc/hosts "$WT/notes.txt"                                # 심링크 → 제외
( cd "$WT/sub" && git init -q && printf 'secret.json\n' > .gitignore && git add .gitignore && git -c user.email=t@t -c user.name=t commit -qm s )
cd "$T"
PYTHONPATH="$HERE/../scripts" python3 - "$WT" <<'PY'
import sys
from pathlib import Path
import marina_worktree_gc as wg
wt = Path(sys.argv[1])
assert wg.unrecoverable_ignored(wt) == [], ("재생성 가능한 것만 있으면 빈 목록", wg.unrecoverable_ignored(wt))
(wt / "tasks/job/research.md").write_text("과업 노트")        # 실측 사례: gitignore 된 tasks/ 노트
(wt / "sub/secret.json").write_text("{}")                      # 중첩 레포 안 gitignore 파일
(wt / ".env.local").write_text("changed locally")              # 원본과 달라짐
lost = wg.unrecoverable_ignored(wt)
assert "tasks/" in lost and "sub/secret.json" in lost and ".env.local" in lost, lost
assert not any(x.startswith(("node_modules", "a.log", ".DS_Store", "notes.txt")) for x in lost), lost
g = wg.guard_report(wt, apply=False, strict=True)
assert not g["eligible"] and any("gitignore 된 로컬 파일" in r for r in g["reasons"]), g
g2 = wg.guard_report(wt, apply=False, strict=False)
assert g2.get("ignoredLocal") and not any("gitignore" in r for r in g2["reasons"]), ("사람이 고를 땐 경고로만", g2)
print("ok ignored")
PY
# ── 2026-12-17 맥미니 디스크 98%: 7일 넘은 워크트리가 '다시 만들 수 있는 파일' 때문에 자동 삭제에서 빠졌다 ──
# 실측 사유: apps/m2/.generated/(빌드 생성물, untracked·ignored 둘 다), tsconfig.tsbuildinfo, .superpowers/sdd/(에이전트 작업 메모),
# .pnpm-store/, *.pyc. 이런 것만 있으면 자동 삭제 대상이어야 한다. 진짜 노트(tasks/…research.md)·untracked 코드는 계속 막는다.
T2="$(mktemp -d)"; trap 'rm -rf "$T" "$T2"' EXIT
S2="$T2/src"; mkdir -p "$S2" && cd "$S2" && git init -q && printf 'apps/m2/.generated/\n*.tsbuildinfo\n.superpowers/\n.pnpm-store/\n*.pyc\ntasks/\n' > .gitignore && git add .gitignore && git -c user.email=t@t -c user.name=t commit -qm init
git -C "$S2" worktree add -q "$S2/.claude/worktrees/wt" -b wt
W2="$S2/.claude/worktrees/wt"
mkdir -p "$W2/apps/m2/.generated" "$W2/.superpowers/sdd/plan" "$W2/.pnpm-store/v10" "$W2/py"
echo gen > "$W2/apps/m2/.generated/a.json"; echo '{}' > "$W2/tsconfig.tsbuildinfo"; echo memo > "$W2/.superpowers/sdd/plan/progress.md"
echo blob > "$W2/.pnpm-store/v10/x"; echo pyc > "$W2/py/t.cpython-315.pyc"
cd "$T2"
PYTHONPATH="$HERE/../scripts" python3 - "$W2" <<'PY'
import sys
from pathlib import Path
import marina_worktree_gc as wg
wt = Path(sys.argv[1])
lost = wg.unrecoverable_ignored(wt)
assert lost == [], ("다시 만들 수 있는 것만 있으면 빈 목록", lost)
g = wg.guard_report(wt, apply=False, strict=True)
assert g["eligible"], ("다시 만들 수 있는 것만 있으면 자동 삭제 대상", g)
# untracked 생성물(.generated)도 막지 않는다
gen = wt / "apps/m4/.generated"; gen.mkdir(parents=True); (gen / "c.json").write_text("{}")
g = wg.guard_report(wt, apply=False, strict=True)
assert g["eligible"] and g.get("regenUntracked") == ["apps/"], ("untracked 생성물만 있으면 자동 삭제 대상", g)
# 리뷰 I1: 가드만 통과하고 git worktree remove(force 없음)가 untracked 때문에 거부하면 안 된다 — gc_remove 가 생성물을 먼저 지운다
import subprocess
import marina_lifecycle as lc
def fake_remove(root, force=False, volumes="all"):
    r = subprocess.run(["git", "-C", str(root), "worktree", "remove", str(root)], capture_output=True, text=True)
    return {"root": {"removed": True} if r.returncode == 0 else {"error": r.stderr}}
lc.remove_worktree = fake_remove
wg.gc_plan = lambda *a, **k: [{"root": str(wt), "eligible": True, "reasons": []}]
res = wg.gc_remove([wt], days=7, strict=True)
assert res[0]["removed"] and not wt.exists(), res
print("ok regenerable-2026-12-17")
PY
# 진짜 작업은 계속 막는다 — 리뷰 I2(흔한 이름 build 는 untracked 면 새 소스) · I3(.superpowers 는 sdd 만)
git -C "$S2" worktree add -q "$S2/.claude/worktrees/wt2" -b wt2
W3="$S2/.claude/worktrees/wt2"
PYTHONPATH="$HERE/../scripts" python3 - "$W3" <<'PY'
import sys
from pathlib import Path
import marina_worktree_gc as wg
wt = Path(sys.argv[1])
def blocked(why):
    g = wg.guard_report(wt, apply=False, strict=True)
    assert not g["eligible"], (why, g)
    return g
(wt / "src/build").mkdir(parents=True); (wt / "src/build/x.ts").write_text("export {}")
blocked("untracked src/build/x.ts 는 새 소스")
(wt / "src/build/x.ts").unlink(); (wt / "src/build").rmdir(); (wt / "src").rmdir()
mixed = wt / "apps/m4"; (mixed / ".generated").mkdir(parents=True); (mixed / ".generated/c.json").write_text("{}"); (mixed / "real.ts").write_text("x")
g = blocked("생성물과 진짜 파일이 섞인 접힌 폴더")
assert any("apps/" in r for r in g["reasons"]), g
(mixed / "real.ts").unlink()
assert wg.guard_report(wt, apply=False, strict=True)["eligible"]
(wt / ".superpowers/brainstorm").mkdir(parents=True); (wt / ".superpowers/brainstorm/idea.html").write_text("<p>")
g = blocked(".superpowers/brainstorm 은 사람이 볼 자료")
assert any(".superpowers" in r for r in g["reasons"]), g
(wt / "tasks").mkdir(); (wt / "tasks/research.md").write_text("노트"); (wt / "loop.ts").write_text("export const x = 1")
g = blocked("노트·코드")
assert any("loop.ts" in r for r in g["reasons"]) and any("tasks/" in r for r in g["reasons"]), g
print("ok regenerable-guards")
PY
# 2026-12-17: 중첩 레포 폴더 자체의 mtime(안에서 빌드 결과를 지우면 바뀜)은 활동이 아니다 — 잠든 mdc 방이 '방금 씀'으로 잡혔다
W4="$S2/.claude/worktrees/wt2"
PYTHONPATH="$HERE/../scripts" python3 - "$W4" <<'PY'
import os, subprocess, sys, time
from pathlib import Path
import marina_worktree_gc as wg
wt = Path(sys.argv[1])
sub = wt / "sub-api"
sub.mkdir()
subprocess.run(["git", "init", "-q", str(sub)], check=True)
(sub / "a.py").write_text("x")
subprocess.run(["git", "-C", str(sub), "add", "a.py"], check=True)
subprocess.run(["git", "-C", str(sub), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"], check=True)
old = time.time() - 40 * 86400
for p in [*wt.rglob("*")]:
    if ".git" not in p.parts:
        os.utime(p, (old, old), follow_symlinks=False)
os.utime(sub, None)                 # 폴더 mtime 만 '지금'(안의 .venv 를 지운 것처럼)
got = wg.latest_file_mtime(wt, refresh=True)
assert got < time.time() - 30 * 86400, ("폴더 mtime 을 활동으로 셈", time.time() - got)
print("ok nested-dir-mtime")
PY
# ── 2026-11-30 디스크 압박: ① 산출물 정리(2일) ② agent-* 유휴 2일 ③ 한 번에 무제한(기본 0) ──
PYTHONPATH="$HERE/../scripts" python3 - "$T" <<'PY'
import json, subprocess, sys
from pathlib import Path
import marina_docker_gc as dgc
import marina_worktree_gc as wg
import marina_worktrees, marina_liveness

T = Path(sys.argv[1])
pol = dgc.load_policy()
assert pol["worktree_artifact_days"] == 2 and pol["worktree_agent_days"] == 2, pol
assert wg.AUTO_MAX_PER_RUN == 0, ("기본은 무제한(0)", wg.AUTO_MAX_PER_RUN)

# prune_artifacts: gitignore 된 산출물 폴더만, 깊이 4까지, .git·.superpowers·중첩 레포 안 제외 — 격리된 임시 git 레포에서만
repo = T / "prune"; repo.mkdir()
def git(*a): subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True, capture_output=True)
git("init", "-q")
(repo / ".gitignore").write_text("node_modules/\n.next/\ndist/\ntarget/\n.gradle/\n.turbo/\n")   # build/ 는 일부러 ignore 에 없음
(repo / "build").mkdir(); (repo / "build/keep.txt").write_text("tracked")   # 추적되는 build/ → 보존
(repo / "src").mkdir(); (repo / "src/a.py").write_text("x")
git("add", "-A"); git("commit", "-qm", "init")
for rel in ["node_modules/x", ".next/c", "a/b/dist", "pkg/target/debug", ".gradle/g", ".turbo/t",
            "a/b/c/d/target", ".superpowers/node_modules", "src/build"]:
    (repo / rel).mkdir(parents=True); (repo / rel / "f").write_text("junk")
# C2: 중첩 레포(.git 폴더)·워크트리(.git 파일)·.claude/worktrees 아래는 안 내려간다
(repo / "nested/node_modules").mkdir(parents=True); (repo / "nested/node_modules/f").write_text("n")
subprocess.run(["git", "-C", str(repo / "nested"), "init", "-q"], check=True, capture_output=True)
(repo / "wtlike/node_modules").mkdir(parents=True); (repo / "wtlike/node_modules/f").write_text("w")
(repo / "wtlike/.git").write_text("gitdir: /nonexistent\n")
(repo / ".claude/worktrees/other/node_modules").mkdir(parents=True); (repo / ".claude/worktrees/other/node_modules/f").write_text("o")
(repo / "link_target").mkdir(); (repo / "dist").symlink_to(repo / "link_target")   # 심링크는 건드리지 않는다
removed = sorted(wg.prune_artifacts(repo))
# C1: src/build 는 추적도 ignore 도 아닌 새 소스 폴더 — 지우면 안 된다
assert removed == sorted(["node_modules", ".next", "a/b/dist", "pkg/target", ".gradle", ".turbo"]), removed
assert (repo / "src/build/f").exists(), "ignore 안 된 untracked 폴더는 보존"
for keep in ["nested/node_modules/f", "wtlike/node_modules/f", ".claude/worktrees/other/node_modules/f"]:
    assert (repo / keep).exists(), ("중첩 레포·워크트리 안은 안 건드림", keep)
assert (repo / "build/keep.txt").exists() and (repo / "src/a.py").exists(), "추적 파일 보존"
# ignore 된 폴더라도 안에 ignore 안 된 untracked 파일이 있으면 보존(! 부정 패턴)
(repo / ".gitignore").write_text("node_modules/*\n!node_modules/keepme\n")
(repo / "node_modules/keepme").mkdir(parents=True); (repo / "node_modules/keepme/f").write_text("k")
(repo / "node_modules/junk").mkdir(); (repo / "node_modules/junk/f").write_text("j")
assert "node_modules" not in wg.prune_artifacts(repo) and (repo / "node_modules/keepme/f").exists(), "안에 소중한 untracked"
import shutil as _sh; _sh.rmtree(repo / "node_modules")
# M2: 지워지지 않은 건 지운 걸로 안 센다
(repo / ".gitignore").write_text("node_modules/\n")
(repo / "node_modules").mkdir(); (repo / "node_modules/f").write_text("x")
_real_rmtree = wg.shutil.rmtree
wg.shutil.rmtree = lambda *a, **k: None
assert wg.prune_artifacts(repo) == [], "rmtree 후에도 남으면 지운 것으로 세지 않는다"
wg.shutil.rmtree = _real_rmtree
assert wg.prune_artifacts(repo) == ["node_modules"]
assert (repo / "a/b/c/d/target/f").exists(), "깊이 4 초과는 안 들어감"
assert (repo / ".superpowers/node_modules/f").exists(), ".superpowers 안은 안 들어감"
assert (repo / "dist").is_symlink() and (repo / "link_target/").exists(), "심링크 보존"
assert not (repo / "node_modules").exists() and (repo / ".git").exists()

# prune_idle_artifacts: 유휴(2일 기준) 로 판정된 것만 정리 — 판정 함수는 스텁
seen = {}
def fake_verdict(root, info, agents, live, days=None, now=None):
    seen[Path(root).name] = days
    return {"gcIdle": Path(root).name != "busy", "gcIdleDays": 3.0}
marina_liveness.live_agent_cwds = lambda refresh=False: set()
marina_worktrees.worktree_info = lambda root, refresh=False: {}
wg.idle_verdict = fake_verdict
wg.is_source_checkout = lambda root: False
busy = T / "busy"; busy.mkdir(); (busy / "node_modules").mkdir()
(repo / "node_modules").mkdir()
out = wg.prune_idle_artifacts(2, roots=[repo, busy], running_fn=lambda r: False)
assert seen == {"prune": 2, "busy": 2}, seen
assert [(o["root"], o["dirs"]) for o in out] == [(str(repo), ["node_modules"])], out
assert (busy / "node_modules").exists(), "유휴 아니면 안 지움"
# I1: compose 서비스가 떠 있는 워크트리는 건너뜀(바인드 마운트된 node_modules 를 지우면 안 된다)
(repo / "node_modules").mkdir(exist_ok=True)
out = wg.prune_idle_artifacts(2, roots=[repo], running_fn=lambda r: True)
assert out == [] and (repo / "node_modules").exists(), out
# 실행 여부를 못 알아내면(예외) 건너뜀 — 모르면 보존
def run_boom(r): raise RuntimeError("docker?")
assert wg.prune_idle_artifacts(2, roots=[repo], running_fn=run_boom) == [] and (repo / "node_modules").exists()
# 기본 판정(_compose_running): docker ps 를 직접 물어 running 이 있으면 True, 0개면 False, **조회 실패는 예외**(=건너뜀)
import marina_compose_svc, marina_cache, marina_runtime_target, subprocess
marina_cache.compose_project_name_for = lambda root: "proj-x"
marina_runtime_target.docker_env_for_root = lambda root: {}
asked = []
def ps_ok(out):
    def f(argv, cwd, env, timeout): asked.append(argv); return out
    return f
marina_compose_svc._ps_exec = ps_ok("exited\nexited\n")
assert wg._compose_running(repo) is False and any("label=com.docker.compose.project=proj-x" in " ".join(a) for a in asked), asked
marina_compose_svc._ps_exec = ps_ok("exited\nrunning\n")
assert wg._compose_running(repo) is True
def ps_fail(argv, cwd, env, timeout): raise subprocess.CalledProcessError(1, argv)
marina_compose_svc._ps_exec = ps_fail
try:
    wg._compose_running(repo); raise SystemExit("조회 실패가 '안 돈다'로 읽힘")
except subprocess.CalledProcessError:
    pass
# 조회 실패 → 산출물 정리가 그 워크트리를 건너뛴다(기본 running_fn)
(repo / "node_modules").mkdir(exist_ok=True)
assert wg.prune_idle_artifacts(2, roots=[repo]) == [] and (repo / "node_modules").exists(), "docker 실패 시 보존"
marina_cache.compose_project_name_for = lambda root: ""        # compose 프로젝트 아님 → 안 떠 있음
assert wg._compose_running(repo) is False

# gc_plan: agent-* 는 worktree_agent_days 로 판정(그보다 길게 잡지 않는다), 나머지는 days
seen.clear()
wg.guard_report = lambda root, apply=False, strict=False: {"eligible": True}
wg.session_id = lambda root: Path(root).name
wg.read_meta = lambda root: {}
wg.project_label = lambda root: "p"
WT = T / ".claude" / "worktrees"
roots = [WT / "agent-ab12cd34ef", WT / "feature-x"]
wg.gc_plan(7, roots=roots, agent_days=2)
assert seen == {"agent-ab12cd34ef": 2, "feature-x": 7}, seen
seen.clear(); wg.gc_plan(1, roots=roots, agent_days=2)
assert seen == {"agent-ab12cd34ef": 1, "feature-x": 1}, ("agent 기준이 days 보다 길어지지 않는다", seen)
seen.clear(); wg.gc_plan(7, roots=roots)
assert seen == {"agent-ab12cd34ef": 7, "feature-x": 7}, seen
# I2: 사람이 만든 agent-foo·짧은 16진·.claude/worktrees 밖의 agent-<hex> 는 agent 가 아니다
seen.clear()
wg.gc_plan(7, roots=[WT / "agent-foo", WT / "agent-ab12", WT / "agent-ab12cd34-x", T / "agent-ab12cd34ef"], agent_days=2)
assert seen == {"agent-foo": 7, "agent-ab12": 7, "agent-ab12cd34-x": 7, "agent-ab12cd34ef": 7}, seen

# auto_tick: 산출물 정리는 첫 실행(armed)에도 바로 돌고, 기록·로그에 남으며, 삭제 정책 인자에 agent_days 가 간다
NOW = 1_789_700_000.0
wg.AUTO_STATE_FILE.unlink()                                     # 격리된 MARINA_HOME 의 상태 파일 — 다시 '첫 실행'
acalls = []
def artifact_fn(days):
    acalls.append(days)
    return [{"root": "/wt/a", "dirs": ["node_modules", "build"]}, {"root": "/wt/b", "dirs": [".next"]}]
plans = []
def plan_fn(days, apply, refresh, strict, agent_days=None):
    plans.append((days, apply, refresh, strict, agent_days)); return []
r = wg.auto_tick(3900, now=NOW, primary=True, plan_fn=plan_fn, remove_fn=lambda *a, **k: [], artifact_fn=artifact_fn)
assert r == "armed:0" and acalls == [2] and plans == [(7, False, True, True, 2)], (r, acalls, plans)
st = json.loads(wg.AUTO_STATE_FILE.read_text())
assert st["artifacts"]["roots"] == 2 and st["artifacts"]["dirs"] == 3, st
assert "artifacts 3 dirs/2 worktrees" in dgc.LOG_FILE.read_text(), dgc.LOG_FILE.read_text()
# 끄기: worktree_artifact_days=0 이면 안 돈다
dgc.set_policy("worktree_artifact_days", 0)
acalls.clear()
wg.auto_tick(3900, now=NOW + 2 * 86400, primary=True, plan_fn=plan_fn, remove_fn=lambda *a, **k: [], artifact_fn=artifact_fn)
assert acalls == [], acalls

# M1: 산출물 정리가 터져도 워크트리 삭제는 계속 돈다(로그에 실패만 남김)
dgc.set_policy("worktree_artifact_days", 2)
def art_boom(days): raise RuntimeError("disk gone")
plans.clear()
r = wg.auto_tick(3900, now=NOW + 5 * 86400, primary=True, plan_fn=plan_fn, remove_fn=lambda *a, **k: [], artifact_fn=art_boom)
assert r.startswith("ran:") and plans, (r, plans)
assert "worktree  artifacts FAILED disk gone" in dgc.LOG_FILE.read_text(), dgc.LOG_FILE.read_text()

# 상한 0 = 무제한: 적격 전부를 지운다(숫자를 주면 그 값까지만)
wg.AUTO_STATE_FILE.write_text(json.dumps({"armedAt": 1, "finishedAt": 1}))
dgc.set_policy("worktree_artifact_days", 0)
many = [{"root": f"/wt/m{i}", "id": f"m{i}", "gcIdleDays": 10 + i, "eligible": True} for i in range(40)]
picked = []
def rm_all(roots, days, volumes, strict, agent_days=None, auto=False):
    picked.append(len(roots)); return []
assert wg.AUTO_MAX_PER_RUN == 0
wg.auto_tick(3900, now=NOW + 10 * 86400, primary=True, plan_fn=lambda *a, **k: many, remove_fn=rm_all)
assert picked == [40], picked
wg.AUTO_MAX_PER_RUN = 7
wg.auto_tick(3900, now=NOW + 20 * 86400, primary=True, plan_fn=lambda *a, **k: many, remove_fn=rm_all)
assert picked == [40, 7], picked
print("ok artifacts")
PY

# ── 마리나 밖 작업 폴더(stray) — 등록 프로젝트 레포의 `git worktree list` 에 있지만 .claude/worktrees/ 밖(형 2026-12-17) ──
# 진짜 git 저장소: 14일 넘게 쉬고 깨끗·잠금 없음·tmux 안 씀이면 원본에 backup/stray-* 를 달고 지운다. 메인 체크아웃은 절대 아니다.
SX="$(mktemp -d)"; trap 'rm -rf "${SX:?}"' EXIT
SXP="$SX/proj"; SXW="$SX/proj-wt"; mkdir -p "$SXW"
d_ago() { date -v-"$1"d '+%Y-%m-%dT%H:%M:%S' 2>/dev/null || date -d "$1 days ago" '+%Y-%m-%dT%H:%M:%S'; }
mkdir -p "$SXP"; git -C "$SXP" init -q -b main; git -C "$SXP" config user.email t@t.invalid; git -C "$SXP" config user.name T
export GIT_AUTHOR_DATE="$(d_ago 30)" GIT_COMMITTER_DATE="$(d_ago 30)"
echo ok > "$SXP/r"; printf 'node_modules/\n' > "$SXP/.gitignore"; git -C "$SXP" add r .gitignore; git -C "$SXP" commit -qm init
for n in old-clean dirty recent locked tmuxed; do git -C "$SXP" worktree add -q -b "br-$n" "$SXW/$n" main; done
mkdir -p "$SXW/old-clean/node_modules"; echo x > "$SXW/old-clean/node_modules/f.js"      # 다시 만들 수 있는 ignored — 막지 않는다
echo mine > "$SXW/dirty/notes.txt"                                                        # untracked
export GIT_AUTHOR_DATE="$(d_ago 10)" GIT_COMMITTER_DATE="$(d_ago 10)"                     # recent: 마지막 커밋 10일 전
echo r > "$SXW/recent/x.txt"; git -C "$SXW/recent" add x.txt; git -C "$SXW/recent" commit -qm recent
unset GIT_AUTHOR_DATE GIT_COMMITTER_DATE
git -C "$SXP" worktree lock --reason "someone is here" "$SXW/locked"
mkdir -p "$SXP/.claude/worktrees"; export GIT_AUTHOR_DATE="$(d_ago 30)" GIT_COMMITTER_DATE="$(d_ago 30)"
git -C "$SXP" worktree add -q -b br-inside "$SXP/.claude/worktrees/inside" main            # 기존 후보 — stray 로 또 세지 않는다
git -C "$SXP" worktree add -q -b br-gone "$SXW/gone" main; rm -rf "${SXW:?}/gone"          # 폴더 없음(prunable)
unset GIT_AUTHOR_DATE GIT_COMMITTER_DATE
cat > "$MARINA_HOME/projects.json" <<JSON
{"projects":[{"id":"sx","root":"$SXP","subrepos":[],"worktreeGlobs":[".claude/worktrees/*"],"kind":"compose"}]}
JSON
HAVE_TMUX=0
if command -v tmux >/dev/null 2>&1; then
  export MARINA_TMUX_SOCKET="stray-$$"; HAVE_TMUX=1
  tmux -L "$MARINA_TMUX_SOCKET" new-session -d -s s1 -c "$SXW/tmuxed" 'sleep 300'
  trap 'tmux -L "stray-$$" kill-server 2>/dev/null || true; rm -rf "${SX:?}"' EXIT
else
  echo "SKIP tmux pane 시험(tmux 없음)"; git -C "$SXP" worktree remove "$SXW/tmuxed"
fi

PYTHONPATH="$HERE/../scripts" python3 - "$SXP" "$SXW" "$HAVE_TMUX" <<'PY'
import json
import os
import subprocess
import sys
import time
from pathlib import Path
import marina_docker_gc as dgc
import marina_worktree_gc as wg

proj, wts, have_tmux = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3] == "1"
wg.prune_idle_artifacts = lambda *a, **k: []      # 안전핀
NOW = 1_789_700_000.0
def gitout(*a): return subprocess.run(["git", "-C", str(proj), *a], capture_output=True, text=True).stdout.strip()
def plist(): return sorted(Path(p[9:]).name for p in gitout("worktree", "list", "--porcelain").splitlines() if p.startswith("worktree "))

assert wg.STRAY_DAYS == 14
plan = wg.stray_plan()
ids = sorted(e["id"] for e in plan)
want = ["old-clean"]
wg.AUTO_STATE_FILE.unlink(missing_ok=True)      # 앞 블록이 남긴 상태(예고 끝남)를 비운다
assert ids == want, ("후보는 14일 넘게 쉰 깨끗한 밖 폴더뿐(미커밋·10일·잠금·tmux·메인·기존 후보·prunable 제외)", ids)
e = plan[0]
assert e["kind"] == "stray" and Path(e["root"]) == wts / "old-clean" and Path(e["repo"]) == proj and e["gcIdleDays"] > 14, e

# 첫 실행은 예고만 — 아무것도 안 지우고 wouldRemove 에 kind 를 싣는다
dgc.set_policy("worktree_auto_days", 7)
r = wg.auto_tick(3900, now=time.time() - 25 * 3600, primary=True, plan_fn=lambda *a, **k: [], remove_fn=lambda *a, **k: [])
assert r == "armed:1", r
armed = json.loads(wg.AUTO_STATE_FILE.read_text())
assert [(w["id"], w.get("kind")) for w in armed["wouldRemove"]] == [("old-clean", "stray")], armed
assert (wts / "old-clean").is_dir() and "old-clean" in plist()

# 다음 주기: 지운다 — 원본에 backup/stray-* 가 그 HEAD 를 가리키고, 작업 폴더·git 등록이 사라지고, 브랜치는 그대로
head = subprocess.run(["git", "-C", str(wts / "old-clean"), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
r = wg.auto_tick(3900, now=time.time(), primary=True, plan_fn=lambda *a, **k: [], remove_fn=lambda *a, **k: [])
assert r == "ran:1", r
assert not (wts / "old-clean").exists() and "old-clean" not in plist()
backs = gitout("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/backup/").splitlines()
assert len(backs) == 1 and backs[0].startswith("backup/stray-old-clean-") and backs[0].endswith(" " + head), backs
assert gitout("rev-parse", "--verify", "-q", "refs/heads/br-old-clean") == head, "브랜치는 지우지 않는다"
st = json.loads(wg.AUTO_STATE_FILE.read_text())
assert [(i["id"], i["kind"], i["removed"]) for i in st["items"]] == [("old-clean", "stray", True)], st
assert not wg.ARCHIVE_DIR.exists() or not list(wg.ARCHIVE_DIR.iterdir()), "마리나 방이 아니라 보관 표식을 안 쓴다"
# 남긴 것들은 그대로
left = plist()
for n in ["dirty", "recent", "locked", "inside", "proj"] + (["tmuxed"] if have_tmux else []):
    assert n in left, (n, left)
assert (wts / "dirty" / "notes.txt").exists()

# I4: 계획 뒤 상태가 바뀌면 지우지 않고(미커밋·잠금), 새 커밋이 생기면 backup 은 그 순간의 HEAD 에 단다
for n in ["late-dirty", "late-commit"]:
    subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "-b", "br-" + n, str(wts / n), "main"], check=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": "2026-01-01T00:00:00", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00"})
plan2 = {e["id"]: e for e in wg.stray_plan()}
assert set(plan2) >= {"late-dirty", "late-commit"}, plan2
(wts / "late-dirty" / "n.txt").write_text("x")                                      # 계획 뒤 미커밋
(wts / "late-commit" / "c.txt").write_text("c")
env_old = {**os.environ, "GIT_AUTHOR_DATE": "2026-01-02T00:00:00", "GIT_COMMITTER_DATE": "2026-01-02T00:00:00"}
subprocess.run(["git", "-C", str(wts / "late-commit"), "add", "c.txt"], check=True)
subprocess.run(["git", "-C", str(wts / "late-commit"), "commit", "-qm", "late"], check=True, env=env_old)   # 계획 뒤 새 커밋(여전히 오래됨)
new_head = subprocess.run(["git", "-C", str(wts / "late-commit"), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
assert new_head != plan2["late-commit"]["head"]
res = {r["id"]: r for r in wg.stray_remove([plan2["late-dirty"], plan2["late-commit"]])}
assert res["late-dirty"]["removed"] is False and (wts / "late-dirty" / "n.txt").exists(), res["late-dirty"]
assert res["late-commit"]["removed"] is True, res["late-commit"]
bk = gitout("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/backup/stray-late-commit*")
assert bk.endswith(" " + new_head), (bk, new_head)
print("ok stray")
PY
echo "PASS test-worktree-gc-auto"
