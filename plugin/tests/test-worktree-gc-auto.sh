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
def plan_fn(days, apply, refresh, strict, agent_days=None, archive=False):
    calls.append(("plan", days, apply, refresh, strict, archive))
    return [entry(1, 8), entry(2, 30), entry(3, 9, eligible=False), entry(4, 12), entry(5, 20), entry(6, 40), entry(7, 10)]
def remove_fn(roots, days, volumes, strict, agent_days=None, auto=False):
    calls.append(("remove", [str(r) for r in roots], days, volumes, strict, auto))
    return [{"id": Path(r).name, "root": str(r), "removed": Path(r).name != "w4", "freedMb": 1000,
             "reason": None if Path(r).name != "w4" else "더는 유휴가 아님",
             "backups": [{"repo": "/repo", "branch": "backup/worktree-w6-20260917"}] if Path(r).name == "w6" else [],
             "archived": "/ca/20260917/p/w5" if Path(r).name == "w5" else None,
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
assert calls[0] == ("plan", 7, False, True, True, True), calls[0]   # 자동 계획은 archive=True(미커밋·untracked 를 보관하고 지우니 막지 않는다)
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
w5 = next(i for i in st["items"] if i["id"] == "w5"); assert w5["archived"] == "/ca/20260917/p/w5", w5
assert "archived 1" in log, log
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
def fake_remove(root, force=False, volumes="all", root_guard=None):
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
            "a/b/c/d/target", ".superpowers/node_modules", ".workspace/share/dist", "src/build"]:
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
assert (repo / ".workspace/share/dist/f").exists(), ".workspace 는 작업 폴더일 수 있다"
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
marina_runtime_target.docker_env_for_root = lambda root, *a, **k: {}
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
wg.guard_report = lambda root, apply=False, strict=False, archive=False: {"eligible": True}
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
def plan_fn(days, apply, refresh, strict, agent_days=None, archive=False):
    plans.append((days, apply, refresh, strict, agent_days)); return []
r = wg.auto_tick(3900, now=NOW, primary=True, plan_fn=plan_fn, remove_fn=lambda *a, **k: [], artifact_fn=artifact_fn)
assert r == "armed:0" and acalls == [2] and plans == [(7, False, True, True, 2)], (r, acalls, plans)
st = json.loads(wg.AUTO_STATE_FILE.read_text())
assert st["artifacts"]["roots"] == 2 and st["artifacts"]["dirs"] == 3, st
assert "artifacts 3 dirs/2 worktrees" in dgc.LOG_FILE.read_text(), dgc.LOG_FILE.read_text()
# 리뷰 I1: cleanup-archive 날짜 폴더는 30일 지나면 틱이 지운다(최근 폴더·날짜 아닌 이름은 둔다)
import time
_ca = wg.CLEANUP_ARCHIVE_DIR
_d_old, _d_new = time.strftime("%Y%m%d", time.localtime(NOW - 31 * 86400)), time.strftime("%Y%m%d", time.localtime(NOW - 29 * 86400))
for _n in (_d_old, _d_new, "memo"):
    (_ca / _n / "p" / "w").mkdir(parents=True, exist_ok=True)
wg.AUTO_STATE_FILE.unlink()
wg.auto_tick(3900, now=NOW, primary=True, plan_fn=plan_fn, remove_fn=lambda *a, **k: [], artifact_fn=artifact_fn)
assert not (_ca / _d_old).exists() and (_ca / _d_new).exists() and (_ca / "memo").exists(), sorted(p.name for p in _ca.iterdir())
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

# 디스크 압박: 두 시간 쉰 빌드 산출물만. ctime 은 못 돌리니 '지금'을 앞으로 옮겨 쉰 시간을 만든다
import subprocess, tempfile, time
import marina_registry
T = Path(tempfile.mkdtemp()).resolve()
def git(where, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *a], check=True, capture_output=True)
def repo_at(path):
    path.mkdir(parents=True); git(path, "init", "-q")
    (path / ".gitignore").write_text("build/\nnode_modules/\nvendor/\n.claude/\nbe-api/\n"); git(path, "add", "."); git(path, "commit", "-qm", "x")
def fill(root):
    for rel in ("build/libs/app.jar", "node_modules/a.js", "vendor/x/build/k"):
        (root / rel).parent.mkdir(parents=True); (root / rel).write_text("x")
    return root / "build"
