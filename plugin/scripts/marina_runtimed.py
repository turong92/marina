"""marina_runtimed.py — 청소 상주 프로그램(runtime, 분리 A·스펙 5장). 화면 없음.

대시보드 데몬이 품고 있던 실행 쪽 백그라운드 일을 옮겼다 — 대시보드를 안 까는 사람(공개 runtime·팀원)도 필요하다.
  · 게이트웨이 동적 반영: 서비스 포트가 바뀌면 Caddy 라우트를 다시 쓴다(5초, MARINA_GATEWAY_POLL)
  · 도커 GC·유휴 워크트리 자동 정리: 부팅 60초 뒤부터 600초마다(실제 주기는 정책 파일이 정한다)
  · 고아 프로세스 리퍼(스레드)
  · marina 새 버전 받기(600초마다 확인, 실제 주기는 AUTO_UPDATE_HOURS) — 대시보드를 내려도 최신으로(2026-10-06)

**자동 삭제는 실제 홈에서만.** 실행 표식 MARINA_RUNTIMED_PRIMARY=1 은 marina-runtimed.sh 가 기본 홈(~/.marina)일 때만
단다. 격리 홈 프리뷰가 실 도커 빌드캐시 9.2GB 를 지운 사고(2026-09-14) 이후의 규칙(도커는 호스트 공유)을 그대로 지킨다.
한 홈에 하나만 돈다(flock) — 업데이트 직후 옛 데몬과 겹쳐도 각 GC 는 자기 상태 파일의 마지막 실행 시각으로 주기를 지킨다.
"""
from __future__ import annotations

import fcntl
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import json

from marina_state import CLAUDE_CONFIG_DIR, MARINA_HOME, PLUGIN_ID, _GATEWAY_ON, _env

GC_BOOT_DELAY_S = 60.0
GC_EVERY_S = 600.0
PLANE_SYNC_EVERY_S = 60.0     # Plane 동기화 주기 — 실패가 이어지면 tick 이 스스로 간격을 늘린다(최대 10분)
STACK_IDLE_EVERY_S = 600.0     # 유휴 스택 판정 주기 — 기준이 분 단위(30분·2시간)라 10분이면 충분


CODE_CHECK_EVERY_S = 60.0
HERE = Path(__file__).resolve().parent


