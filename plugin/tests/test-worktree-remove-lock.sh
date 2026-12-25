#!/usr/bin/env bash
# 분리 A: 워크트리 삭제는 git 표준 잠금을 존중한다 — 쓰는 중(남이 잠금)이면 force 없이 안 지운다.
# runtime 은 Discord 코드를 부르지 않는다(채널 정리는 discord 쪽 사후 정리가 맡음, 스펙 R1·3장).
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd -P)"
SRC="$MARINA_HOME/proj"; mkdir -p "$SRC"; git -C "$SRC" init -q -b main
git -C "$SRC" -c user.email=t@t -c user.name=t commit -q --allow-empty -m init
mkdir -p "$SRC/.claude/worktrees"
for wt in wl wd ws; do git -C "$SRC" worktree add -q --detach "$SRC/.claude/worktrees/$wt" HEAD; done
printf '{"projects":[{"id":"proj","root":"%s","subrepos":[],"worktreeGlobs":[".claude/worktrees/*"]}],"schemaVersion":1}\n' "$SRC" > "$MARINA_HOME/projects.json"
git -C "$SRC" worktree lock --reason "marina-session proj/wl" "$SRC/.claude/worktrees/wl"
git -C "$SRC" worktree lock --reason "claude session wd (pid 999999 start x)" "$SRC/.claude/worktrees/wd"
PYTHONPATH="$SCRIPTS" python3 - "$SRC" <<'PY'
import sys
from pathlib import Path
src = Path(sys.argv[1])
import marina_lifecycle as lc
from marina_registry import discover_all_roots
discover_all_roots(refresh=True)
fails = []
def check(c, m):
    if not c: fails.append(m)
W = lambda n: src / ".claude" / "worktrees" / n
lc.stop_all = lambda root: {"stoppedAll": True}
lc.cleanup_session = lambda root: {"removed": ""}
lc.bootout_session_dashboard = lambda sid: None
try:
    lc.remove_worktree(W("wl"), keep_images=True); check(False, "잠긴 워크트리를 지웠다")
except ValueError as exc:
    check("잠김" in str(exc) and "marina-session" in str(exc), f"이유를 보여 준다: {exc}")
check(W("wl").exists(), "잠긴 워크트리는 남는다")
# 실측(2026-10-03): force 삭제가 중간(stop_all)에 실패하면 잠금만 풀린 채 남았다 — 잠금은 실제로 지우기 직전에 푼다
_stop = lc.stop_all
lc.stop_all = lambda root: (_ for _ in ()).throw(ValueError("stop-all failed"))
try:
    lc.remove_worktree(W("wl"), force=True, keep_images=True)
except ValueError:
    pass
import marina_liveness as lv
check((lv.worktree_lock(W("wl")) or {}).get("owner") == "marina-session", "삭제가 실패하면 잠금은 그대로")
lc.stop_all = _stop
lc.remove_worktree(W("wl"), force=True, keep_images=True)
check(not W("wl").exists(), "force 면 잠금을 풀고 지운다")
lc.remove_worktree(W("wd"), keep_images=True)
check(not W("wd").exists(), "죽은 프로세스의 낡은 잠금은 막지 않는다")
lc.remove_worktree(W("ws"), keep_images=True)
check(not W("ws").exists(), "잠금 없으면 그대로 지운다")
# 진짜 폴더인 .workspace 의 git 밖 파일(ignore 된 것 포함)도 '변경사항' — 비강제 삭제는 스택을 내리기 전에 거절한다(2026-12-25)
import subprocess
def with_ws(name):
    subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--detach", str(W(name)), "HEAD"], check=True)
    discover_all_roots(refresh=True)
    (W(name) / ".gitignore").write_text(".gitignore\n.workspace/\n")
    art = W(name) / ".workspace" / "share" / "art.png"
    art.parent.mkdir(parents=True); art.write_text("work")
    return art
art = with_ws("wa")
stops = []
lc.stop_all = lambda root: stops.append(root) or {"stoppedAll": True}
try:
    lc.remove_worktree(W("wa"), keep_images=True); check(False, ".workspace 작업 파일이 있는데 지웠다")
except ValueError as exc:
    check(".workspace/share/art.png" in str(exc) and "force" in str(exc), f"무엇 때문인지 말한다: {exc}")
check(art.exists() and not stops, f"파일은 남고 스택도 안 내린다: {stops}")
import marina_worktree_gc as wg
_real_ws = wg.workspace_work_files
wg.workspace_work_files = lambda root: (_ for _ in ()).throw(RuntimeError("못 읽음"))
try:
    lc.remove_worktree(W("wa"), keep_images=True); check(False, "판정에 실패했는데 지웠다")
except Exception as exc:
    check("못 읽음" in str(exc), f"판정 실패 이유: {exc}")
check(art.exists(), "판정 실패면 남긴다")
lc.remove_worktree(W("wa"), force=True, keep_images=True)
check(not W("wa").exists(), "force 는 판정과 무관하게 폐기하고 지운다")
wg.workspace_work_files = _real_ws

