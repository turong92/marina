#!/usr/bin/env python3
"""marina_worktree_gc.py — 유휴 워크트리 판정 + 삭제 전 안전 가드 (+ CLI `marina worktree gc`).

배경(2026-09-14 실측): mdc-main 워크트리 28개 중 22개가 세션·프로세스 0, 마지막 커밋 2~9주
전이었다. 워크트리당 1.5~8GB(node_modules)에 이미지 3~6GB × 서비스 수가 붙고, 감시 파일 수
폭증으로 fseventsd 가 4.5GB·CPU 100% 로 39일을 버텼다. "지워도 되는 것"을 기계가 골라 주고,
지우기 전에 잃을 게 없게 만드는 것이 이 모듈의 일이다.

**유휴 판정** (셋 다 만족해야 유휴):
  ① 붙은 에이전트 세션 0 — 작업중/대기/차단 상태이거나 살아있는 PTY(reachable)가 있는 세션이 없다.
  ② cwd 프로세스 0 — 기존 liveness 규칙 재사용(`ps comm` → lsof cwd → root, argv 파싱 금지).
  ③ 마지막 커밋 **과** 파일 mtime **모두** K일(기본 7) 초과. mtime 은 git 이 아는 파일(tracked +
     non-ignored untracked)만 본다 — node_modules·빌드 산출물의 churn 은 사람의 활동이 아니다.

**안전 가드** (삭제 전):
  (a) 루트 HEAD 가 detached 이고 어느 ref 에서도 닿지 않으면 메인 클론에 `backup/worktree-<name>-<date>` 브랜치.
  (b) 서브레포 클론(부모 기준 untracked 중첩 레포)에 원격 어디에도 없는 커밋이 있으면 메인 클론의 그
      서브레포로 같은 이름의 브랜치로 fetch 해 보존.
  (c) 서브레포 밖의 진짜 untracked/미커밋 파일이 있으면 삭제 대상에서 빼고 사유를 남긴다.
      (서브레포 안의 미커밋도 같은 이유로 뺀다 — remove 는 서브레포를 --force 로 지운다.)
      단 자동 정리(archive=True)는 서브레포 밖 미커밋·untracked·다시 못 만드는 ignored 를 막지 않고, 지우기 직전
      MARINA_HOME/cleanup-archive/<날짜>/<projectId>/<폴더>/ 에 diff.patch·untracked.tgz·meta.json 으로 묶어 둔 뒤 지운다(형 2026-12-17).

**잠든 방**: 잠금 주인이 방(Discord 세션)이고 방이 꺼져 있으면(에이전트 프로세스·그 폴더의 tmux 창 없음) 잠금을 활동으로
안 치고 기한만 SLEEPING_ROOM_DAYS(14)로 늘린다. 자동 삭제(auto_tick → gc_remove(auto=True))는 이 잠금을 풀고 지우며
삭제 직전 보관 표식(ARCHIVE_FILE)을 남겨 데몬이 방 채널을 지우지 않고 보관하게 한다.
CLI 는 판정·가드까지만, 수동 삭제는 대시보드 "유휴 정리"에서 골라서 한 번에(표식 없음 = 채널까지 정리).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable

from marina_state import MARINA_HOME, _env
from marina_registry import discover_all_roots, external_repos_for, is_source_checkout, project_label, source_root_for, subrepos_of, project_for
from marina_paths import read_meta, session_dir, session_id

GC_DAYS_DEFAULT = int(_env("GC_DAYS", "7"))      # 2026-09-17 형: "7일 사용 안 한 거 자동 gc" (배지·CLI·자동 정리가 같은 기준)
SLEEPING_ROOM_DAYS = 14      # 형(2026-12-17): 잠든 방(Discord 방 잠금만 남고 꺼진 것)은 최소 14일은 둔다 — 일반 기본 7일은 그대로
STRAY_DAYS = 14              # 형(2026-12-17): 마리나 밖 작업 폴더(프로젝트 레포의 git worktree 인데 .claude/worktrees/ 밖)는 마지막 커밋 14일 초과여야 지운다
SESSION_LOCK_OWNER = "marina-session"
ARCHIVE_DIR = MARINA_HOME / "worktree-archive"   # 자동 삭제가 남기는 보관 표식(root 마다 파일 하나 — 읽고-고쳐-쓰기 경쟁이 없다). 데몬(Discord)이 읽고 채널을 지우지 않고 보관한다
LIVE_AGENT_STATUSES = ("working", "blocked", "waiting")
MTIME_TTL = 600.0          # 파일 mtime 스캔은 stat 수만 번 — 10분 캐시(폴링마다 돌지 않게)
_mtime_cache: dict[str, tuple[float, int]] = {}


def _git(repo: Path, *args: str, timeout: float = 60) -> tuple[int, str]:
    try:
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)
        return out.returncode, (out.stdout or "").strip() or (out.stderr or "").strip()
    except Exception as exc:
        return 1, str(exc)


def _git_ok(repo: Path, *args: str, timeout: float = 60) -> str:
    code, text = _git(repo, *args, timeout=timeout)
    return text if code == 0 else ""


# (d) gitignore 된 로컬 파일 — git 이 모르니 (a)(b)(c) 어디에도 안 걸리고 백업도 못 만든다. 코드리뷰 Critical + 실측
#     (2026-09-17 mdc-main compaction-skill-control 워크트리의 gitignore 된 tasks/…/research.md·progress.md 과업 노트).
#     다시 만들 수 있는 것은 뺀다: 빌드 산출물·의존성 폴더, 마리나 관리 폴더(.workspace), 로그, 심링크,
#     원본 체크아웃의 같은 경로와 내용이 같은 파일(links copy 로 들어온 .env*.local·*local.yml 등).
_REGENERABLE_DIRS = {"node_modules", ".next", "dist", "build", "out", "target", ".gradle", ".venv", "venv", "__pycache__",
                     ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".turbo", ".cache", "coverage", ".parcel-cache",
                     ".nuxt", ".svelte-kit", ".expo", "DerivedData", "Pods",
                     # 형(2026-12-17, 맥미니 디스크 98%): 빌드 생성물·패키지 저장소만 남은 워크트리도 자동 삭제 대상
                     ".generated", ".pnpm-store"}
_REGENERABLE_FILES = {".DS_Store"}
_REGENERABLE_SUFFIXES = (".tsbuildinfo", ".pyc")
# 에이전트 작업 메모(.superpowers/sdd — 기록은 git 커밋이 정본)만. .superpowers 의 brainstorm·mockups·shots 는 사람이 볼 자료라 지키다
_REGENERABLE_PREFIXES = ((".superpowers", "sdd"),)
# untracked(ignore 도 안 된) 항목에는 좁은 목록만 — build·out·dist 같은 흔한 이름은 새 소스 폴더일 수 있다(prune_artifacts 와 같은 규칙)
_UNTRACKED_REGENERABLE_DIRS = {".generated", ".pnpm-store", "node_modules", "__pycache__"}
_IGNORED_WALK_LIMIT = 400


def _ignored_entries(repo: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "-C", str(repo), "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"],
                             capture_output=True, text=True, timeout=120)
    except Exception:
        return ["<git ls-files 실패>"]
    if out.returncode != 0:
        return ["<git ls-files 실패>"]
    return [e for e in out.stdout.split("\0") if e]


def _has_prefix(parts: list[str]) -> bool:
    return any(tuple(parts[i:i + len(pre)]) == pre for pre in _REGENERABLE_PREFIXES for i in range(len(parts)))


def _regenerable_path(rel: str) -> bool:
    parts = [p for p in rel.split("/") if p]
    return (not parts or parts[0] == ".workspace" or any(p in _REGENERABLE_DIRS for p in parts) or _has_prefix(parts) or parts[-1] in _REGENERABLE_FILES
            or parts[-1].endswith(".log") or parts[-1].endswith(_REGENERABLE_SUFFIXES))


def _untracked_regenerable_path(rel: str) -> bool:
    parts = [p for p in rel.split("/") if p]
    return bool(parts) and (any(p in _UNTRACKED_REGENERABLE_DIRS for p in parts) or _has_prefix(parts)
                            or parts[-1] in _REGENERABLE_FILES or parts[-1].endswith(_REGENERABLE_SUFFIXES))


def _untracked_regenerable(root: Path, rel: str) -> bool:
    """git status 의 untracked 항목이 다시 만들 수 있는 것뿐인가. git 은 untracked 폴더를 'apps/' 처럼 접어 주므로
    폴더면 안의 파일을 다 본다. 모르면 막는다: 파일이 너무 많거나, 못 읽는 폴더가 있으면 다시 못 만든다고 본다."""
    if _untracked_regenerable_path(rel):
        return True
    p = root / rel
    if not rel.endswith("/") or p.is_symlink() or not p.is_dir():
        return False
    errors: list[OSError] = []
    walked = 0
    for dirpath, dirnames, filenames in os.walk(p, onerror=errors.append):
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames
                       if not _untracked_regenerable_path((base / d).relative_to(root).as_posix() + "/")]   # 생성물 폴더는 안 들어간다
        for name in filenames:
            walked += 1
            f = base / name
            if walked > _IGNORED_WALK_LIMIT:
                return False
            if not f.is_symlink() and not _untracked_regenerable_path(f.relative_to(root).as_posix()):
                return False
    return not errors


def regenerable_untracked(root: Path) -> list[str]:
    """지워도 되는 untracked 항목(가드가 사유에서 뺀 것). 삭제 직전에 이것만 먼저 지워야 git worktree remove 가 통과한다."""
    _, untracked = _own_changes(root)
    return [p for p in untracked if _untracked_regenerable(root, p)]


def _same_file(a: Path, b: Path) -> bool:
    import filecmp
    try:
        return b.is_file() and a.stat().st_size == b.stat().st_size and filecmp.cmp(str(a), str(b), shallow=False)
    except OSError:
        return False


def unrecoverable_ignored(root: Path, limit: int = 20) -> list[str]:
    """워크트리를 지우면 영영 사라지는 gitignore 파일(최대 limit 개 경로). 판단 불가(git 실패·너무 많음)도 항목으로 돌려준다
    — '모르면 안전하지 않다'."""
    try:
        source = source_root_for(root)
    except Exception:
        source = root
    nested = nested_repos(root)
    found: list[str] = []
    for repo_rel in [""] + list(nested):
        repo = root / repo_rel if repo_rel else root
        src_repo = source / repo_rel if repo_rel else source
        for entry in _ignored_entries(repo):
            rel = entry.rstrip("/")
            full = f"{repo_rel}/{rel}" if repo_rel else rel
            if entry.startswith("<"):
                found.append(f"{full or '.'}: 판단 불가")
                continue
            if not repo_rel and any(rel == n or rel.startswith(n + "/") for n in nested):
                continue                                   # 중첩 레포는 자기 차례에 본다
            if _regenerable_path(rel):
                continue
            p = repo / rel
            if p.is_symlink():
                continue
            if p.is_file():
                if not _same_file(p, src_repo / rel):
                    found.append(full)
            elif p.is_dir():
                walked = 0
                for f in sorted(p.rglob("*")):
                    walked += 1
                    if walked > _IGNORED_WALK_LIMIT:
                        found.append(f"{full}/ (파일이 너무 많아 판단 불가)")
                        break
                    frel = f.relative_to(repo).as_posix()
                    if f.is_symlink() or not f.is_file() or _regenerable_path(frel):
                        continue
                    if not _same_file(f, src_repo / frel):
                        found.append(f"{full}/")
                        break
            if len(found) >= limit:
                return found
    return found


def nested_repos(root: Path) -> list[str]:
    from marina_lifecycle import _nested_repos     # 같은 규칙(심링크 제외·등록분 합침) — 두 벌 두지 않는다
    return _nested_repos(root)


# ── ③ 파일 mtime ─────────────────────────────────────────────────────────────

def latest_file_mtime(root: Path, refresh: bool = False) -> int:
    """워크트리(+중첩 레포)의 git 이 아는 파일 중 가장 최근 mtime(epoch s). 없으면 0.

    `git ls-files --cached --others --exclude-standard` 라 ignore 된 node_modules·dist 는 안 본다 —
    그 안은 설치·빌드가 건드리는 것이지 사람이 일한 흔적이 아니다."""
    key = str(root)
    cached = _mtime_cache.get(key)
    if cached and not refresh and time.time() - cached[0] < MTIME_TTL:
        return cached[1]
    latest = 0
    for repo in [root, *(root / name for name in nested_repos(root))]:
        try:
            out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                                 capture_output=True, timeout=120)
        except Exception:
            continue
        for rel in out.stdout.split(b"\0"):
            # .workspace/ 는 마리나 자기 폴더(로그·터미널 상태) — 데몬이 쓰는 것이지 사람의 활동이 아니다
            # (세션 폴더의 mtime 은 worktree_info.lastTs 가 따로 반영한다)
            if not rel or rel.startswith(b".workspace/"):
                continue
            try:
                st = os.lstat(repo / os.fsdecode(rel))
            except OSError:
                continue
            # 폴더 항목(중첩 레포·접힌 untracked 폴더)의 mtime 은 안의 것을 지우기만 해도 바뀐다 — 활동이 아니다(2026-12-17)
            if stat.S_ISDIR(st.st_mode):
                continue
            if st.st_mtime > latest:
                latest = int(st.st_mtime)
    _mtime_cache[key] = (time.time(), latest)
    return latest


# ── 유휴 판정 ────────────────────────────────────────────────────────────────

def attached_agents(agents: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """"붙어 있는" 세션 — 상태가 살아있거나(작업중·대기·차단) 마리나가 그 PTY 를 쥐고 있는 것.
    끝났거나(completed) 프로세스 없는 idle 트랜스크립트는 영원히 남으니 세지 않는다."""
    return [a for a in (agents or []) if a.get("status") in LIVE_AGENT_STATUSES or a.get("reachable")]


def idle_verdict(root: Path, info: dict[str, Any], agents: list[dict[str, Any]] | None,
                 live_cwds: set[Path], days: int | None = None, now: float | None = None) -> dict[str, Any]:
    """카드/CLI 공통 판정. info = worktree_info(root) — 커밋 시각은 lastCommitTs(세션 폴더 mtime 을
    섞은 lastTs 가 아니라). 세션 폴더는 데몬이 부팅 때마다 건드려 "지금"이 되므로 활동 신호가 못 된다
    (실측 2026-09-14: 재시작 후 워크트리 6개 전부 당일 mtime). 세션·프로세스는 ①②가 따로 본다.
    mtime 스캔은 커밋 기준으로 이미 K일을 넘긴 것에만 한다(대부분의 활성 워크트리는 여기서 끝)."""
    from marina_liveness import lock_holds, root_has_live_agent, tmux_pane_cwds
    days = GC_DAYS_DEFAULT if days is None else int(days)
    now = time.time() if now is None else now
    attached = attached_agents(agents)
    live_proc = root_has_live_agent(root, live_cwds or set())
    # git 표준 잠금 = "쓰는 중"(Discord 세션·Claude Code 세션 등). 죽은 프로세스가 남긴 낡은 잠금은 무시(스펙 실측 6)
    lock = None if live_proc else lock_holds(root)
    # 잠든 방: 잠금 주인이 방(Discord 세션)이고 방이 꺼져 있다(에이전트 프로세스·그 폴더의 tmux 창 없음) — 잠금은 방이 남긴
    # 흔적일 뿐 활동이 아니다. 기한만 SLEEPING_ROOM_DAYS 로 늘린다. tmux 를 못 읽으면(모름) 쓰는 중으로 둔다.
    sleeping = False
    if lock and lock["owner"] == SESSION_LOCK_OWNER:
        panes = tmux_pane_cwds()
        if panes is not None and not root_has_live_agent(root.resolve(), panes):   # pane 경로는 resolve 된 값 — root 도 맞춘다
            sleeping, lock = True, None
            days = max(days, SLEEPING_ROOM_DAYS)
    out: dict[str, Any] = {"gcDays": days, "gcIdle": False, "gcIdleDays": None,
                           "gcAgents": len(attached), "gcLiveProcess": bool(live_proc)}
    if sleeping:
        out["gcSleepingRoom"] = True
    if lock:
        out["gcLocked"] = lock["reason"]
    last_ts = int(info.get("lastCommitTs") if info.get("lastCommitTs") is not None else (info.get("lastTs") or 0))
    if last_ts:
        out["gcIdleDays"] = round((now - last_ts) / 86400, 1)
    if attached or live_proc or lock:
        return out
    if last_ts and (now - last_ts) / 86400 <= days:
        return out                                   # 커밋/세션이 최근 — 스캔 없이 활성
    file_ts = latest_file_mtime(root)
    last = max(last_ts, file_ts)
    if not last:
        return out                                   # 판정 근거 없음 — 유휴로 부르지 않는다
    idle_days = (now - last) / 86400
    out["gcIdleDays"] = round(idle_days, 1)
    out["gcIdle"] = idle_days > days
    return out


# ── 안전 가드 ────────────────────────────────────────────────────────────────

def backup_branch_name(name: str, date: str | None = None, kind: str = "worktree") -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "-", str(name or "")).strip("-.") or "worktree"
    return f"backup/{kind}-{slug}-{date or time.strftime('%Y%m%d')}"


def _unique_branch(repo: Path, name: str, sha: str) -> tuple[str, bool]:
    """(이름, 이미 같은 sha 로 있음). 같은 이름이 다른 커밋을 가리키면 시각을 붙인다(남의 백업을 덮지 않는다)."""
    existing = _git_ok(repo, "rev-parse", "--verify", "-q", f"refs/heads/{name}")
    if existing and existing != sha:
        return f"{name}-{time.strftime('%H%M%S')}", False
    return name, bool(existing)


def _reachable_from_any_ref(repo: Path, sha: str) -> bool:
    out = _git_ok(repo, "for-each-ref", f"--contains={sha}", "--format=%(refname)", "refs/heads", "refs/remotes")
    return bool(out)


def _unpushed_count(repo: Path) -> int | None:
    """원격 어디에도 없는 HEAD 쪽 커밋 수. 원격이 하나도 없으면 전부가 그렇다(그게 맞다)."""
    code, text = _git(repo, "rev-list", "--count", "HEAD", "--not", "--remotes")
    if code != 0 or not text.isdigit():
        return None
    return int(text)


def _own_changes(repo: Path) -> tuple[list[str], list[str]]:
    """(미커밋 수정, untracked) — 중첩 레포·마리나 자기 폴더는 뺀다(방 상태 판정과 같은 규칙)."""
    from marina_worktrees import own_changed_paths
    # _git 은 strip 을 한다 — porcelain 의 첫 레코드(" M a") 앞 공백이 날아가면 경로가 뭉개진다. 사용자 설정(untracked 숨김)에 흔들리지 않게 -unormal,
    # 비 UTF-8 이름은 surrogateescape. 못 읽으면 "변경 없음"이 아니라 예외 — 모르는 채 보관 안 하고 지우면 untracked 를 잃는다.
    text = _git_bytes(repo, "status", "--porcelain", "-z", "-unormal", timeout=120).decode("utf-8", "surrogateescape")
    own = set(own_changed_paths(text, repo))
    modified: list[str] = []
    untracked: list[str] = []
    records = [r for r in text.split("\0") if r.strip()]
    i = 0
    while i < len(records):
        rec = records[i]
        i += 1
        if rec[:1] in ("R", "C"):
            i += 1
        path = rec[3:] if len(rec) > 3 else ""
        if path not in own:
            continue
        (untracked if rec.startswith("?? ") else modified).append(path)
    return modified, untracked


def _preserve_into(main_repo: Path, src_repo: Path, sha: str, name: str, apply: bool) -> dict[str, Any]:
    """src_repo 의 sha 를 main_repo 의 refs/heads/<name> 으로 보존. 워크트리면 객체를 이미 공유하므로
    `branch` 로 끝나고, 별도 클론이면 fetch 로 가져온다."""
    name, existed = _unique_branch(main_repo, name, sha)
    item = {"repo": str(main_repo), "branch": name, "sha": sha[:12], "created": False, "existed": existed}
    if not apply or existed:
        return item                       # 이미 같은 커밋으로 보존돼 있다 — 다시 만들 것 없음(멱등)
    code, _ = _git(main_repo, "branch", "--no-track", name, sha)
    if code != 0:
        code, err = _git(main_repo, "fetch", "-q", "--no-tags", str(src_repo), f"{sha}:refs/heads/{name}", timeout=300)
        if code != 0:
            item["error"] = err[-200:]
            return item
    item["created"] = True
    return item


CLEANUP_ARCHIVE_DIR = MARINA_HOME / "cleanup-archive"   # 형(2026-12-17): 자동 정리가 지우기 직전 묶어 두는 "안 올린 파일" 보관소(<날짜>/<projectId>/<폴더>/)
_ARCHIVE_IGNORED_LIMIT = 500


def _newest_mtime(root: Path, rels: list[str], now: float) -> float:
    """rels(미커밋·untracked 경로, 폴더면 안의 파일까지)의 가장 최근 mtime. 이미 지워진 파일은 건너뛴다.
    그 밖에 읽을 수 없는 것은 now(주입)로 본다(모르면 최근)."""
    newest = 0.0
    for rel in rels:
        p = root / rel
        try:
            newest = max(newest, p.lstat().st_mtime)
            if p.is_dir() and not p.is_symlink():
                for dirpath, _dirs, files in os.walk(p):
                    for name in files:
                        try:
                            newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
                        except FileNotFoundError:
                            continue
        except FileNotFoundError:
            continue
        except OSError:
            return now
    return newest


_ARCHIVE_DIFF_OPTS = ["--binary", "--no-textconv", "--no-ext-diff", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "-U3"]   # 사용자 git 설정(noprefix·textconv·ext diff)에 흔들리지 않게
ARCHIVE_MAX_BYTES = 500 * 1024 * 1024          # 보관 한 폴더의 untracked·ignored 합산 상한 — 넘으면 보관 실패=지우지 않음
CLEANUP_ARCHIVE_KEEP_DAYS = 30                 # cleanup-archive 날짜 폴더는 이 일수가 지나면 auto_tick 이 지운다
_NESTED_WALK_LIMIT = 20000


def _git_bytes(repo: Path, *args: str, timeout: float = 300) -> bytes:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError(f"git {args[0]} 실패: " + out.stderr.decode("utf-8", "replace")[-200:])
    return out.stdout


def _contains_git(path: Path) -> bool:
    """path 안(어느 깊이든)에 .git 이 있는가. 다 못 보면(너무 많음·못 읽음) 있다고 본다 — 모르면 막는다."""
    errors: list[OSError] = []
    walked = 0
    for dirpath, dirnames, filenames in os.walk(path, onerror=errors.append):
        if ".git" in dirnames or ".git" in filenames:
            return True
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not _untracked_regenerable_path((base / d).relative_to(path).as_posix() + "/")]   # 상대경로로 — 절대경로에 node_modules 가 있어도 안쪽을 건너뛰지 않게
        walked += len(dirnames) + len(filenames)
        if walked > _NESTED_WALK_LIMIT:
            return True
    return bool(errors)


def _hidden_nested(root: Path, status_text: str) -> str | None:
    """git status 에서 own_changed_paths 가 빼 버리는 것 — 중첩 레포(깊이·이름 무관)와 gitlink(서브모듈) 변경. 있으면 그 경로.
    깊이 1의 점 없는 서브레포(nested_repos)는 가드·remove_worktree 가 따로 다룬다."""
    known = set(nested_repos(root))
    gitlinks: set[str] | None = None
    records = [r for r in status_text.split("\0") if r.strip()]
    i = 0
    while i < len(records):
        rec = records[i]
        i += 1
        if rec[:1] in ("R", "C"):
            i += 1
        path = rec[3:] if len(rec) > 3 else ""
        if not path:
            continue
        if rec.startswith("?? "):
            if path.rstrip("/") == ".workspace" or path.startswith(".workspace/"):
                continue                       # git 밖 파일은 workspace_work_files 가 본다 — 서브모듈 변경은 아래에서 막는다
            if path.endswith("/") and path.rstrip("/") not in known and not _untracked_regenerable(root, path) and _contains_git(root / path):
                return path
            continue
        if gitlinks is None:
            gitlinks = {e.split(b"\t", 1)[1].decode("utf-8", "surrogateescape") for e in _git_bytes(root, "ls-files", "-s", "-z").split(b"\0")
                        if e.startswith(b"160000 ") and b"\t" in e}
        if path.rstrip("/") in gitlinks:
            return path
    return None


def _archive_files(root: Path, ignored: list[str]) -> list[str]:
    """tar 에 담을 파일 목록(파일 단위·정렬) — untracked 는 `git ls-files --others --exclude-standard`, ignored 는 unrecoverable_ignored 결과를 파일로 풀어서.
    폴더째 add 하면 그 안의 ignored 빌드 산출물까지 GB 로 들어간다."""
    files: set[str] = set()
    for raw in _git_bytes(root, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0"):
        rel = os.fsdecode(raw)
        if rel and not rel.endswith("/") and not _untracked_regenerable_path(rel) and rel.split("/")[0] != ".workspace":   # 루트 .workspace 만 — workspace_work_files 가 따로 막는다
            files.add(rel)
    for entry in ignored:
        rel = entry.rstrip("/")
        p = root / rel
        if p.is_symlink():
            continue
        if p.is_file():
            files.add(rel)
        elif p.is_dir():
            for dirpath, dirnames, names in os.walk(p):
                base = Path(dirpath)
                dirnames[:] = [d for d in dirnames if not _regenerable_path((base / d).relative_to(root).as_posix())]
                for name in names:
                    f = base / name
                    frel = f.relative_to(root).as_posix()
                    if not f.is_symlink() and not _regenerable_path(frel):
                        files.add(frel)
    return sorted(files)


_MARINA_WS_DIRS = (".workspace/marina/", ".workspace/dev-sessions/")    # 마리나가 쓰는 자리(marina_paths.session_dir) — 로그·별칭


def _kept_ignored(repo: Path, entry: str) -> bool:
    """외부 레포의 ignore 된 항목이 지우면 잃는 것인가. _regenerable_path 는 .workspace·로그도 다시 만든다고 치므로 쓰지 않는다."""
    parts = entry.rstrip("/").split("/")
    return not (any(p in _REGENERABLE_DIRS for p in parts) or parts[-1] in _REGENERABLE_FILES or (repo / entry.rstrip("/")).is_symlink())


def _clean_external(root: Path, rel: str) -> bool:
    """rel(`.workspace/external/<이름>/`)이 프로젝트에 등록된 외부 레포를 마리나가 붙인 worktree 이고, 지워도 잃을 게 없는가 —
    미커밋·untracked·ignore 된 파일(재생성 폴더 빼고)이 없고 HEAD 가 어느 브랜치에든 있다(브랜치는 원본 레포에 남는다). 모르면 False(막는다)."""
    source = next((e["source"] for e in external_repos_for(root) if rel == f".workspace/external/{e['name']}/"), "")
    if not source:
        return False
    try:
        common = [os.path.realpath(os.fsdecode(_git_bytes(p, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=60)).strip())
                  for p in (root / rel, Path(source))]
        return (common[0] == common[1] and os.path.realpath(root / rel) != os.path.realpath(source)
                and not _git_bytes(root / rel, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none", timeout=120).strip()
                and not any(_kept_ignored(root / rel, e) for e in _ignored_entries(root / rel))
                and bool(_git_bytes(root / rel, "for-each-ref", "--count=1", "--contains", "HEAD", "refs/heads", "refs/remotes", timeout=60).strip()))
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False


def workspace_work_files(root: Path) -> list[str]:
    """진짜 폴더인 .workspace(루트·서브레포) 안에서 git 에 없는 작업 파일(ignore 된 것 포함). 레포에 따라 .workspace 가 공용 폴더 링크가 아니라
    작업 폴더다 — 여기 것은 보관 목록에서 빠지므로 있으면 폴더를 지우지 않는다(2026-12-25 pixel-game 의 .workspace/share 가 보관 없이 사라졌다)."""
    found: list[str] = []
    for name in [""] + list(nested_repos(root)):
        repo = root / name if name else root
        ws = repo / ".workspace"
        if ws.is_symlink() or not ws.is_dir():
            continue
        cp = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--others", "--", ".workspace"], capture_output=True, timeout=120)
        if cp.returncode != 0 or cp.stderr.strip():        # 못 읽는 폴더는 경고만 내고 0 으로 끝난다 — 모르면 막는다
            raise RuntimeError(f".workspace 를 다 읽지 못함: {os.fsdecode(cp.stderr)[-120:].strip()}")
        for raw in cp.stdout.split(b"\0"):
            rel = os.fsdecode(raw)
            if rel and not rel.startswith(_MARINA_WS_DIRS) and not (repo / rel.rstrip("/")).is_symlink() and rel.rsplit("/", 1)[-1] not in _REGENERABLE_FILES \
                    and (name or not _clean_external(root, rel)):
                found.append(f"{name}/{rel}" if name else rel)
    return found


def _loss_snapshot(root: Path) -> dict[str, Any]:
    """지우면 잃는 것의 한 장면 — 보관할 것(modified·untracked·ignored·files·diff·staged)과 지문(fp). 보관할 수 없으면 RuntimeError.
    같은 함수로 삭제 직전에 다시 떠서 지문이 같을 때만 지운다."""
    status = _git_bytes(root, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=none",
                        timeout=120).decode("utf-8", "surrogateescape")    # 사용자 git 설정(untracked 숨김·서브모듈 무시)에 흔들리지 않게
    bad = _hidden_nested(root, status)
    if bad:
        raise RuntimeError(f"중첩 레포·서브모듈({bad})은 보관할 수 없다")
    registered = set(subrepos_of(root))
    loose = [n for n in nested_repos(root) if n not in registered]
    if loose:                                  # 등록 안 된 깊이 1 클론은 루트 --force 가 폴더째 지운다 — 마리나가 되살리지도 못한다
        raise RuntimeError(f"등록 안 된 중첩 레포({', '.join(loose[:3])})는 보관할 수 없다")
    external = root / ".workspace" / "external"
    if not (root / ".workspace").is_symlink() and external.is_dir() and any(external.iterdir()):   # 링크면 공용 폴더 — 그 안은 이 방 것이 아니다
        raise RuntimeError(".workspace/external 에 외부 레포가 있어 보관할 수 없다")
    ws_work = workspace_work_files(root)
    if ws_work:
        raise RuntimeError(f".workspace 안에 작업 파일 {len(ws_work)}개({ws_work[0]})가 있어 지우지 않는다")
    heads: dict[str, str] = {}
    for name in nested_repos(root):
        if _git_bytes(root / name, "status", "--porcelain", "-z", "-unormal", timeout=120).strip(b"\0"):
            raise RuntimeError(f"서브레포 {name} 에 미커밋 변경이 있어 보관할 수 없다")
        heads[name] = _git_ok(root / name, "rev-parse", "--verify", "-q", "HEAD")
    modified, untracked_all = _own_changes(root)
    untracked = [p for p in untracked_all if not _untracked_regenerable(root, p)]
    ignored = unrecoverable_ignored(root, limit=_ARCHIVE_IGNORED_LIMIT)
    if any("판단 불가" in x for x in ignored) or len(ignored) >= _ARCHIVE_IGNORED_LIMIT:
        raise RuntimeError("gitignore 파일을 다 헤아릴 수 없어 보관할 수 없다")
    files = _archive_files(root, ignored)
    stats: list[list[Any]] = []
    total = 0
    for rel in files:
        st = os.lstat(root / rel)
        total += st.st_size
        if total > ARCHIVE_MAX_BYTES:
            raise RuntimeError(f"보관 크기 상한({ARCHIVE_MAX_BYTES // (1024 * 1024)}MB)을 넘어 보관할 수 없다")
        stats.append([rel, st.st_size, st.st_mtime_ns])
    diff = _git_bytes(root, "diff", "HEAD", *_ARCHIVE_DIFF_OPTS)
    staged = _git_bytes(root, "diff", "--cached", *_ARCHIVE_DIFF_OPTS)
    if total + len(diff) + len(staged) > ARCHIVE_MAX_BYTES:
        raise RuntimeError(f"보관 크기 상한({ARCHIVE_MAX_BYTES // (1024 * 1024)}MB)을 넘어 보관할 수 없다")
    h = hashlib.sha256()
    h.update(json.dumps([modified, untracked, stats, heads], ensure_ascii=True).encode())
    h.update(b"\0" + diff + b"\0" + staged)
    return {"modified": modified, "untracked_all": untracked_all, "untracked": untracked, "ignored": ignored, "files": files,
            "diff": diff, "staged": staged, "fp": h.hexdigest()}


def _archive_dest(project_id: str, name: str) -> Path:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "-", str(project_id or "")).strip("-.") or "project"
    base = CLEANUP_ARCHIVE_DIR / time.strftime("%Y%m%d") / slug
    dest = base / name
    n = 1
    while dest.exists():                      # 같은 날 같은 이름이 또 있으면 덮지 않는다
        n += 1
        dest = base / f"{name}-{n}"
    return dest


def _write_archive(dest: Path, root: Path, files: list[str], patches: dict[str, bytes], ws_meta: list[Path], meta: dict[str, Any]) -> None:
    """보관 폴더 하나를 쓴다. 실패하면 흔적을 지우고 예외."""
    try:
        dest.mkdir(parents=True)
        for name, data in patches.items():
            (dest / name).write_bytes(data)
        if files:
            with tarfile.open(dest / "untracked.tgz", "w:gz") as tf:
                for rel in files:
                    tf.add(str(root / rel), arcname=rel, recursive=False)
        if ws_meta:
            (dest / "workspace-meta").mkdir()
            for f in ws_meta:
                shutil.copy2(f, dest / "workspace-meta" / f.name)
        (dest / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def _workspace_changes(repo: Path, work: list[str]) -> dict[str, Any] | None:
    """진짜 폴더인 .workspace 에서 repo 를 지우면 잃는 것 — git 밖 파일(work) + 추적 파일의 수정·추가. 없으면 None, 담을 수 없으면 RuntimeError.
    추적 파일 삭제는 내용이 HEAD 에 있어 뺀다. 고친 추적 파일은 patch 대신 파일째 담는다(filter·LFS 에 흔들리지 않게).
    index 에만 있는 내용(올린 뒤 또 고치거나 지움)은 staged.patch 로 남긴다."""
    base = _git_ok(repo, "rev-parse", "--verify", "-q", "HEAD") or _git_ok(repo, "hash-object", "-t", "tree", "/dev/null")   # 첫 커밋 전이면 빈 트리

    def names(*args: str) -> set[str]:
        out = _git_bytes(repo, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=none", *args, "--", ".workspace")
        return {os.fsdecode(raw) for raw in out.split(b"\0") if raw}

    changed = names(base)
    staged = names("--cached", "--diff-filter=d", base)
    bad = [p for p in work if p.endswith("/")] + sorted(p for p in changed | staged if (repo / p).is_dir() and not (repo / p).is_symlink())
    if bad:
        raise RuntimeError(f".workspace 안의 git 레포는 보관할 수 없음: {', '.join(bad[:3])}")
    modified = sorted(p for p in changed | staged if os.path.lexists(repo / p))
    files = sorted({*work, *modified})
    size = sum(os.lstat(repo / p).st_size for p in files)
    patch = b""
    if size <= ARCHIVE_MAX_BYTES and staged & names():
        patch = _git_bytes(repo, "diff", "--cached", *_ARCHIVE_DIFF_OPTS, "--no-renames", "--diff-filter=d", base, "--", ".workspace")
    if size + len(patch) > ARCHIVE_MAX_BYTES:
        raise RuntimeError(f".workspace 가 보관 크기 상한({ARCHIVE_MAX_BYTES // (1024 * 1024)}MB)을 넘어 보관할 수 없다")
    return {"files": files, "patch": patch, "modified": sorted(changed | staged), "stats": _file_stats(repo, files)} if files or patch else None


def _file_stats(repo: Path, files: list[str]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for rel in files:
        st = os.lstat(repo / rel) if os.path.lexists(repo / rel) else None
        out.append([rel, st.st_size, st.st_mtime_ns] if st else [rel])
    return out


def _workspace_snapshot(root: Path) -> list[tuple[str, dict[str, Any]]]:
    """레포(루트 "" + 중첩)별로 .workspace 에서 지우면 잃는 것. 잃을 게 없는 레포는 뺀다."""
    work = workspace_work_files(root)
    todo: list[tuple[str, dict[str, Any]]] = []
    for name in [""] + nested_repos(root):
        prefix = f"{name}/" if name else ""
        found = _workspace_changes(root / name, [p[len(prefix):] for p in work if p.startswith(prefix + ".workspace/")])
        if found:
            todo.append((name, found))
    return todo


def room_fingerprint(root: Path, workspace: list[tuple[str, dict[str, Any]]] | None = None) -> str:
    """사람이 방을 지울 때 쓰는 지문 — .workspace 작업 파일 + 레포마다 HEAD 와 미커밋 변경. 보관(wip 커밋·묶음)이 끝난 뒤 한 번,
    삭제 직전에 _unchanged_since_archive 로 한 번 더 뜬다. workspace = 묶을 때 뜬 장면(묶는 사이 바뀐 것도 잡게 그것을 쓴다)."""
    from marina_worktrees import own_changed_paths
    found = _workspace_snapshot(root) if workspace is None else workspace
    repos = []
    for name in [""] + nested_repos(root):
        repo = root / name
        status = _git_bytes(repo, "status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none", timeout=120)
        repos.append([name, _git_ok(repo, "rev-parse", "--verify", "-q", "HEAD"), _file_stats(repo, own_changed_paths(os.fsdecode(status), repo))])
    marks = [[name, f["stats"]] for name, f in found if f["stats"]]
    return hashlib.sha256(json.dumps([marks, repos], ensure_ascii=True).encode()).hexdigest()


def archive_workspace(root: Path) -> tuple[list[str], list[tuple[str, dict[str, Any]]]]:
    """사람이 방을 지우기 전 .workspace(루트·서브레포)의 작업 파일을 CLEANUP_ARCHIVE_DIR 에 묶는다 — 레포마다 보관 폴더 하나.
    → (보관 폴더 경로들, 묶은 장면). 커밋하지 않는 이유: ignore 된 것·비밀·큰 파일이 섞인다. 하나라도 못 담으면 아무것도 남기지 않고 예외."""
    todo = _workspace_snapshot(root)
    project = project_for(root)
    done: list[str] = []
    try:
        for name, found in todo:
            repo = root / name
            dest = _archive_dest(str(project["id"]) if project else "", "-".join([session_id(root), *([re.sub(r"[^0-9A-Za-z._-]+", "-", name)] if name else [])]))
            _write_archive(dest, repo, found["files"], {"staged.patch": found["patch"]} if found["patch"] else {}, [],
                           {"root": str(repo), "branch": _git_ok(repo, "branch", "--show-current") or None,
                            "head": _git_ok(repo, "rev-parse", "--verify", "-q", "HEAD"), "backup": None,
                            "modified": found["modified"], "kept": found["files"]})
            done.append(str(dest))
    except BaseException:
        for d in done:
            shutil.rmtree(d, ignore_errors=True)
        raise
    return done, todo


def _archive_losable(root: Path, project_id: str, branch: str | None, head: str, backup: str | None) -> dict[str, Any]:
    """지우기 직전 미커밋 수정(diff.patch·staged.patch)·untracked·다시 못 만드는 ignored(untracked.tgz, 파일 단위)를 CLEANUP_ARCHIVE_DIR 에 묶는다.
    {"path": 보관 폴더 또는 None(보관할 것 없음), "force": 삭제에 force 가 필요한가(stray 용), "fp": 삭제 직전 재확인용 지문}.
    실패(중첩 레포·크기 상한 포함)하면 예외 — 그러면 지우지 않는다."""
    snap = _loss_snapshot(root)
    modified, untracked, ignored = snap["modified"], snap["untracked"], snap["ignored"]
    force = bool(modified or snap["untracked_all"])
    kept = untracked + ignored
    sdir = session_dir(root)                  # 쉴 때마다 cleanup_session 이 지우는 방 별칭(meta.json)·overrides.env — 되살릴 때 돌려놓게 같이 담는다
    ws_meta = [sdir / n for n in ("meta.json", "overrides.env") if (sdir / n).is_file()] + [f for f in (sdir.parent / "local.env",) if f.is_file()]
    if not (modified or kept or snap["files"] or snap["diff"] or snap["staged"] or ws_meta):   # 보관 여부는 스냅샷(ls-files·diff)으로도 — status 파싱이 비어도 파일을 잃지 않게
        return {"path": None, "force": force, "fp": snap["fp"]}
    dest = _archive_dest(project_id, session_id(root))
    patches = {**({"diff.patch": snap["diff"]} if modified or snap["diff"] else {}), **({"staged.patch": snap["staged"]} if snap["staged"] else {})}
    _write_archive(dest, root, snap["files"], patches, ws_meta,
                   {"root": str(root), "branch": branch or None, "head": head, "backup": backup, "modified": modified, "kept": kept})
    return {"path": str(dest), "force": force, "fp": snap["fp"]}


def _unchanged_since_archive(root: Path, fp: str, fingerprint: Callable[[Path], str] | None = None) -> None:
    """삭제 바로 앞 재확인 — 보관 뒤 파일이 바뀌었으면(방이 열려 고침) RuntimeError. 보관에 없는 변경을 지우지 않는다.
    fingerprint = fp 를 뜬 함수(없으면 자동 정리의 _loss_snapshot)."""
    if (fingerprint(root) if fingerprint else _loss_snapshot(root)["fp"]) != fp:
        raise RuntimeError("보관 뒤 파일이 바뀌어 지우지 않음(보관에 없는 변경)")


def _archived_room_refs() -> tuple[set[str], set[str]]:
    """아직 보관 상태인 방이 가리키는 (root, 보관본 경로) — sessions.json 의 archived 레코드 + worktree-archive 표식. 못 읽으면 예외(모름)."""
    roots: set[str] = set()
    paths: set[str] = set()

    def add(root: Any, cleanup: Any) -> None:
        if root:
            roots.update({str(root), os.path.realpath(str(root))})
        if cleanup:
            paths.add(str(cleanup))

    sessions = MARINA_HOME / "sessions.json"
    if sessions.exists():
        data = json.loads(sessions.read_text(encoding="utf-8"))
        items = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("sessions.json 모양이 예상과 다르다")
        for rec in items:
            arch = rec.get("archived") if isinstance(rec, dict) else None
            if arch:
                add(rec.get("root"), arch.get("cleanupArchive") if isinstance(arch, dict) else None)
    if ARCHIVE_DIR.is_dir():
        for f in ARCHIVE_DIR.glob("*.json"):
            mark = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(mark, dict):
                add(mark.get("root"), mark.get("cleanupArchive"))
    return roots, paths


def prune_cleanup_archive(now: float | None = None, keep_days: int = CLEANUP_ARCHIVE_KEEP_DAYS) -> list[str]:
    """cleanup-archive/<YYYYMMDD> 폴더 중 keep_days 가 지난 것을 지운다. 날짜 모양이 아닌 이름·심링크는 건드리지 않는다.
    단 그 보관본의 방이 아직 보관 상태(sessions.json archived·worktree-archive 표식)면 그 보관본은 둔다 — 방 기록이 없는 것만 지운다.
    방 기록을 못 읽으면 아무것도 지우지 않는다. 날짜 폴더째 지운 이름 목록."""
    now = time.time() if now is None else now
    removed: list[str] = []
    if not CLEANUP_ARCHIVE_DIR.is_dir():
        return removed
    refs: tuple[set[str], set[str]] | None = None
    for child in sorted(CLEANUP_ARCHIVE_DIR.iterdir()):
        if not re.fullmatch(r"\d{8}", child.name) or child.is_symlink() or not child.is_dir():
            continue
        try:
            made = time.mktime(time.strptime(child.name, "%Y%m%d"))
        except ValueError:
            continue
        if now - made <= keep_days * 86400:
            continue
        try:
            if refs is None:
                refs = _archived_room_refs()
            held: list[Path] = []
            for meta in child.glob("*/*/meta.json"):
                if meta.parent.parent.is_symlink():
                    continue                                 # 심링크 프로젝트 폴더는 밖을 가리킨다 — 건드리지 않는다
                try:
                    root = str(json.loads(meta.read_text(encoding="utf-8")).get("root") or "")
                except (OSError, ValueError, AttributeError):
                    held.append(meta.parent)                 # 이 보관본의 방을 모른다 — 이것만 두고 나머지는 계속
                    continue
                if str(meta.parent) in refs[1] or (root and (root in refs[0] or os.path.realpath(root) in refs[0])):
                    held.append(meta.parent)
        except Exception:
            return removed                                   # 방 기록(sessions.json·표식)을 못 읽었다 — 모르면 지우지 않는다
        if not held:
            shutil.rmtree(child, ignore_errors=True)
            if not child.exists():
                removed.append(child.name)
            continue
        for proj in [p for p in child.iterdir() if p.is_dir() and not p.is_symlink()]:
            for arch in [a for a in proj.iterdir() if a not in held]:
                if arch.is_dir() and not arch.is_symlink():
                    shutil.rmtree(arch, ignore_errors=True)
                else:
                    arch.unlink(missing_ok=True)
            if not any(proj.iterdir()):
                proj.rmdir()
    return removed


def guard_report(root: Path, apply: bool = False, date: str | None = None, strict: bool = False, archive: bool = False) -> dict[str, Any]:
    """삭제 전 가드 (a)(b)(c). apply=False 면 계획만(쓰기 0). eligible=False 면 삭제 대상에서 뺀다.
    archive=True(자동 정리)면 서브레포 밖 미커밋·untracked·다시 못 만드는 ignored 가 있어도 막지 않고 out["archive"] 에 싣는다 —
    gc_remove 가 지우기 직전 _archive_losable 로 묶어 둔다."""
    out: dict[str, Any] = {"eligible": True, "reasons": [], "backups": []}
    try:
        main = source_root_for(root)
    except Exception:
        main = root
    if is_source_checkout(root) or main.resolve() == root.resolve():
        out["eligible"] = False
        out["reasons"].append("원본 체크아웃 — 삭제 대상 아님")
        return out
    name = session_id(root)
    bname = backup_branch_name(name, date)

    # (c) 서브레포 밖 진짜 untracked/미커밋 — 잃을 수 있는 것은 자동으로 지우지 않는다
    try:
        modified, untracked = _own_changes(root)
    except Exception as exc:                                               # 변경을 못 읽으면 "없다"가 아니라 모른다 — 제외
        out["eligible"] = False
        out["reasons"].append(f"git status 실패 — 변경 여부를 몰라 제외: {str(exc)[-120:]}")
        return out
    try:                                                                   # .workspace 는 위 변경 목록에서 빠진다 — 작업 파일이 있으면 어느 길로도 안 지운다
        ws_work = workspace_work_files(root)
    except Exception as exc:
        ws_work = [f"판단 불가: {str(exc)[-80:]}"]
    if ws_work:
        out["eligible"] = False
        out["reasons"].append(f".workspace 안 작업 파일 {len(ws_work)}개: " + ", ".join(ws_work[:3]) + (" …" if len(ws_work) > 3 else ""))
    regen = [p for p in untracked if _untracked_regenerable(root, p)]       # untracked 생성물(.generated 등)은 다시 만든다
    if regen:
        out["regenUntracked"] = regen                                      # 사람이 고를 때도 보이게 — 삭제 직전 gc_remove 가 지운다
    untracked = [p for p in untracked if p not in regen]
    if untracked and not archive:
        out["eligible"] = False
        out["reasons"].append(f"untracked {len(untracked)}개: " + ", ".join(untracked[:3]) + (" …" if len(untracked) > 3 else ""))
    if modified and not archive:
        out["eligible"] = False
        out["reasons"].append(f"미커밋 수정 {len(modified)}개: " + ", ".join(modified[:3]) + (" …" if len(modified) > 3 else ""))

    # (d) 다시 못 만드는 gitignore 파일 — strict(자동 정리)면 제외, 아니면(사람이 고를 때) 경고로만 싣는다. archive 면 보관한다(헤아릴 수 없을 때만 제외)
    lost = unrecoverable_ignored(root, limit=_ARCHIVE_IGNORED_LIMIT if archive else 20)
    if lost:
        out["ignoredLocal"] = lost
        if archive:
            if any("판단 불가" in x for x in lost) or len(lost) >= _ARCHIVE_IGNORED_LIMIT:
                out["eligible"] = False
                out["reasons"].append(f"gitignore 된 로컬 파일을 다 헤아릴 수 없어 보관 불가: " + ", ".join(lost[:3]) + (" …" if len(lost) > 3 else ""))
        elif strict:
            out["eligible"] = False
            out["reasons"].append(f"gitignore 된 로컬 파일 {len(lost)}개(자동 삭제 제외): " + ", ".join(lost[:3]) + (" …" if len(lost) > 3 else ""))
    if archive and (modified or untracked or lost):
        out["archive"] = {"modified": modified, "untracked": untracked, "ignored": lost}

    # (a) detached HEAD — 어느 ref 에서도 못 닿으면 이름을 붙여 둔다(폴더가 사라지면 sha 를 잃는다)
    head = _git_ok(root, "rev-parse", "--verify", "-q", "HEAD")
    branch = _git_ok(root, "branch", "--show-current")
    if head and not branch and not _reachable_from_any_ref(root, head):
        item = _preserve_into(main, root, head, bname, apply and out["eligible"])
        item["why"] = "detached HEAD — 이름 있는 ref 없음"
        out["backups"].append(item)
        if item.get("error"):
            out["eligible"] = False
            out["reasons"].append(f"루트 백업 실패: {item['error']}")

    # (b) 서브레포 클론 — 원격에 없는 커밋은 메인 클론에 브랜치로
    for repo in nested_repos(root):
        sub = root / repo
        try:
            sub_mod, sub_untracked = _own_changes(sub)
        except Exception as exc:
            out["eligible"] = False
            out["reasons"].append(f"{repo}: git status 실패 — 변경 여부를 몰라 제외: {str(exc)[-120:]}")
            continue
        if sub_mod or sub_untracked:
            out["eligible"] = False
            out["reasons"].append(f"{repo}: 미커밋 {len(sub_mod)}·untracked {len(sub_untracked)}")
        unpushed = _unpushed_count(sub)
        if unpushed is None:
            # "확인 불가"를 "안전"으로 읽지 않는다(코드리뷰 지적) — git 실패(락·타임아웃)면 보존 여부를 모르니 뺀다
            out["eligible"] = False
            out["reasons"].append(f"{repo}: 원격 확인 불가(git rev-list 실패) — 보존 여부를 판단할 수 없어 제외")
            continue
        if not unpushed:
            continue
        sub_head = _git_ok(sub, "rev-parse", "--verify", "-q", "HEAD")
        main_sub = main / repo
        if not (main_sub / ".git").exists():
            out["eligible"] = False
            out["reasons"].append(f"{repo}: 원격에 없는 커밋 {unpushed}개인데 메인 클론에 {repo} 가 없어 보존 불가")
            continue
        item = _preserve_into(main_sub, sub, sub_head, bname, apply and out["eligible"])
        item.update({"subrepo": repo, "why": f"원격에 없는 커밋 {unpushed}개"})
        out["backups"].append(item)
        if item.get("error"):
            out["eligible"] = False
            out["reasons"].append(f"{repo} 백업 실패: {item['error']}")
    return out


# ── 계획/실행 ────────────────────────────────────────────────────────────────

def _days_for(root: Path, days: int, agent_days: int | None) -> int:
    """Claude Code 서브에이전트 isolation 워크트리(.claude/worktrees/agent-<hex 8+>)는 agent_days 로 판정 — days 보다 길게 잡지 않는다.
    사람이 이름 붙인 agent-foo 는 해당 없음."""
    p = Path(root)
    if (agent_days and agent_days > 0 and re.fullmatch(r"agent-[0-9a-f]{8,}", p.name)
            and p.parent.name == "worktrees" and p.parent.parent.name == ".claude"):
        return min(days, int(agent_days))
    return days


def gc_plan(days: int | None = None, roots: list[Path] | None = None, apply: bool = False,
            refresh: bool = False, can_root=None, strict: bool = False,
            agent_days: int | None = None, sleeping_ok: bool = True, archive: bool = False) -> list[dict[str, Any]]:
    """유휴 워크트리 목록(가드 포함). sleeping_ok=False 면 잠든 방은 가드(백업 브랜치 생성)를 돌리지 않고 부적격으로 싣는다. apply=True 면 가드 (a)(b) 를 실제로 적용(백업 브랜치 생성).
    삭제는 여기서 하지 않는다."""
    from marina_liveness import live_agent_cwds
    from marina_worktrees import worktree_info
    days = GC_DAYS_DEFAULT if days is None else int(days)
    live = live_agent_cwds(refresh)
    entries: list[dict[str, Any]] = []
    for root in (roots if roots is not None else discover_all_roots(refresh)):
        if is_source_checkout(root) or (can_root and not can_root(root)):
            continue
        try:
            info = worktree_info(root, refresh)
            agents = None   # 붙은 에이전트 = 살아 있는 프로세스 → live_cwds 가 잡는다(runtime 은 대화 기록을 안 본다)
        except Exception as exc:
            entries.append({"root": str(root), "id": session_id(root), "gcIdle": False, "error": str(exc)[-200:]})
            continue
        verdict = idle_verdict(root, info, agents, live, _days_for(root, days, agent_days))
        if not verdict["gcIdle"]:
            continue
        entry = {"root": str(root), "id": session_id(root), "alias": read_meta(root).get("alias", ""),
                 "projectId": info.get("projectId") or project_label(root),
                 "diskMb": info.get("diskMb"), "imageMb": info.get("imageMb"), "cacheMb": info.get("cacheMb"),
                 "aheadTotal": info.get("aheadTotal"), "lastTs": info.get("lastTs"), **verdict}
        if verdict.get("gcSleepingRoom") and not sleeping_ok:
            entry.update({"eligible": False, "backups": [], "reasons": ["잠든 방 — 자동 정리만 지운다"]})
        else:
            entry.update(guard_report(root, apply=apply, strict=strict, archive=archive))
        entries.append(entry)
    return entries


def _archive_path(key: str) -> Path:
    return ARCHIVE_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def _archive_update(key: str, entry: dict[str, Any] | None) -> None:
    """key(realpath) 의 보관 표식 파일 하나를 쓰거나(entry) 지운다(None). 같은 폴더 tmp + os.replace 원자적."""
    path = _archive_path(key)
    if entry is None:
        path.unlink(missing_ok=True)
        return
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"root": key, **entry}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _in_use(root: Path) -> bool:
    """지금 이 폴더를 에이전트·tmux 창이 쓰는가(새로 확인). tmux 를 못 읽으면(모름) 쓰는 중으로 본다."""
    from marina_liveness import live_agent_cwds, root_has_live_agent, tmux_pane_cwds
    panes = tmux_pane_cwds()
    return panes is None or root_has_live_agent(root.resolve(), live_agent_cwds(True)) or root_has_live_agent(root.resolve(), panes)


def _discard_archive(kept: dict[str, Any]) -> None:
    """지우지 못한 폴더의 보관본(방금 만든 것)을 치운다 — 폴더가 그대로 있으니 사본은 30일 뒤까지 쌓일 뿐이다."""
    if kept.get("path"):
        shutil.rmtree(kept["path"], ignore_errors=True)


def _retire_entry(root: Path) -> dict[str, Any]:
    """retire_room 용 계획 항목 — 유휴 일수 판정 없이 가드(자동 정리와 같은 strict·archive)만 건다. 방 잠금이 방 자신의 것이면 잠든 방으로 다룬다."""
    from marina_liveness import worktree_lock
    entry: dict[str, Any] = {"root": str(root), "id": session_id(root), "projectId": project_label(root)}
    lk = worktree_lock(root)
    if lk and lk["owner"] == SESSION_LOCK_OWNER:
        entry["gcSleepingRoom"] = True
    entry.update(guard_report(root, apply=True, strict=True, archive=True))
    return entry


def gc_remove(roots: list[Path], days: int | None = None, volumes: str = "all", strict: bool = False,
              agent_days: int | None = None, auto: bool = False, retire: bool = False) -> list[dict[str, Any]]:
    """대시보드 일괄 삭제 — 고른 root 마다 **지금** 다시 유휴인지 보고, 가드를 적용한 뒤 지운다.
    하나가 실패해도 나머지는 계속. 결과에 회수 용량(reclaim)을 싣는다.
    auto=True(데몬 자동 정리)면 ① 잠든 방의 방 잠금을 삭제 직전에 풀고 ② 지우기 직전에 보관 표식(ARCHIVE_FILE)을 남겨
    데몬이 방 채널을 지우지 않고 보관하게 한다(삭제가 실패하면 그 표식 파일만 거둔다). 수동 삭제는 표식이 없어 채널까지 지워지므로
    잠든 방은 손대기 전에 건너뛴다. 자동 삭제도 잠든 방은 지우기 직전 한 번 더 쓰는 중인지 본다."""
    from marina_lifecycle import remove_worktree
    from marina_liveness import unlock_worktree, worktree_lock
    results: list[dict[str, Any]] = []
    auto = auto or retire
    if retire:                                       # 방이 스스로 쉬러 들어갔다 — 유휴 일수는 이미 idle 이 판정했으니 가드만 건다
        plan = {str(r): _retire_entry(r) for r in roots}
    else:
        plan = {e["root"]: e for e in gc_plan(days, roots=roots, apply=True, refresh=True, strict=strict,
                                              agent_days=agent_days, sleeping_ok=auto, archive=auto)}
    for root in roots:
        entry = plan.get(str(root))
        item: dict[str, Any] = {"root": str(root), "id": session_id(root), "removed": False, "freedMb": 0}
        if entry is None:
            item["reason"] = "더는 유휴가 아님(세션·프로세스·최근 변경) — 건너뜀"
            results.append(item)
            continue
        item["backups"] = entry.get("backups", [])
        if not entry.get("eligible"):
            item["reason"] = "; ".join(entry.get("reasons") or ["삭제 부적격"])
            results.append(item)
            continue
        if auto and entry.get("gcSleepingRoom") and _in_use(root):
            item["reason"] = "판정 뒤 방이 깨어났다(에이전트·tmux 창) — 건너뜀"
            results.append(item)
            continue
        undo: list[Any] = []                                 # 지우지 못했을 때 되돌릴 것(잠금·링크)
        deleting = {"started": False}
        kept: dict[str, Any] | None = None
        try:
            key = os.path.realpath(root)
            guard = None
            if auto:
                head = _git_ok(root, "rev-parse", "--verify", "-q", "HEAD")
                branch = _git_ok(root, "branch", "--show-current")
                root_backup = next((b.get("branch") for b in item["backups"] if not b.get("subrepo")), None)
                try:                                         # 안 올린 파일은 지우기 전에 묶어 둔다 — 못 묶으면 지우지 않는다(아무것도 안 건드린 채로)
                    kept = _archive_losable(root, entry.get("projectId") or project_label(root), branch, head, root_backup)
                except Exception as exc:
                    item["reason"] = f"보관 실패 — 지우지 않음: {str(exc)[-200:]}"
                    results.append(item)
                    continue
                item["archived"] = kept["path"]
                _archive_update(key, {"branch": branch or None, "head": head, "backup": root_backup,
                                      "at": int(time.time()), "reason": "auto-gc", "cleanupArchive": kept["path"]})
                if _in_use(root):                            # 보관하는 사이 방이 열렸을 수 있다 — 잠든 방이 아니어도 지우기 직전에 본다
                    _archive_update(key, None)
                    _discard_archive(kept)
                    item["archived"] = None
                    item["reason"] = "보관 뒤 방이 깨어났다(에이전트·tmux 창) — 건너뜀"
                    results.append(item)
                    continue
                if entry.get("gcSleepingRoom"):
                    lock0 = worktree_lock(root)
                    if unlock_worktree(root, SESSION_LOCK_OWNER) and lock0:     # 잠든 방만 푼다 — 다른 주인 잠금은 plan 단계에서 이미 걸러졌다
                        undo.append(lambda root=root, why=lock0["reason"]: subprocess.run(
                            ["git", "-C", str(root), "worktree", "lock", "--reason", why, str(root)], capture_output=True, timeout=10))
                fp = kept["fp"]
                def guard(last=True, root=root, fp=fp):   # remove_worktree 가 도커 회수 전(last=False)과 git 삭제 직전에 부른다
                    if _in_use(root):
                        raise RuntimeError("지우기 직전 방이 깨어났다(에이전트·tmux 창)")
                    _unchanged_since_archive(root, fp)
                    deleting["started"] = last                   # 여기를 지나면 삭제가 시작된다 — 일부만 지우고 실패해도 보관본이 유일한 사본
            for rel in regenerable_untracked(root):   # 다시 만들 수 있는 untracked 만 먼저 지운다 — 그래야 force 없이 지워진다(auto 는 보관 성공 뒤에야)
                target = root / rel
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            ws_link = root / ".workspace"          # 마리나가 건 공용 폴더 링크 — 판정에선 빠지지만 git 엔 untracked 라 remove 를 막는다
            if ws_link.is_symlink():               # 링크만 끊는다(대상 폴더는 공용) — 지우지 못하면 되돌린다
                link_to = os.readlink(ws_link)
                ws_link.unlink()
                undo.append(lambda link=ws_link, to=link_to: os.symlink(to, link))
            res = remove_worktree(root, force=False, volumes=volumes, root_guard=guard)   # force 는 안 쓴다 — 미커밋·서브레포 검사를 끄면 보관 뒤 바뀐 파일이 지워진다
            root_res = res.get("root") if isinstance(res, dict) else None
            item["removed"] = isinstance(root_res, dict) and ("removed" in root_res or "missing" in root_res)
            item["result"] = res
            reclaim = (res.get("reclaim") or {}) if isinstance(res, dict) else {}
            item["freedMb"] = int(reclaim.get("freedMb") or 0) + int(entry.get("diskMb") or 0)
            if reclaim.get("errors"):
                item["reclaimErrors"] = reclaim["errors"]
            if not item["removed"]:
                item["reason"] = json.dumps(root_res, ensure_ascii=False)[:200]
        except Exception as exc:
            item["reason"] = str(exc)[-300:]
        if not item["removed"]:
            if auto and root.exists():                 # 폴더가 이미 없으면 표식을 둔다 — 지우면 데몬이 방 채널까지 지운다
                try:
                    _archive_update(os.path.realpath(root), None)
                except Exception:
                    pass
            if root.exists():                      # 폴더가 남았으면 방이 계속 쓴다 — 풀었던 잠금·끊은 링크를 되돌리고, 쓸모없어진 보관본을 치운다
                for fn in reversed(undo):
                    try:
                        fn()
                    except Exception:
                        pass
                if kept and not deleting["started"]:   # 아무것도 지우기 전에 멈춘 경우만 — 삭제가 시작된 뒤의 실패는 보관본이 유일한 사본일 수 있다
                    _discard_archive(kept)
                    item["archived"] = None
        results.append(item)
    return results


def retire_room(root: Path, volumes: str = "cache") -> dict[str, Any]:
    """형(2026-12-17): "작업 폴더는 일회용" — 방이 쉬러 들어가면(Discord idle 이 내린 뒤) 그 자리에서 폴더를 지운다. 안 올린 파일은
    cleanup-archive 에 보관하고, 보관 표식을 남겨 데몬이 방 채널을 지우지 않고 보관한다(다시 말 걸면 새로 만든다).
    자동 정리(gc_remove auto)와 같은 가드·보관·재확인이고 유휴 일수만 안 본다. 지울 수 없으면(중첩 레포·상한·쓰는 중·보관 실패) 폴더를 남기고
    reason 을 돌려준다. 서브레포가 있는 프로젝트는 제외 — 되살리기가 루트만 붙인다(기존 7일 자동 정리가 맡는다)."""
    root = Path(root)
    try:
        project = project_for(root)
        known = {p.resolve() for p in discover_all_roots(True)}
    except Exception as exc:
        return {"root": str(root), "removed": False, "reason": f"프로젝트 확인 실패: {str(exc)[-200:]}"}
    out: dict[str, Any] = {"root": str(root), "id": session_id(root), "removed": False}
    if not project or not root.is_dir() or root.resolve() not in known:
        out["reason"] = "마리나가 아는 작업 폴더가 아님"
    elif project.get("subrepos"):
        out["reason"] = "서브레포가 있는 프로젝트 — 되살리기가 루트만 붙여 제외(7일 자동 정리 유지)"
    else:
        out = gc_remove([root], volumes=volumes, strict=True, retire=True)[0]
    return out


# ── 마리나 밖 작업 폴더(stray) ────────────────────────────────────────────────
# 등록 프로젝트 레포의 `git worktree list` 에 있지만 .claude/worktrees/ 밖(crabs/zero/*, *-wt/* 등)인 폴더. 마리나 방이 아니라
# remove_worktree(프로젝트 경로로 main 을 판정한다)를 쓰지 않고 원본 레포에서 `git worktree remove` 를 직접 한다.
# 가드는 일부러 가장 단순하게 — 다시 못 만드는 ignored·중첩 레포·잠금(주인 무관)·tmux 창·살아 있는 에이전트가 있으면 남긴다.
# 판정 시각은 마지막 커밋. 미커밋·untracked 는 형(2026-12-17)대로 막지 않고 cleanup-archive 에 묶은 뒤 지우되(_archive_losable),
# 그 파일을 STRAY_DAYS 안에 만졌으면 쓰는 중이니 남긴다.

def _stray_listed(repo: Path) -> list[dict[str, Any]]:
    """`git worktree list --porcelain` 의 메인 뒤 항목들 — {path, head, locked, bare, prunable}."""
    code, text = _git(repo, "worktree", "list", "--porcelain")
    if code != 0:
        return []
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    out: list[dict[str, Any]] = []
    for block in blocks[1:]:                       # 첫 항목 = 메인 체크아웃 — 절대 대상 아님
        item: dict[str, Any] = {"locked": False, "bare": False, "prunable": False}
        for line in block.splitlines():
            key, _, val = line.partition(" ")
            if key == "worktree":
                item["path"] = val
            elif key == "HEAD":
                item["head"] = val
            elif key in ("locked", "bare", "prunable"):
                item[key] = True
        if item.get("path"):
            out.append(item)
    return out


def _stray_check(path: Path, panes: set[Path], live: set[Path], days: int, now: float) -> tuple[str | None, str, float]:
    """(막는 이유 또는 None, HEAD sha, 쉰 일수). 계획과 삭제 직전에 같은 검사를 돈다."""
    from marina_liveness import root_has_live_agent, worktree_lock
    if worktree_lock(path):
        return "잠김", "", 0.0
    if root_has_live_agent(path, panes) or root_has_live_agent(path, live):
        return "쓰는 중(tmux·에이전트)", "", 0.0
    if _git(path, "status", "--porcelain")[0] != 0:
        return "git status 실패", "", 0.0
    try:
        modified, untracked = _own_changes(path)
    except Exception:
        return "git status 실패", "", 0.0
    if (modified or untracked) and now - _newest_mtime(path, modified + untracked, now) <= days * 86400:
        return "미커밋·untracked 를 최근에 만짐", "", 0.0       # 안 올린 파일은 지우기 전에 보관하지만(stray_remove), 쓰는 중인 건 남긴다
    try:
        if workspace_work_files(path):
            return ".workspace 안에 작업 파일", "", 0.0
    except Exception:
        return ".workspace 를 못 읽음", "", 0.0
    if nested_repos(path) or unrecoverable_ignored(path):
        return "중첩 레포·다시 못 만드는 ignored", "", 0.0
    head = _git_ok(path, "rev-parse", "--verify", "-q", "HEAD")
    ts = _git_ok(path, "log", "-1", "--format=%ct")
    if not head or not ts.isdigit():
        return "HEAD 를 못 읽음", "", 0.0
    idle = round((now - int(ts)) / 86400, 1)
    return (None if idle > days else "최근 커밋"), head, idle


def stray_plan(days: int = STRAY_DAYS, now: float | None = None) -> list[dict[str, Any]]:
    """지울 수 있는 마리나 밖 작업 폴더 목록(적격한 것만, 쓰기 0). tmux 를 못 읽으면(모름) 아무것도 안 낸다."""
    from marina_liveness import live_agent_cwds, root_has_live_agent, tmux_pane_cwds
    from marina_registry import load_projects
    now = time.time() if now is None else now
    panes = tmux_pane_cwds()
    if panes is None:
        return []
    try:
        known = {p.resolve() for p in discover_all_roots(True)}
    except Exception:
        return []
    live = live_agent_cwds(True)
    out: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for project in load_projects():
        repo = project["root"]
        try:
            main = repo.resolve()
            listed = _stray_listed(repo)
        except Exception:
            continue
        for item in listed:
            try:
                path = Path(item["path"])
                if item["locked"] or item["bare"] or item["prunable"] or not path.is_dir():
                    continue
                path = path.resolve()
                if path == main or path in known or is_source_checkout(path):
                    continue
                if path in seen:
                    continue                                   # 같은 레포를 가리키는 프로젝트가 둘이어도 한 번만
                seen.add(path)
                reason, head, idle = _stray_check(path, panes, live, days, now)
                if reason:
                    continue
                out.append({"kind": "stray", "root": str(path), "id": path.name, "repo": str(main), "head": head,
                            "projectId": project["id"], "gcIdleDays": idle, "eligible": True})
            except Exception:
                continue
    return out


def stray_remove(entries: list[dict[str, Any]], days: int = STRAY_DAYS, now: float | None = None) -> list[dict[str, Any]]:
    """원본 레포에 backup/stray-<폴더>-<날짜> 를 HEAD 에 달고(무조건) `git worktree remove`(--force 없음)로 지운다.
    브랜치는 지우지 않는다. 항목마다 지우기 직전에 다시 검사하고(계획 뒤 상태가 바뀔 수 있다) backup 은 그 순간의 HEAD 에 단다.
    하나가 실패해도 나머지는 계속."""
    from marina_liveness import live_agent_cwds, tmux_pane_cwds
    now = time.time() if now is None else now
    results: list[dict[str, Any]] = []
    for e in entries:
        path, repo = Path(e["root"]), Path(e["repo"])
        item: dict[str, Any] = {"kind": "stray", "root": str(path), "id": e.get("id"), "removed": False, "freedMb": 0, "backups": []}
        try:
            du = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, timeout=300).stdout.split()
            panes = tmux_pane_cwds()
            reason, head, _ = _stray_check(path, panes if panes is not None else {path}, live_agent_cwds(True), days, now) if path.is_dir() else ("폴더 없음", "", 0.0)
            if reason:
                item["reason"] = f"계획 뒤 상태가 바뀌어 건너뜀: {reason}"
                results.append(item)
                continue
            backup = _preserve_into(repo, path, head, backup_branch_name(path.name, kind="stray"), True)
            item["backups"] = [backup]
            if backup.get("error"):
                item["reason"] = f"백업 실패: {backup['error']}"
            else:
                try:                                         # 안 올린 파일은 지우기 전에 묶어 둔다 — 못 묶으면 지우지 않는다
                    kept = _archive_losable(path, e.get("projectId") or "", _git_ok(path, "branch", "--show-current") or None, head, backup.get("branch"))
                except Exception as exc:
                    item["reason"] = f"보관 실패 — 지우지 않음: {str(exc)[-200:]}"
                    results.append(item)
                    continue
                item["archived"] = kept["path"]
                try:                                         # 보관하는 사이 방이 열려 고쳤으면 보관에 없는 변경이다 — 지우기 직전에 다시 본다(tmux 도 새로)
                    panes2 = tmux_pane_cwds()
                    again, head2, _ = _stray_check(path, panes2 if panes2 is not None else {path}, live_agent_cwds(True), days, now)
                    if again or head2 != head:
                        raise RuntimeError(again or "HEAD 가 바뀜")
                    _unchanged_since_archive(path, kept["fp"])
                except Exception as exc:
                    _discard_archive(kept)
                    item["archived"] = None
                    item["reason"] = f"보관 뒤 상태가 바뀌어 지우지 않음: {str(exc)[-200:]}"
                    results.append(item)
                    continue
                code, err = _git(repo, "worktree", "remove", *(["--force"] if kept["force"] else []), str(path), timeout=300)
                item["removed"] = code == 0
                if code == 0:
                    item["freedMb"] = int(du[0]) // 1024 if du and du[0].isdigit() else 0
                else:
                    item["reason"] = f"git worktree remove 실패: {err[-200:]}"
                    if path.exists():                        # 삭제를 시작하기 전에 실패했다 — 방금 만든 보관본은 쌓일 뿐이다
                        _discard_archive(kept)
                        item["archived"] = None
        except Exception as exc:
            item["reason"] = str(exc)[-300:]
        results.append(item)
    return results


# ── 자동 정리(데몬) ─────────────────────────────────────────────────────────────
# 형(2026-09-17): "워크트리 남은 건 까먹을 것 같다 — 7일 사용 안 한 거 자동 gc". 판정·가드는 대시보드 일괄 정리와 같다
# (세션·프로세스 0 + 커밋·파일 7일↑, 미push 커밋은 backup/ 브랜치로 보존, 진짜 미커밋 파일 있으면 제외).
# 자동이라 다른 점 두 가지: ① 명명 볼륨은 캐시성만 지운다(개발 DB 보존) ② 한 번에 AUTO_MAX 개까지만(기본 0=무제한, 형 2026-11-30) — 발견이 잘못돼
# 멀쩡한 워크트리가 한꺼번에 유휴로 보이는 사고의 폭을 제한할 수 있다(기본은 무제한 — 가드(미push 백업·미커밋 제외)가 안전망, 상한은 환경변수로 켠다).
AUTO_MAX_PER_RUN = int(_env("WORKTREE_AUTO_MAX", "0"))      # 0 = 무제한(형 2026-11-30). 숫자를 주면 그 값까지만
AUTO_STATE_FILE = MARINA_HOME / "worktree-gc-state.json"

# ── 빌드 산출물 정리 ────────────────────────────────────────────────────────────
# 형(2026-11-30): 디스크가 찼다(워크트리 수백 개). 2일 쉰 워크트리의 추적 안 된 산출물 폴더만 지운다 — 코드·커밋은 그대로고
# 다시 빌드하면 돌아오니 첫 실행 '예고' 없이 바로 한다. 크기는 재지 않는다(du 가 너무 느리다).
ARTIFACT_NAMES = frozenset({"node_modules", "build", ".next", "dist", ".gradle", "target", ".turbo"})
ARTIFACT_MAX_DEPTH = 4


def prune_artifacts(root: Path, names: frozenset[str] = ARTIFACT_NAMES, keep=None) -> list[str]:
    """root 안(깊이 4까지)의 **gitignore 된** 산출물 폴더를 지우고 상대경로를 돌려준다. .git·.superpowers·.workspace(작업 폴더로 쓰는 레포가 있다)·.claude/worktrees 와
    .git 을 가진 하위 디렉터리(중첩 레포·워크트리) 안은 들어가지 않는다 — 그쪽은 이번엔 건드리지 않는다.
    names 는 지울 이름, keep(폴더) 이 참이면 그 폴더는 남긴다."""
    root = Path(root)
    found: list[str] = []
    for dirpath, dirnames, _ in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
        if depth >= ARTIFACT_MAX_DEPTH:
            dirnames[:] = []
            continue
        for d in list(dirnames):
            full = os.path.join(dirpath, d)
            if d in (".git", ".superpowers", "vendor", "Pods", ".venv", "venv", ".workspace") or os.path.lexists(os.path.join(full, ".git")) \
                    or (d == "worktrees" and os.path.basename(dirpath) == ".claude"):
                dirnames.remove(d)
            elif d in ARTIFACT_NAMES:
                dirnames.remove(d)                     # 안으로 안 들어간다(지우거나, 그대로 두거나)
                if d in names and not os.path.islink(full):
                    found.append(os.path.relpath(full, root))
    removed: list[str] = []
    for rel in found:
        # ignore 됨 + 추적 파일 0 + ignore 안 된 untracked 파일 0 일 때만 — 새 소스 폴더(build/ 등)를 산출물로 오인하지 않는다
        if _git(root, "check-ignore", "-q", "--", rel)[0] != 0:
            continue
        code, tracked = _git(root, "ls-files", "--", rel)
        code2, loose = _git(root, "ls-files", "--others", "--exclude-standard", "--", rel)
        if code != 0 or code2 != 0 or tracked.strip() or loose.strip():
            continue                                   # 모르면 보존
        if keep and keep(root / rel):
            continue
        shutil.rmtree(root / rel, ignore_errors=True)
        if not (root / rel).exists():                  # 못 지운 건 지운 걸로 세지 않는다
            removed.append(rel)
    return removed


def _compose_running(root: Path) -> bool:
    """이 워크트리 compose 프로젝트에 떠 있는 컨테이너가 있나. compose 프로젝트가 아니면 False.
    compose_ps 는 실패해도 []("안 돈다")를 줘서 못 쓴다 — 같은 런타임 타깃으로 docker ps 를 직접 묻고, **조회 실패는 예외로
    올린다**(호출부가 건너뜀 = 모르면 보존)."""
    from marina_cache import compose_project_name_for
    from marina_compose_svc import _docker_cmd, _ps_exec, _PS_TIMEOUT_S
    from marina_runtime_target import docker_env_for_root
    from marina_ssh_mux import mux_env
    name = compose_project_name_for(root)
    if not name:
        return False
    delta = docker_env_for_root(root)
    env = mux_env({**os.environ, **delta}) if (delta or {}).get("DOCKER_HOST") else None
    out = _ps_exec(_docker_cmd("ps", "--filter", f"label=com.docker.compose.project={name}",
                               "--filter", "status=running", "--format", "{{.State}}"), None, env, _PS_TIMEOUT_S)
    return any(line.strip().lower() == "running" for line in out.splitlines())


def prune_idle_artifacts(days: int, roots: list[Path] | None = None, refresh: bool = True,
                         running_fn=None) -> list[dict[str, Any]]:
    """idle_verdict(gc_plan 과 같은 신호)가 days 일 넘게 쉼으로 본 워크트리마다 prune_artifacts. [{root, dirs}] — 지운 게 있는 것만.
    compose 서비스가 떠 있거나(바인드 마운트된 node_modules 보호) 떠 있는지 못 알아내면 건너뛴다. running_fn 은 테스트 이음매."""
    running_fn = running_fn or _compose_running
    from marina_liveness import live_agent_cwds
    from marina_worktrees import worktree_info
    live = live_agent_cwds(refresh)
    out: list[dict[str, Any]] = []
    for root in (roots if roots is not None else discover_all_roots(refresh)):
        if is_source_checkout(root):
            continue
        try:
            if not idle_verdict(root, worktree_info(root, refresh), None, live, days)["gcIdle"]:
                continue
            if running_fn(root):
                continue
            dirs = prune_artifacts(root)
        except Exception:
            continue                                   # 한 워크트리 실패가 나머지를 막지 않는다
        if dirs:
            out.append({"root": str(root), "dirs": dirs})
    return out


# ── 디스크 압박 ─────────────────────────────────────────────────────────────────
PRESSURE_NAMES = ARTIFACT_NAMES - {"node_modules"}      # 다시 빌드하면 생기는 것만 — node_modules 는 dev 서버·설치가 걸린다
PRESSURE_IDLE_S = 2 * 3600
PRESSURE_EVERY_S = 30 * 60
PRESSURE_LOOK_S = 5.0
SWEEP_STATE_FILE = MARINA_HOME / "artifact-sweep.json"
_pressure_at = 0.0


def _written_since(folder: Path, since: float) -> bool:
    """폴더 안에 since 뒤에 쓴 것이 있나(ctime 도 본다 — 옛 시각을 지닌 채 방금 복사한 것). 못 읽으면 있다고 본다(보존)."""
    def fail(exc: OSError) -> None:
        raise exc

    def fresh(path: str) -> bool:
        st = os.lstat(path)
        return max(st.st_mtime, st.st_ctime) >= since
    try:
        for dirpath, _, files in os.walk(folder, onerror=fail):
            if fresh(dirpath) or any(fresh(os.path.join(dirpath, f)) for f in files):
                return True
    except OSError:
        return True
    return False


def _pressure_roots() -> list[Path]:
    """마리나 워크트리 + 등록 레포와 그 안 중첩 레포(mdc 의 be-api 등)의 바깥 작업 폴더. 메인 체크아웃과 그 안은 뺀다."""
    from marina_registry import load_projects
    mains = [Path(p["root"]).resolve() for p in load_projects()]
    homes = [r / ".claude" / "worktrees" for m in mains for r in [m, *(m / name for name in nested_repos(m))]]
    out: dict[Path, None] = {Path(p).resolve(): None for p in discover_all_roots(True)}
    for main in mains:
        for repo in [main, *(main / name for name in nested_repos(main))]:
            for item in _stray_listed(repo):
                path = Path(item["path"]).resolve()
                inside = any(path == m or m in path.parents for m in mains)
                if item["bare"] or item["prunable"] or (inside and not any(h in path.parents for h in homes)):
                    continue
                out[path] = None
    return [p for p in out if p.is_dir() and p not in mains and not is_source_checkout(p)]


def _mounts() -> list[Path] | None:
    """떠 있는 로컬 컨테이너가 마운트한 폴더들. 도커가 없거나 꺼져 있으면 None, 모르겠으면(시간 초과 등) 예외."""
    from marina_state import _bin                      # launchd 의 짧은 PATH 에서도 찾는다
    try:
        ids = subprocess.run([_bin("docker"), "ps", "-q"], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return None
    if ids.returncode != 0:
        if re.search(r"cannot connect|failed to connect|unable to start|is the docker daemon running", ids.stderr, re.I):
            return None
        raise RuntimeError(f"docker ps 실패: {ids.stderr[-200:]}")
    if not ids.stdout.split():
        return []
    got = subprocess.run([_bin("docker"), "inspect", "-f", "{{range .Mounts}}{{.Source}}\n{{end}}", *ids.stdout.split()],
                         capture_output=True, text=True, timeout=30)
    if got.returncode != 0:                            # 그새 꺼진 컨테이너가 있다 — 다음에
        raise RuntimeError("docker inspect 실패")
    return [Path(os.path.realpath(re.sub(r"^/host_mnt(?=/)", "", line))) for line in got.stdout.splitlines() if line.strip()]


def _nfc(path: Path) -> Path:
    return Path(unicodedata.normalize("NFC", str(path)))


def _mounted(folder: Path, holders: list[Path], mounts: list[Path]) -> bool:
    """컨테이너가 이 산출물을 보나: 품은 작업 폴더 안을 마운트했거나, 산출물의 윗폴더를 통째로 마운트했다.
    메인 체크아웃 마운트는 그 안 .claude/worktrees 의 워크트리까지 쓰는 것으로 치지 않는다."""
    from marina_liveness import _crosses_nested_worktree
    folder, holders = _nfc(folder), [_nfc(h) for h in holders]
    for mount in map(_nfc, mounts):
        if any(mount == h or h in mount.parents for h in holders):
            return True
        if mount != Path("/") and mount in folder.parents and not _crosses_nested_worktree(mount, folder):
            return True
    return False


def _stack_up(root: Path, docker_off: bool) -> bool:
    """_compose_running 과 같되, 로컬 도커가 꺼져 있으면 로컬 스택은 안 떠 있는 것이다."""
    from marina_runtime_target import docker_env_for_root
    if docker_off and not (docker_env_for_root(root, False) or {}).get("DOCKER_HOST"):
        return False
    return _compose_running(root)


def _busy_text() -> str:
    """지금 쓰는 경로가 적힌 글: 프로세스 명령줄과 작업 폴더. 하나라도 못 읽으면 예외."""
    env = {**os.environ, "LC_ALL": "en_US.UTF-8"}      # 없으면 lsof 가 한글 경로를 \\x.. 로 적는다
    ps = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, errors="replace", timeout=20, env=env).stdout
    cwd = subprocess.run(["lsof", "-w", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fn"], capture_output=True, text=True,
                         errors="replace", timeout=60, env=env).stdout
    if not ps.strip() or not cwd.strip():
        raise RuntimeError("ps·lsof 실패")
    return ps + "\n" + cwd


def _swept_at() -> float:
    try:
        return float(json.loads(SWEEP_STATE_FILE.read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def pressure_tick(primary: bool, now: float | None = None, free_fn=None, roots_fn=None, busy_fn=None, running_fn=None, mounts_fn=None) -> str:
    """모든 작업 폴더의 안 쓰는 빌드 산출물을 지운다 — 빈 자리가 disk_pressure_gb 아래면 두 시간 쉰 것까지(30분에 한 번까지),
    넉넉하면 하루 한 번 worktree_artifact_days 넘게 쉰 것만(prune_idle_artifacts 는 마리나 워크트리만 본다).
    그 폴더나 그것을 품은 작업 폴더를 쓰는 프로세스·컨테이너가 있으면 건너뛴다. *_fn 은 테스트 이음매."""
    global _pressure_at
    import marina_docker_gc as dgc
    now = time.time() if now is None else now
    policy = dgc.load_policy()
    if not primary or not policy.get("enabled", True):
        return "skipped:off"
    limit, days = int(policy.get("disk_pressure_gb") or 0), int(policy.get("worktree_artifact_days") or 0)
    free_fn = free_fn or (lambda: shutil.disk_usage(str(MARINA_HOME)).free)
    before = free_fn()
    short = before < limit * 1024 ** 3
    if not (now - _pressure_at >= PRESSURE_EVERY_S if short else days > 0 and now - _swept_at() >= 86400):
        return "skipped:ok"
    busy_fn, running_fn, mounts_fn = busy_fn or _busy_text, running_fn or _stack_up, mounts_fn or _mounts
    since = now - (PRESSURE_IDLE_S if short else days * 86400)
    stamp = datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec="seconds")
    try:
        busy_fn()
        docker_off = mounts_fn() is None               # 못 읽는 상태면 시작도 안 한다
        roots = (roots_fn or _pressure_roots)()
        dirs = cleaned = 0
        seen: dict[str, Any] = {"at": float("-inf")}
        stacks: dict[Path, bool] = {}
        for root in roots:
            holders = [r for r in roots if r == root or r in root.parents]      # 스택은 W 에서 뜨고 산출물은 W/be-api 에 있다

            def keep(folder: Path) -> bool:
                if _written_since(folder, since):
                    return True
                for h in holders:                      # 도커에 묻는 값이 비싸 지울 게 있는 곳만, 한 곳에 한 번
                    if h not in stacks:
                        stacks[h] = running_fn(h, docker_off)
                    if stacks[h]:
                        return True
                if time.monotonic() - seen["at"] > PRESSURE_LOOK_S:      # 지우기 직전에 새로 본다(산출물이 천 개라 몇 초는 같이 쓴다)
                    text, mounts = unicodedata.normalize("NFC", busy_fn()), mounts_fn() or []
                    seen.update(at=time.monotonic(), text=text, mounts=mounts)
                text = seen["text"]
                if _mounted(folder, holders, seen["mounts"]):
                    return True
                return any(re.search(re.escape(unicodedata.normalize("NFC", str(h))) + r"(?![\w.\-])", text) for h in holders)
            try:
                gone = prune_artifacts(root, PRESSURE_NAMES, keep=keep)
            except Exception:
                continue                               # 모르면 보존, 나머지는 계속
            dirs, cleaned = dirs + len(gone), cleaned + bool(gone)
        if short:
            _pressure_at = now
        SWEEP_STATE_FILE.write_text(json.dumps({"at": now}), encoding="utf-8")
        dgc._append_log(f"{stamp} worktree  {'pressure' if short else 'sweep'} {dirs} dirs/{cleaned} worktrees  "
                        f"free {before / 1024 ** 3:.0f}GB → {free_fn() / 1024 ** 3:.0f}GB (기준 {limit}GB)")
        return f"ran:{dirs}"
    except Exception as exc:
        dgc._append_log(f"{stamp} worktree  pressure FAILED {exc}")
        return f"failed:{exc}"


def _auto_state() -> dict[str, Any]:
    try:
        data = json.loads(AUTO_STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def auto_tick(port: int, now: float | None = None, primary: bool | None = None,
              plan_fn=None, remove_fn=None, artifact_fn=None) -> str:
    """데몬 루프 한 틱. 예외를 밖으로 안 낸다. 도커 GC 와 같은 정책 파일(worktree_auto_days, interval_hours)·같은 '기록된
    데몬만' 규칙을 쓴다 — 격리 프리뷰가 실 워크트리를 지우면 안 된다. plan_fn/remove_fn/artifact_fn 은 테스트 이음매.
    산출물 정리(worktree_artifact_days)는 첫 실행 예고 없이 바로 하고, agent-* 는 worktree_agent_days 로 판정한다."""
    import marina_docker_gc as dgc
    now = time.time() if now is None else now
    try:
        if primary is None:
            recorded = dgc.recorded_daemon_port()
            primary = recorded is not None and recorded == int(port)
        if not primary:
            return "skipped:not-primary"
        policy = dgc.load_policy()
        days = int(policy.get("worktree_auto_days") or 0)
        if not policy.get("enabled", True) or days <= 0:
            return "skipped:off"
        prev = _auto_state()
        last = prev.get("finishedAt")
        if isinstance(last, (int, float)) and now < float(last) + float(policy.get("interval_hours") or 24) * 3600:
            return "skipped:not-due"
        plan_fn = plan_fn or gc_plan
        remove_fn = remove_fn or gc_remove
        agent_days = int(policy.get("worktree_agent_days") or 0) or None
        artifact_days = int(policy.get("worktree_artifact_days") or 0)
        artifacts: dict[str, Any] | None = None
        if artifact_days > 0:
            stamp = datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec="seconds")
            try:                                       # 산출물 정리가 터져도 아래 워크트리 삭제는 계속 돈다
                free0 = shutil.disk_usage(str(MARINA_HOME)).free
                done = (artifact_fn or prune_idle_artifacts)(artifact_days)
                freed_mb = max(0, shutil.disk_usage(str(MARINA_HOME)).free - free0) // (1024 * 1024)   # df 전후 차이(du 안 씀)
                artifacts = {"days": artifact_days, "roots": len(done), "dirs": sum(len(d.get("dirs") or []) for d in done),
                             "freedMb": int(freed_mb)}
                if artifacts["dirs"]:
                    dgc._append_log(f"{stamp} worktree  artifacts {artifacts['dirs']} dirs/{artifacts['roots']} worktrees "
                                    f"idle>{artifact_days}d  freed ~{dgc.fmt_mb(artifacts['freedMb'])} (df)")
            except Exception as exc:
                dgc._append_log(f"{stamp} worktree  artifacts FAILED {exc}")
        try:                                           # 보관(cleanup-archive)은 30일 뒤 지운다 — 디스크를 다시 채우지 않게
            pruned = prune_cleanup_archive(now)
            if pruned:
                dgc._append_log(f"{datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec='seconds')} worktree  cleanup-archive expired {','.join(pruned)}")
        except Exception as exc:
            dgc._append_log(f"{datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec='seconds')} worktree  cleanup-archive prune FAILED {exc}")
        eligible = [e for e in plan_fn(days, apply=False, refresh=True, strict=True, agent_days=agent_days, archive=True) if e.get("eligible")]
        try:
            eligible += stray_plan(now=now)                    # 마리나 밖 작업 폴더도 같은 예고·상한·기록에 묶는다
        except Exception as exc:
            dgc._append_log(f"{datetime.now().astimezone().isoformat(timespec='seconds')} worktree  stray plan FAILED {exc}")
        eligible.sort(key=lambda e: -(e.get("gcIdleDays") or 0))       # 오래 쉰 것부터
        picked = eligible[:AUTO_MAX_PER_RUN] if AUTO_MAX_PER_RUN > 0 else eligible
        when = datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec="seconds")
        if not prev.get("armedAt"):
            # 첫 실행은 **예고만**(코드리뷰): 켜자마자(배포 60초 뒤) 지우지 않고, 다음 주기에 지울 목록을 기록해 보여준다.
            armed = {"armedAt": now, "finishedAt": now, "days": days, "removed": 0, "freedMb": 0, "eligible": len(eligible), "artifacts": artifacts,
                     "wouldRemove": [{"id": e.get("id"), "root": e.get("root"), "idleDays": e.get("gcIdleDays"), "kind": e.get("kind")} for e in picked]}
            try:
                dgc._atomic_write_json(AUTO_STATE_FILE, armed)
            except OSError:
                pass
            dgc._append_log(f"{when} worktree  armed — 다음 주기부터 자동 삭제, 지금 기준 대상 {len(picked)}개 "
                            f"[{', '.join(str(e.get('id')) for e in picked) or '-'}]")
            return f"armed:{len(picked)}"
        regular = [e for e in picked if e.get("kind") != "stray"]
        results = remove_fn([Path(e["root"]) for e in regular], days, volumes="cache", strict=True,
                            agent_days=agent_days, auto=True) if regular else []
        results = list(results) + stray_remove([e for e in picked if e.get("kind") == "stray"], now=now)
        removed = [r for r in results if r.get("removed")]
        freed = sum(int(r.get("freedMb") or 0) for r in removed)
        backups = [b for r in removed for b in (r.get("backups") or [])]
        archived = [r for r in removed if r.get("archived")]
        state = {"armedAt": prev.get("armedAt"), "finishedAt": now, "days": days, "eligible": len(eligible), "removed": len(removed), "artifacts": artifacts,
                 "deferred": max(0, len(eligible) - len(picked)), "freedMb": freed,
                 "items": [{"id": r.get("id"), "root": r.get("root"), "kind": r.get("kind"), "removed": bool(r.get("removed")),
                            "freedMb": int(r.get("freedMb") or 0), "reason": r.get("reason"), "archived": r.get("archived"),
                            "backups": [f"{b.get('repo')}:{b.get('branch')}" for b in (r.get("backups") or [])],
                            "keptVolumes": ((r.get("result") or {}).get("reclaim") or {}).get("keptVolumes", [])}
                           for r in results]}
        try:
            dgc._atomic_write_json(AUTO_STATE_FILE, state)
        except OSError:
            pass
        names = ", ".join(str(r.get("id")) for r in removed) or "-"
        line = (f"{when} worktree  removed {len(removed)}/{len(eligible)} idle>{days}d  freed {dgc.fmt_mb(freed)}  [{names}]"
                + (f"  backups {len(backups)}" if backups else "") + (f"  archived {len(archived)} → {CLEANUP_ARCHIVE_DIR}" if archived else "")
                + (f"  deferred {state['deferred']}" if state["deferred"] else ""))
        failed = [r for r in results if not r.get("removed")]
        if failed:
            line += "  SKIPPED " + "; ".join(f"{r.get('id')}: {str(r.get('reason') or '')[:80]}" for r in failed)
        dgc._append_log(line)
        return f"ran:{len(removed)}"
    except Exception as exc:
        try:
            dgc._append_log(f"{datetime.now().astimezone().isoformat(timespec='seconds')} worktree  FAILED {exc}")
        except Exception:
            pass
        return f"failed:{exc}"


# ── CLI ──────────────────────────────────────────────────────────────────────

def _fmt_gb(mb: Any) -> str:
    try:
        return f"{float(mb or 0) / 1024:.1f}GB"
    except (TypeError, ValueError):
        return "?"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="marina worktree gc",
                                 description="유휴 워크트리 판정 + 삭제 전 가드. 삭제는 하지 않는다(대시보드 '유휴 정리'에서 골라서).")
    ap.add_argument("--days", type=int, default=GC_DAYS_DEFAULT, help=f"유휴 기준 일수(기본 {GC_DAYS_DEFAULT})")
    ap.add_argument("--dry-run", action="store_true", help="가드를 적용하지 않고 계획만(백업 브랜치를 만들지 않는다)")
    ap.add_argument("--json", action="store_true", help="JSON 출력")
    ap.add_argument("--retire", metavar="ROOT", help="이 방의 작업 폴더를 지금 보관 후 삭제(Discord idle 이 방을 내린 뒤 부른다). 결과를 JSON 으로 낸다")
    args = ap.parse_args(argv)
    if args.retire:
        print(json.dumps(retire_room(Path(args.retire)), ensure_ascii=False))
        return 0
    entries = gc_plan(args.days, apply=not args.dry_run, refresh=True)
    if args.json:
        print(json.dumps({"days": args.days, "dryRun": bool(args.dry_run), "items": entries}, ensure_ascii=False, indent=2))
        return 0
    if not entries:
        print(f"유휴 워크트리 없음 (기준 {args.days}일)")
        return 0
    print(f"유휴 워크트리 {len(entries)}개 (기준 {args.days}일){' — dry-run: 백업 브랜치 안 만듦' if args.dry_run else ''}")
    total = 0
    for e in entries:
        mark = "✓" if e.get("eligible") else "✗"
        label = e.get("alias") or e.get("id")
        print(f"  {mark} {label}  유휴 {e.get('gcIdleDays')}일 · 디스크 {_fmt_gb(e.get('diskMb'))} · 이미지 {_fmt_gb(e.get('imageMb'))}  {e['root']}")
        for b in e.get("backups") or []:
            state = "생성" if b.get("created") else ("실패: " + b["error"] if b.get("error") else "계획")
            print(f"      ↳ 보존 {b.get('subrepo') or 'root'} → {b['branch']} ({b.get('why')}) [{state}]")
        for r in e.get("reasons") or []:
            print(f"      ✗ {r}")
        if e.get("eligible"):
            total += int(e.get("diskMb") or 0) + int(e.get("imageMb") or 0)
    print(f"삭제 가능 회수 예상 {_fmt_gb(total)} — 삭제는 대시보드 🧹 유휴 정리에서 골라서 한 번에")
    return 0


if __name__ == "__main__":
    sys.exit(main())
