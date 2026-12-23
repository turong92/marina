"""tmux 실행·한 판 캐시·방 띄우기(tmux_start)·로그인 셸 환경(launch_env)·방 잠금·내림 표식(marina_session 에서 옮김, E5-3).
시험이 ms._tmux·ms.tmux_alive 등을 갈아 끼우므로 이 모듈 안에서도 그 이름은 ms.X 로 부른다(부를 때 찾는다)."""
from __future__ import annotations

from typing import Any
from pathlib import Path
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_launch as mla


def _tmux_exe() -> str:
    """launchd 데몬 PATH(/usr/bin:/bin)엔 homebrew tmux 가 없다 — 못 찾으면 워크트리를 지워도
    claude 가 계속 돈다(최종 리뷰 C1). which 다음 흔한 설치 경로로 폴백."""
    found = shutil.which("tmux")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"):
        if os.access(cand, os.X_OK):
            return cand
    return ""


def _tmux_base() -> list[str]:
    """테스트는 MARINA_TMUX_SOCKET 으로 전용 소켓을 쓴다 — 형의 tmux 와 섞이지 않게."""
    sock = os.environ.get("MARINA_TMUX_SOCKET")
    exe = _tmux_exe() or "tmux"
    return [exe, "-L", sock] if sock else [exe]


_TICK = threading.local()


_TICK_READS = ("has-session", "capture-pane", "display-message", "list-sessions")


TICK_TTL = 1.5          # 한 판 안에서도 화면 변화를 기다리는 반복이 있다 — 오래 묵히지 않는다


@contextlib.contextmanager
def tmux_tick_cache() -> Any:
    """데몬 한 판(4초) 동안 같은 tmux 조회는 한 번만. 판마다 tmux 가 100번 넘게 떠(실측 109 → 캐시 후 19)
    데몬이 CPU 를 상시 20~40% 썼다(2026-10-23 loadlog). 스레드별이라 버튼 처리 등 다른 스레드엔 안 묻는다.
    주의: 이 안에서 '바뀔 때까지 화면 다시 읽기' 폴링을 하지 말 것 — TTL 동안 같은 화면만 받는다(필요하면 tmux_tick_fresh)."""
    prev = getattr(_TICK, "cache", None)
    _TICK.cache = {}
    try:
        yield
    finally:
        _TICK.cache = prev


def tmux_tick_fresh() -> None:
    """되돌릴 수 없는 일(세션 죽이기 등) 직전 재확인은 새로 읽게 — 판 캐시를 비운다."""
    cache = getattr(_TICK, "cache", None)
    if cache is not None:
        cache.clear()


def _run_tmux(args: tuple) -> subprocess.CompletedProcess:
    # 첫 호출이 서버를 띄우면 서버는 이 프로세스의 cwd 를 물려받는다. 플러그인 캐시 폴더면 자동 업데이트가 지운 뒤
    # 리퍼가 'cwd 사라진 고아'로 보고 죽여 모든 방이 꺼졌다(2026-10-29) — 안 지워지는 홈에서 부른다.
    import marina_session as ms
    return subprocess.run(ms._tmux_base() + list(args), capture_output=True, text=True, cwd=str(Path.home()))


def _tmux(*args: str) -> subprocess.CompletedProcess:
    import marina_session as ms
    cache = getattr(_TICK, "cache", None)
    if cache is None:
        return _run_tmux(args)
    if not args or args[0] not in _TICK_READS:
        cache.clear()                    # 키 입력·종료가 끼면 이 판에 읽은 것은 버린다
        return _run_tmux(args)
    if args[:3] == ("capture-pane", "-p", "-t") and len(args) == 4 and not args[3].startswith("="):
        args = ("capture-pane", "-p", "-t", f"={args[3]}:")   # 같은 화면을 '-t 이름'·'-t =이름:' 두 꼴로 따로 읽던 것(2026-11-09 점검)
    hit = cache.get(args)
    if hit is None or time.monotonic() - hit[0] > ms.TICK_TTL:
        hit = cache[args] = (time.monotonic(), _run_tmux(args))
    return hit[1]


def tmux_leave_mode(name: str) -> None:
    """창이 tmux 보기·복사 모드면 빠져나온다 — 그 상태에선 send-keys 가 Claude 가 아니라 보기 모드로 가서
    입력·Esc 가 통째로 사라진다(실사용: run-shell 출력이 창을 보기 모드로 바꿔 이 세션만 입력이 안 먹었다)."""
    import marina_session as ms
    if name and ms._tmux("display-message", "-p", "-t", name, "#{pane_in_mode}").stdout.strip() == "1":
        ms._tmux("send-keys", "-t", name, "-X", "cancel")


