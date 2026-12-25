"""marina_lifecycle.py — marina-control.py 에서 분리(레이어드). 동작 변경 0."""
from __future__ import annotations
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
import importlib.util as _ilu

import threading

from marina_state import LIFECYCLE_BUSY, MARINA_ATTACH, MARINA_HOME, WORKTREES_ROOT, _GATEWAY_ON, _GATEWAY_PORT, _GATEWAY_STATE, _env, _gw, _mc, _roots_cache, _status_cache, _worktree_du_cache, _worktree_info_cache, busy_key
from marina_cache import _docker_cmd, remote_owner_block, cache_items_by_category, compose_build_image_items, compose_project_volume_items, disk_usage_mb, docker_env, docker_image_rm, docker_volume_rm
from marina_registry import discover_roots, has_attached_subrepos, is_source_checkout, project_for, project_label, source_root_for, subrepos_of
from marina_paths import session_dir, session_id
from marina_cli import _marina_cli, _marina_cli_logged, marina_env, script
from marina_logtext import redact_text
from marina_worktrees import git_output, session_payload, worktree_status
from marina_memory import acquire_memory_reservation, release_memory_reservation
from marina_compose_svc import _compose_services, compose_start_targets, invalidate_remote_ps

def stop_external(root: Path, service: str, port: int) -> dict[str, Any]:
    """'외부 :<port>'(marina 컨테이너가 아닌 호스트 프로세스가 서비스 포트 점유 — IDE/터미널 직접 실행) 정지.
    리스너 pid 를 찾아 SIGTERM. docker 소유 리스너는 거부(다른 워크트리 컨테이너의 published 포트일 수 있음 —
    그건 그 워크트리 카드에서 내려야 안전)."""
    if not (0 < int(port) < 65536):
        raise ValueError(f"잘못된 포트: {port}")
    try:
        out = subprocess.check_output(["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"],
                                      text=True, stderr=subprocess.DEVNULL, timeout=5)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return {"stopped": False, "reason": f":{port} 리스너 없음 — 이미 종료된 듯(새로고침하면 반영)"}
    pids = sorted({int(x) for x in out.split() if x.strip().isdigit()})
    if not pids:
        return {"stopped": False, "reason": f":{port} 리스너 없음 — 이미 종료된 듯(새로고침하면 반영)"}
    comms = {}
    for pid in pids:
        try:
            comms[pid] = subprocess.run(["ps", "-p", str(pid), "-o", "comm="],
                                        capture_output=True, text=True, timeout=3).stdout.strip()
        except Exception:
            comms[pid] = ""
        if "docker" in comms[pid].lower():
            raise ValueError(f":{port} 는 docker 가 점유 중(pid {pid}) — 다른 워크트리 컨테이너일 수 있어 여기선 안 내림. 그 워크트리 카드에서 정지하세요.")
    import signal
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            raise ValueError(f"pid {pid} 종료 권한 없음({comms.get(pid) or '?'})")
    import socket
    def _listening() -> bool:
        for family, addr in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                with socket.socket(family, socket.SOCK_STREAM) as s:
                    s.settimeout(0.25)
                    if s.connect_ex((addr, int(port))) == 0:
                        return True
            except OSError:
                pass
        return False
    for _ in range(15):   # 최대 ~3s 포트 해제 대기 — 폴링이 바로 '꺼짐'으로 그리게
        if not _listening():
            break
        time.sleep(0.2)
    return {"stopped": True, "pids": pids, "comm": [comms.get(p) or "?" for p in pids]}


def _clear_busy_error(key: str) -> None:
    """최근 실패 마커만 청소(진행중 항목은 그 스레드가 스스로 정리)."""
    cur = LIFECYCLE_BUSY.get(key)
    if cur and "error" in cur:
        LIFECYCLE_BUSY.pop(key, None)

def stop_service(root: Path, service: str) -> dict[str, Any]:
    try:
        out = _marina_cli(root, "stop", f"--{service}")   # compose_main → docker compose stop <svc>
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"stop failed: {(exc.output or '')[-500:]}")
    _clear_busy_error(busy_key(root, service))
    invalidate_remote_ps(root)   # 원격 ps 캐시 — 정지 결과를 TTL 안 기다리고 보이게
    refresh_gateway()   # 이벤트 즉시반영
    return {"stopped": True, "output": out[-1000:]}

class ForeignStackError(ValueError):
    """박스에 같은 이름의 **다른 사람 스택**이 있어 marina 가 stop 을 거부했다(종료 코드 3). 확인 불가(4)와 다르다."""


def stop_all(root: Path) -> dict[str, Any]:
    try:
        out = _marina_cli(root, "stop", "--all")          # compose_main → docker compose down --remove-orphans
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 3:
            raise ForeignStackError(f"stop-all skipped: {(exc.output or '')[-500:]}")
        raise ValueError(f"stop-all failed: {(exc.output or '')[-500:]}")
    for k in [k for k in LIFECYCLE_BUSY if k.startswith(f"{root}::")]:
        _clear_busy_error(k)
    invalidate_remote_ps(root)
    refresh_gateway()   # 이벤트 즉시반영
    return {"stoppedAll": True, "output": out[-1000:]}

LIFECYCLE_TIMEOUT = int(_env("LIFECYCLE_TIMEOUT", "1800"))   # start/restart 백그라운드 실행 상한 — prebuild(gradle)+첫 이미지 빌드가 몇 분 걸림(120s 로 죽이던 버그 수정)


_lifecycle_spawn_lock = threading.Lock()


def _spawn_lifecycle(
    key: str,
    op: str,
    fn,
    reservation_token: str | None = None,
) -> dict[str, Any]:
    """긴 lifecycle(start/restart)을 백그라운드 스레드로 — API 는 즉시 응답, 진행/실패는
    LIFECYCLE_BUSY 로 폴링 payload 에 실린다(대시보드가 120s 타임아웃으로 빌드를 죽이던 버그의 근본 수정).
    이미 진행 중이면 중복 기동 거부. 실패 항목은 다음 시도/정지 때 청소."""
    with _lifecycle_spawn_lock:
        cur = LIFECYCLE_BUSY.get(key)
        if cur and "error" not in cur:
            release_memory_reservation(reservation_token)
            return {"busy": True, "op": cur.get("op")}
        LIFECYCLE_BUSY[key] = {"op": op, "ts": time.time()}

    def _run():
        try:
            fn()
            LIFECYCLE_BUSY.pop(key, None)
            invalidate_remote_ps(None)   # 게이트웨이 스냅샷보다 먼저 — 원격 캐시의 기동 전 행으로 라우트를 만들지 않게
            refresh_gateway()   # 라우트 반영(자동 기동은 marina.sh 훅의 gateway-ensure 가 단일 처리 — CLI·대시보드 공통)
        except subprocess.CalledProcessError as exc:
            detail = redact_text(str(exc.output or ""))[-500:]
            LIFECYCLE_BUSY[key] = {"op": op, "error": f"{op} failed: {detail}", "endedTs": time.time()}
        except subprocess.TimeoutExpired:
            LIFECYCLE_BUSY[key] = {"op": op, "error": f"{op} timed out ({LIFECYCLE_TIMEOUT}s)", "endedTs": time.time()}
        except Exception as exc:
            LIFECYCLE_BUSY[key] = {"op": op, "error": redact_text(str(exc))[-500:], "endedTs": time.time()}
        finally:
            release_memory_reservation(reservation_token)
            try:                  # 원격 compose ps 캐시·백오프 비움 — 방금 띄운/내린 결과가 TTL(15s) 기다리지 않고 보이게
                invalidate_remote_ps(None)
            except Exception:
                pass

    try:
        threading.Thread(target=_run, daemon=True, name=f"lifecycle-{op}").start()
    except Exception:
        LIFECYCLE_BUSY.pop(key, None)
        release_memory_reservation(reservation_token)
        raise
    return {"starting": True, "op": op}