main, api = T / "main", T / "main/be-api"
repo_at(main); repo_at(api)
W, stray, inner = main / ".claude/worktrees/W", T / "api-wt/한글", main / "sub"
git(main, "worktree", "add", "-q", str(W)); git(api, "worktree", "add", "-q", str(W / "be-api")); git(api, "worktree", "add", "-q", str(stray))
git(api, "worktree", "add", "-q", str(inner))
nested = fill(W / "be-api"); out = fill(stray); kept = [fill(main), fill(api), fill(inner)]
marina_registry.load_projects = lambda: [{"id": "m", "root": main, "subrepos": []}]
wg.discover_all_roots = lambda *a, **k: [W]
wg.is_source_checkout = lambda p: False
assert set(wg._pressure_roots()) == {W, W / "be-api", stray}, "메인 체크아웃과 그 안은 뺀다"
dgc.set_policy("worktree_artifact_days", 2)
G, NOW2 = 1024 ** 3, time.time()
def tick(free, hours, busy="", primary=True, up=(), mounts=()):
    return wg.pressure_tick(primary, now=NOW2 + hours * 3600, free_fn=lambda: free * G, busy_fn=lambda: busy, running_fn=lambda r, off: r in up, mounts_fn=lambda: list(mounts))
assert dgc.load_policy()["disk_pressure_gb"] == 40
assert tick(1, 3, primary=False) == "skipped:off"
assert tick(1, 1) == "ran:0", "방금 쓴 것(ctime)은 남긴다"
assert tick(1, 1.1) == "skipped:ok", "30분에 한 번"
def boom(): raise RuntimeError("lsof")
assert wg.pressure_tick(True, now=NOW2 + 3 * 3600, free_fn=lambda: G, busy_fn=boom, mounts_fn=lambda: []).startswith("failed") and out.exists(), "누가 쓰는지 모르면 안 지운다"
assert tick(1, 3, busy=f"n{W}\nn{stray}/x\n") == "ran:0" and nested.exists() and out.exists(), "품은 폴더에서 뜬 서버도 쓰는 중"
M = wg._mounted
assert M(out, [stray], [T]) and M(out, [stray], [stray / "build/libs"]) and not M(out, [stray], [Path("/"), T / "api-w"])
assert not M(nested, [W, W / "be-api"], [main]) and M(nested, [W, W / "be-api"], [W / "src"]), "메인 마운트는 워크트리를 쓰는 게 아니다"
assert tick(1, 3.6, mounts=[T / "api-wt", W]) == "ran:0" and nested.exists() and out.exists()
# 도커: 꺼짐 = None(로컬 스택도 안 떠 있음), 그 밖의 실패 = 예외
import marina_state, os
fake = T / "docker"; marina_state._bin = lambda name: str(fake)
def docker(body): fake.write_text("#!/bin/sh\n" + body); fake.chmod(0o755)
docker('echo "failed to connect to the docker API at unix:///x/docker.sock" >&2; exit 1\n')
assert wg._mounts() is None and wg._stack_up(W, True) is False
docker('echo "permission denied" >&2; exit 1\n')
try: wg._mounts(); raise SystemExit("모르는 실패는 예외여야 한다")
except RuntimeError: pass
(T / "link").symlink_to(T / "api-wt")
docker(f'[ "$1" = ps ] && echo c1 || printf "%s\\n\\n" "/host_mnt{T}/link"\n')
assert wg._mounts() == [T / "api-wt"], wg._mounts()
assert tick(1, 4.5, busy=f"n{T}\nn{stray}-other\n", up=[W]) == "ran:1" and nested.exists() and not out.exists()
assert (stray / "node_modules/a.js").exists() and (stray / "vendor/x/build/k").exists()
assert tick(100, 5) == "skipped:ok", "넉넉하면 하루 한 번"
assert tick(100, 30) == "ran:0" and nested.exists(), "넉넉하면 이틀 쉰 것만"
assert tick(100, 55) == "ran:1" and not nested.exists() and all(k.exists() for k in kept)
assert "worktree  pressure 1 dirs/1 worktrees" in dgc.LOG_FILE.read_text() and "worktree  sweep 1 dirs" in dgc.LOG_FILE.read_text()
print("ok pressure")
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
assert ids == want, ("후보는 14일 넘게 쉰 깨끗한 밖 폴더뿐(최근에 만진 미커밋·10일·잠금·tmux·메인·기존 후보·prunable 제외)", ids)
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

