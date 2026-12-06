"""원격 Compose Watch 가 멈춘 업로드로 컨테이너를 잠그면 watch 를 다시 띄운다.

**왜.** 2026-12-06 ovation a2-1(win-wsl): 맥 `compose watch` 의 파일 동기화(PUT archive) ssh 연결이 데이터 없이
살아만 있어, 박스 dockerd 가 그 컨테이너 잠금을 8~13분씩 쥐었다. 그동안 stop·exec·inspect·up 이 전부 대기했고,
하루에 세 번 손으로 그 ssh 를 kill 해 풀었다. 업로드가 왜 멈추는지는 아직 모른다 — 여기선 **증상**을 잡는다.

**어떻게.** watch 를 자식으로 띄우고, 주기마다 **감시 대상 서비스** 컨테이너를 `docker inspect` 해 본다(잠금이
걸리면 inspect 가 멈춘다). 연속으로 정해진 횟수만큼 시간 안에 안 돌아오면 watch 와 그 자손을 끊고 다시 띄운다 —
멈춘 연결이 끊겨야 dockerd 가 잠금을 놓는다(실측: 그 ssh 를 kill 하자 즉시 풀림).

- docker CLI 가 띄운 ssh 는 **자기 프로세스 그룹**에 있다(실측) — 그룹 kill 로는 안 닿아 ppid 를 따라 자손을 모은다.
  marina.sh 의 정지(그룹 TERM)도 그래서 감시자가 받아 자손에 전한다.
- 끊은 뒤 10분 안에 또 잠기면 원인이 watch 가 아니다 — 다시 끊지 않고 로그만 남긴다.
- watch 가 스스로 끝나면 그 종료 코드를 돌려준다(exec 하던 때와 같다).
- `docker ps` 가 늦거나 docker 가 오류로 끝나는 건 잠김이 아니다(연결·박스 문제 = marina_remote_watch 몫).

조사(probe)는 폴링용 ssh 멀티플렉싱(marina_ssh_mux)을 쓴다. watch 자신은 쓰지 않는다 — compose 는 연결을 여럿
열어 MaxSessions 에 걸린다(win-wsl-ssh-maxstartups 사고).

끄기: `MARINA_WATCH_GUARD=0`. 판정 간격·횟수: `MARINA_WATCH_GUARD_INTERVAL`(초, 기본 30)·
`MARINA_WATCH_GUARD_MISSES`(기본 3) — 기본값이면 2~2.5분 막히면 끊는다.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Callable, List, Optional

_REKILL_COOLDOWN = 600.0      # 끊은 뒤 이 시간 안에 또 잠기면 watch 탓이 아니다
_PS_TIMEOUT = 10.0
_INSPECT_TIMEOUT = 20.0

_probe_proc: Optional[subprocess.Popen] = None     # 진행 중인 조사 — 정지 신호가 오면 같이 걷는다


class _Terminate(Exception):
    pass


def enabled(env: dict) -> bool:
    """원격(ssh) 도커일 때만 켠다. 로컬 도커는 이 사고가 없고, 지금처럼 exec 한다."""
    if (env.get("MARINA_WATCH_GUARD", "1") or "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return (env.get("DOCKER_HOST") or "").startswith("ssh://")


def _int_env(env: dict, key: str, default: int) -> int:
    try:
        v = int((env.get(key) or "").strip())
    except ValueError:
        return default
    return v if v > 0 else default


def descendants(pid: int) -> List[int]:
    """pid 의 자손 전부(자식이 부모보다 앞). ps 한 번으로 읽는다."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    found: List[int] = []

    def walk(p: int) -> None:
        for c in kids.get(p, []):
            walk(c)
            found.append(c)

    walk(pid)
    return found


def _signal_all(pids: List[int], sig: int) -> None:
    for p in pids:
        try:
            os.kill(p, sig)
        except OSError:
            pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def kill_tree(proc: subprocess.Popen, grace: float = 3.0) -> None:
    """proc 와 그 자손을 끊는다. 자손을 먼저 모아 둔다 — 부모가 죽으면 고아가 돼 ppid 로 못 찾는다.
    KILL 은 TERM 때 모은 목록 중 아직 산 것에만 — 목록은 grace 초 전 것이라 재사용 틈은 그만큼이다."""
    if proc.poll() is not None:
        _signal_all(descendants(proc.pid), signal.SIGTERM)   # 부모는 갔어도 고아 ssh 가 남았을 수 있다
        return
    pids = descendants(proc.pid) + [proc.pid]
    _signal_all(pids, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc.poll() is not None and not any(_alive(p) for p in pids[:-1]):
            return
        time.sleep(0.1)
    _signal_all([p for p in pids if p == proc.pid or _alive(p)], signal.SIGKILL)
    proc.wait()


def _run_bounded(argv: List[str], env: dict, timeout: float) -> Optional[subprocess.CompletedProcess]:
    """시간 안에 끝나면 결과, 아니면 None. 넘기면 docker CLI 와 그 자손(그룹 밖 ssh 포함)을 죽인다."""
    global _probe_proc
    p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, start_new_session=True)
    _probe_proc = p
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p, grace=1.0)
        p.communicate()
        return None
    finally:
        _probe_proc = None
    return subprocess.CompletedProcess(argv, p.returncode, out, "")