def tmux_alive(name: str) -> bool:
    import marina_session as ms
    if not name or not _tmux_exe():
        return False
    if getattr(_TICK, "cache", None) is not None:         # 판 안에선 세션 목록 한 번으로 전부 답한다
        return name in tick_sessions()
    return ms._tmux("has-session", "-t", f"={name}").returncode == 0


def tick_sessions() -> dict[str, float]:
    """세션 이름 → 만든 시각. 판 안에선 list-sessions 한 번으로 살았나·언제 떴나를 다 답한다(방마다 display-message 를 따로 부르던 것)."""
    import marina_session as ms
    r = ms._tmux("list-sessions", "-F", "#{session_name}\t#{session_created}")
    out: dict[str, float] = {}
    if r.returncode != 0:
        return out
    for line in r.stdout.splitlines():
        n, _, t = line.partition("\t")
        try:
            out[n] = float(t)
        except ValueError:
            out[n] = 0.0
    return out


def clean_env_prefix(extra: dict[str, str]) -> list[str]:
    """화이트리스트 env 만 넘긴다. Claude 세션 안에서 부르면 CLAUDECODE·CLAUDE_CODE_* 를 물려받아
    자식 세션이 되고 트랜스크립트 저장이 꺼진다(실측 2026-09-10)."""
    import marina_session as ms
    out = ["/usr/bin/env", "-i"]
    out += [f"{k}={os.environ[k]}" for k in mru._KEEP_ENV if os.environ.get(k)]
    out.append("TERM=xterm-256color")
    out += [f"{k}={v}" for k, v in extra.items()]
    return out


TMUX_RETRY_OVER = 8192     # 이보다 긴 명령이 실패하면 거절 문구가 달라도 스크립트로 한 번 더 해 본다


def _launch_script(name: str, cmd: str, sdir: str) -> str:
    """긴 기동 명령을 스크립트로 빼고 tmux 에 줄 짧은 한 줄을 돌려준다.
    방 규칙(CLAUDE.md)이 1KB 늘자 비서 방 둘이 'tmux 실행 실패: command too long' 으로 안 떴다(2026-10-26).
    한계는 감싸기(알림 셸·계정 토큰 셸)와 이스케이프에 따라 달라지므로 미리 재지 않고,
    tmux 가 거절했을 때만 이 길로 간다."""
    import marina_session as ms
    base = Path(sdir) if sdir and Path(sdir).is_dir() else mst.marina_home() / "launch"
    sh = base / f"launch-{re.sub(r'[^A-Za-z0-9_-]', '-', name)}.sh"
    try:
        base.mkdir(parents=True, exist_ok=True)
        # 처음부터 0600 으로 쓰고 바꿔 끼운다 — 제자리에서 자르면 앞 기동의 /bin/sh 가 읽던 중에
        # 반쯤 잘린 스크립트(방 규칙에 개행이 있어 여러 줄이다)를 실행하고, chmod 전까지 남이 읽을 수도 있다
        tmp = sh.with_name(f".{sh.name}.{os.getpid()}")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexec " + cmd + "\n")
        os.replace(tmp, sh)
    except OSError as exc:
        raise mst.SessionError(f"긴 기동 명령을 파일로 못 썼어: {exc}") from None
    return shlex.join(["/bin/sh", str(sh)])