def _stopped_start_targets(root: Path) -> list[str]:
    """Return stopped services selected by the dashboard's start-group policy."""
    project = project_for(root)
    if not project:
        raise ValueError("등록된 프로젝트를 찾을 수 없습니다")
    planned = compose_start_targets(root, project, [])
    services = _compose_services(root, project)
    running = {
        str(service.get("service"))
        for service in services
        if isinstance(service, dict) and service.get("service") and service.get("running")
    }
    return [service for service in planned if service not in running]


def start_all(root: Path, force: bool = False) -> dict[str, Any]:
    targets = _stopped_start_targets(root)
    block, reservation = acquire_memory_reservation(root, targets, force=force)
    if block:
        return block
    if not targets:
        return {"starting": False, "op": "start", "alreadyRunning": True}
    args = tuple(f"--{service}" for service in targets)
    return _spawn_lifecycle(
        busy_key(root, "--all"), "start",
        lambda: _marina_cli_logged(root, "start", *args, timeout=LIFECYCLE_TIMEOUT),
        reservation_token=reservation,
    )

def _stop_all_if_any(root: Path) -> str | None:
    """compose 를 등록 안 한 프로젝트(예: marina 자신)는 띄운 서비스가 없다 — 그것 때문에 삭제가 막히면 안 된다(실측).

    박스에 같은 이름의 **남의 스택**이 있어 거부되면 "박스에 내 것 없음"이다 — stop 만 건너뛰고 이유를 돌려준다
    (워크트리 삭제는 계속 진행). 박스가 안 닿는 등 확인 불가는 지금처럼 예외로 중단한다."""
    try:
        stop_all(root)
    except ForeignStackError as exc:
        return " ".join(str(exc).split())[-300:]
    except ValueError as exc:
        if "compose 파일 없음" not in str(exc):
            raise
    return None


def cleanup_session(root: Path) -> dict[str, Any]:
    _stop_all_if_any(root)
    path = session_dir(root)
    if path.exists():
        shutil.rmtree(path)
    return {"removed": str(path)}

def remove_git_worktree(source_repo: Path, target: Path, force: bool = False, rmtree_fallback: bool | None = None) -> dict[str, Any]:
    # rmtree_fallback: 실패 시 폴더째 지우는 폴백을 force 와 따로 정한다(None = force 를 따름). 자동 정리는 git 의 force 만 쓰고 폴백은 끈다.
    if not target.exists():
        return {"missing": str(target)}
    args = ["worktree", "remove"]
    if force:
        args.append("--force")  # 미커밋 변경·untracked 가 있어도 폐기하고 제거
    args.append(str(target))
    try:
        git_output(args, source_repo)
        return {"removed": str(target)}
    except subprocess.CalledProcessError as exc:
        # 고아/깨진 워크트리는 'git worktree remove' 가 실패('not a working tree' 등) → 폴더가 남는다.
        # force 면 폴더 직접 정리 + prune 으로 메타데이터까지 청소(깨진 워크트리도 실제로 삭제되게).
        if force if rmtree_fallback is None else rmtree_fallback:
            shutil.rmtree(target, ignore_errors=True)
            try:
                git_output(["worktree", "prune"], source_repo)
            except Exception:
                pass
            if not target.exists():
                return {"removed": str(target), "orphanCleanup": True}
        return {"error": exc.output.strip() or str(exc), "path": str(target)}

def _nested_repos(root: Path) -> list[str]:
    """이 워크트리 안의 중첩 git 레포 이름들.

    등록된 서브레포(subrepos_of)만 보면 부족하다 — 등록 안 된 중첩 레포도 워크트리를 지울 때
    폴더째 사라지므로 똑같이 보관해야 한다. 그래서 **파일시스템에서 직접** 찾는다(한 겹만:
    마리나 레이아웃에서 서브레포는 워크트리 바로 아래에 있다)."""
    names: list[str] = []
    try:
        for item in sorted(root.iterdir()):
            # **심링크는 따라가지 않는다.** Path.is_dir() 은 링크를 따르므로, 워크트리 안의
            # 링크가 바깥 레포를 가리키면 거기서 checkout·commit 을 하게 된다 — 그 레포를 쓰는
            # 다른 워크트리 발밑에서 브랜치가 바뀐다(marina_cache 도 같은 이유로 링크를 거른다).
            if item.name.startswith(".") or item.is_symlink() or not item.is_dir():
                continue
            if (item / ".git").exists():
                names.append(item.name)
    except OSError:
        pass
    for repo in subrepos_of(root):        # 등록분도 합친다(중복은 뺀다)
        if repo not in names and (root / repo / ".git").exists():
            names.append(repo)
    return names