# 형(2026-12-17): 미커밋·untracked 가 있어도 오래(14일↑) 안 만졌으면 막지 않고 cleanup-archive 에 묶은 뒤 지운다. 최근에 만졌으면 계속 남긴다.
env_30 = {**os.environ, "GIT_AUTHOR_DATE": "2026-01-01T00:00:00", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00"}
for n in ["arch-old", "arch-fresh"]:
    subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "-b", "br-" + n, str(wts / n), "main"], check=True, env=env_30)
    (wts / n / "r").write_text("edited-" + n + "\n")                      # 미커밋 수정(tracked r)
    (wts / n / "memo.txt").write_text("memo-" + n + "\n")                 # untracked
(wts / "arch-old" / "node_modules").mkdir(); (wts / "arch-old" / "node_modules" / "f.js").write_text("x")   # 다시 만들 수 있는 ignored
old = time.time() - 40 * 86400
for p in [wts / "arch-old", *(wts / "arch-old").rglob("*")]:
    os.utime(p, (old, old), follow_symlinks=False)
plan3 = {e["id"]: e for e in wg.stray_plan()}
assert "arch-old" in plan3 and "arch-fresh" not in plan3, ("오래 만지지 않은 미커밋 폴더만 후보", sorted(plan3))
res = wg.stray_remove([plan3["arch-old"]])[0]
assert res["removed"] is True and not (wts / "arch-old").exists() and "arch-old" not in plist(), res
arch = Path(res["archived"])
assert arch.parent.name == "sx" and arch.name == "arch-old" and arch.parent.parent.parent == wg.CLEANUP_ARCHIVE_DIR, arch
assert "edited-arch-old" in (arch / "diff.patch").read_text()
import tarfile
with tarfile.open(arch / "untracked.tgz") as tf:
    assert [m.name for m in tf.getmembers() if m.isfile()] == ["memo.txt"], tf.getnames()
meta = json.loads((arch / "meta.json").read_text())
assert meta["modified"] == ["r"] and meta["branch"] == "br-arch-old", meta   # 리뷰 Minor: stray meta.json branch 는 실제 브랜치
assert (wts / "arch-fresh").is_dir(), "최근에 만진 폴더는 남는다"

# 리뷰 C1: stray 도 보관 뒤 삭제 직전에 다시 본다 — 보관 사이에 파일이 바뀌면 지우지 않는다
env_30b = {**os.environ, "GIT_AUTHOR_DATE": "2026-01-01T00:00:00", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00"}
subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "-b", "br-arch-race", str(wts / "arch-race"), "main"], check=True, env=env_30b)
(wts / "arch-race" / "r").write_text("edited-race\n")
for p_ in [wts / "arch-race", *(wts / "arch-race").rglob("*")]:
    os.utime(p_, (old, old), follow_symlinks=False)
plan4 = {e["id"]: e for e in wg.stray_plan()}
assert "arch-race" in plan4, sorted(plan4)
_orig_arch = wg._archive_losable
def _arch_then_touch(*a, **k):
    out = _orig_arch(*a, **k)
    (wts / "arch-race" / "r").write_text("changed-after-archive\n")      # 보관 뒤(=tar 하는 사이) 방이 열려 고침
    return out
wg._archive_losable = _arch_then_touch
res = wg.stray_remove([plan4["arch-race"]])[0]
wg._archive_losable = _orig_arch
assert res["removed"] is False and (wts / "arch-race" / "r").read_text() == "changed-after-archive\n", res
assert not list(wg.CLEANUP_ARCHIVE_DIR.glob("*/sx/arch-race*")), ("최종 리뷰: 재확인에 걸려 안 지웠으면 방금 만든 보관본도 치운다", list(wg.CLEANUP_ARCHIVE_DIR.glob("*/sx/*")))
# 최종 리뷰: git worktree remove 가 (삭제를 시작하기 전에) 실패해도 방금 만든 보관본을 치운다 — 폴더가 그대로 있으니 사본은 쌓일 뿐이다
subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "-b", "br-arch-rmfail", str(wts / "arch-rmfail"), "main"], check=True, env=env_30b)
(wts / "arch-rmfail" / "r").write_text("edited-rmfail\n")
for p_ in [wts / "arch-rmfail", *(wts / "arch-rmfail").rglob("*")]:
    os.utime(p_, (old, old), follow_symlinks=False)