def tmux_start(name: str, cwd: Path, argv: list[str], env_extra: dict[str, str], notify_ref: str = "",
               account: str = "") -> None:
    """account = 코덱스 방의 계정 이름(account-running 에 적는다). 클로드 방은 토큰 파일 이름 / 기본 계정."""
    import marina_session as ms
    run = list(argv)
    if notify_ref:
        # claude 가 스스로 끝나면 채널에 알린다. kill-session(stop·rm)은 셸째 죽어 알리지 않는다.
        notify = shlex.join(ms._hook_entry() + ["notify-exit", notify_ref])
        # 알림은 떼어 보내 셸이 바로 끝나게 한다("기동 직후 죽음"을 tmux_alive 가 놓치지 않게).
        # nohup 은 셸 종료 시 tmux 의 HUP 과 경쟁해 같이 죽었다(실측) — 부모가 먼저 HUP 를 무시하고 띄운다.
        run = ["/bin/sh", "-c", f'"$@"; code=$?; trap "" HUP; {notify} "$code" >/dev/null 2>&1 </dev/null &', "sh"] + run
    tok = env_extra.get(ms.ACCOUNT_TOKEN_ENV)
    if tok:
        # 토큰은 셸이 파일에서 읽어 claude 의 env 로만 — tmux 명령줄·argv 에 안 남는다(같은 사용자의 `ps eww` 에는 보인다).
        # Claude Code 는 Bash 도구의 env 에서 이 변수를 뺀다(실측 2026-10-18). 파일이 비었으면 export 하지 않는다(= a 로 뜬다)
        run = ["/bin/sh", "-c", f'if [ -s "${ms.ACCOUNT_TOKEN_ENV}" ]; then CLAUDE_CODE_OAUTH_TOKEN="$(cat "${ms.ACCOUNT_TOKEN_ENV}")"; '
               f'export CLAUDE_CODE_OAUTH_TOKEN; fi; unset {ms.ACCOUNT_TOKEN_ENV}; exec "$@"', "sh"] + run
    # tmux 서버가 지워진 폴더(옛 플러그인 캐시)에서 떠 있으면 -c 가 안 먹어 새 창이 '폴더 없음'으로 바로 죽는다
    # (2026-11-12 실측: 10/29 에 뜬 서버의 폴더가 업데이트 정리로 지워져 꺼진 방이 하나도 못 떴다). 스스로 들어간다.
    run = ["/bin/sh", "-c", 'cd "$1" || exit 1; shift; exec "$@"', "sh", str(cwd)] + run
    cmd = shlex.join(clean_env_prefix(env_extra) + run)
    r = ms._tmux("new-session", "-d", "-s", name, "-x", "200", "-y", "50", "-c", str(cwd), cmd)
    first = ""
    # tmux 가 명령이 길다고 거절했다 — 스크립트로 빼고 다시(짧은 명령은 지금까지와 똑같이 간다).
    # 문구가 바뀌어도 긴 명령이면 한 번 더 해 본다(한 번의 tmux 호출이 비용의 전부다)
    if r.returncode != 0 and ("too long" in (r.stderr or r.stdout or "").lower() or len(cmd) > TMUX_RETRY_OVER):
        first = (r.stderr or r.stdout or "").strip()[:120]
        cmd = _launch_script(name, cmd, env_extra.get("DISCORD_STATE_DIR") or "")
        r = ms._tmux("new-session", "-d", "-s", name, "-x", "200", "-y", "50", "-c", str(cwd), cmd)
    if r.returncode != 0:
        raise mst.SessionError(f"tmux 실행 실패: {(r.stderr or r.stdout).strip()}"
                           + (f" (스크립트로 다시 해 봤고, 처음은: {first})" if first else ""))
    sdir = env_extra.get("DISCORD_STATE_DIR") or ""
    if sdir and Path(sdir).is_dir():
        try:
            ran = account or (Path(tok).stem if tok and Path(tok).is_file() and Path(tok).stat().st_size > 0 else mla.ACCOUNT_DEFAULT)
            local = (Path(sdir) / "local-active").is_file()       # 로컬 모델은 계정을 안 쓴다 — 고른 계정을 덮지 않는다
            last, prior = Path(sdir) / ms.ACCOUNT_LAST, Path(sdir) / "account-running"
            if local and not last.exists():     # 비워 두면 _last_account 가 아래에서 덮는 account-running 을 읽는다
                keep = prior.read_text(encoding="utf-8").strip() if prior.is_file() and not (Path(sdir) / "account-failover-at").exists() else ""
                last.write_text((keep or "-") + "\n", encoding="utf-8")
            (Path(sdir) / "account-running").write_text(ran + "\n", encoding="utf-8")
            if not account and not local:     # 클로드 방만 — 다음에 깰 때 이 계정으로(_last_account)
                (Path(sdir) / ms.ACCOUNT_LAST).write_text(ran + "\n", encoding="utf-8")
        except OSError:
            pass
    ms.dashboard_signal()
    time.sleep(float(os.environ.get("MARINA_SESSION_BOOT_WAIT") or 2.0))
    engine = {"codex": ("codex", "코덱스"), "agy": ("gemini", "제미나이")}.get(argv[0] if argv else "")
    if not ms.tmux_alive(name):
        if engine:
            raise mst.SessionError(f"{argv[0]} 가 바로 꺼졌어 — 직접 확인: cd {shlex.quote(str(cwd))} && {argv[0]}")
        raise mst.SessionError(f"claude 가 바로 꺼졌어 — 직접 확인: cd {shlex.quote(str(cwd))} && claude --channels {mru.PLUGIN}")
    if engine:
        import marina_engine
        phrase = marina_engine.engine_of({"kind": engine[0]}).boot_check(name)
        if phrase:                 # 업데이트·신뢰 창 같은 막는 화면 — 입력을 조용히 삼키는 방을 만들지 않는다
            ms.tmux_stop(name)
            raise mst.SessionError(f"{engine[1]}가 '{phrase}' 창에서 멈춰 있어")
    ms._save_launch_env(env_extra.get("DISCORD_STATE_DIR") or "")