def _undo_stash(repo: Path, branch: str) -> str:
    """보관을 되돌린다 — 커밋을 풀어 워킹트리를 원래대로 돌리고 보관 브랜치를 지운다.

    **모든 단계의 반환코드를 확인한다.** 예전엔 무시했는데, 그러면 이런 일이 난다:
    보관 브랜치로 checkout 이 실패하면(그 워크트리에서 CLI 가 파일을 다시 써서 거부되는 게
    흔하다) HEAD 는 원래 브랜치에 그대로인데 다음 줄의 `reset --mixed HEAD~1` 이 **그 브랜치**를
    한 커밋 되감는다 — 형이 어제 한 진짜 커밋이 사라지고, 보관 브랜치까지 지워져 사본도 없다.
    실증했다. 게다가 롤백이 도는 상황이 바로 "다른 레포에서 git 이 실패했다"라, 필요한 순간에
    정확히 이 경로를 밟는다.

    되돌리지 못하면 **아무것도 건드리지 않고 보관 브랜치를 남긴다.** 작업은 거기 있다.
    → 못 되돌린 것의 안내(다 되돌렸으면 빈 문자열)."""
    def run(*args: str) -> bool:
        try:
            out = subprocess.run(["git", "-C", str(repo), *args],
                                 capture_output=True, text=True, timeout=60)
            return out.returncode == 0
        except Exception:
            return False

    앞 = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"],
                        capture_output=True, text=True).stdout.strip()
    돌아갈곳 = 앞 if 앞 and 앞 != branch else ""
    남음 = f"{repo} 의 {branch} 브랜치"
    # --no-overwrite-ignore: 보관 뒤 .gitignore 가 되돌아가 다시 ignore 된 파일에 그사이 새로 쓴 내용을 말없이 덮지 않는다
    if not run("checkout", "-q", "--no-overwrite-ignore", branch):
        return 남음     # 못 갔으면 손대지 않는다 — 여기서 밀면 남의 브랜치를 되감는다
    # 첫 커밋이면 HEAD~1 이 없다. 그때는 커밋을 못 풀지만 파일은 디스크에 그대로다.
    if not run("rev-parse", "--verify", "-q", "HEAD~1") or not run("reset", "-q", "--mixed", "HEAD~1"):
        return 남음     # 보관 브랜치를 남겨둔다 — 작업은 거기 있다
    if not 돌아갈곳:
        return ""       # detached 였다 — 돌아갈 이름이 없으니 브랜치도 안 지운다
    if not run("checkout", "-q", 돌아갈곳):
        return f"{남음}(파일은 폴더에 있고, {돌아갈곳} 브랜치로 못 돌아감)"
    run("branch", "-q", "-D", branch)     # 떠난 뒤에만 지운다
    return ""


def _stash_one(repo: Path, room_name: str, label: str = "") -> str:
    """레포 하나를 wip 브랜치로 보관한다. 담을 게 없으면 빈 문자열."""
    def git(*args: str) -> str:
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120)
        if out.returncode != 0:
            raise ValueError((out.stderr or out.stdout or "").strip()[:300])
        return out.stdout

    # "지울 게 있나"는 **방 상태 판정과 같은 규칙**으로 본다(marina_rooms.own_changed_paths):
    # 중첩 레포(`?? sub/`)와 마리나 자기 폴더(.workspace)는 이 레포의 작업이 아니다.
    # 그냥 status 를 보면 중첩 레포가 있는 워크트리는 **영원히 "지울 게 있음"** 이라,
    # 아무것도 안 바꿨는데 gitlink 한 줄짜리 빈 보관 브랜치가 쌓인다.
    from marina_worktrees import own_changed_paths

    변경 = own_changed_paths(git("status", "--porcelain", "-z"), repo)
    if not 변경:
        return ""
    현재 = git("branch", "--show-current").strip()
    슬러그 = re.sub(r"[^0-9A-Za-z가-힣]+", "-", str(room_name or "")).strip("-")[:24] or "room"
    꼬리 = f"-{label}" if label else ""
    이름 = f"wip/{슬러그}{꼬리}-{time.strftime('%Y%m%d-%H%M%S')}"
    git("checkout", "-q", "-b", 이름)
    try:
        # 바뀐 것만 담는다. `add -A` 로 싸잡으면 중첩 레포가 gitlink 한 줄로 딸려 들어와
        # 보관본이 지저분해진다(그 안의 진짜 작업은 서브레포별 보관이 따로 담는다).
        #
        # 경로를 **stdin 으로** 넘긴다(NUL 구분). 인자로 주면 두 가지가 터진다:
        #   · `:` 로 시작하는 파일명 — `--` 는 옵션 파싱만 끝내고 pathspec magic 은 안 꺼서
        #     `fatal: pathspec ':x.txt' did not match` (실측)
        #   · 파일이 아주 많으면 argv 한계 — 실측 2만 개 근처에서 "Argument list too long"
        # --literal-pathspecs: `:` 로 시작하는 이름을 pathspec magic 으로 읽지 않게 한다.
        # (--pathspec-file-nul 만으로는 안 꺼진다 — 실측)
        add = subprocess.run(["git", "-C", str(repo), "--literal-pathspecs",
                              "add", "--pathspec-from-file=-", "--pathspec-file-nul"],
                             input="\0".join(변경).encode("utf-8"),
                             capture_output=True, timeout=120)
        if add.returncode != 0:
            raise ValueError((add.stderr or b"").decode("utf-8", "replace").strip()[:300])
        # 사람이 미리 올려 둔(git add) .workspace 파일은 커밋에서 뺀다 — archive_workspace 가 이미 묶었다
        if not (repo / ".workspace").is_symlink():
            git("reset", "-q", "--", ".workspace")
        # --no-verify: 훅(pre-commit/lint)이 1을 반환하면 영영 못 지운다. 여기 커밋은 형의
        # 작업물이 아니라 **보관본**이라 훅을 태울 이유가 없다.
        git("-c", "user.email=marina@local", "-c", "user.name=marina",
            "commit", "-q", "--no-verify", "-m", f"wip: {room_name or '보관'} (지우기 전 자동 보관)")
    except Exception:
        # 실패하면 흔적을 남기지 않는다 — 스테이징된 채 두면 그 워크트리에서 돌던 CLI 가
        # 다음 커밋에 마리나가 올려둔 것까지 같이 담는다(실측 지적).
        subprocess.run(["git", "-C", str(repo), "reset", "-q"], capture_output=True, text=True)
        if 현재:
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", 현재], capture_output=True, text=True)
        subprocess.run(["git", "-C", str(repo), "branch", "-q", "-D", 이름], capture_output=True, text=True)
        raise
    finally:
        # 원래 자리로 돌려놓는다. detached HEAD 면 현재가 빈 문자열이라 되돌릴 이름이 없다 —
        # 그때는 아까 그 커밋으로 detach 해서 원래와 같은 상태로 만든다.
        if 현재:
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", 현재], capture_output=True, text=True)
    return 이름


def undo_delete_stash(root: Path, 보관: dict[str, Any], keep_archived: bool = False) -> str:
    """stash_before_delete 를 되돌린다(지우지 않게 됐을 때). → 되돌리지 못해 남긴 자리 안내(없으면 빈 문자열).
    .workspace 묶음은 파일이 디스크에 그대로라 거두되, staged.patch 가 있으면 남긴다 — index 에만 있던 내용은 되돌려도 안 돌아온다.
    keep_archived = 보관 뒤 파일이 바뀌었다 — 묶음이 옛 내용의 유일한 사본일 수 있어 모두 남긴다."""
    남은: list[str] = []
    곳들 = [(root / repo, 이름) for repo, 이름 in 보관["subrepos"].items()] + ([(root, 보관["branch"])] if 보관["branch"] else [])
    for repo_path, 브랜치 in reversed(곳들):
        try:
            못되돌림 = _undo_stash(repo_path, 브랜치)
            if 못되돌림:
                남은.append(못되돌림)
        except Exception:
            # 되돌리다 실패해도 **나머지는 계속** 되돌리고, 원래 실패 원인을 덮지 않는다.
            남은.append(f"{repo_path} 의 {브랜치} 브랜치")
    for 곳 in 보관["archived"]:
        if keep_archived or (Path(곳) / "staged.patch").exists():
            남은.append(곳)
        else:
            shutil.rmtree(곳, ignore_errors=True)
    return f" · 남겨 둔 보관본: {', '.join(남은)}" if 남은 else ""