plan_rf = {e["id"]: e for e in wg.stray_plan()}
assert "arch-rmfail" in plan_rf, sorted(plan_rf)
_orig_git = wg._git
wg._git = lambda repo, *a, **k: (1, "boom") if a[:2] == ("worktree", "remove") else _orig_git(repo, *a, **k)
res = wg.stray_remove([plan_rf["arch-rmfail"]])[0]
wg._git = _orig_git
assert res["removed"] is False and (wts / "arch-rmfail").is_dir(), res
assert not list(wg.CLEANUP_ARCHIVE_DIR.glob("*/sx/arch-rmfail*")), ("remove 실패면 보관본을 치운다", list(wg.CLEANUP_ARCHIVE_DIR.glob("*/sx/*")))
assert res.get("archived") is None, res
# 리뷰 I2: 보관 뒤 재검사는 tmux 창을 **새로** 읽는다 — 보관하는 사이 그 폴더에 창이 열렸으면 지우지 않는다
import marina_liveness as _lv
subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "-b", "br-arch-pane", str(wts / "arch-pane"), "main"], check=True, env=env_30b)
(wts / "arch-pane" / "r").write_text("edited-pane\n")
for p_ in [wts / "arch-pane", *(wts / "arch-pane").rglob("*")]:
    os.utime(p_, (old, old), follow_symlinks=False)
plan5 = {e["id"]: e for e in wg.stray_plan()}
assert "arch-pane" in plan5, sorted(plan5)
_panes_calls = []
_real_panes = _lv.tmux_pane_cwds
_lv.tmux_pane_cwds = lambda: (_panes_calls.append(1), set() if len(_panes_calls) == 1 else {(wts / "arch-pane").resolve()})[1]
res = wg.stray_remove([plan5["arch-pane"]])[0]
_lv.tmux_pane_cwds = _real_panes
assert res["removed"] is False and (wts / "arch-pane" / "r").exists() and len(_panes_calls) >= 2, (res, len(_panes_calls))
print("ok stray")

# ── 형(2026-12-17): 방이 쉬러 들어가면 그 자리에서 폴더를 지운다(retire_room) — 자동 정리와 같은 가드·보관·표식, 유휴 일수만 안 본다 ──
import hashlib
import marina_lifecycle as lc
lc.reclaim_worktree_docker = lambda root, volumes="all": {"freedMb": 0, "errors": []}     # docker 는 여기 관심사가 아니다
lc._stop_all_if_any = lambda root: None
os.environ.setdefault("MARINA_TMUX_SOCKET", f"marina-retire-none-{os.getpid()}")          # 실 tmux 와 섞이지 않게
rwt = proj / ".claude" / "worktrees"
def room(name, dirty=True):
    subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "-b", "br-" + name, str(rwt / name), "main"], check=True)
    if dirty:
        (rwt / name / "r").write_text("edited-" + name + "\n")
        (rwt / name / "memo.txt").write_text("memo-" + name + "\n")
    return rwt / name
mark = lambda r: wg.ARCHIVE_DIR / (hashlib.sha1(os.path.realpath(r).encode()).hexdigest() + ".json")