_LAUNCH_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "JAVA_HOME", "SDKMAN_DIR")   # 읽고 적고 입히는 키는 이것뿐 — 토큰이 든 변수는 만지지 않는다


LOGIN_ENV_TTL = 6 * 3600.0


LOGIN_ENV_TIMEOUT = 10.0


LOGIN_ENV_RETRY = 600.0                  # 조회가 실패하면 이만큼은 다시 부르지 않는다


_LOGIN_ENV_PASS = ("HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TMPDIR")      # 로그인 셸 rc 에 넘기는 환경 — 봇 토큰·MARINA_* 는 안 넘긴다


BOT_MARK = "MARINA_DISCORD_BOTPROC"      # 봇 프로세스(launchd·nohup 둘 다)와 그 자식이 가진 표식


_RC_FILES = (".zshenv", ".zprofile", ".zshrc")


_DAEMON_DEPTH = [0]


@contextlib.contextmanager
def daemon_context() -> Any:
    """데몬(깨우기·이어받기·새 작업)이 세션을 띄우는 동안 — 이때의 환경은 사람이 켠 환경이 아니다."""
    _DAEMON_DEPTH[0] += 1
    try:
        yield
    finally:
        _DAEMON_DEPTH[0] -= 1


def launched_by() -> str:
    """누가 세션을 띄우나: session(세션 안에서 부른 restart·start·open_chat) → daemon(봇 프로세스·그 자식) → human."""
    if os.environ.get("DISCORD_STATE_DIR"):
        return "session"
    if _DAEMON_DEPTH[0] or os.environ.get(BOT_MARK) or os.environ.get("MARINA_DISCORD_SUPERVISED") == "launchd":
        return "daemon"
    return "human"


def _login_env_path() -> Path:
    import marina_session as ms
    return mst.marina_home() / "login-env.json"


def _login_env_fail_path() -> Path:
    import marina_session as ms
    return mst.marina_home() / "login-env.fail"


def _login_env_read(fresh: bool) -> "dict[str, str] | None":
    """캐시. fresh=True 면 6시간 안이고 rc(.zshenv·.zprofile·.zshrc)보다 새로울 때만, False 면 낡아도 있는 대로."""
    p = _login_env_path()
    try:
        age = p.stat().st_mtime
        if fresh:
            if time.time() - age > LOGIN_ENV_TTL:
                return None
            for rc in _RC_FILES:
                try:
                    if (Path.home() / rc).stat().st_mtime > age:
                        return None
                except OSError:
                    pass
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    out = {k: str(d[k]) for k in _LAUNCH_ENV_KEYS if isinstance(d, dict) and d.get(k)}
    return out if out.get("PATH") else None


def _login_shell() -> str:
    """MARINA_LOGIN_SHELL → 계정의 셸 → $SHELL → /bin/zsh."""
    got = os.environ.get("MARINA_LOGIN_SHELL")
    if got:
        return got
    try:
        import pwd
        got = pwd.getpwuid(os.getuid()).pw_shell
    except (ImportError, KeyError, OSError):
        got = ""
    return got or os.environ.get("SHELL") or "/bin/zsh"