def stash_before_delete(root: Path, room_name: str = "") -> dict[str, Any]:
    """지우기 전에 **잃을 게 없는 상태로 만든다** — 미커밋 변경을 wip 브랜치로 보관한다(스펙 §7).

    막지 않고 보관하는 이유(형 지적 "내가 무조건 보는것도 아닐거같은데"): 차단은 사람의
    주의력에 기대는 설계다. 형이 안 보면 그 방은 영영 안 치워지고 멤버는 할 수 있는 게 없다.
    목표는 "삭제를 막는 것"이 아니라 **"작업을 잃지 않는 것"** 이라, 지우기 전에 커밋 한 번을
    끼운다.

    **중첩 레포도 각각 보관한다.** 부모에서 `git add -A` 를 하면 중첩 git 레포는 gitlink
    한 줄로만 담기고 그 안의 미커밋 작업은 어디에도 안 남는다(실증). 그런데 remove_worktree 는
    서브레포마다 `worktree remove --force` 로 지운다 — 즉 부모만 보관하면 mdc-main 계열
    (중첩 레포 4개)에서는 정작 일한 내용이 통째로 사라진다.

    보관이 살아남는 근거: remove_worktree 의 브랜치 정리는 delete_merged_branch 라 **머지 안 된
    브랜치는 지우지 않는다**. 폴더가 사라져도 작업은 브랜치에 남는다."""
    # 진짜 작업 폴더인 .workspace 는 커밋하지 않고 묶어 둔다(status 판정에서도 빠진다). 못 묶으면 예외 — 아직 아무것도 안 바꿨다.
    from marina_worktree_gc import archive_workspace, room_fingerprint
    묶음, 장면 = archive_workspace(root)
    보관: dict[str, Any] = {"branch": "", "saved": False, "subrepos": {}, "archived": 묶음}
    try:
        for repo in _nested_repos(root):
            target = root / repo
            if (target / ".git").exists():
                이름 = _stash_one(target, room_name,
                                  label=re.sub(r"[^0-9A-Za-z]+", "-", repo).strip("-"))
                if 이름:
                    보관["subrepos"][repo] = 이름
        보관["branch"] = _stash_one(root, room_name)
        보관["fp"] = room_fingerprint(root, 장면)      # 삭제 직전 재확인용
    except Exception as exc:
        # **하나라도 실패하면 전부 되돌린다.** 안 그러면 앞서 보관한 레포는 커밋+체크아웃 백으로
        # 워킹트리가 깨끗해지는데 삭제는 거부되어, 형 눈엔 그 폴더의 작업만 증발한 것으로 보인다
        # (그 안에서 CLI 가 돌고 있었다면 발밑에서 파일이 바뀐다). 전부 되거나 전부 아니거나다.
        raise ValueError(f"{exc}{undo_delete_stash(root, 보관)}") from exc
    보관["saved"] = bool(보관["branch"] or 보관["subrepos"] or 묶음)
    return 보관


def reclaim_worktree_docker(root: Path, volumes: str = "all") -> dict[str, Any]:
    """워크트리를 지울 때 그 compose 프로젝트의 **이미지·볼륨을 함께** 회수한다.

    실측(2026-09-14): 워크트리 28개 중 22개가 세션·프로세스 0 인데도 워크트리당 이미지 3~6GB
    × 서비스 수가 그대로 붙어 있었다 — 삭제가 stop_all(compose down) 만 하고 이미지는 안 지웠기
    때문이다. 컨테이너는 이미 down 됐으니 이미지 rm 이 "in use" 로 막힐 일은 없다.

    **항목 하나가 실패해도 계속 간다** — 회수는 부가 작업이라 워크트리 삭제 자체를 막으면 안 된다.
    실패는 errors 에 담아 결과에 실어 보낸다(조용히 삼키지 않는다)."""
    out: dict[str, Any] = {"images": [], "volumes": [], "freedMb": 0, "errors": []}
    # 원격 워크트리는 그 박스의 데몬을 본다(marina_cache.docker_env). 박스가 안 닿으면 **건너뛴다** — 로컬 데몬으로
    # 대신 돌리면 이름이 같은 로컬 자원을 지우고, 조용히 [] 로 돌아가면 회수한 줄 안다.
    _env = docker_env(root)
    _rk = {"root": root} if _env is not None else {}      # 로컬은 호출 모양을 안 바꾼다(기존 시그니처 그대로)
    if _env is not None:
        try:
            subprocess.check_output(_docker_cmd("info"), stderr=subprocess.DEVNULL, timeout=15, env=_env)
        except Exception:
            out["errors"].append(f"런타임 박스({_env.get('DOCKER_HOST')})에 닿지 않아 이미지·볼륨 회수를 건너뜀")
            return out
        _blocked = remote_owner_block(root)       # 박스에 같은 이름의 남의 스택이 있으면 그 이미지·볼륨은 남의 것
        if _blocked:
            out["errors"].append(_blocked if "건너뜀" in _blocked else _blocked + " — 회수를 건너뜀")
            return out
    try:
        images = compose_build_image_items(root)
    except Exception as exc:
        images = []
        out["errors"].append(f"images: {exc}")
    for item in images:
        image_id = str(item.get("imageId") or "")
        if not image_id:
            continue
        try:
            docker_image_rm(image_id, **_rk)
            out["images"].append(image_id)
            out["freedMb"] += int(item.get("sizeMb") or 0)
        except Exception as exc:
            out["errors"].append(f"image {image_id[:19]}: {str(exc)[-160:]}")
    # volumes="all"(사람이 골라 지울 때) = 그 프로젝트의 명명 볼륨 전부. volumes="cache"(자동 GC) = node_modules·.next 같은
    # 캐시성 볼륨만 — 일주일 쉰 워크트리를 자동으로 지울 때 개발 DB 데이터까지 날리면 안 된다(2026-09-17 형 결정: 7일 자동 정리).
    keep: set[str] = set()
    if volumes == "cache":
        try:
            from marina_cache import cache_items_by_category
            cache_names = {str(i.get("volume")) for items in cache_items_by_category(root).values()
                           for i in items if i.get("type") == "volume" and i.get("volume")}
        except Exception as exc:
            cache_names = set()
            out["errors"].append(f"cache volumes: {exc}")
    try:
        vol_items = compose_project_volume_items(root)
    except Exception as exc:
        vol_items = []
        out["errors"].append(f"volumes: {exc}")
    for item in vol_items:
        name = str(item.get("volume") or "")
        if not name:
            continue
        if volumes == "cache" and name not in cache_names:
            keep.add(name)
            continue
        try:
            docker_volume_rm(name, **_rk)
            out["volumes"].append(name)
            out["freedMb"] += int(item.get("sizeMb") or 0)
        except Exception as exc:
            out["errors"].append(f"volume {name}: {str(exc)[-160:]}")
    if keep:
        out["keptVolumes"] = sorted(keep)
    _worktree_du_cache.pop(str(root), None)
    return out


