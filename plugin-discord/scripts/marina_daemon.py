"""데몬 기동·교체·자동 업데이트(marina_session 에서 옮김, E5-5).
시험이 ms.X 로 갈아 끼우는 이름은 이 모듈 안에서도 ms.X 로 부른다(부를 때 찾는다). __file__ 은 session 과 같은 폴더라 같은 뜻."""
from __future__ import annotations

from typing import Any
from marina_tmux import BOT_MARK
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import marina_room_store as mst


def daemon_pid_path() -> Path:
    import marina_session as ms
    return mst.marina_home() / "discord-daemon.pid"


_DAEMON_ENV_KEEP = ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "SHELL", "SSH_AUTH_SOCK")


def daemon_path() -> str:
    """데몬(과 그가 띄우는 것)이 쓰는 PATH — claude(~/.local/bin)·tmux·git(homebrew)을 찾게."""
    return ":".join([str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin",
                     "/usr/bin", "/bin", "/usr/sbin", "/sbin"])


def _daemon_env() -> dict[str, str]:
    """데몬 환경 — 처음 깨운 세션의 것을 물려받지 않는다(DISCORD_STATE_DIR·CLAUDECODE·세션 PATH, 리뷰 I2)."""
    import marina_session as ms
    env = {k: v for k, v in os.environ.items() if k in _DAEMON_ENV_KEEP or k.startswith(("LC_", "MARINA_"))}
    env["PATH"] = daemon_path()
    env["MARINA_HOME"] = str(mst.marina_home())
    env["PYTHONUNBUFFERED"] = "1"
    env[BOT_MARK] = "1"                              # nohup 으로 띄운 데몬도 '데몬' 이다(launchd 는 SUPERVISED 로 이미 안다)
    env.pop("MARINA_DISCORD_SUPERVISED", None)       # launchd 자식이라는 표식은 떼어 띄운 데몬에 물려주지 않는다 — 물려주면 핸드오프가 아무도 안 띄운다
    return env


def _spawn_daemon(entry: "list[str] | None" = None) -> int:
    import marina_session as ms
    log_path = mst.marina_home() / "discord-daemon.log"
    try:
        if log_path.stat().st_size > 1 << 20:        # 1MB 넘으면 새로(리뷰 M7)
            log_path.unlink()
    except OSError:
        pass
    log = open(log_path, "a")
    # cwd 를 홈으로 — 세션 워크트리를 cwd 로 물면 그 워크트리가 지워진 뒤 고아 리퍼가 데몬을 죽인다(리뷰 I2)
    proc = subprocess.Popen([*(entry or ms._hook_entry()), "daemon"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            start_new_session=True, cwd=str(mst.marina_home()), env=_daemon_env())
    return proc.pid


def _is_daemon_cmd(cmd: str) -> bool:
    """`… marina_session.py daemon` 또는 `… marina-session-hook daemon` 으로 끝나는 프로세스만(리뷰 M1)."""
    parts = cmd.split()
    return bool(parts) and parts[-1] == "daemon" and any(
        p.endswith("marina_session.py") or p.endswith("marina-session-hook") for p in parts[:-1])


def _off_notice() -> None:
    """daemon-uninstall 로 끈 상태면 알린다(훅이 다시 안 띄우므로 형이 모르면 봇이 없는 채로 지낸다)."""
    try:
        import marina_discord_launchd as ld
        if ld.off_mark().exists():
            print("봇이 꺼져 있어 — marina-session daemon-install", file=sys.stderr)
    except Exception:
        pass


def _stop_daemon() -> None:
    """pid 파일의 데몬에 SIGTERM — 진짜 데몬 명령일 때만(재사용된 pid 를 죽이지 않게)."""
    import marina_session as ms
    import signal
    try:
        pid = int(daemon_pid_path().read_text().strip())
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=2).stdout
        if ms._is_daemon_cmd(cmd.strip()):
            os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _daemon_alive() -> bool:
    import marina_session as ms
    try:
        pid = int(daemon_pid_path().read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=2).stdout
    except subprocess.SubprocessError:
        return True                               # 확인 못 하면 띄우지 않는다(중복보다 낫다)
    return ms._is_daemon_cmd(cmd.strip())