def _probe_env(env: dict) -> dict:
    if (env.get("MARINA_SSH_MUX", "1") or "1").strip().lower() in ("0", "false", "no", "off"):
        return env      # --env MARINA_SSH_MUX=0 도 먹게 — mux_env 는 os.environ 만 본다
    try:
        from marina_ssh_mux import mux_env
    except ImportError as exc:
        print(f"marina watch-guard: ssh 멀티플렉싱 못 씀({exc}) — 조사마다 새 접속", flush=True)
        return env
    return mux_env(env)


def probe(project: str, env: dict, services: Optional[List[str]] = None,
          timeout: float = _INSPECT_TIMEOUT, ps_timeout: float = _PS_TIMEOUT) -> bool:
    """감시 대상 컨테이너가 inspect 에 시간 안에 답하면 True. **inspect 시간초과만 False**(잠김).
    ps 가 늦거나·docker 가 오류로 끝나거나·컨테이너가 없거나·docker 를 못 찾으면 True."""
    penv = _probe_env(env)
    try:
        ls = _run_bounded(["docker", "ps", "--filter", "label=com.docker.compose.project=" + project,
                           "--format", '{{.ID}} {{.Label "com.docker.compose.service"}}'], penv, ps_timeout)
        if ls is None or ls.returncode != 0:
            return True
        want = set(services or [])
        ids = []
        for line in (ls.stdout or "").splitlines():
            parts = line.split()
            if parts and (not want or (len(parts) > 1 and parts[1] in want)):
                ids.append(parts[0])
        if not ids:
            return True
        return _run_bounded(["docker", "inspect", "-f", "{{.State.Status}}", *ids], penv, timeout) is not None
    except OSError:
        return True


def run(argv: List[str], env: dict, project: str, services: Optional[List[str]] = None, *,
        probe_fn: Optional[Callable[[], bool]] = None,
        interval: Optional[float] = None, misses: Optional[int] = None,
        cooldown: float = _REKILL_COOLDOWN,
        log: Callable[[str], None] = lambda m: print(m, flush=True),
        max_restarts: Optional[int] = None) -> int:
    """watch(argv)를 띄워 지키다가, 스스로 끝나면 그 종료 코드를 돌려준다. max_restarts 는 테스트용."""
    interval = interval if interval is not None else _int_env(env, "MARINA_WATCH_GUARD_INTERVAL", 30)
    misses = misses if misses is not None else _int_env(env, "MARINA_WATCH_GUARD_MISSES", 3)
    probe_fn = probe_fn or (lambda: probe(project, env, services))
    restarts = 0
    last_kill = None
    child: Optional[subprocess.Popen] = None

    def on_term(signum, frame):
        raise _Terminate()

    prev = signal.signal(signal.SIGTERM, on_term)
    try:
        while True:
            child = subprocess.Popen(argv, env=env)
            miss = 0
            while True:
                try:
                    return child.wait(timeout=interval)
                except subprocess.TimeoutExpired:
                    pass
                if probe_fn():
                    miss = 0
                    continue
                miss += 1
                if child.poll() is not None:
                    return child.returncode
                if miss < misses:
                    log(f"marina watch-guard: 컨테이너 inspect 시간초과 {miss}/{misses}")
                    continue
                if last_kill is not None and time.monotonic() - last_kill < cooldown:
                    if miss == misses:
                        log("marina watch-guard: 다시 띄운 뒤에도 컨테이너가 잠겨 있다 — watch 탓이 아니라 끊지 않는다")
                    continue
                log(f"marina watch-guard: 컨테이너가 {miss}번 연속 잠겨 있다 — 멈춘 업로드로 보고 watch 를 끊고 "
                    "다시 띄운다. 그때 올리던 파일 변경은 컨테이너에 안 들어갔을 수 있다(그 파일을 다시 저장하면 올라간다)")
                kill_tree(child)
                last_kill = time.monotonic()
                break
            restarts += 1
            if max_restarts is not None and restarts > max_restarts:
                return 0
    except _Terminate:
        return 143
    finally:
        # 정지(그룹 TERM)·예외 어느 쪽이든 자손을 남기지 않는다. ssh 는 그룹 밖이라 여기서 안 걷으면 산다.
        # marina.sh 는 3초 뒤 그룹 KILL 이라 유예는 그보다 짧게.
        signal.signal(signal.SIGTERM, prev)
        if _probe_proc is not None:
            kill_tree(_probe_proc, grace=0.5)
        if child is not None:
            kill_tree(child, grace=2.0)


if __name__ == "__main__":   # 손 점검용: python3 marina_watch_guard.py <compose project> [서비스...]
    print("responsive" if probe(sys.argv[1], dict(os.environ), sys.argv[2:] or None) else "stalled")