def remove_worktree(root: Path, force: bool = False, keep_images: bool = False, volumes: str = "all", root_guard=None) -> dict[str, Any]:
    """워크트리 삭제. keep_images=False(기본)면 그 compose 프로젝트의 이미지·볼륨도 함께 회수한다
    (결과 `reclaim` — freedMb·errors). 회수가 실패해도 삭제는 진행한다.
    root_guard: 미커밋 검사를 대신하는 확인. 스택을 내린 뒤·도커 회수 전에 root_guard(last=False), 회수 뒤·삭제 직전에 root_guard() — 예외를 던지면 지우지 않는다(results.root.error).
    방 지우기는 force 와 함께 준다(확인만 더해지고 나머지는 force 그대로). force 없이 주는 자동 정리는 루트에만 git --force 를 쓰고(보관한 미커밋·untracked 를 폐기), 남의 잠금 검사·서브레포 삭제·rmtree 폴백은 force 를 따르지 않는다."""
    # 전역 대시보드는 프로젝트 worktree 밖(marina 레포)에서 돌므로 "자기 세션 삭제" 가드 불요.
    # 원본(main) 보호 — 레지스트리 root 일치(subrepos=[] 단일레포도 커버) 또는 서브레포 .git 존재.
    project = project_for(root)
    if (project and project["root"].resolve() == root.resolve()) or is_source_checkout(root):
        raise ValueError("원본 체크아웃(main)은 삭제할 수 없습니다")

    status = worktree_status(root)
    if not status["clean"] and not (force or root_guard):
        raise ValueError("변경사항이 있어 삭제할 수 없습니다 (force 로 폐기+삭제 가능): " + json.dumps(status, ensure_ascii=False))
    if not (force or root_guard):        # worktree_status 는 .workspace 를 빼고 본다 — 진짜 작업 폴더면 그 안의 git 밖 파일도 변경사항이다
        from marina_worktree_gc import workspace_work_files
        ws_work = workspace_work_files(root)      # 못 읽으면 예외 그대로 — 모르면 지우지 않는다
        if ws_work:
            raise ValueError(f".workspace 안에 작업 파일 {len(ws_work)}개가 있어 삭제할 수 없습니다 (force 로 폐기+삭제 가능): "
                             + ", ".join(ws_work[:3]) + (" …" if len(ws_work) > 3 else ""))

    # git 표준 잠금 = 쓰는 중(Discord 세션 등). 남이 잠갔으면 force 없이 안 지운다(분리 A, 스펙 3장).
    # Discord 채널·세션 정리는 runtime 이 부르지 않는다 — discord 쪽이 워크트리가 사라진 걸 보고 정리한다.
    from marina_liveness import lock_holds, worktree_lock
    held = lock_holds(root)
    if held and not force:
        raise ValueError(f"잠김: {held['reason']} — 쓰는 중인 워크트리입니다(force 로 지울 수 있음)")

    sid = session_id(root)
    # 브랜치/worktree 정리는 원본(main) 체크아웃에서 돌아야 한다 (삭제될 worktree 경로가 아니라).
    main_checkout = source_root_for(root)
    if main_checkout.resolve() == root.resolve():
        raise ValueError("원본 체크아웃을 찾지 못해 삭제를 중단합니다")
    stop_skipped = _stop_all_if_any(root)       # 남의 스택과 이름이 겹치면 stop 만 건너뛴다(이유는 결과 stopSkipped)
    # 이미지·볼륨 회수는 **세션 폴더가 지워지기 전에** — 원격 타깃(세션 계층 설정)과 "이 박스에 띄운 기록"이 거기 있다.
    # cleanup_session 뒤에 하면 세션 계층에만 원격 설정이 있던 워크트리의 회수가 로컬 데몬을 보고, 기록도 읽지 못한다.
    reclaim_result = None
    def refused(exc: Exception) -> dict[str, Any]:
        return {"subrepos": {}, "branches": {}, "reclaim": reclaim_result,
                "root": {"error": f"삭제 직전 확인 실패 — 지우지 않음: {str(exc)[-200:]}", "path": str(root)}}

    if root_guard is not None:               # 볼륨은 되살릴 수 없다 — 지우지 않을 거면 회수도 하지 않는다
        try:
            root_guard(last=False)
        except Exception as exc:
            return refused(exc)
    if not keep_images:
        try:
            reclaim_result = reclaim_worktree_docker(root, volumes=volumes)
        except Exception as exc:
            reclaim_result = {"images": [], "volumes": [], "freedMb": 0, "errors": [str(exc)[-200:]]}
    if root_guard is not None:
        try:
            root_guard()
        except Exception as exc:
            return refused(exc)
    cleanup_session(root)
    bootout_session_dashboard(sid)

    branch = f"codex/{sid}"
    try:
        root_branch = git_output(["branch", "--show-current"], root).strip()
    except Exception:
        root_branch = ""
    results: dict[str, Any] = {"subrepos": {}, "branches": {}, "root": None}
    if stop_skipped:
        results["stopSkipped"] = stop_skipped
    if reclaim_result is not None:
        results["reclaim"] = reclaim_result
    for repo in subrepos_of(root):
        target = root / repo
        source_repo = main_checkout / repo
        if source_repo.exists():
            removed = remove_git_worktree(source_repo, target, force=force)
            results["subrepos"][repo] = removed
            if "error" not in removed:
                # worktree 가 빠졌으니 codex/<id> 브랜치도 안전 삭제 시도 (미머지면 skipped)
                results["branches"][repo] = delete_merged_branch(source_repo, branch)
        elif target.exists():
            results["subrepos"][repo] = {"error": f"source repo not found: {source_repo}", "path": str(target)}

    # 자동 정리(root_guard)의 루트 --force 는 남은 중첩 레포까지 지운다 — 서브레포 삭제가 하나라도 실패했으면 루트를 지우지 않는다.
    if root_guard is not None and not force and any("error" in (v or {}) for v in results["subrepos"].values()):
        results["root"] = {"error": "서브레포 삭제 실패 — 루트를 지우지 않음", "path": str(root)}
        return results

    # force 거나 낡은 잠금 — git 은 잠긴 워크트리를 안 지우므로 **지우기 직전에** 푼다
    # (앞 단계가 실패하면 잠금이 그대로 남아야 한다 — 실측: stop_all 실패로 잠금만 풀린 채 남았음)
    if worktree_lock(root):
        subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
    results["root"] = remove_git_worktree(main_checkout, root, force=force or root_guard is not None, rmtree_fallback=force)
    # 루트 레포 브랜치 정리: claude worktree 는 claude/<id> 를 물고 있음. codex 루트는 보통
    # detached HEAD 라 root_branch 가 비어 스킵되지만, 브랜치 체크아웃이면 동일하게 -d 시도.
    if root_branch and re.match(r"^(codex|claude)/", root_branch) and "removed" in (results["root"] or {}):
        results["branches"][project_label(main_checkout)] = delete_merged_branch(main_checkout, root_branch)
    # codex 레이아웃(<id>/<projectBasename>)은 제거 후 빈 부모 셸 <id>/ 가 남는다 → 정리
    parent = root.parent
    if "removed" in (results["root"] or {}) and root.name == main_checkout.name and parent.parent == WORKTREES_ROOT:
        try:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
                results["parentDir"] = f"removed {parent}"
        except OSError:
            pass
    _worktree_info_cache.pop(str(root), None)
    _worktree_du_cache.pop(str(root), None)
    _roots_cache.clear()  # 삭제된 root 가 60s 캐시에 남지 않게
    return results