def _launchd_program(entry: "list[str] | None" = None) -> "list[str] | None":
    """LaunchAgent 가 돌릴 명령. 고정 입구일 때만 — 작업 트리 파일을 가리키면 그 워크트리를 지우는 순간 봇이 죽는다."""
    import marina_session as ms
    head = entry or ms._hook_entry()
    shim = str(mst.marina_home() / "bin" / "marina-session-hook")
    return [shim, "daemon"] if head == [shim] else None


def ensure_daemon(entry: "list[str] | None" = None) -> str:
    """discord 봇(#상태·🛑·숫자판·typing·bun 봇)을 discord 가 스스로 띄운다(분리 B — 대시보드가 안 띄운다).
    떠 있으면 그대로, 없을 때만 하나. 훅마다 불리므로 싸야 한다. 동시에 여러 훅이 불러도 하나만(잠금, 리뷰 I1)."""
    import marina_session as ms
    if os.environ.get("MARINA_DISCORD_DAEMON") == "off":
        return "off"
    import marina_discord_launchd as ld
    if ld.off_mark().exists():
        return "off"                   # 형이 daemon-uninstall 로 끈 것 — 훅이 다시 등록하지 않는다(daemon-install 로 해제)
    if _daemon_alive():
        return "running"
    import fcntl
    try:
        mst.marina_home().mkdir(parents=True, exist_ok=True)
        lk = open(mst.marina_home() / "discord-daemon.spawn.lock", "w")
        fcntl.flock(lk, fcntl.LOCK_EX)
    except OSError:
        return "running"
    try:
        if _daemon_alive():
            return "running"
        program = _launchd_program(entry)
        if program and ld.supervisor() == "launchd":       # 맥 기본 홈: launchd 가 유일한 주인(스펙 §3.2)
            r = ld.ensure(program)
            if not r.startswith("failed"):
                return "launchd:" + r
            sys.stderr.write(f"LaunchAgent 등록 실패 — 떼어 띄운다: {r[-200:]}\n")
        pid = ms._spawn_daemon(entry) if entry else ms._spawn_daemon()
        daemon_pid_path().write_text(f"{pid}\n")
        return "started"
    finally:
        lk.close()


def _code_updated(me: "Path | None" = None, home: "Path | None" = None) -> bool:
    return _newest_scripts(me, home) is not None


