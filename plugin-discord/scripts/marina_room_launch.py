"""방 띄우기 바탕 — 계정 고르기·세션 환경·워크트리 만들기·marina start"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import marina_room_store as mst
import json
import os
import re
import shutil
import subprocess
import time


ACCOUNT_STATE_MAX_AGE = 900.0      # 봇이 30초마다 적는다 — 15분 넘게 낡았으면 봇이 죽은 것, 안 믿는다


def _account_free_at() -> dict[str, float]:
    """봇이 적은 계정별 '다시 쓸 수 있는 때'(바닥 아니면 0). 없거나 낡았으면 빈 dict."""
    import marina_accounts as mac
    try:
        d = json.loads((mac.accounts_dir() / "state.json").read_text(encoding="utf-8"))
        if time.time() - float(d.get("at") or 0) > ACCOUNT_STATE_MAX_AGE:
            return {}
        return {str(k): float(v or 0) for k, v in (d.get("freeAt") or {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def launch_choice(base: str) -> str:
    """지금 규칙으로 띄울 계정 — 계산만 한다(파일을 안 쓴다). base 가 바닥이고 다른 계정에 여유가 있으면 그쪽.
    launch_account 와 `marina session route`(dry-run)가 같이 쓴다."""
    import marina_accounts as mac
    free_at, now = _account_free_at(), time.time()
    def gone(n: str) -> bool:
        return free_at.get(n, 0.0) > now
    if not gone(base):
        return base
    return next((n for n in mac.failover_order(base) if not gone(n)), base)


def launch_account(sdir: Path, base: str) -> str:
    """띄울 계정 — base 가 사용량 바닥이고 다른 계정에 여유가 있으면 그쪽으로 바꿔 방에 적는다(형 2026-11-12 상호보완:
    한도로 멈췄다 쉬어 내려간 방이 깨면 또 같은 계정으로 떠 같은 자리에 멈췄다)."""
    import marina_accounts as mac
    n = launch_choice(base)
    if n != base:
        try:
            mac.fallback_account(sdir, n)
        except (OSError, mst.SessionError):
            pass
    return n


def session_env(sdir: Path, chat: bool = False) -> dict[str, str]:
    """claude 는 깨끗한 env 로 뜨므로, 훅·알림이 마리나 상태를 찾을 변수를 넣어 준다.
    방 계정이 토큰 계정이면 토큰 **파일 경로**만 넣는다 — tmux_start 의 셸이 읽어 CLAUDE_CODE_OAUTH_TOKEN 으로 넘긴다.
    chat=True(채팅방·로비): 전체 기본 계정은 안 따라가고 방·프로젝트에 콕 집은 계정만 — 형이 바꾸는 기본 계정이 비서 방까지
    옮기지 않게(2026-11-12 비서 방은 프로젝트 계정 b 를 따르게)."""
    import marina_session as ms
    import marina_accounts as mac
    env = {"DISCORD_STATE_DIR": str(sdir), "MARINA_HOME": str(mst.marina_home())}
    for k in ("MARINA_DISCORD_API", "MARINA_CHANNELS_DIR"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if chat:
        base = (mac._read_name(Path(sdir) / "account") or mac._last_account(Path(sdir))
                or mac.project_account(mac._project_of(Path(sdir))) or ACCOUNT_DEFAULT)
    else:
        base = mac.account_of(sdir)
    tok = ms.account_token_file(launch_account(Path(sdir), base))
    if tok is not None:
        env[mac.ACCOUNT_TOKEN_ENV] = str(tok)
    return env


# ── 구독 계정(2026-10-18) — 'a' = 키체인 로그인, 그 밖 = accounts/<이름>.token(claude setup-token). 설정 폴더는 하나 ──
ACCOUNT_DEFAULT = "a"


def notify_exit(ref: str, code: str) -> None:
    import marina_session as ms
    import marina_tmux as mtx
    try:
        s = ms.find_session(ref)
    except mst.SessionError:
        return                                   # 기동 실패(기록 전) · 이미 rm 된 세션
    mtx.mark_down(str(s.get("tmux") or ""))         # 스스로 끝났다 — 봇의 '갑자기 꺼짐' 알림과 겹치지 않게
    if not s.get("channelId"):
        return
    cfg = ms.load_config()
    again = " · 여기에 글을 쓰면 다시 켜져" if cfg.get("wake", True) is not False else ""   # marina_discord_wake 를 import 하지 않는다(알림 경로를 가볍게)
    ms.Discord(ms.read_token_file(ms.token_file(cfg, str(s.get("project") or "")))).send_message(
        str(s["channelId"]), f"⚠ 세션이 꺼졌어 (종료 코드 {code}) — 다시 켜기: `marina session start {ref}`{again}")


def cli_notify_exit(a: Any) -> int:       # marina session notify-exit — marina_session.main 이 부른다
    try:   # 알림 실패가 아무것도 막지 않게
        notify_exit(a.ref, a.code)
    except Exception:
        pass
    return 0


def runtime_bin() -> "str | None":
    """runtime(마리나 실행 격리) 명령 — 있으면 `marina` CLI 로만 부른다(스펙 R0·R2, 분리 B). 없으면 None.
    MARINA_RUNTIME_BIN 이 있으면 그것만 본다(테스트·고정 경로, 'none' = 없음). 데몬은 PATH 가 짧아
    ~/.local/bin·플러그인 bin 도 본다."""
    forced = os.environ.get("MARINA_RUNTIME_BIN")
    if forced is not None:
        return forced if forced not in ("", "none") and os.access(forced, os.X_OK) else None
    inst = ""
    try:      # 설치된 marina(runtime) 플러그인의 bin — 데몬 PATH 가 짧아도 찾게(리뷰 D-I3)
        home = Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")
        d = json.loads((home / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))["plugins"]
        es = [e for k, v in d.items() if str(k).startswith("marina@") for e in (v or []) if isinstance(e, dict)]
        es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
        inst = str(Path(str(es[0]["installPath"])) / "bin" / "marina") if es else ""
    except (OSError, ValueError, KeyError, AttributeError):
        inst = ""
    for cand in (shutil.which("marina"), inst, str(Path.home() / ".local" / "bin" / "marina"),
                 str(Path(__file__).resolve().parent.parent.parent / "plugin" / "bin" / "marina")):   # 레포 개발
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def _run_marina(args: list[str], cwd: Path | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
    rb = runtime_bin()
    if not rb:
        raise mst.SessionError("runtime(marina) 이 없어")
    return subprocess.run([rb] + args, cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True, timeout=timeout)


def _git_worktree_add(project: str, task: str, base: str = "") -> Path:
    """runtime 없이 표준 git 워크트리 — runtime 과 같은 위치·브랜치(<root>/.claude/worktrees/<task 의 /:→->, 브랜치=task)."""
    root = mst.project_root(project)
    wt = root / ".claude" / "worktrees" / re.sub(r"[/:]", "-", task)
    if wt.exists():
        raise mst.SessionError(f"이미 있어: {wt}")
    wt.parent.mkdir(parents=True, exist_ok=True)
    has = subprocess.run(["git", "-C", str(root), "show-ref", "--verify", "--quiet", f"refs/heads/{task}"]).returncode == 0
    if not has and not base:
        # runtime 과 같은 규칙 — 원격 기본 브랜치 최신(origin/HEAD), 원격 없거나 실패하면 로컬 HEAD(리뷰 I4: 메인 체크아웃이
        # 다른 브랜치에 있어도 그 커밋을 안고 태어나지 않게)
        rmt = "origin" if subprocess.run(["git", "-C", str(root), "remote", "get-url", "origin"], capture_output=True).returncode == 0 else ""
        if rmt:
            subprocess.run(["git", "-C", str(root), "fetch", "-q", rmt], capture_output=True, timeout=120)
            subprocess.run(["git", "-C", str(root), "remote", "set-head", rmt, "-a"], capture_output=True, timeout=60)
            head = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "--short", f"refs/remotes/{rmt}/HEAD"],
                                  capture_output=True, text=True).stdout.strip()
            if head:
                base = head
    args = ["worktree", "add", str(wt), task] if has else ["worktree", "add", "-b", task, str(wt)] + ([base] if base else [])
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise mst.SessionError("워크트리 생성 실패: " + (r.stderr or r.stdout).strip()[-800:])
    return wt


def worktree_create(project: str, task: str, base: str = "") -> Path:
    if not runtime_bin():
        return _git_worktree_add(project, task, base)
    r = _run_marina(["worktree", "create", task] + ([base] if base else []) + ["--project", project])
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        raise mst.SessionError("워크트리 생성 실패: " + out.strip()[-800:])
    m = re.search(r"✓ 워크트리:\s*(.+)", out)
    if not m:
        raise mst.SessionError("워크트리 경로를 출력에서 찾지 못했어: " + out.strip()[-400:])
    return Path(m.group(1).strip())


def marina_start(root: Path) -> str:
    """실행 환경 시작. 실패해도 세션은 연다 — 실행 환경은 나중에 켜도 된다. 성공이면 빈 문자열.
    runtime 이 없으면 시작할 실행 환경이 없다(조용히 건너뜀)."""
    if not runtime_bin():
        return ""
    try:
        r = _run_marina(["start", "--all"], cwd=root, timeout=900)
    except subprocess.TimeoutExpired:
        return "marina start 가 15분 안에 끝나지 않았어 — marina status 로 확인해"
    if r.returncode == 0:
        return ""
    return "marina start 실패(세션은 열었어): " + (r.stderr or r.stdout or "").strip()[-400:]