def attach_subrepo_action(root: Path, subrepo: str) -> dict[str, Any]:
    # 단일 subrepo 물리 attach — 기존 attach 스크립트 재사용(MARINA_SUBREPOS=<하나>). idempotent + yml/env/venv 동기화.
    source = source_root_for(root)
    if source.resolve() == root.resolve():
        raise ValueError("원본 체크아웃에는 attach 대상이 없습니다")
    env = {
        **os.environ,
        "DEST_ROOT": str(root),
        "SOURCE_ROOT": str(source),
        "MARINA_SUBREPOS": subrepo,
        "SYNC_IDEA": os.environ.get("SYNC_IDEA", "false"),
    }
    try:
        out = subprocess.check_output([str(MARINA_ATTACH)], text=True, stderr=subprocess.STDOUT, env=env)
    except subprocess.CalledProcessError as exc:
        raise ValueError((exc.output or "").strip() or str(exc))
    _worktree_info_cache.pop(str(root), None)
    _worktree_du_cache.pop(str(root), None)
    _status_cache.pop(str(root), None)
    return {"ok": True, "attached": subrepo, "output": out.strip()}

def detach_subrepo_action(root: Path, subrepo: str, force: bool = False, stop_services: bool = False) -> dict[str, Any]:
    target = root / subrepo
    if not (target / ".git").exists():
        return {"ok": True, "detached": subrepo, "note": "already detached"}
    # dirty working tree — clean 이면 지금 제거, 미커밋 변경 있으면 confirm 후 --force.
    status = worktree_status(root)
    entry = next((r for r in status["repos"] if r["name"] == subrepo), None)
    if entry and entry.get("dirty") and not force:
        return {"needsConfirm": True, "changes": entry.get("changes", [])}
    if not force:                    # worktree_status 는 .workspace 를 안 본다 — 진짜 작업 폴더면 그 안의 파일도 변경이다
        from marina_worktree_gc import workspace_work_files
        try:
            ws_work = workspace_work_files(target)
        except Exception as exc:
            return {"error": f"서브레포를 떼지 않았습니다 — {exc}"}
        if ws_work:
            return {"needsConfirm": True, "changes": ws_work}
    source_repo = source_root_for(root) / subrepo
    if not source_repo.exists():
        return {"error": f"source repo not found: {source_repo}"}
    # 브랜치는 보존(worktree remove 만) — 미머지 커밋 안전, 재attach 시 재사용.
    res = remove_git_worktree(source_repo, target, force=force)
    _worktree_info_cache.pop(str(root), None)
    _worktree_du_cache.pop(str(root), None)
    _status_cache.pop(str(root), None)
    if "error" in res:
        return res
    return {"ok": True, "detached": subrepo, **res}

def start_service(root: Path, service: str, force: bool = False) -> dict[str, Any]:
    # 구버전은 foreground 모드 + 자체 로그 fd 로 띄워서 (1) 시작마다 로그 run 이 2개 생기고
    # (2) fd 가 누수됐다. CLI start 경로로 일원화 — 로그·pid 관리는 marina.sh 가 전담.
    session_dir(root).mkdir(parents=True, exist_ok=True)
    env = marina_env(root)
    # codex worktree 는 dashboard 기동 시 prepare 완료 — claude worktree 는 미attach 면 start 가 attach 수행
    env["MARINA_SKIP_PREPARE"] = "1" if has_attached_subrepos(root) else "0"
    project = project_for(root)
    if not project:
        raise ValueError("등록된 프로젝트를 찾을 수 없습니다")
    targets = compose_start_targets(root, project, [service])
    block, reservation = acquire_memory_reservation(root, targets, force=force)
    if block:
        return block

    def _do_start():
        _marina_cli_logged(root, "start", f"--{service}", timeout=LIFECYCLE_TIMEOUT,
                           extra_env={"MARINA_SKIP_PREPARE": env["MARINA_SKIP_PREPARE"]})

    return _spawn_lifecycle(
        busy_key(root, service), "start", _do_start, reservation_token=reservation,
    )

def restart_service(root: Path, service: str, force: bool = False) -> dict[str, Any]:
    block, reservation = acquire_memory_reservation(root, [], force=force)
    if block:
        return block
    return _spawn_lifecycle(busy_key(root, service), "restart",
                            lambda: _marina_cli_logged(root, "restart", f"--{service}", timeout=LIFECYCLE_TIMEOUT),
                            reservation_token=reservation)

def rebuild_service(root: Path, service: str, force: bool = False) -> dict[str, Any]:
    project = project_for(root)
    if not project:
        raise ValueError("등록된 프로젝트를 찾을 수 없습니다")
    targets = compose_start_targets(root, project, [service])
    block, reservation = acquire_memory_reservation(root, targets, force=force)
    if block:
        return block
    return _spawn_lifecycle(busy_key(root, service), "rebuild",
                            lambda: _marina_cli_logged(root, "rebuild", f"--{service}", timeout=LIFECYCLE_TIMEOUT),
                            reservation_token=reservation)

def clean_rebuild_service(root: Path, service: str, force: bool = False) -> dict[str, Any]:
    project = project_for(root)
    if not project:
        raise ValueError("등록된 프로젝트를 찾을 수 없습니다")
    targets = compose_start_targets(root, project, [service])
    block, reservation = acquire_memory_reservation(root, targets, force=force)
    if block:
        return block
    return _spawn_lifecycle(busy_key(root, service), "clean-rebuild",
                            lambda: _marina_cli_logged(root, "clean-rebuild", f"--{service}", timeout=LIFECYCLE_TIMEOUT),
                            reservation_token=reservation)