# 등록된 외부 레포(externalRepos)를 마리나가 붙인 것은 깨끗하면 작업 파일이 아니다 — 안에서 고쳤거나 등록 안 된 것이면 막는다
import json
def git(where, *args):
    return subprocess.run(["git", "-C", str(where), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True, text=True).stdout
ext = src.parent / "ext"; ext.mkdir()
git(ext, "init", "-q", "-b", "main"); git(ext, "commit", "-q", "--allow-empty", "-m", "init")
reg = Path(lc.MARINA_HOME) / "projects.json"
data = json.loads(reg.read_text()); data["projects"][0]["externalRepos"] = [{"name": "lib", "source": str(ext)}]; reg.write_text(json.dumps(data))
import marina_registry
git(src, "worktree", "add", "-q", "--detach", str(W("we")), "HEAD"); discover_all_roots(refresh=True)
(W("we") / ".gitignore").write_text(".gitignore\n.workspace/\n")
lib = W("we") / ".workspace/external/lib"
git(ext, "worktree", "add", "-q", "-b", "marina/we", str(lib), "HEAD")
check(wg.workspace_work_files(W("we")) == [], f"깨끗한 등록 외부 레포는 안 센다: {wg.workspace_work_files(W('we'))}")
(lib / "edit.txt").write_text("x")
check(wg.workspace_work_files(W("we")) == [".workspace/external/lib/"], "안에 고친 것이 있으면 막는다")
(lib / "edit.txt").unlink()
git(lib, "checkout", "-q", "--detach"); git(lib, "commit", "-q", "--allow-empty", "-m", "loose")
check(wg.workspace_work_files(W("we")) == [".workspace/external/lib/"], "어느 브랜치에도 없는 커밋이 있으면 막는다")
git(lib, "checkout", "-q", "marina/we")
# ignore 된 파일도 지우면 사라진다 — 다시 만드는 폴더(node_modules 등)만 뺀다
(Path(git(lib, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "info/exclude").write_text(".env\n.workspace/\nnode_modules/\n")
(lib / "node_modules").mkdir(); (lib / "node_modules/a.js").write_text("x")
check(wg.workspace_work_files(W("we")) == [], "재생성 폴더만 있으면 안 센다")
for rel in (".env", ".workspace/share/art.png"):
    (lib / rel).parent.mkdir(parents=True, exist_ok=True); (lib / rel).write_text("secret")
    check(wg.workspace_work_files(W("we")) == [".workspace/external/lib/"], f"ignore 된 {rel} 이 있으면 막는다")
    (lib / rel).unlink()
import shutil
shutil.rmtree(lib / ".workspace")
other = W("we") / ".workspace/external/other"
git(ext, "worktree", "add", "-q", "-b", "marina/other", str(other), "HEAD")
check(wg.workspace_work_files(W("we")) == [".workspace/external/other/"], "등록 안 된 외부 레포는 막는다")
git(ext, "worktree", "remove", str(other))
lc.remove_worktree(W("we"), keep_images=True)
check(not W("we").exists(), "깨끗한 외부 레포만 있으면 force 없이 지운다")

# 서브레포 떼기도 같은 판정 — force 없이는 묻고, 못 읽으면 거절한다
sub_src = src / "api"; sub_src.mkdir()
git(sub_src, "init", "-q", "-b", "main"); (sub_src / ".gitignore").write_text(".workspace/\n"); git(sub_src, "add", "-A"); git(sub_src, "commit", "-q", "-m", "init")
git(src, "worktree", "add", "-q", "--detach", str(W("wsub")), "HEAD"); discover_all_roots(refresh=True)
sub = W("wsub") / "api"
git(sub_src, "worktree", "add", "-q", "-b", "t", str(sub), "HEAD")
art = sub / ".workspace/share/art.png"; art.parent.mkdir(parents=True); art.write_text("work")
res = lc.detach_subrepo_action(W("wsub"), "api")
check(res.get("needsConfirm") and any("art.png" in str(c) for c in res.get("changes") or []) and art.exists(), f"떼기 거절: {res}")
wg.workspace_work_files = lambda root: (_ for _ in ()).throw(RuntimeError("못 읽음"))
res = lc.detach_subrepo_action(W("wsub"), "api")
check("못 읽음" in str(res.get("error")) and art.exists(), f"판정 실패면 거절: {res}")
wg.workspace_work_files = _real_ws
res = lc.detach_subrepo_action(W("wsub"), "api", force=True)
check(res.get("ok") and not sub.exists(), f"force 는 뗀다: {res}")

# 방 지우기 — 묶은 뒤 스택을 내리는 사이 쓴 파일이 있으면 지우지 않고 되돌린다. 삭제 실패도 ok 로 돌려주지 않는다
import marina_mobile as mm
mm.safe_root = lambda raw: Path(raw)
reclaimed, reclaim_hook = [], []
lc.reclaim_worktree_docker = lambda root, volumes="all": reclaimed.append(root.name) or [h(root) for h in reclaim_hook] and {}
_stop_all, _remove = lc.stop_all, lc.remove_git_worktree
def room(name, during, prep=lambda r: None):
    git(src, "worktree", "add", "-q", "-b", name, str(W(name)), "HEAD"); discover_all_roots(refresh=True)
    f = W(name) / ".workspace/share/art.png"; f.parent.mkdir(parents=True); f.write_text("work")
    (W(name) / "code.py").write_text("code")
    prep(W(name))
    lc.stop_all = lambda root: during(W(name)) or {"stoppedAll": True}
    before = set(wg.CLEANUP_ARCHIVE_DIR.glob("*/*/*"))
    try:
        res = mm.mobile_remove_room({"root": str(W(name)), "name": name})
    except ValueError as exc:
        res = str(exc)
    return res, [str(d) for d in set(wg.CLEANUP_ARCHIVE_DIR.glob("*/*/*")) - before], git(src, "branch", "--list", f"wip/{name}*").strip()
for name, during in (("rnew", lambda r: (r / ".workspace/late.txt").write_text("late") and None),
                     ("redit", lambda r: (r / ".workspace/share/art.png").write_text("work2") and None),
                     ("rcode", lambda r: (r / "late.py").write_text("late") and None)):
    res, kept, wip = room(name, during)
    check(isinstance(res, str) and "바뀌어" in res, f"{name}: 묶은 뒤 바뀌었으면 지우지 않는다: {res}")
    check((W(name) / "code.py").read_text() == "code" and (W(name) / ".workspace/share/art.png").exists(), f"{name}: 하던 작업이 제자리에")
    check(not wip and len(kept) == 1 and kept[0] in res, f"{name}: wip 는 풀고, 묶음은 유일한 옛 사본일 수 있으니 남기고 알린다: {kept} {wip} {res}")
    check(name not in reclaimed, f"{name}: 거절이면 볼륨도 회수하지 않는다")
# 회수하는 사이 바뀐 것은 마지막 확인이 잡는다 — 아직 지우기 전이므로 되돌린다
reclaim_hook.append(lambda r: (r / "late.py").write_text("late"))
res, kept, wip = room("rlast", lambda r: None)
reclaim_hook.clear()
check(isinstance(res, str) and "지우지 않았어요" in res and (W("rlast") / "code.py").exists() and not wip, f"마지막 확인: {res} {wip}")
# 되돌릴 때 다시 ignore 된 파일에 새로 쓴 내용을 옛 내용으로 덮지 않는다 — wip 를 남기고 알린다
def unignore(r):
    (r / ".gitignore").write_text("cfg.txt\n"); git(r, "add", ".gitignore"); git(r, "commit", "-qm", "ig")
    (r / ".gitignore").write_text("#\n"); (r / "cfg.txt").write_text("old")
res, kept, wip = room("rign", lambda r: (r / "cfg.txt").write_text("new") and (r / "late.py").write_text("late") and None, unignore)
check((W("rign") / "cfg.txt").read_text() == "new" and wip and wip in res, f"새로 쓴 ignore 파일을 덮지 않는다: {(W('rign') / 'cfg.txt').read_text()} {wip} {res}")
# 그사이 원래 브랜치에 커밋이 생겨 못 돌아가면 어느 브랜치에 있는지 알린다
def moved(r):
    (r / "code.py").write_text("other"); git(r, "add", "code.py"); git(r, "commit", "-qm", "moved")
res, kept, wip = room("rback", moved)
now = git(W("rback"), "branch", "--show-current").strip()
check(now.startswith("wip/") and now in res and "rback 브랜치로" in res and (W("rback") / "code.py").read_text() == "code", f"못 돌아간 것을 알린다: {now} {res}")
lc.remove_git_worktree = lambda *a, **k: {"error": "boom"}
res, kept, wip = room("rfail", lambda r: None)
check(isinstance(res, str) and "boom" in res and len(kept) == 1 and kept[0] in res and wip and wip in res, f"삭제 실패를 알리고 보관 자리를 남긴다: {res} {kept} {wip}")
lc.remove_git_worktree = _remove
res, kept, wip = room("rok", lambda r: None)
check(isinstance(res, dict) and res["ok"] and res["archived"] == kept and not W("rok").exists() and wip, f"그대로면 지운다: {res}")
lc.stop_all = _stop_all
check("marina_session" not in Path(lc.__file__).read_text(), "runtime 은 Discord 코드를 안 부른다")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
# CLI — .workspace 를 못 읽어도 트레이스백 대신 한 줄
WU="$SRC/.claude/worktrees/wu"; git -C "$SRC" worktree add -q --detach "$WU" HEAD
mkdir -p "$WU/.workspace/locked"; chmod 000 "$WU/.workspace/locked"
rc=0; out="$(bash "$SCRIPTS/marina.sh" worktree rm "$WU" 2>&1)" || rc=$?
chmod 755 "$WU/.workspace/locked"
[[ $rc -ne 0 && -d "$WU" && "$out" == *"marina: "*".workspace"* && "$out" != *Traceback* && "$(printf '%s\n' "$out" | wc -l)" -eq 1 ]] \
  || { echo "FAIL: 못 읽는 .workspace 안내(rc=$rc): $out"; exit 1; }
echo "PASS test-worktree-remove-lock"