def installed_scripts_dir() -> Optional[Path]:
    try:
        data = json.loads((CLAUDE_CONFIG_DIR / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
        return Path(str(data["plugins"][PLUGIN_ID][0]["installPath"])) / "scripts"
    except Exception:
        return None


def stale_code(running: Path, installed: Optional[Path]) -> bool:
    """설치 경로가 바뀌었으면(플러그인 업데이트) 옛 코드 — 스스로 끝내면 launchd KeepAlive 가 런처로 새 코드를 띄운다.
    설치 기록이 없으면(레포에서 개발 실행) 계속 돈다."""
    if installed is None:
        return False
    try:
        return running.resolve() != installed.resolve()
    except OSError:
        return False


def is_primary() -> bool:
    return os.environ.get("MARINA_RUNTIMED_PRIMARY") == "1"


def _gateway_every() -> float:
    return float(max(2, int(_env("GATEWAY_POLL", "5") or "5")))


GW_FULL_EVERY_S = 300.0     # 서명이 같아도 이만큼 지나면 한 번은 통째로(놓친 변화 보정)
_GW_LAST = {"sig": None, "at": 0.0}


def _gateway_signature() -> str:
    """라우트가 바뀔 수 있는 것만 싸게 — 워크트리 목록 + 도커 호스트별 `docker ps` 한 번(컨테이너·포트·상태).
    (2026-10-28) 통째 스냅샷은 한 번에 git 97회·docker 72회·38초 — 5초마다 돌면 쉬지 않는다."""
    import hashlib
    import subprocess
    import marina_runtime_target as rt
    from marina_registry import discover_roots
    roots = sorted(str(r) for r in discover_roots())
    hosts = sorted({str((rt.docker_env_for_root(r) or {}).get("DOCKER_HOST") or "") for r in roots})
    h = hashlib.sha1("\n".join(roots).encode())
    for host in hosts:
        env = dict(os.environ)
        if host:
            env["DOCKER_HOST"] = host
            # 5초마다 새 ssh 면 박스 sshd 에 시간당 수백 번 새 접속(2026-11-11 실측 528/h) — 접속 하나를 나눠 쓴다
            from marina_ssh_mux import mux_env
            env = mux_env(env)
        r = subprocess.run(["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.State}} {{.Ports}}"],
                           env=env, capture_output=True, text=True, timeout=30)
        h.update(f"{host}|{r.returncode}|{''.join(sorted(r.stdout.splitlines(True)))}".encode())
    return h.hexdigest()


def _refresh_full() -> None:
    from marina_lifecycle import refresh_gateway
    refresh_gateway()      # 떠 있으면 라우트 갱신


def _refresh_gateway(now: "float | None" = None) -> None:
    now = time.time() if now is None else now
    try:
        sig = _gateway_signature()
    except Exception:
        sig = None                                   # 서명을 못 구하면 안전하게 통째로
    if sig is None or sig != _GW_LAST["sig"] or now - _GW_LAST["at"] >= GW_FULL_EVERY_S:
        _refresh_full()
        _GW_LAST.update(sig=sig, at=now)
    try:
        from marina_lifecycle import boot_gateway
        boot_gateway()     # 꺼져 있으면(재부팅 직후 등) 띄운다 — 의도적 정지는 존중
    except ImportError:
        pass


def _docker_gc(primary: bool) -> None:
    from marina_docker_gc import daemon_tick
    daemon_tick(0, primary=primary)


def _worktree_gc(primary: bool) -> None:
    from marina_worktree_gc import auto_tick
    auto_tick(0, primary=primary)


_transcript_gcing = threading.Lock()


def _transcript_gc(primary: bool) -> None:
    """대화 기록 GC 는 수 GB 를 압축할 수 있어 따로 스레드에서 — 5초 게이트웨이 루프를 막으면 안 된다(_stack_idle 과 같은 방식).
    앞선 실행이 아직 돌면 건너뛴다."""
    if not primary or not _transcript_gcing.acquire(blocking=False):
        return

    def work() -> None:
        try:
            from marina_transcript_gc import auto_tick
            res = auto_tick(0, primary=primary)
            if res.startswith("failed"):
                _log(f"대화 기록 GC 실패(무시): {res}")
        except Exception as exc:
            _log(f"대화 기록 GC 실패(무시): {exc!r}")
        finally:
            _transcript_gcing.release()
    try:
        threading.Thread(target=work, daemon=True, name="marina-transcript-gc").start()
    except Exception:
        _transcript_gcing.release()
        raise


_pressuring = threading.Lock()


def _disk_pressure(primary: bool) -> None:
    """빈 자리가 적으면 빌드 산출물부터 치운다. 폴더를 훑으니 따로 스레드에서(_transcript_gc 와 같은 방식)."""
    if not primary or not _pressuring.acquire(blocking=False):
        return

    def work() -> None:
        try:
            from marina_worktree_gc import pressure_tick
            pressure_tick(primary)
        except Exception as exc:
            _log(f"디스크 압박 정리 실패(무시): {exc!r}")
        finally:
            _pressuring.release()
    try:
        threading.Thread(target=work, daemon=True, name="marina-disk-pressure").start()
    except Exception:
        _pressuring.release()
        raise


_worklogging = threading.Lock()


def _worklog(primary: bool) -> None:
    """업무일지는 요약기(claude haiku)를 부르느라 오래 걸릴 수 있어 따로 스레드에서(_transcript_gc 와 같은 방식). 앞선 실행이 돌면 건너뛴다."""
    if not primary or not _worklogging.acquire(blocking=False):
        return

    def work() -> None:
        try:
            from marina_worklog import auto_tick
            res = auto_tick(primary=primary)
            if res.startswith("failed"):
                _log(f"업무일지 실패(무시): {res}")
            elif res.startswith("ran"):
                _log(f"업무일지: {res}")
        except Exception as exc:
            _log(f"업무일지 실패(무시): {exc!r}")
        finally:
            _worklogging.release()
    try:
        threading.Thread(target=work, daemon=True, name="marina-worklog").start()
    except Exception:
        _worklogging.release()
        raise


_stack_idling = threading.Lock()


def _stack_idle(primary: bool) -> None:
    """유휴 스택 내림은 따로 스레드에서 — 도커·ssh·파일 스캔에 몇 분 걸릴 수 있어 5초 게이트웨이 루프를 막으면 안 된다.
    앞선 실행이 아직 돌면 건너뛴다. 기록된 데몬만 실제로 내린다(tick 안의 가드)."""
    if not primary or not _stack_idling.acquire(blocking=False):
        return

    def work() -> None:
        try:
            from marina_stack_idle import tick
            res = tick(0, primary=primary)
            if not res.startswith("skipped"):
                _log(f"유휴 스택 내림: {res}")
        except Exception as exc:
            _log(f"유휴 스택 내림 실패(무시): {exc!r}")
        finally:
            _stack_idling.release()
    try:
        threading.Thread(target=work, daemon=True, name="marina-stack-idle").start()
    except Exception:
        _stack_idling.release()
        raise


_plane_syncing = threading.Lock()


def _plane_sync(primary: bool) -> None:
    """Plane 일감 동기화는 따로 스레드에서 — Plane 이 느리면 5초씩 걸릴 수 있어 게이트웨이 루프를 막으면 안 된다(_stack_idle 과 같은 방식).
    primary 이고 plane.json 이 enabled 일 때만. 앞선 실행이 아직 돌면 건너뛴다. 로그는 tick 이 꺼짐·되살아남 때만 남긴다."""
    if not primary:
        return
    try:
        from marina_plane import load_config
        if not load_config(MARINA_HOME):
            return
    except Exception as exc:
        _log(f"Plane 설정 읽기 실패(무시): {exc!r}")
        return
    if not _plane_syncing.acquire(blocking=False):
        return

    def work() -> None:
        try:
            from marina_plane_sync import tick
            tick(MARINA_HOME, time.time())
        except Exception as exc:
            _log(f"Plane 동기화 실패(무시): {exc!r}")
        finally:
            _plane_syncing.release()
    try:
        threading.Thread(target=work, daemon=True, name="marina-plane-sync").start()
    except Exception:
        _plane_syncing.release()
        raise


_updating = threading.Lock()


def _is_dev() -> bool:
    """레포에서 개발 실행 — 설치본으로 갈아타지도, 설치본을 받아 오지도 않는다."""
    return HERE.parent.name == "plugin" and (HERE.parent.parent / ".git").exists()


def _update(primary: bool) -> None:
    """새 버전 받기는 따로 스레드에서 — 네트워크·검증에 몇 분 걸릴 수 있어 5초 게이트웨이 루프를 막으면 안 된다(리뷰 I5)."""
    if _is_dev() or not _updating.acquire(blocking=False):
        return                                        # 개발 실행이거나, 앞선 받기가 아직 도는 중

    def work() -> None:
        try:
            from marina_selfupdate import tick
            res = tick(primary)
            if not res.startswith(("skipped", "noop")):
                _log(f"자동 업데이트: {res}")
        except Exception as exc:
            _log(f"자동 업데이트 실패(무시): {exc!r}")
        finally:
            _updating.release()
    try:
        threading.Thread(target=work, daemon=True, name="marina-selfupdate").start()
    except Exception:                                 # 스레드를 못 띄우면 잠금을 쥔 채 남지 않게
        _updating.release()
        raise


RECHECK_BAD_S = 3600.0        # 안 뜨는 설치본 — 한 시간 뒤 다시 본다(영영 안 갈아타는 일이 없게)
RECHECK_UNAVAILABLE_S = 600.0  # 검증을 못 돌림(타임아웃 등) — 곧 다시
SWAP_DRAIN_MAX_S = 600.0      # 갈아타려고 새 일을 미루는 한도 — 도는 일이 안 끝나면 다른 일은 다시 한다


def _busy() -> list[str]:
    """끝낼 때 끊기면 안 되는 일이 도는 중인가. 받는 중(_updating)이면 같은 프로세스 그룹의 `claude plugin …` 자식이 함께 죽는다(재리뷰 M-1).
    → 도는 일의 이름들."""
    jobs = {"update": _updating, "stack-idle": _stack_idling, "plane-sync": _plane_syncing, "disk-pressure": _pressuring,
            "worklog": _worklogging}      # 대화 기록 GC 는 뺀다 — 잠금을 무제한 기다릴 수 있고, 끊겨도 잃는 게 없다
    return [name for name, lock in jobs.items() if lock.locked()]


def _new_code_ok(inst: Path) -> "tuple[bool, float]":
    """갈아탈 새 설치본이 이 파이썬에서 뜨는지 → (갈아타도 되나, 안 되면 몇 초 뒤 다시 볼지).
    안 뜨는 코드로 갈아타면 launchd 가 깨진 코드를 되풀이해 띄우고, 받기도 멈춰 고친 버전을 못 받는다(리뷰 I1).
    설치는 Claude Code 세션 시작 때도 일어나 우리 검증을 안 거칠 수 있다."""
    try:
        from marina_selfupdate import preflight, unavailable
        ok, err = preflight(inst)
        wait = RECHECK_UNAVAILABLE_S if unavailable(err) else RECHECK_BAD_S
    except Exception as exc:
        ok, err, wait = False, repr(exc), RECHECK_UNAVAILABLE_S
    if not ok:
        _log(f"새 설치본({inst})을 못 쓴다 — 옛 코드로 계속 돈다({wait / 60:g}분 뒤 다시 확인): {err}")
    return ok, wait


def _log(line: str) -> None:
    print(time.strftime("%m-%d %H:%M:%S ") + line, flush=True)


class Loop:
    def __init__(self, gateway: Callable[[], None] = _refresh_gateway,
                 docker_gc: Callable[[bool], None] = _docker_gc,
                 worktree_gc: Callable[[bool], None] = _worktree_gc,
                 transcript_gc: Callable[[bool], None] = _transcript_gc,
                 worklog: Callable[[bool], None] = _worklog,
                 primary: Optional[bool] = None, gateway_on: Optional[bool] = None,
                 update: Callable[[bool], None] = _update,
                 stack_idle: Callable[[bool], None] = _stack_idle,
                 plane_sync: Callable[[bool], None] = _plane_sync,
                 disk_pressure: Callable[[bool], None] = _disk_pressure) -> None:
        self.gateway, self.docker_gc, self.worktree_gc, self.update = gateway, docker_gc, worktree_gc, update
        self.stack_idle = stack_idle
        self.plane_sync = plane_sync
        self.disk_pressure = disk_pressure
        self.last_plane = float("-inf")
        self.transcript_gc = transcript_gc
        self.worklog = worklog
        self.last_stack = float("-inf")
        self.primary = is_primary() if primary is None else primary
        self.gateway_on = _GATEWAY_ON if gateway_on is None else gateway_on
        self.started: Optional[float] = None
        self.last_gw = float("-inf")
        self.last_gc = float("-inf")
        self.lockf: Any = None

    def own(self, wait: bool = False) -> bool:
        """한 홈에 하나. wait=True 면 쥔 쪽이 끝날 때까지 기다린다 — 끝내 버리면 launchd KeepAlive 가 10초마다
        다시 띄워 로그만 쌓인다(리뷰 M8)."""
        if self.lockf is not None:
            return True
        try:
            MARINA_HOME.mkdir(parents=True, exist_ok=True)
            fh = open(MARINA_HOME / "runtimed.lock", "w")
        except OSError:
            return False
        try:
            fcntl.flock(fh, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.lockf = fh
        return True

    def step(self, now: float, jobs: bool = True) -> bool:
        """jobs=False 면 게이트웨이만 갱신하고 청소·동기화는 시작하지 않는다(새 설치본으로 갈아타기 직전)."""
        if not self.own():
            return False
        if self.started is None:
            self.started = now
        if self.gateway_on and now - self.last_gw >= _gateway_every():
            self.last_gw = now
            self._safe("gateway", self.gateway)
        if not jobs:
            return True
        if now - self.started >= GC_BOOT_DELAY_S and now - self.last_gc >= GC_EVERY_S:
            self.last_gc = now
            self._safe("update", lambda: self.update(self.primary))   # 새 버전 받기 — 대시보드가 꺼져 있어도 최신으로. GC 보다 먼저:
            self._safe("docker-gc", lambda: self.docker_gc(self.primary))    # GC 가 고장 나도 고친 버전은 받는다
            self._safe("worktree-gc", lambda: self.worktree_gc(self.primary))
            self._safe("transcript-gc", lambda: self.transcript_gc(self.primary))
            self._safe("worklog", lambda: self.worklog(self.primary))
        if now - self.started >= GC_BOOT_DELAY_S and now - self.last_stack >= STACK_IDLE_EVERY_S:
            self.last_stack = now
            self._safe("stack-idle", lambda: self.stack_idle(self.primary))
            self._safe("disk-pressure", lambda: self.disk_pressure(self.primary))
        if now - self.started >= GC_BOOT_DELAY_S and now - self.last_plane >= PLANE_SYNC_EVERY_S:
            self.last_plane = now
            self._safe("plane-sync", lambda: self.plane_sync(self.primary))
        return True

    @staticmethod
    def _safe(name: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as exc:          # 청소가 어떻게 실패해도 루프는 산다
            _log(f"{name} 실패(무시): {exc!r}")


def run_forever() -> int:
    if os.environ.get("MARINA_RUNTIMED_NOOP") == "1":     # 테스트용: 프로세스만 살아 있고 아무것도 안 함
        while True:
            time.sleep(3600)
    loop = Loop()
    if not loop.own():
        _log("다른 runtimed 가 돈다 — 그쪽이 끝날 때까지 기다린다")
        loop.own(wait=True)
    _log(f"runtimed 시작 home={MARINA_HOME} primary={loop.primary} gateway={loop.gateway_on}")
    if loop.primary:
        try:
            import marina_reaper
            if marina_reaper.enabled():
                threading.Thread(target=marina_reaper.run_forever, daemon=True, name="marina-reaper").start()
                _log(f"reaper: {marina_reaper.min_age_s() / 3600:g}h 넘은 고아 정리")
        except Exception as exc:
            _log(f"reaper 기동 실패(무시): {exc!r}")
        try:
            import marina_remote_watch
            if marina_remote_watch.enabled():
                threading.Thread(target=marina_remote_watch.run_forever, kwargs={"log": _log},
                                 daemon=True, name="marina-remote-watch").start()
                _log("remote-watch: 원격 박스가 꺼지면 그 스택을 맥에서 다시 띄운다")
        except Exception as exc:
            _log(f"remote-watch 기동 실패(무시): {exc!r}")
    last_check = time.time()
    hold: "tuple[Optional[Path], float]" = (None, 0.0)   # (검증에 떨어진 설치본, 다시 볼 시각) — 매분 다시 검증하지 않는다
    swap: Optional[Path] = None       # 갈아탈 새 설치본
    swap_since = 0.0
    swap_late = False                 # 한도를 넘겼다고 이미 남겼나
    while True:
        now = time.time()
        if now - last_check >= CODE_CHECK_EVERY_S:
            last_check = now
            inst = installed_scripts_dir()
            held = inst is not None and inst == hold[0] and now < hold[1]
            ready = (not _is_dev() and stale_code(HERE, inst) and inst is not None and not held
                     and (inst / "marina_runtimed.py").is_file())
            if ready and swap is None:
                swap_since, swap_late = now, False
            swap = inst if ready else None
        # step 보다 먼저 본다 — 뒤에서 보면 같은 회차에 막 띄운 60초 주기 Plane 동기화 때문에 매번 미뤄진다(2026-12, 이틀 넘게 옛 코드)
        if swap is not None and not _busy():
            ok, wait = _new_code_ok(swap)
            if ok:
                _log(f"플러그인이 업데이트됨({HERE} → {swap}) — 끝내고 새 코드로 다시 뜬다")
                return 0
            hold = (swap, time.time() + wait)
            swap = None
        late = swap is not None and now - swap_since >= SWAP_DRAIN_MAX_S
        if late and not swap_late:
            swap_late = True
            _log(f"새 설치본({swap})으로 갈아타지 못한 지 {SWAP_DRAIN_MAX_S / 60:g}분 — 아직 도는 일: {', '.join(_busy())}. 다른 일은 다시 시작한다")
        loop.step(now, jobs=swap is None or late)
        time.sleep(1.0)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(run_forever())