def clear_worktree_cache(root: Path, category: str = "all") -> dict[str, Any]:
    by_category = cache_items_by_category(root)
    if category != "all" and category not in by_category:
        raise ValueError("unknown cache category")
    targets = [item for cat, items in by_category.items() if category in ("all", cat) for item in items]
    removed: list[str] = []
    freed = 0
    if any(item.get("type") == "volume" for item in targets):
        _blocked = remote_owner_block(root)       # 원격 볼륨을 지우기 전 주인 확인(로컬이면 None)
        if _blocked:
            raise ValueError(_blocked)
    for item in targets:
        size = int(item.get("sizeMb") or 0)
        try:
            if item.get("type") == "volume":
                volume = str(item.get("volume") or "")
                docker_volume_rm(volume, **({"root": root} if docker_env(root) is not None else {}))
                removed.append(volume)
            else:
                path = item.get("path")
                if not isinstance(path, Path):
                    continue
                if not size:
                    size = disk_usage_mb(path) or 0
                shutil.rmtree(path)
                try:
                    label = os.path.relpath(os.path.realpath(str(path)), os.path.realpath(str(root))).replace(os.sep, "/")
                except (ValueError, OSError):
                    label = str(path)
                removed.append(label)
            freed += size
        except (OSError, subprocess.CalledProcessError) as exc:
            label = str(item.get("volume") or item.get("name") or item.get("path") or "cache")
            removed.append(f"{label} (실패: {exc})")
    _worktree_info_cache.pop(str(root), None)
    _worktree_du_cache.pop(str(root), None)
    return {"removed": removed, "freedMb": freed}

def clear_worktree_images(root: Path) -> dict[str, Any]:
    items = compose_build_image_items(root)
    removed: list[str] = []
    freed = 0
    _blocked = remote_owner_block(root) if items else None     # 원격 이미지를 지우기 전 주인 확인(로컬이면 None)
    if _blocked:
        raise ValueError(_blocked)
    for item in items:
        image_id = str(item.get("imageId") or "")
        if not image_id:
            continue
        size = int(item.get("sizeMb") or 0)
        docker_image_rm(image_id, **({"root": root} if docker_env(root) is not None else {}))
        removed.append(image_id)
        freed += size
    _worktree_du_cache.pop(str(root), None)
    return {"removed": removed, "freedMb": freed}

def delete_merged_branch(source_repo: Path, branch: str) -> dict[str, Any]:
    # 안전 삭제(-d): 미머지 커밋이 있으면 git 이 거부 → skipped 로 보고
    try:
        git_output(["branch", "-d", branch], source_repo)
        return {"deleted": branch}
    except subprocess.CalledProcessError as exc:
        return {"skipped": branch, "reason": (exc.output or "").strip()[-200:]}
    except Exception as exc:
        return {"skipped": branch, "reason": str(exc)[-200:]}

def bootout_session_dashboard(sid: str) -> None:
    # worktree 삭제 후 launchd 에 세션 라벨이 유령으로 남는 것 방지 (best-effort)
    if not shutil.which("launchctl"):
        return
    # 신 라벨 + 리네이밍 전 설치본 라벨 둘 다 정리
    for label in (f"marina.dashboard.{sid}", f"dev.codex.session-dashboard.{sid}"):
        subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

def _expose_cors_targets(xm_gateway: dict) -> dict:
    """x-marina.gateway.expose 에서 `gateway:svc` 로 지목된 be → 그 consumer 서비스명 목록(=CORS 허용 origin 의 주인).
    `origin:` 은 same-origin 이라 CORS 불요 → 제외. consumer 가 비대표(admin 등)여도 그 origin 을 허용해야
    하므로 bool 이 아니라 consumer 목록을 스냅샷에 실어 보낸다(코덱스 P2)."""
    out = {}
    for consumer, envmap in ((xm_gateway or {}).get("expose") or {}).items():
        for _var, val in (envmap or {}).items():
            tok = _mc().parse_expose_token(str(val))
            if tok and tok[0] == "gateway":
                out.setdefault(tok[1], [])
                if consumer not in out[tok[1]]:
                    out[tok[1]].append(consumer)
    return {k: sorted(v) for k, v in out.items()}


def _gateway_services(root, proj: dict) -> list:
    return _compose_services(root, proj) if proj.get("kind", "compose") == "compose" else []


def _root_source(root) -> str:
    from marina_registry import root_source
    return root_source(root)


def _gateway_snapshot() -> list:
    """모든 워크트리 → {id, projectId, services:[{service,port,running,routes}]} (라이브 호스트포트). 게이트웨이 config 입력.
    routes = backing.json top-level gatewayRoutes[<service>](경로 prefix 리스트) — 브라우저 상대주소 be 호출을 대표 도메인에서 path 라우팅(limit#1)."""
    out = []
    for root in discover_roots():
        try:
            # (2026-10-28) 통째 session_payload 는 메모리·git status --untracked-files=all·로그까지 읽어 한 번에 git 97회·38초 —
            # 게이트웨이엔 서비스·포트만 필요하다
            proj = project_for(root) or {}
            p = {"id": session_id(root), "services": _gateway_services(root, proj)}
            pid = proj.get("id") or _root_source(root) or ""
        except Exception:
            continue
        groutes = {}; gprimary = ""; xm_gw = {}             # 선언형 — 감지 안 함(SPEC 원칙)
        try:                                                # x-marina.gateway (보관 compose, 새 SoT) 우선
            cfile = proj.get("composeFile", "docker-compose.yml")
            xm_gw = _mc().xmarina_for_stored(str(MARINA_HOME / str(pid) / cfile)).get("gateway") or {}
            xm_routes = xm_gw.get("routes") or {}
            gprimary = str(xm_gw.get("primary") or "")      # 대표 도메인 서비스(명시). 없으면 web-name 자동
        except Exception:
            xm_routes = {}
        if xm_routes:
            groutes = xm_routes
        else:                                               # 레거시 backing.json gatewayRoutes fallback (전환기)
            try:
                _bj = json.loads((MARINA_HOME / str(pid) / "backing.json").read_text(encoding="utf-8"))
                groutes = _bj.get("gatewayRoutes") or {}
            except Exception:
                groutes = {}
        cors_map = _expose_cors_targets(xm_gw)              # 도메인 모드 expose 타겟 → {be: [consumer...]} (그 be 서브도메인에 consumer origin CORS)
        out.append({"id": p.get("id"), "projectId": pid, "primary": gprimary,
                    "services": [{"service": s.get("service"), "port": s.get("port"), "running": s.get("running"),
                                  "routes": groutes.get(s.get("service")) or [],
                                  "cors": s.get("service") in cors_map,
                                  "corsConsumers": cors_map.get(s.get("service")) or []}
                                 for s in (p.get("services") or [])]})
    return out

_GW_DIR = MARINA_HOME / "gateway"
_GW_PORT_FILE = _GW_DIR / "port"
_GW_PID_FILE = _GW_DIR / "caddy.pid"
_GW_CONTROL = Path(__file__).resolve().parent / "marina-gateway-control.sh"


def _gw_pid_alive() -> bool:
    try:
        pid = int(_GW_PID_FILE.read_text().strip())
        os.kill(pid, 0)                                   # 존재 확인
        # PID 재사용 오판 방지 — 그 PID 가 실제 caddy 인지 검증(아니면 stale 로 간주)
        comm = subprocess.run(["ps", "-p", str(pid), "-o", "comm="],
                              capture_output=True, text=True, timeout=3).stdout
        return "caddy" in comm
    except Exception:
        return False