def _newest_scripts(me: "Path | None" = None, home: "Path | None" = None) -> "Path | None":
    """설치본으로 도는데 설치 목록의 최신이 이 파일이 아니면 참(업데이트됨) — 데몬이 스스로 끝나고 다음 훅이 새 코드로.
    업데이트하면 installPath 가 새 해시로 바뀌고 옛 캐시는 남으므로 '설치본인가'는 캐시 폴더 아래인지로 본다(리뷰 C1).
    최신 고르기는 셸 입구(shim)와 같은 규칙: user 범위·lastUpdated 최신."""
    me = (me or Path(__file__).with_name("marina_session.py")).resolve()
    home = home or Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")
    try:
        me.relative_to((home / "plugins" / "cache").resolve())
    except ValueError:
        return None                              # 작업 트리·테스트
    try:
        data = json.loads((home / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        return None
    # 이 파일이 깔린 플러그인(분리 D 이후 marina-discord@, 그 전엔 marina@)에서만 최신을 고른다
    key = next((k for k in data if str(k).startswith("marina-discord@")), None) or \
        next((k for k in data if str(k).startswith("marina@")), None)
    es = [e for e in (data.get(key) or []) if isinstance(e, dict)] if key else []
    es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
    if not es:
        return None
    latest = Path(str(es[0].get("installPath") or "")) / "scripts" / "marina_session.py"
    return latest.parent if latest.exists() and latest.resolve() != me else None


UPDATE_EVERY_S = 3600.0


_DISCORD_PLUGIN = "marina-discord@marina-dev"


_PREFLIGHT_MODULES = ("marina_session", "marina_discord_rest", "marina_tmux", "marina_accounts", "marina_daemon", "marina_discord_bot", "marina_discord_ask", "marina_outgoing_guard", "marina_share", "marina_discord_usage",
                       "marina_discord_launchd", "marina_discord_wake", "marina_discord_idle",
                       "marina_discord_brief", "marina_codex", "marina_gemini", "marina_engine", "marina_engine_claude", "marina_engine_claude_transcript",
                       "marina_discord_boxes", "marina_discord_tools", "marina_discord_deliver",
                       "marina_board", "marina_board_agents", "marina_modori_reply", "marina_modori_bridge", "marina_discord_outbox",
                       "marina_discord_roomsend", "marina_discord_renew", "marina_discord_gitsync", "marina_discord_roles", "marina_forum", "marina_discord_panes", "marina_reminders", "marina_room_tools", "marina_room_mcp", "marina_discord_restart", "marina_discord_failover", "marina_guards", "marina_hooks_turn", "marina_hooks_stop", "marina_hooks_activity", "marina_room_new", "marina_room_life", "marina_room_view", "marina_discord_input", "marina_discord_slash", "marina_discord_meters", "marina_discord_panel", "marina_discord_cli", "marina_room_rules", "marina_room_store", "marina_room_threads", "marina_room_launch")


def _claude_home() -> Path:
    return Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")


def _marketplace_scripts() -> Path:
    return _claude_home() / "plugins" / "marketplaces" / "marina-dev" / "plugin-discord" / "scripts"


def _run_claude(argv: list[str]) -> tuple[int, str]:
    exe = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    try:
        r = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=300, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


PREFLIGHT_ENV = "env: "      # 이 말머리가 붙은 실패는 환경 탓 — 그 버전을 영구 거부하지 않는다


def _preflight(scripts: Path) -> tuple[bool, str]:
    """새 코드가 데몬 파이썬(sys.executable)으로 import 되는지 — 격리 홈에서. 깨진 버전을 깔지 않는다(3.9 사고 교훈).
    단 **파이썬 자체를 못 띄운 것은 코드 탓이 아니다** — homebrew 가 python 을 바꿔 깔던 순간
    sys.executable 이 없어 이 검사가 실패했고, 그 버전이 영구 거부 목록에 박혀 사흘간 아무것도 안 깔렸다
    (2026-10-19, 계정 기능 8bbfa52). 그런 실패는 PREFLIGHT_ENV 를 붙여 다음 판에 다시 해 보게 한다."""
    import tempfile
    code = "import sys; sys.path.insert(0, sys.argv[1])\n" + "".join(f"import {m}\n" for m in _PREFLIGHT_MODULES)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            r = subprocess.run([sys.executable, "-c", code, str(scripts)], capture_output=True, text=True, timeout=60,
                               env={"HOME": tmp, "MARINA_HOME": tmp, "PATH": "/usr/bin:/bin"})
        except Exception as exc:                        # 형제(marina_selfupdate._preflight_one)와 같은 범위 —
            return False, PREFLIGHT_ENV + str(exc)      # 파이썬을 못 띄웠다·시간이 지났다 = 코드 문제가 아니다
    return r.returncode == 0, (r.stderr or "")[-400:]


def _marketplace_sha() -> str:
    r = subprocess.run(["git", "-C", str(_marketplace_scripts().parent.parent), "rev-parse", "HEAD"],
                       capture_output=True, text=True, timeout=10)
    return r.stdout.strip()


def self_update_tick(now: float, installed: "bool | None" = None, run=None, preflight=None, new_sha=None) -> str:
    """discord 자동 업데이트(형 결정 2026-10-03: discord 도 자동) — marina 강제 업데이트는 marina@ 만 갱신하므로 스스로.
    한 시간마다: 마켓플레이스 갱신 → 새 코드 import 사전 검사 → plugin update. 깔고 나면 _code_updated 가 데몬을 교체한다.
    실패한 버전(sha)은 기록해 다시 시도하지 않는다. MARINA_AUTO_UPDATE=0 이면 끔(marina 와 같은 스위치)."""
    import marina_session as ms
    if str(os.environ.get("MARINA_AUTO_UPDATE", "1")).strip().lower() in ("0", "off", "false", "no"):
        return "off"                                 # marina enabled() 와 같은 값(리뷰 I3)
    if installed is None:
        try:
            Path(__file__).resolve().relative_to((_claude_home() / "plugins" / "cache").resolve())
            installed = True
        except ValueError:
            installed = False
    if not installed:
        return "skip:dev"
    run = run or _run_claude
    preflight = preflight or _preflight
    new_sha = new_sha or _marketplace_sha
    sf = mst.marina_home() / "discord-update.json"
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if st.get("lastAt") and now - float(st["lastAt"]) < UPDATE_EVERY_S:
        return "skip:not-due"
    import fcntl
    try:                                             # runtime 자동 업데이트와 같은 공용 잠금(리뷰 M3) — 잡혀 있으면 다음 분에
        mst.marina_home().mkdir(parents=True, exist_ok=True)
        lk = open(mst.marina_home() / "plugin-update.lock", "w")
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return "skip:busy"
    try:
        return _self_update_locked(st, sf, now, run, preflight, new_sha)
    finally:
        lk.close()


def _self_update_locked(st: dict[str, Any], sf: Path, now: float, run, preflight, new_sha) -> str:
    st["lastAt"] = now
    st.pop("lastError", None)                        # 이번 판 결과만 남긴다(리뷰 M4)
    try:
        sf.write_text(json.dumps(st, ensure_ascii=False))   # 먼저 — 아래서 예외가 나도 1시간 쉰다(리뷰 M1)
    except OSError:
        pass
    out = "updated"
    rc, msg = run(["claude", "plugin", "marketplace", "update", "marina-dev"])
    sha = new_sha() if rc == 0 else ""
    if rc != 0:                                      # 리뷰 M2: 받기 실패를 '설치됨'으로 적지 않는다
        st["lastError"] = f"marketplace: {msg[-300:]}"
        out = "failed:marketplace"
    elif sha and sha in (st.get("rejected") or []):
        out = "skip:rejected"
    else:
        ok, why = preflight(_marketplace_scripts())
        if not ok:
            if why.startswith(PREFLIGHT_ENV):           # 환경 탓이면 거부 목록에 넣지 않는다 — 다음 판에 다시
                out, why = "failed:preflight-env", why[len(PREFLIGHT_ENV):]
            else:
                st["rejected"] = ((st.get("rejected") or []) + [sha])[-20:]
                out = "rejected"
            st["lastError"] = why
        else:
            rc, msg = run(["claude", "plugin", "update", _DISCORD_PLUGIN])
            if rc != 0:
                st["lastError"] = msg[-400:]
                out = "failed"
    try:
        sf.write_text(json.dumps(st, ensure_ascii=False))
        with open(sf.with_name("discord-update.log"), "a", encoding="utf-8") as fh:     # 무슨 일이 있었나(리뷰 M2)
            fh.write(f"{time.strftime('%m-%d %H:%M:%S')} {out} {sha or '-'} {str(st.get('lastError') or '')[-200:]}\n")
    except OSError:
        pass
    return out


_UPDATE_LOCK = threading.Lock()


def _update_in_background(tick) -> None:
    """업데이트(최대 수 분)는 뒤에서, 하나만 — 봇 루프(#상태·권한 버튼)를 막지 않는다(리뷰 I4)."""
    if not _UPDATE_LOCK.acquire(blocking=False):
        return
    def go() -> None:
        try:
            tick(time.time())
        except Exception:
            pass
        finally:
            _UPDATE_LOCK.release()
    threading.Thread(target=go, daemon=True).start()


def _daemon_stop_check(updated=None, preflight=None, tick=None) -> bool:
    """데몬이 1분마다 부른다: 자동 업데이트(한 시간에 한 번, 뒤에서) + 설치본이 바뀌었으면 끝낸다.
    단 새 설치본이 데몬 파이썬으로 import 안 되면 끝내지 않는다 — 옛 코드로 계속 돈다(리뷰 I2: 봇 벽돌 방지)."""
    _update_in_background(tick or self_update_tick)
    newest = (updated or _newest_scripts)()
    if not newest:
        return False
    ok, why = (preflight or _preflight)(Path(newest))
    if not ok:
        sys.stderr.write(f"새 설치본 import 실패 — 옛 코드로 계속: {why[-200:]}\n")
    return ok


def _daemon_adopt_launchd() -> bool:
    """떼어 띄워진 데몬(옛 방식·첫 배포)이 맥 기본 홈에서 입구로 떴으면 LaunchAgent 를 올리고 물러난다(스펙 §3.3)."""
    import marina_session as ms
    if os.environ.get("MARINA_DISCORD_DAEMON") == "off":
        return False
    try:
        import marina_discord_launchd as ld
        program = _launchd_program()
        if not program or ld.supervised() or ld.supervisor() != "launchd" or ld.off_mark().exists():
            return False
        import fcntl
        mst.marina_home().mkdir(parents=True, exist_ok=True)
        with open(mst.marina_home() / "discord-daemon.spawn.lock", "w") as lk:    # ensure_daemon 과 같은 잠금 — 훅이 동시에 등록하지 않게
            fcntl.flock(lk, fcntl.LOCK_EX)
            return not ld.ensure(program).startswith("failed")
    except Exception:
        return False


def _trim_daemon_log() -> None:
    import marina_session as ms
    p = mst.marina_home() / "discord-daemon.log"
    try:
        if p.stat().st_size > 1 << 20:
            os.truncate(p, 0)
    except OSError:
        pass


def _daemon_handoff() -> None:
    """업데이트로 끝난 데몬이 새 코드로 스스로 다시 띄운다 — 다음 훅(사람)을 기다리면 그사이 🛑·권한 버튼이 멈춘다(리뷰 I1)."""
    import marina_session as ms
    try:
        if daemon_pid_path().read_text().strip() == str(os.getpid()):
            daemon_pid_path().unlink()
    except OSError:
        pass
    import marina_discord_launchd as ld
    if ld.supervised():
        return          # launchd(KeepAlive)가 새 코드로 다시 띄운다 — 직접 띄우면 둘이 된다(스펙 §3.4)
    # 고정 입구로 — 이 프로세스는 옛 설치본이라 _hook_entry() 가 자기 경로(옛 코드)를 돌려준다. 그러면 옛 데몬이
    # 1분마다 다시 뜬다(실배포 2026-10-04). 입구는 부를 때마다 설치 목록의 최신을 찾는다
    shim = mst.marina_home() / "bin" / "marina-session-hook"
    ms.ensure_daemon([str(shim)] if shim.is_file() and os.access(shim, os.X_OK) else None)


def _ensure_daemon_quiet() -> None:
    import marina_session as ms
    try:
        if mst.config_path().exists():
            ms.ensure_daemon()
    except Exception:
        pass


# ── 명령줄(marina session daemon·daemon-*) — marina_session.main 이 부른다 ────────────────

def cli_daemon(a: Any) -> int:
    import marina_session as ms
    if _daemon_adopt_launchd():
        return 0                     # launchd 가 띄운 데몬이 맡는다
    _trim_daemon_log()
    ms._hook_entry(fast=True)        # 배포 뒤 첫 기동 — 훅 빠른 입구가 쓸 .path 를 새 설치본으로(2026-11-09)
    daemon_pid_path().write_text(f"{os.getpid()}\n")
    import marina_discord_bot
    marina_discord_bot.run_forever(stop=_daemon_stop_check)
    _daemon_handoff()
    return 0


def cli_daemon_ensure(a: Any) -> None:
    import marina_session as ms
    print(ms.ensure_daemon())


def cli_daemon_uninstall(a: Any) -> None:
    import marina_discord_launchd as ld
    if ld.managed():
        _stop_daemon()                 # 떼어 띄운 데몬(pid 파일)도 멈춘다 — launchd 만 내리면 그 데몬이 남는다
    print(ld.uninstall(permanent=True))


def cli_daemon_install(a: Any) -> None:
    import marina_discord_launchd as ld
    import marina_session as ms
    ld.clear_off()
    print(ms.ensure_daemon())