def _login_env_run() -> "dict[str, str] | None":
    """사용자의 대화형 로그인 셸에서 환경을 얻는다. 시작 표식 뒤 ~ 끝 표식 앞의 `env -0` 출력만 믿고(끝 표식이 있으면 EOF 가 안 와도 완결),
    허용한 키만 뽑는다. 셸에는 HOME·USER·LOGNAME·SHELL·PATH·LANG·TMPDIR 만 넘긴다."""
    import marina_session as ms
    import signal
    shell = _login_shell()
    uid = uuid.uuid4().hex
    mark, end = f"__MARINA_ENV_{uid}__", f"__MARINA_END_{uid}__"
    env = {k: os.environ[k] for k in _LOGIN_ENV_PASS if os.environ.get(k)}
    env["SHELL"] = shell
    try:
        proc = subprocess.Popen([shell, "-l", "-i", "-c", f"printf '%s\\0' {mark}; env -0; printf '%s\\0' {end}"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=ms.LOGIN_ENV_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        out = exc.output or b""
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        try:
            more, _ = proc.communicate(timeout=2)      # 손자가 stdout 을 쥐고 있으면 EOF 가 안 온다 — 오래 안 기다린다
            out = more if more is not None else out
        except subprocess.TimeoutExpired as exc2:
            out = exc2.output or out
        except (OSError, ValueError):
            pass
    head, tail = (mark + "\0").encode(), ("\0" + end + "\0").encode()
    if head not in out or tail not in out:         # 끝 표식까지 읽었을 때만 완결로 본다
        return None
    got: dict[str, str] = {}
    body = out.split(head, 1)[1].split(tail, 1)[0]
    for item in body.split(b"\0"):
        k, eq, v = item.decode("utf-8", "replace").partition("=")
        if eq and k in _LAUNCH_ENV_KEYS and v:
            got[k] = v
    if not got.get("PATH"):
        return None
    parts = [x for x in got["PATH"].split(":") if x]
    got["PATH"] = ":".join(parts + [x for x in ms.daemon_path().split(":") if x not in parts])     # claude·tmux 를 못 찾는 일 방지
    return got


def login_env() -> "dict[str, str] | None":
    """데몬이 세션을 띄울 때 쓸 '사람의 환경'(로그인 셸). 캐시가 없거나 낡았을 때만 셸을 부르고 동시에 하나만.
    조회가 실패하면 이전 캐시를 그대로 쓰고(없으면 None), 실패 시각을 적어 10분간 다시 부르지 않는다."""
    import marina_session as ms
    got = _login_env_read(True)
    if got:
        return got
    stale = _login_env_read(False)
    try:
        if time.time() - _login_env_fail_path().stat().st_mtime < LOGIN_ENV_RETRY:
            return stale
    except OSError:
        pass
    try:
        mst.marina_home().mkdir(parents=True, exist_ok=True)
        lock = open(mst.marina_home() / "login-env.lock", "w")
    except OSError:
        return stale
    import fcntl
    with lock:
        end = time.monotonic() + ms.LOGIN_ENV_TIMEOUT + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    return stale
                time.sleep(0.1)
        got = _login_env_read(True)           # 기다리는 사이 다른 쪽이 얻었을 수 있다
        if got:
            return got
        env = _login_env_run()
        if not env:
            with contextlib.suppress(OSError):
                _login_env_fail_path().write_text(f"{time.time()}\n")
            print("login-env: 로그인 셸에서 환경을 못 얻었다 — " + ("이전 캐시를 쓴다" if stale else "지금 환경으로 띄운다"), file=sys.stderr)
            return stale
        with contextlib.suppress(OSError):
            _login_env_fail_path().unlink()
        try:
            mst._write_json(_login_env_path(), env)
        except OSError:
            pass
        print(f"login-env: 로그인 셸 환경 갱신 (PATH {len(env['PATH'].split(':'))}개 항목)", file=sys.stderr)
        return env


def _bot_path_entries() -> "set[str]":
    """봇이 자기 PATH 로 굳히는 항목: bun 위치 + /usr/bin:/bin (bot_command 와 같은 규칙)."""
    out = {"/usr/bin", "/bin"}
    for cand in (shutil.which("bun"), "/opt/homebrew/bin/bun", str(Path.home() / ".bun/bin/bun"), "/usr/local/bin/bun"):
        if cand and os.access(cand, os.X_OK):
            out.add(str(Path(cand).parent))
    return out


def _launch_record_is_human(d: Any) -> bool:
    import marina_session as ms
    if not isinstance(d, dict) or not d.get("PATH"):
        return False
    if d.get("by"):
        return d["by"] == "human"
    # 옛 기록(by 없음): 데몬이 굳힌 PATH 는 daemon_path() 뒤에 봇 PATH(bun 위치:/usr/bin:/bin)가 붙은 꼴이다 —
    # 모든 항목이 그 두 집합 안에 있으면 데몬 것, 하나라도 밖이면 사람 것
    known = set(ms.daemon_path().split(":")) | _bot_path_entries()
    return any(x and x not in known for x in str(d["PATH"]).split(":"))


def _save_launch_env(sdir: str) -> None:
    """사람이 이 세션을 켠 환경을 적어 둔다 — 봇(launchd 의 짧은 PATH)이 깨울 때 같은 환경으로 띄우게(스펙 §4.7).
    데몬·세션이 띄운 환경은 사람의 것이 아니라 적지 않는다."""
    import marina_session as ms
    if not sdir or not Path(sdir).is_dir() or launched_by() != "human":
        return
    try:
        mst._write_json(Path(sdir) / "launch-env.json", {**{k: os.environ[k] for k in _LAUNCH_ENV_KEYS if os.environ.get(k)}, "by": "human"})
    except OSError:
        pass


def apply_launch_env(sdir: "Path | None") -> bool:
    """띄울 환경을 os.environ 에 입힌다: 사람이 켠 기록(launch-env.json) → 로그인 셸 → (없으면 입히지 않고 False)."""
    d: Any = None
    if sdir is not None:
        try:
            d = json.loads((sdir / "launch-env.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    if not _launch_record_is_human(d):
        d = login_env()
    if not isinstance(d, dict) or not d.get("PATH"):
        return False
    for k in _LAUNCH_ENV_KEYS:
        if d.get(k):
            os.environ[k] = str(d[k])
        else:
            os.environ.pop(k, None)
    return True


_LAUNCH_ENV_LOCK = threading.RLock()      # os.environ 은 프로세스에 하나 — 데몬의 두 방이 동시에 뜨면 섞인다


@contextlib.contextmanager
def launch_env_scope(sd: "Path | None") -> Any:
    """데몬이 세션을 띄우는 동안 — 사람의 환경을 입히고, 끝나면 이 프로세스의 환경을 되돌린다."""
    with _LAUNCH_ENV_LOCK:
        keep = {k: os.environ.get(k) for k in _LAUNCH_ENV_KEYS}
        try:
            with daemon_context():
                apply_launch_env(sd)
                yield
        finally:
            for k, v in keep.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def start_with_launch_env(ref: str, sd: Path, first: str = "", adopt: bool = True) -> tuple[list[str], list[str]]:
    """데몬이 세션을 띄운다 — 사람의 환경을 입혀 cmd_start. adopt=False 면 기록한 대화 ID 를 폴더의 최신 대화로 바꾸지 않는다."""
    import marina_session as ms
    with launch_env_scope(sd):
        return ms.cmd_start(ref, first=first, adopt=adopt)


ROOM_LOCK_WAIT = 120.0           # restart 가 방 잠금을 기다리는 최대(깨우는 중이면 몇 초~수십 초)


@contextlib.contextmanager
def room_lock(sd: Any, wait: float = 0.0) -> Any:
    """방별 기동 잠금(<상태 폴더>/wake.lock). 깨우기(wake)와 재시작(stop→start)이 같은 잠금을 쓴다 — 한쪽이
    stop~start 사이에 있으면 다른 쪽은 세션을 띄우지 않는다. 잡았으면 True(못 잡거나 폴더가 없으면 False)."""
    import fcntl
    try:
        fh: Any = open(Path(str(sd)) / "wake.lock", "w")
    except OSError:
        fh = None
    got = False
    if fh is not None:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.1)
    try:
        yield got
    finally:
        if fh is not None:
            fh.close()                   # 닫으면 잠금도 풀린다


def _down_mark(name: str) -> Path:
    import marina_session as ms
    return mst.marina_home() / "tmux-down" / name


def mark_down(name: str) -> None:
    """marina 가 이 방을 일부러 내린다(멈춤·재시작·쉼·스스로 종료) — 봇이 '갑자기 꺼짐'으로 오인하지 않게 시각을 남긴다."""
    if not name:
        return
    try:
        _down_mark(name).parent.mkdir(parents=True, exist_ok=True)
        _down_mark(name).touch()
    except OSError:
        pass


def tmux_down_at(name: str) -> float:
    try:
        return _down_mark(name).stat().st_mtime if name else 0.0
    except OSError:
        return 0.0


def tmux_stop(name: str) -> None:
    import marina_session as ms
    mark_down(name)
    if ms.tmux_alive(name):
        ms._tmux("kill-session", "-t", f"={name}")
        ms.dashboard_signal()