# 방금 커밋·수정한 폴더(유휴 일수 미달)도 지운다 + 안 올린 파일은 보관하고 표식에 보관 경로를 싣는다
ra = room("retire-a")
res = wg.retire_room(ra)
arch_a = Path(res.get("archived") or "/nonexistent")
assert res["removed"] is True and not ra.exists(), res
assert "edited-retire-a" in (arch_a / "diff.patch").read_text() and (arch_a / "untracked.tgz").exists(), arch_a
m = json.loads(mark(ra).read_text())
assert m["reason"] == "auto-gc" and m["branch"] == "br-retire-a" and m["cleanupArchive"] == str(arch_a), m
mark(ra).unlink()
# 잠든 방(잠금 주인이 방)도 지운다
rb = room("retire-b", dirty=False)
subprocess.run(["git", "-C", str(proj), "worktree", "lock", "--reason", "marina-session sx/retire-b", str(rb)], check=True)
res = wg.retire_room(rb)
assert res["removed"] is True and not rb.exists(), res
mark(rb).unlink(missing_ok=True)
# 중첩 레포가 있으면 보관할 수 없으니 폴더를 남기고 표식도 안 남긴다
rc = room("retire-c")
subprocess.run(["git", "init", "-q", "-b", "main", str(rc / "clone")], check=True)
res = wg.retire_room(rc)
assert res["removed"] is False and rc.exists() and (rc / "r").read_text() == "edited-retire-c\n" and not mark(rc).exists() and res.get("reason"), res
# 쓰는 중이면(보관 뒤 확인) 남기고, 만든 보관본도 치운다
rd = room("retire-d")
_real_in_use = wg._in_use
wg._in_use = lambda r: True
res = wg.retire_room(rd)
wg._in_use = _real_in_use
assert res["removed"] is False and rd.exists() and not mark(rd).exists() and not res.get("archived"), res
# 서브레포가 등록된 프로젝트는 제외(되살리기가 루트만 붙인다)
re_ = room("retire-e")
_real_pf = wg.project_for
wg.project_for = lambda r: {**(_real_pf(r) or {}), "subrepos": ["sub"]}
res = wg.retire_room(re_)
wg.project_for = _real_pf
assert res["removed"] is False and re_.exists() and "서브레포" in res["reason"] and not mark(re_).exists(), res
# 진짜 폴더인 .workspace 에 작업 파일이 있으면(ignore 됐든 아니든) 남긴다 — 마리나 자기 로그만 있으면 지운다(2026-12-25 pixel-game)
for name, ignored in (("retire-f", False), ("retire-g", True)):
    rf = room(name)
    if ignored:
        (rf / ".gitignore").write_text(".workspace/\n")
    (rf / ".workspace" / "share").mkdir(parents=True)
    (rf / ".workspace" / "share" / "art.png").write_text("work\n")
    res = wg.retire_room(rf)
    assert res["removed"] is False and (rf / ".workspace/share/art.png").exists() and ".workspace" in res["reason"] and not mark(rf).exists(), res
    assert (rf / "memo.txt").exists() and not res.get("archived"), res
ri = room("retire-i")     # 하위 폴더의 .workspace 는 마리나 것이 아니다 — 보관본에 들어간다
(ri / "apps/foo/.workspace").mkdir(parents=True); (ri / "apps/foo/.workspace/art.png").write_text("deep\n")
res = wg.retire_room(ri)
import tarfile
with tarfile.open(Path(res["archived"]) / "untracked.tgz") as tf:
    assert res["removed"] is True and "apps/foo/.workspace/art.png" in tf.getnames(), (res, tf.getnames())
mark(ri).unlink()
rj = room("retire-j")     # 읽지 못하는 폴더가 있으면 모르니 남긴다
(rj / ".workspace/locked").mkdir(parents=True); (rj / ".workspace/locked/f").write_text("x"); os.chmod(rj / ".workspace/locked", 0)
res = wg.retire_room(rj); os.chmod(rj / ".workspace/locked", 0o755)
assert res["removed"] is False and (rj / ".workspace/locked/f").exists(), res
assert wg._stray_check(rj, set(), set(), 0, time.time() + 9e6)[0] == ".workspace 안에 작업 파일", "stray 도 계획 단계에서 막는다"
assert wg.gc_remove([rj], days=0, volumes="cache")[0]["removed"] is False and (rj / ".workspace/locked/f").exists(), "수동 일괄 정리"
rh = room("retire-h")
(rh / ".workspace" / "marina" / "hooks").mkdir(parents=True)
(rh / ".workspace" / "marina" / "hooks" / "x.log").write_text("log\n")
res = wg.retire_room(rh)
assert res["removed"] is True and not rh.exists(), res
mark(rh).unlink()
# 원본 체크아웃·마리나가 모르는 폴더는 건드리지 않는다
assert wg.retire_room(proj)["removed"] is False and proj.exists()
for n in ("retire-c", "retire-d", "retire-e", "retire-f", "retire-g", "retire-j"):
    subprocess.run(["git", "-C", str(proj), "worktree", "remove", "--force", str(rwt / n)], capture_output=True)
print("ok retire")
PY
# CLI 배선: marina worktree retire <root> 는 결과 JSON 을 낸다(원본 체크아웃은 지우지 않는다)
out="$(bash "$HERE/../scripts/marina.sh" worktree retire "$SXP")"
python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d["removed"] is False, d' "$out" || { echo "FAIL: retire CLI: $out"; exit 1; }
[[ -d "$SXP/.git" ]] || { echo "FAIL: retire CLI 가 원본을 지웠다"; exit 1; }
echo "PASS test-worktree-gc-auto"
