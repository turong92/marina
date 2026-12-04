"""marina_stack_idle.py — 안 쓰는 compose 스택을 자동으로 내린다(`marina stop --all` 과 같은 경로).

**왜.** 2026-12-04 집 윈도우 빌드 박스(WSL 16GB)가 두 번 멈췄다. 방 하나가 서브에이전트마다 워크트리를 만들고 각각
compose 스택(서버·워커 셋)을 박스에 띄운 채 안 내려 13개 스택이 메모리를 다 먹었다. 기존 정리는 못 잡았다 —
방 유휴 내림은 "방이 있는 워크트리"만(서브에이전트 워크트리엔 방이 없고 부모 방은 계속 바쁘다), 워크트리 GC 는 7일 뒤,
도커 GC 는 이미지·캐시만.

**원칙: 모르면 안 내린다.** 조회 실패·시각 못 읽음·방 기록 깨짐·프로세스 조회 실패는 전부 "유지"다.

**판정.** 도는 스택마다(로컬 도커 + 워크트리가 가리키는 원격 박스):
  ① 컨테이너의 compose working_dir 라벨이 그 워크트리 root 와 같아야 그 워크트리 스택이다(같은 박스의 남의 스택은 안 센다).
  ② 살아 있는 방(sessions.json 의 tmux 가 산 것)이 있거나, 그 워크트리 아래를 cwd 로 쥔 프로세스가 하나라도 있으면
     (서브에이전트가 돌리는 java·node·bash 포함) 건드리지 않는다. 방 기록·프로세스를 못 읽으면 이번 틱은 전부 유지.
  ③ 마지막 활동 = max(마지막 marina 명령(`last-command`), 스택 시작, git HEAD·index mtime, git 이 아는 파일 mtime).
     파일 스캔은 stat 수만 번이라 앞의 싼 신호로 이미 활성이면 건너뛴다. 시작 시각·파일 mtime 을 못 읽으면(0) 유지.
  ④ 쉰 시간 > 기준(policy stack_idle_minutes, 기본 120분)이면 내린다. 원격 박스 MemAvailable < 20% 면 그 박스는
     stack_idle_pressure_minutes(30분). 메모리는 호스트당 한 번만 읽는다.
  원본(main) 체크아웃은 건드리지 않는다(장기 개발 DB 가 있을 수 있음).

내리기는 `marina stop --all`(compose down, 볼륨 미삭제) — 다시 start 하면 뜬다. 내리기 전에 근거를 docker-gc.log 에 먼저 적는다.
자동은 **기록된 데몬만**(도커 GC 와 같은 가드 — 격리 프리뷰가 실 도커를 지운 2026-09 사고). 읽기만 하는 확인은 `marina docker stacks`.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from marina_state import MARINA_HOME, _bin

LAST_COMMAND = "last-command"          # 세션 폴더 안 — marina.sh main 이 명령마다 touch
PRESSURE_PCT = 20                      # 박스 MemAvailable 이 이 % 미만이면 압박
DOCKER_TIMEOUT_S = 30
LSOF_TIMEOUT_S = 30
STOP_TIMEOUT_S = 600
_LABEL = '{{index .Config.Labels "%s"}}'


# ─────────────────────────── 이음매(테스트가 갈아끼운다) ───────────────────────────

def _now() -> float:
    return time.time()


def _run(argv: "list[str]", timeout: float, cwd: "Optional[str]" = None,
         env: "Optional[dict[str, str]]" = None) -> "tuple[int, str, str]":
    """프로세스 한 번 → (rc, stdout, stderr). 타임아웃이면 **프로세스 그룹째** 죽이고 TimeoutExpired —
    직계만 죽이면 그 자식(ssh·docker)이 남는다."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        raise
    return proc.returncode, out, err


def _list_roots() -> "list[Path]":
    from marina_registry import discover_all_roots
    return discover_all_roots(False)


def _is_source(root: Path) -> bool:
    from marina_registry import is_source_checkout
    return is_source_checkout(root)


def _stack_of(root: Path) -> "tuple[str, str]":
    """(compose 프로젝트 이름, 도커 호스트). compose 가 아니면 이름이 빈 문자열. 호스트 ""= 이 맥."""
    from marina_cache import compose_project_name_for
    from marina_runtime_target import docker_env_for_root
    return compose_project_name_for(root), str((docker_env_for_root(root) or {}).get("DOCKER_HOST") or "")