def _port_free(p: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", p))
            return True
        except OSError:
            return False


def _port_file_reusable_raw() -> int:
    """port 파일에 적힌 값(점유 여부 무관), 없거나 깨졌으면 0 — 포트가 바뀌었는지 알리는 용."""
    try:
        return int(_GW_PORT_FILE.read_text().strip())
    except Exception:
        return 0


def _port_file_reusable() -> int:
    """게이트웨이 미기동 상태에서 port 파일 값이 유효 범위·빈 포트면 그 값(재사용), 아니면 0."""
    try:
        p = int(_GW_PORT_FILE.read_text().strip())
        if not (0 < p < 65536):
            return 0
    except Exception:
        return 0
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            return 0


def _free_port_from(base: int, span: int = 50) -> int:
    """base 부터 위로 첫 빈 포트(127.0.0.1). base=3902 위로만 가 대시보드(3900)·프리뷰(3901)와 절대 안 겹침."""
    import socket
    for p in range(base, base + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return base


def _resolved_gateway_port() -> int:
    if _env("GATEWAY_PORT", ""):                          # 명시 지정이면 그대로
        return _GATEWAY_PORT
    try:
        return int(_GW_PORT_FILE.read_text().strip())     # 자동 기동 시 확정·기록한 포트
    except Exception:
        return _GATEWAY_PORT


def _gateway_port_ready(port: int) -> bool:
    """실제 marina Caddy runtime listener 확인. PID 생존이나 타 프로세스 포트 점유를 정상으로 보지 않는다."""
    return _gw().runtime_listens(port, timeout=0.3)


def ensure_gateway() -> None:
    """서비스 start 이벤트 — 라우트 대상(실행중·호스트포트 보유 서비스)이 있고 caddy 설치돼 있으면
    게이트웨이를 없을 때 자동 기동(비특권 포트, 권한 불요)하고 라우트를 반영한다. 절대 예외 안 던짐(서비스 흐름·데몬 안 깸)."""
    if not _GATEWAY_ON:
        return
    try:
        snap = _gateway_snapshot()
        if not any((s or {}).get("running") and str((s or {}).get("port") or "").isdigit()
                   for wt in (snap or []) for s in ((wt or {}).get("services") or [])):
            return                                        # 라우팅할 게 없으면 안 띄움
        if not _gw().caddy_bin():
            return                                        # caddy 미설치 → 조용히(나머지 marina 정상)
        running = _gw_pid_alive()
        if running:
            port = _resolved_gateway_port()
        else:
            # port 파일 값이 아직 빈 포트면 재사용 — 먼저 돈 cmd_up(expose env 주입)이 그 파일을 읽고/선기록하므로
            # 여기서 딴 포트를 고르면 주입 URL 과 기동 포트가 어긋난다(코덱스 P2). 못 쓰면 그때만 새로.
            # 단, 기본 포트(3902)가 비어 있으면 기본으로 복귀한다 — 한 번 3903 으로 밀리면 port 파일이 영영 붙잡던 것.
            # 이미 돌고 있는 게이트웨이는 건드리지 않고 이 미기동 경로에서만 복귀한다(살아 있는 걸 옮기면 연결이 끊김).
            if _env("GATEWAY_PORT", ""):
                port = _GATEWAY_PORT
            else:
                prev = _port_file_reusable_raw()
                port = _GATEWAY_PORT if _port_free(_GATEWAY_PORT) else (_port_file_reusable() or _free_port_from(_GATEWAY_PORT))
                if prev and prev != port:
                    sys.stderr.write(f"게이트웨이 포트 {prev}→{port}, 스택 재시작 필요(주입 URL 이 옛 포트)\n")
            _GW_DIR.mkdir(parents=True, exist_ok=True)
            _GW_PORT_FILE.write_text(str(port))
        listener_ready = running and _gateway_port_ready(port)
        if not running or not listener_ready:
            _GW_DIR.mkdir(parents=True, exist_ok=True)
            _GW_PORT_FILE.write_text(str(port))
            # 신규 기동과 PID-only 드리프트 복구 모두 desired config를 먼저 기록한다.
            _gw().write_config(_gw().build_caddyfile(snap, port), _GATEWAY_STATE)
            # 새 세션으로 — runtimed 안에서 띄운 caddy 가 같은 그룹이면 runtimed 가 갈아탈 때 launchd 가 함께 죽인다. 다음 runtimed 는 pid 파일로 이어 쓴다
            subprocess.run(["bash", str(_GW_CONTROL), "start"], start_new_session=True,
                           env={**os.environ, "MARINA_GATEWAY_PORT": str(port), "MARINA_HOME": str(MARINA_HOME)},
                           timeout=20, capture_output=True)
        _gw().apply(snap, port, _GATEWAY_STATE, force=running and not listener_ready)
    except Exception as exc:
        sys.stderr.write(f"gateway ensure 실패(무시): {exc}\n")


_BOOT_EVERY_S = 60.0
_boot_last = float("-inf")


def boot_gateway() -> None:
    """runtimed 가 뜰 때·틱마다 — 게이트웨이가 **꺼져 있으면** 띄운다(대시보드 없이 재부팅한 맥에서 caddy 가 안 뜨던 구멍).

    refresh_gateway 는 이미 떠 있을 때만 갱신하므로 이 경로가 따로 필요하다. 기동은 서비스 start 가 쓰던
    ensure_gateway 를 그대로 쓴다(라우팅할 실행 서비스가 있을 때만 띄움). `marina gateway stop` 으로 일부러 끈 경우
    (gateway/stopped-by-user)는 존중한다. 꺼져 있는 동안 5초마다 스냅샷을 뜨지 않도록 간격을 둔다. 절대 예외 안 던짐."""
    global _boot_last
    if not _GATEWAY_ON:
        return
    try:
        if (_GW_DIR / "stopped-by-user").exists() or not _gw().caddy_bin() or _gw_pid_alive():
            return
        now = time.time()
        if now - _boot_last < _BOOT_EVERY_S:
            return
        _boot_last = now
        ensure_gateway()
    except Exception as exc:
        sys.stderr.write(f"gateway boot 실패(무시): {exc}\n")


def refresh_gateway() -> None:
    """stop 등 이벤트 — 게이트웨이가 이미 떠있을 때만 라우트 reload(자동 기동은 안 함). caddy 없거나 미기동이면 no-op. 절대 예외 안 던짐."""
    if not _GATEWAY_ON:
        return
    try:
        if _gw().caddy_bin() and _gw_pid_alive():
            _gw().apply(_gateway_snapshot(), _resolved_gateway_port(), _GATEWAY_STATE)
    except Exception as exc:
        sys.stderr.write(f"gateway refresh 실패(무시): {exc}\n")