def _docker(host: str, args: "list[str]") -> str:
    """도커 한 번. 원격이면 DOCKER_HOST + 공유 ssh 접속(marina_ssh_mux) — 새 접속을 마구 열지 않는다."""
    from marina_compose_svc import _docker_cmd, _ps_exec
    from marina_ssh_mux import mux_env
    env = {**os.environ, "DOCKER_HOST": host} if host else {k: v for k, v in os.environ.items() if k != "DOCKER_HOST"}
    return _ps_exec(_docker_cmd(*args), None, mux_env(env) if host else env, DOCKER_TIMEOUT_S)


def _mem_pct(host: str) -> "Optional[int]":
    """원격 박스의 MemAvailable %. 이 맥(host "")·못 읽으면 None."""
    if not host:
        return None
    from marina_memory import host_memory
    return host_memory(SimpleNamespace(host=host, is_remote=True)).get("availablePercent")


def _room_roots() -> "Optional[set[Path]]":
    """살아 있는 방(tmux 가 산 것)의 워크트리 root 들. 기록·tmux 를 못 읽으면 None(= 모름).
    sessions.json 이 아예 없는 건 방이 없다는 뜻이지만, 있는데 못 읽거나 깨졌으면 모른다."""
    try:
        text = (MARINA_HOME / "sessions.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    except OSError:
        return None
    try:
        records = json.loads(text).get("sessions")
    except (ValueError, AttributeError):
        return None
    if not isinstance(records, list):
        return None
    records = [r for r in records if isinstance(r, dict) and r.get("root") and r.get("tmux")]
    if not records:
        return set()
    try:
        rc, out, err = _run([_bin("tmux"), "list-sessions", "-F", "#{session_name}"], 10)
    except (OSError, subprocess.SubprocessError):
        return None
    if rc != 0:
        # tmux 서버가 없어서면 산 방이 0 — 그 밖의 실패는 모름
        return set() if any(s in (err or "") for s in ("no server running", "error connecting to")) else None
    alive = set(out.split())
    return {Path(os.path.realpath(str(r["root"]))) for r in records if str(r["tmux"]) in alive}


def _busy_cwds() -> "Optional[set[Path]]":
    """지금 도는 모든 프로세스의 cwd(lsof 한 번). 아무 프로세스(claude·codex·java·node·셸)든 워크트리 안에 있으면 일하는 중이다.
    lsof 가 안 돌거나 한 건도 못 읽으면 None(= 모름)."""
    try:
        _, out, _ = _run(["lsof", "-d", "cwd", "-Fn"], LSOF_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    cwds = {Path(line[1:]) for line in out.splitlines() if line.startswith("n/")}
    return cwds or None


def _last_command_ts(root: Path) -> float:
    from marina_paths import session_dir
    try:
        return (session_dir(root) / LAST_COMMAND).stat().st_mtime
    except OSError:
        return 0.0


def _git_ts(root: Path) -> float:
    """HEAD·index mtime(커밋·체크아웃·스테이징이 건드린다)."""
    from marina_liveness import _git_dir
    gd = _git_dir(root)
    latest = 0.0
    for name in ("HEAD", "index"):
        try:
            latest = max(latest, (gd / name).stat().st_mtime) if gd else latest
        except OSError:
            pass
    return latest


def _file_ts(root: Path) -> float:
    """git 이 아는 파일의 최신 mtime. 0 = 못 읽음(타임아웃·git 실패 포함). 캐시를 안 쓴다 — 후보에게만 도는 스캔이라 싸고,
    10분 묵은 값으로 지금 쓰는 워크트리를 놓치면 안 된다."""
    from marina_worktree_gc import latest_file_mtime
    return float(latest_file_mtime(root, refresh=True))


# ─────────────────────────── 도는 스택 조회 ───────────────────────────

def running_stacks(hosts: "list[str]") -> "dict[str, Optional[dict[str, tuple[float, set[str]]]]]":
    """도커 호스트마다 {도는 compose 프로젝트: (스택 시작 시각, working_dir 라벨 집합)}.
    시작 = 컨테이너 중 가장 늦은 것, 하나라도 못 읽으면 0.0(= 모름). 박스당 docker 호출 2번(ps → inspect).
    조회가 실패한 호스트는 None — 호출부가 "모름"으로 다룬다."""
    from marina_docker_gc import parse_docker_time
    out: "dict[str, Optional[dict[str, tuple[float, set[str]]]]]" = {}
    fmt = "\t".join([_LABEL % "com.docker.compose.project", _LABEL % "com.docker.compose.project.working_dir",
                     "{{.State.StartedAt}}"])
    for host in hosts:
        try:
            ids = _docker(host, ["ps", "-q", "--filter", "label=com.docker.compose.project",
                                 "--filter", "status=running"]).split()
            stacks: "dict[str, tuple[float, set[str]]]" = {}
            if ids:
                text = _docker(host, ["inspect", "--format", fmt, *ids])
                started: "dict[str, float]" = {}
                unknown: "set[str]" = set()
                dirs: "dict[str, set[str]]" = {}
                for line in text.splitlines():
                    if not line.strip():
                        continue
                    project, workdir, at = (line.split("\t") + ["", ""])[:3]
                    project = project.strip()
                    if not project:
                        continue
                    ts = parse_docker_time(at.strip())
                    if ts is None:
                        unknown.add(project)
                    else:
                        started[project] = max(started.get(project, 0.0), ts)
                    dirs.setdefault(project, set())
                    if workdir.strip():
                        dirs[project].add(workdir.strip())
                for project, wd in dirs.items():
                    stacks[project] = (0.0 if project in unknown else started.get(project, 0.0), wd)
            out[host] = stacks
        except Exception:
            out[host] = None
    return out


# ─────────────────────────── 판정 ───────────────────────────

def _limit_min(policy: "dict[str, Any]", host: str, mem: "dict[str, Optional[int]]") -> "tuple[int, Optional[int]]":
    """(기준 분, 박스 여유 %). 압박(<20%)이면 압박 기준(더 짧을 때만). 메모리는 호스트당 한 번만 읽는다."""
    normal = int(policy.get("stack_idle_minutes") or 0)
    if host and host not in mem:
        mem[host] = _mem_pct(host)
    pct = mem.get(host) if host else None
    pressure = int(policy.get("stack_idle_pressure_minutes") or 0)
    if pct is not None and pct < PRESSURE_PCT and 0 < pressure < normal:
        return pressure, pct
    return normal, pct


def plan(policy: "dict[str, Any]", now: "Optional[float]" = None) -> "list[dict[str, Any]]":
    """도는 스택마다 내릴지(action=stop) 둘지(keep)와 근거. 읽기만 한다 — 아무것도 안 내린다.
    기준이 0(꺼짐)이면 빈 목록."""
    now = _now() if now is None else now
    if int(policy.get("stack_idle_minutes") or 0) <= 0:
        return []
    roots = list(_list_roots())
    stacks = {r: _stack_of(r) for r in roots}
    stacks = {r: s for r, s in stacks.items() if s[0]}
    running = running_stacks(sorted({h for _, h in stacks.values()}))
    rooms = _room_roots()
    room_set = {Path(os.path.realpath(str(p))) for p in rooms} if rooms is not None else None
    busy = _busy_cwds()
    mem: "dict[str, Optional[int]]" = {}
    out: "list[dict[str, Any]]" = []
    for root, (project, host) in stacks.items():
        up = running.get(host)
        real = Path(os.path.realpath(str(root)))
        entry = up.get(project) if up is not None else None
        if up is not None and (entry is None or not ({str(root), str(real)} & entry[1])):
            continue                       # 안 도는 스택, 또는 working_dir 가 이 워크트리가 아닌 스택(남의 것)
        item: "dict[str, Any]" = {"root": str(root), "project": project, "host": host, "action": "keep",
                                  "why": "", "lastSource": None, "lastActivityTs": None, "idleMin": None,
                                  "limitMin": None, "pressure": None}
        out.append(item)
        if entry is None:
            item["why"] = f"박스 {host} 조회 실패 — 모르면 안 내린다"
            continue
        if _is_source(root):
            item["why"] = "메인 체크아웃은 건드리지 않는다"
            continue
        if room_set is None:
            item["why"] = "방 기록·tmux 를 못 알아냈다 — 모르면 안 내린다"
            continue
        if real in room_set:
            item["why"] = "방이 살아 있다 — 방 유휴 내림 몫"
            continue
        if busy is None:
            item["why"] = "프로세스 조회(lsof) 실패 — 모르면 안 내린다"
            continue
        from marina_liveness import root_has_live_agent
        if root_has_live_agent(real, busy):
            item["why"] = "이 워크트리 안에서 프로세스가 돌고 있다(에이전트·서버·셸)"
            continue
        start = entry[0]
        if start <= 0:
            item["why"] = "스택 시작 시각을 못 읽었다 — 모르면 안 내린다"
            continue
        limit, pct = _limit_min(policy, host, mem)
        item["limitMin"], item["pressure"] = limit, pct
        signals = {"marina-command": _last_command_ts(root), "stack-start": start, "git": _git_ts(root)}
        source, last = max(signals.items(), key=lambda kv: kv[1])
        if now - last <= limit * 60:                     # 싼 신호로 이미 활성 — 파일 스캔을 안 한다
            _finish(item, source, last, now, limit)
            continue
        file_ts = _file_ts(root)
        if file_ts <= 0:
            item["why"] = "파일 mtime 을 못 읽었다 — 모르면 안 내린다"
            continue
        if file_ts > last:
            source, last = "file", file_ts
        _finish(item, source, last, now, limit)
    return out


def _finish(item: "dict[str, Any]", source: str, last: float, now: float, limit: int) -> None:
    if last <= 0:                                        # 활동 시각을 하나도 못 읽었다 — 모르면 유지
        item["why"] = "활동 시각을 못 읽었다 — 모르면 안 내린다"
        return
    idle_min = (now - last) / 60.0
    item.update(lastSource=source, lastActivityTs=last, idleMin=idle_min)
    if idle_min > limit:
        item["action"], item["why"] = "stop", f"{idle_min:.0f}분째 활동 없음(기준 {limit}분)"
    else:
        item["why"] = f"{idle_min:.0f}분 전 활동({source})"


# ─────────────────────────── 내리기·데몬 틱 ───────────────────────────

def _stop_stack(root: Path) -> int:
    """`marina stop --all` 을 그 워크트리에서 — 게이트웨이·터널·원격 소유 확인까지 사람이 치는 것과 같다.
    데몬이 ROOT 를 환경에 갖고 있어도 대상이 바뀌지 않게 뺀다. 타임아웃이면 프로세스 그룹째 죽는다(_run)."""
    entry = Path(__file__).resolve().parent / "marina-entrypoint.sh"
    env = {k: v for k, v in os.environ.items() if k != "ROOT"}
    rc, _, _ = _run([str(entry), "stop", "--all"], STOP_TIMEOUT_S, cwd=str(root), env=env)
    return rc


def _stamp(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec="seconds")


def _basis(item: "dict[str, Any]") -> str:
    when = _stamp(item["lastActivityTs"]) if item.get("lastActivityTs") else "-"
    line = (f"{item['root']} project={item['project']} host={item['host'] or 'local'} "
            f"idle={item['idleMin']:.0f}m limit={item['limitMin']}m last={item['lastSource']}@{when}")
    if item.get("pressure") is not None:
        line += f" pressure={item['pressure']}%"
    return line


def tick(port: int, now: "Optional[float]" = None, primary: "Optional[bool]" = None,
         stop_fn: "Optional[Callable[[Path], int]]" = None) -> str:
    """데몬 루프 한 틱. 예외를 밖으로 안 낸다. **기록된 데몬만** 돈다(marina_docker_gc.daemon_tick 과 같은 가드)."""
    import marina_docker_gc as dgc
    now = _now() if now is None else now
    try:
        if primary is None:
            recorded = dgc.recorded_daemon_port()
            primary = recorded is not None and recorded == int(port)
        if not primary:
            return "skipped:not-primary"
        policy = dgc.load_policy()
        if not policy.get("enabled", True) or int(policy.get("stack_idle_minutes") or 0) <= 0:
            return "skipped:off"
        stop_fn = stop_fn or _stop_stack
        targets = [p for p in plan(policy, now) if p["action"] == "stop"]
        done = 0
        for item in targets:
            dgc._append_log(f"{_stamp(now)} stack     stopping {_basis(item)}")      # 근거를 먼저 남기고 내린다
            try:
                rc = stop_fn(Path(item["root"]))
            except Exception as exc:
                rc = f"{exc!r}"
            if rc == 0:
                done += 1
                dgc._append_log(f"{_stamp(now)} stack     stopped {item['root']}")
            else:
                dgc._append_log(f"{_stamp(now)} stack     FAILED {item['root']}: rc={rc}")
        return f"ran:{done}/{len(targets)}"
    except Exception as exc:
        try:
            dgc._append_log(f"{_stamp(now)} stack     FAILED {exc}")
        except Exception:
            pass
        return f"failed:{exc}"
