"""마리나 Discord 봇 1단계 — 🛑 정지 · #상태 대시보드 · 주간 숫자판 · 작업 중 '입력 중…'.

discord.json 이 있을 때만 마리나 데몬이 run_forever 를 돌린다(선택 기능). 판단·그리기는 전부 여기(파이썬)에 두고,
봇(marina-discord-bot/bot.ts, bun)은 반응 이벤트를 받아 `interrupt` 를 부르는 일만 한다 — 로직을 두 언어로 나누지 않는다.
설계: docs/superpowers/specs/2026-10-02-marina-discord-bot-design.md
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any

import marina_session as ms

_MANAGE = 1 << 4
_SEND = 1 << 11
_HISTORY = 1 << 16
TYPING_EVERY = 8.0       # Discord '입력 중…' 은 10초면 꺼진다
BUSY_EVERY = 30.0        # 작업 중일 때만 대시보드를 이 간격으로 다시 그린다
RECONCILE_EVERY = 60.0
WEEKLY_EVERY = 600.0     # 채널 이름 변경은 10분 2회 제한
USAGE_TTL = 120.0
DASHBOARD_NAME = "상태"
BOT_DIR = Path(__file__).resolve().parent / "marina-discord-bot"

mark_dirty = ms.dashboard_signal


def dirty_mtime() -> float:
    try:
        return ms.dashboard_signal_path().stat().st_mtime
    except OSError:
        return 0.0


def should_render(now: float, last: float, dirty: float, busy: bool) -> bool:
    """신호(턴 시작·끝, 세션 켜짐·꺼짐)는 바로, 작업 중이면 30초마다. 쉬는 동안엔 안 그린다(늦게 바뀌는 표시 금지)."""
    return dirty > last or (busy and now - last >= BUSY_EVERY)


# ── 상태 저장(~/.marina/discord-bot.json) ───────────────────────────────────

def _state_path() -> Path:
    return ms.marina_home() / "discord-bot.json"


def _load_state() -> dict[str, Any]:
    try:
        d = json.loads(_state_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_section(key: str, val: dict[str, Any]) -> None:
    d = _load_state()
    d[key] = val
    ms._write_json(_state_path(), d)


# ── 수집 ────────────────────────────────────────────────────────────────────

def owner_ids(cfg: dict[str, Any]) -> list[str]:
    """형 = 개발 프로젝트(채팅 프로젝트 제외)의 allow 목록."""
    out: list[str] = []
    if ms.chat_project_items() is None:      # projects.json 을 못 읽으면 어느 쪽이 채팅인지 모른다 → 아무도 형으로 안 친다(닫는 쪽 실패)
        return out
    for name, pc in (cfg.get("projects") or {}).items():
        if ms.is_chat_project(name) or not isinstance(pc, dict):
            continue
        for u in pc.get("allow") or []:
            if str(u) not in out:
                out.append(str(u))
    return out


def claude_usage() -> list[dict[str, Any]]:
    try:
        import marina_discord_usage        # discord 자기 사본(분리 B) — 대시보드 코드를 안 부른다
        return marina_discord_usage.claude_windows()
    except Exception:
        return []


_usage_cache: dict[str, Any] = {"at": 0.0, "val": []}


def _row_account(rec: dict[str, Any], alive: bool) -> str:
    """방 줄 계정 — 떠 있으면 실제로 띄운 계정, 잠들었으면 다음에 깨어날 계정(토큰이 없으면 a 로 뜨니 a)."""
    if rec.get("kind") in ms.CHAT_KINDS or ms.is_gemini(rec):     # 제미나이 방의 account-running("gemini")은 계정이 아니다
        return ms.ACCOUNT_DEFAULT
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    if alive:
        return ms.running_account(sd)
    n = ms.account_of(sd)
    return n if ms.account_token_file(n) is not None else ms.ACCOUNT_DEFAULT


_TOPIC_ACCOUNT = ms.TOPIC_ACCOUNT     # 정규식은 marina_session 에 하나(📦 보관 접두와 순서를 같이 맞추려고)


def account_tick() -> None:
    """방이 실제로 다른 계정으로 뜨면(account-running 이 account-shown 과 다르면) 채널에 한 줄 알리고
    채널 주제 앞에 '🔑 B · ' 를 붙인다(A 는 표시 없음 — 기본이라 조용히). 실패하면 다음 tick 에 다시."""
    dc = None
    for rec in ms.load_sessions():
        kind = str(rec.get("kind") or "")
        if kind in ms.CHAT_KINDS or ms.is_gemini(rec) or kind.endswith("lobby") or not rec.get("channelId"):
            continue
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        if not sd.is_dir() or not ms.tmux_alive(str(rec.get("tmux") or "")):
            continue
        cur = ms.running_account(sd)
        try:
            prev = (sd / "account-shown").read_text(encoding="utf-8").strip() or ms.ACCOUNT_DEFAULT
        except OSError:
            prev = ms.ACCOUNT_DEFAULT
        codex = ms.is_codex(rec)
        label = "코덱스" if codex else ms.account_label(cur)     # 코덱스 계정 이름(b)을 클로드 b 계정과 헷갈리지 않게
        shown = codex or cur != ms.ACCOUNT_DEFAULT
        try:
            prev_label = (sd / "account-label-shown").read_text(encoding="utf-8").strip()
        except OSError:
            prev_label = ""      # 기록 전 방(2026-12-08 이전)은 주제에 옛 글자(B)가 있을 수 있다 — 한 번 다시 쓴다
        if cur == prev and (prev_label == label or not shown):
            continue             # 계정 글자만 바뀌었으면(labels.json) 주제만 다시 쓴다(형 2026-12-08 "방 제목에 B 아직 남아있는데")
        ch = str(rec["channelId"])
        try:
            dc = dc or _dc(ms.load_config())
            topic = str((dc._req("GET", f"/channels/{ch}") or {}).get("topic") or "")
            dc._req("PATCH", f"/channels/{ch}", {"topic": ms.compose_topic(topic, account=label if shown else "")})     # 📦 보관 접두는 그대로 두고 🔑 만 갈아 끼운다
            if cur != prev and not _recent_failover(sd):     # 한도로 바꾼 직후면 failover 알림이 이미 같은 말을 했다(형 2026-11-17 '상황에 안 맞는 메시지 남발')
                dc._req("POST", f"/channels/{ch}/messages", {"content": f"🔑 이 방은 이제 **{label} 계정**으로 떠 있어",
                                                              "allowed_mentions": {"parse": []}})
        except ms.SessionError as exc:
            _log(f"account_tick {ch}: {type(exc).__name__}")
            if getattr(exc, "code", 0) not in (403, 404):     # 지워졌거나 못 만지는 채널은 다시 시도해도 같다 — 기록하고 넘어간다
                continue
        (sd / "account-shown").write_text(cur + "\n", encoding="utf-8")
        (sd / "account-label-shown").write_text(label + "\n", encoding="utf-8")


def account_usage() -> dict[str, list[dict[str, Any]]]:
    """토큰 계정(a 말고)마다 5시간·주간 창 — 응답 헤더로 읽고 10분 캐시(marina_discord_usage.token_windows)."""
    out: dict[str, list[dict[str, Any]]] = {}
    try:
        import marina_discord_usage
        for n in ms.accounts()[1:]:
            f = ms.account_token_file(n)
            if f is not None:
                out[n] = marina_discord_usage.token_windows(n, f, ms.accounts_dir())
    except Exception as exc:
        _log(f"account_usage failed: {type(exc).__name__}")
    return out


LOGIN_WARN_S = 3 * 86400     # 로그인 만료가 이만큼 안으로 오면 #상태 사용량 줄에 🔑(형 2026-11-17 "갱신해야되는거도 상태 채널에")
LOGIN_TTL = 600.0            # claude auth status 는 프로세스 하나 — 10분에 한 번만
TOKEN_LIFE_S = 365 * 86400   # claude setup-token 토큰은 1년
_login_cache: dict[str, Any] = {"at": 0.0, "a": 0.0}


def _parse_login_expiry(out: str) -> float:
    """claude auth status(JSON)의 loginExpiresAt → epoch. 모르면 0."""
    try:
        v = json.loads(out).get("loginExpiresAt")
        return datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() if v else 0.0
    except (ValueError, TypeError, AttributeError):
        return 0.0


def login_expiry() -> dict[str, float]:
    """계정별 로그인 만료 시각. a = claude auth status(10분 캐시), 토큰 계정 = 토큰 파일 만든 때 + 1년."""
    now = time.time()
    if now - _login_cache["at"] > LOGIN_TTL:
        _login_cache["at"] = now
        def probe() -> None:      # 뒤에서 — #상태 갱신 루프를 claude 기동(수 초)만큼 막지 않게. 이번 판은 지난 값
            try:
                env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
                r = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, timeout=20,
                                   cwd=str(Path.home()), env=env)
                _login_cache["a"] = _parse_login_expiry(r.stdout)
            except (OSError, subprocess.SubprocessError):
                pass
        _spawn_bg(probe)
    out = {ms.ACCOUNT_DEFAULT: float(_login_cache["a"])}
    for n in ms.accounts()[1:]:
        f = ms.account_token_file(n)
        if f is not None:
            try:
                out[n] = f.stat().st_mtime + TOKEN_LIFE_S
            except OSError:
                pass
    return out


LOGIN_RENEW_RETRY_S = 6 * 3600   # 자동 연장이 실패하면(Aside 꺼짐 등) 이만큼 뒤에 다시 — 🔑 경고는 #상태에 계속 남는다
_renew_state: dict[str, Any] = {"at": float("-inf"), "running": False}


def _run_login_renew() -> bool:
    """marina_login_renew.sh — claude auth login 을 tmux 에 띄우고 Aside(u0) 로 승인해 코드를 붙인다(2026-11-17 실측 성공)."""
    r = subprocess.run(["bash", str(Path(__file__).with_name("marina_login_renew.sh"))], capture_output=True, text=True, timeout=300)
    _log(f"login_renew: rc={r.returncode} {(r.stdout or '').strip()[-120:]}")
    return r.returncode == 0


def login_renew_tick(now: float, expiry=None, run=None, spawn=None) -> bool:
    """A 계정 로그인 만료가 사흘 안이면 묻지 않고 자동으로 연장한다(형 2026-11-17 "나한테 물어보지말고 너가 자동으로 연장").
    뒤 스레드에서 한 번에 하나, 실패하면 6시간 뒤 다시. 성공하면 만료 캐시를 비워 #상태 🔑 가 바로 사라지게."""
    exp = float(((expiry or login_expiry)() or {}).get(ms.ACCOUNT_DEFAULT) or 0)
    if not exp or exp - now > LOGIN_WARN_S or _renew_state["running"] or now - _renew_state["at"] < LOGIN_RENEW_RETRY_S:
        return False
    _renew_state.update(at=now, running=True)
    def job() -> None:
        try:
            if (run or _run_login_renew)():
                _login_cache["at"] = 0.0
        except Exception as exc:
            _log(f"login_renew job failed: {type(exc).__name__}")
        finally:
            _renew_state["running"] = False
    (spawn or _spawn_bg)(job)
    return True


def _usage() -> list[dict[str, Any]]:
    now = time.time()
    if now - _usage_cache["at"] > USAGE_TTL:
        _usage_cache.update(at=now, val=claude_usage())
    return _usage_cache["val"]


_SPINNER = re.compile(r"^\S\s+\S.*…\s*\((?:\d|esc to interrupt)")


def _status_line(name: str) -> str:
    """입력창(❯) 바로 위의 표시 줄('✢ Schlepping… (5m 41s · …)'). 화면 전체를 찾으면 대화 내용에 같은 글자가 있을 때 틀린다 —
    입력창 바로 위 블록만 본다(실측). 도는 표시 줄이 아니면 ''."""
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()
    box = max((i for i, l in enumerate(lines) if l.startswith("❯")), default=-1)
    # 입력창 위로 올라가며 빈 줄·구분선·들여쓴 줄(⎿ 팁·할 일 목록 등, 길이 무관)을 건너뛴 첫 줄이 표시 줄이다(리뷰 M1)
    for line in reversed(lines[:max(box, 0)]):
        if not line.strip() or line.lstrip().startswith(("─", "←")) or line[:1].isspace():
            continue                          # '← discord · …' = 막 받은 메시지 알림 줄(실사용: 이걸 표시 줄로 봐서 일하는 세션을 쉰다고 봄)
        return line if _SPINNER.search(line) else ""
    return ""


def _pane_busy(name: str) -> tuple[bool, bool]:
    """(켜짐, 작업 중). 작업 중 = 입력창 바로 위에 돌아가는 표시 줄이 있음(`_status_line`)."""
    if not ms.tmux_alive(name):
        return False, False
    return True, bool(_status_line(name))


def _hook_asking(rec: dict[str, Any]) -> bool:
    """질문 훅이 살아서 Discord 답을 기다리는 중인가."""
    import marina_discord_ask as ask
    st = ask._load(Path(str(rec.get("stateDir") or "/nonexistent")))
    return bool(st) and ask.hook_alive(st)


def _room_busy(rec: dict[str, Any]) -> tuple[bool, bool]:
    """(켜짐, 작업 중) — 코덱스·제미나이 방은 화면 또는 기록의 열린 턴 중 하나라도 바쁨이면 바쁨. 클로드 방은 `_pane_busy`."""
    name = str(rec.get("tmux") or "")
    marina_codex = ms.agent_mod(rec)          # 이름은 그대로 — 모듈마다 같은 이름(rollout_of·pane_busy·turn_busy)을 둔다
    if not marina_codex:
        return _pane_busy(name)
    if not ms.tmux_alive(name):
        return False, False
    try:      # 코덱스 쪽 예외(rollout 이 archive 로 옮겨지는 경합 등)가 snapshot 으로 올라가 클로드 #상태까지 깨뜨리지 않게
        ro = marina_codex.rollout_of(rec)
        # 이 tmux 가 뜬 뒤 시작한 턴만 친다 — 재시작으로 끊겨 열린 채 남은 옛 턴이 30분 바쁨으로 보이면 이어받기가 막힌다
        return True, marina_codex.pane_busy(name) or bool(ro and marina_codex.turn_busy(ro, after=_session_born(name)))
    except Exception as exc:
        _log(f"codex busy {rec.get('task')}: {type(exc).__name__}: {exc}")
        return True, False


def _ctx_percent(rec: dict[str, Any]) -> float | None:
    if ms.is_gemini(rec):
        import marina_gemini
        ro = marina_gemini.transcript_of(rec)
        return marina_gemini.context_percent(ro) if ro else None
    if ms.is_codex(rec):
        import marina_codex
        ro = marina_codex.rollout_of(rec)
        if not ro:
            return None
        import marina_discord_usage
        return marina_discord_usage.context_percent(ro, "codex")
    path = _session_transcript(rec)      # sessionId 없는 새 방은 방 폴더의 가장 최근 기록으로
    if path and not rec.get("sessionId"):
        # 같은 폴더에서 사람이 연 다른 세션일 수 있다 — 이 세션이 뜨기 전에 끝난 기록은 이 방 것이 아니다
        try:
            if path.stat().st_mtime < _session_born(str(rec.get("tmux") or "")):
                return None
        except OSError:
            return None
    if not path:
        return None
    try:
        import marina_discord_usage
        return marina_discord_usage.context_percent(path)
    except Exception:
        return None


_BG_SHELL = re.compile(r"Command running in background with ID: (\w+)")
_BG_AGENT = re.compile(r"agentId: (\w+)")
_BG_MOVED = re.compile(r"moved to the background \(ID: (\w+)\)")   # 시간 초과로 하네스가 백그라운드로 옮긴 명령(실측)
_MONITOR_START = re.compile(r"Monitor started \(task (\w+)(?:, (?:timeout (\d+)ms|expires in ([^)]*)))?")
_MONITOR_DEFAULT_S = 3600.0        # 만료 시각을 못 읽으면 이만큼 지나야 끝난 것으로(막는 쪽)
_TASK_DONE = re.compile(r"<task-id>(\w+)</task-id>.*?<status>(\w+)</status>", re.S)


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [str(b.get("text") or "") for b in content if isinstance(b, dict)]
    return []


def background_tasks(transcript: Path) -> list[dict[str, Any]]:
    """지금 뒤에서 도는 일(백그라운드 셸·서브에이전트) = 기록에서 시작됨 − 끝남 알림. 기록 끝 2MB 만 본다."""
    started, done = _scan_tasks(transcript)
    return [t for i, t in started.items() if i not in done]


def _scan_tasks(transcript: Path, monitors: "dict[str, dict[str, Any]] | None" = None) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """monitors 를 주면 Monitor 도구로 건 감시({id: {"at": 시작 시각(0=모름), "ttl": 만료까지 초}})도 채운다 — 셸·에이전트 목록과는 따로(대시보드 표시를 안 바꾼다)."""
    try:
        data = _tail_text(transcript)          # 끝 2MB 만 seek 로(통째로 읽지 않는다)
    except OSError:
        return {}, set()
    descs: dict[str, str] = {}
    bg_use: dict[str, str] = {}          # tool_use_id → 'shell'|'agent' (백그라운드로 띄운 것만, 리뷰 I1)
    started: dict[str, dict[str, Any]] = {}
    done: set[str] = set()
    for raw in data.splitlines():
        if "<task-id>" in raw:
            for m in _TASK_DONE.finditer(raw.replace("\\n", "\n")):
                if m.group(2) != "running":
                    done.add(m.group(1))
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        content = ((row.get("message") or {}) if isinstance(row, dict) else {}).get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and isinstance(b.get("input"), dict):
                descs[str(b.get("id"))] = str(b["input"].get("description") or b.get("name") or "")
                if b["input"].get("run_in_background") and b.get("name") in ("Bash", "Agent", "Task"):
                    bg_use[str(b.get("id"))] = "shell" if b.get("name") == "Bash" else "agent"
                elif b.get("name") == "Bash":
                    bg_use[str(b.get("id"))] = "moved"
                if b.get("name") == "Monitor":
                    bg_use[str(b.get("id"))] = "monitor"
                if b.get("name") in ("TaskStop", "KillShell", "KillBash"):    # 손으로 끈 건 알림이 없다(실측)
                    done.add(str(b["input"].get("task_id") or b["input"].get("shell_id") or b["input"].get("bash_id") or ""))
            elif b.get("type") == "tool_result":
                # 백그라운드로 띄운 도구의 결과만 — 동기 에이전트 결과·파일 내용 속 같은 글자는 무시(리뷰 I1)
                kind = bg_use.get(str(b.get("tool_use_id")))
                if not kind:
                    continue
                if kind == "monitor":
                    for t in _texts(b.get("content")):
                        m = _MONITOR_START.search(t)
                        if m and monitors is not None:
                            monitors[m.group(1)] = {"at": _row_time(row), "ttl": float(m.group(2)) / 1000.0 if m.group(2) else _MONITOR_DEFAULT_S}
                    continue
                rx = {"shell": _BG_SHELL, "agent": _BG_AGENT, "moved": _BG_MOVED}[kind]
                for t in _texts(b.get("content")):
                    for m in rx.finditer(t):
                        started[m.group(1)] = {"id": m.group(1), "kind": "agent" if kind == "agent" else "shell",
                                               "desc": descs.get(str(b.get("tool_use_id")), "")}
    return started, done


def _task_output(transcript: Path, task_id: str) -> Path | None:
    base = Path(os.environ.get("MARINA_CLAUDE_TMP") or "/private/tmp")
    hits = list(base.glob(f"claude-*/{transcript.parent.name}/{transcript.stem}/tasks/{task_id}.output"))
    return hits[0] if hits else None


def _agent_last_words(transcript: Path, task_id: str) -> str:
    p = transcript.parent / transcript.stem / "subagents" / f"agent-{task_id}.jsonl"
    try:
        lines = p.read_bytes()[-300_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if row.get("type") == "assistant":
            t = " ".join(x for x in _texts((row.get("message") or {}).get("content")) if x).strip()
            if t:
                return t
    return ""


_SHELLS = re.compile(r"(?:· |\b)(\d+) shells?\b")


def _pane_shells(name: str) -> int:
    """화면 아래쪽(입력창 근처)에 하네스가 띄우는 'N shell(s)' — 지금 실제로 도는 백그라운드 셸 수."""
    if not ms.tmux_alive(name):
        return 0
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()
    box = max((i for i, l in enumerate(lines) if l.startswith("❯")), default=-1)
    if box < 0:
        return 0
    # 입력창 바로 위(턴 끝 줄 '… · 1 shell still running')부터 아래 상태 줄까지만 — 대화 본문의 같은 글자는 무시
    near = lines[max(0, box - 4):]
    return max([int(m.group(1)) for ln in near for m in _SHELLS.finditer(ln)] + [0])


def marina_codex_terms(name: str) -> int:
    import marina_codex
    return marina_codex.background_terminals(name)


def _session_born(name: str) -> float:
    if name and getattr(ms._TICK, "cache", None) is not None:      # 판 안에선 list-sessions 한 번에서(2026-11-09 점검)
        return ms.tick_sessions().get(name, 0.0)
    r = ms._tmux("display-message", "-p", "-t", name, "#{session_created}") if name else None
    try:
        return float((r.stdout or "").strip()) if r else 0.0
    except ValueError:
        return 0.0


_TEAM = re.compile(r"^\s*[◯◐◑◒◓●○]\s+(\S+)\s+(.*)$")


def _pane_team(name: str) -> list[dict[str, Any]]:
    """화면 아래 에이전트 목록(⏺ main 아래) = SendMessage 로 맡긴 팀 에이전트(기록엔 백그라운드로 안 남는다, 실사용)."""
    if not name or not ms.tmux_alive(name):
        return []
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-12:]
    try:
        i = next(k for k, l in enumerate(lines) if l.strip() == "⏺ main")
    except StopIteration:
        return []
    out = []
    for l in lines[i + 1:]:
        m = _TEAM.match(l)
        if m:
            # 상태 문구 뒤엔 칸 맞춤 공백이 길게 붙는다 — 접어서 80자로. "pane" = 화면에서만 본 것(보기 목록의 중복 제거용 표시, 개수엔 영향 없음)
            out.append({"id": m.group(1), "kind": "agent", "desc": " ".join(m.group(2).split())[:120], "pane": True})
    return out


AGENT_STALL = 600.0      # 에이전트 기록이 이만큼 안 움직이면 '일하는 중'이 아니라 '멈춤'(화면의 마지막 진행 문구는 그대로 남는다)
_IDLE_WORD = re.compile(r"\bidle\s*$")


def _mark_agents(tr: Path | None, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """에이전트마다 state — work(일함) · rest(화면에 idle, 끝났거나 쉼) · stall(기록이 AGENT_STALL 넘게 안 움직임, age 초).
    판정할 신호가 없으면(기록 파일을 못 찾음) 일하는 것으로 둔다 — 없는 걸 있다고 숨기지 않게."""
    d = tr.parent / tr.stem / "subagents" if tr else None
    names: dict[str, float] = {}
    if d:
        try:
            for m in d.glob("agent-*.meta.json"):
                try:
                    nm = str((json.loads(m.read_text()) or {}).get("name") or "")
                    names[nm] = max(names.get(nm, 0.0), m.with_name(m.name[:-len(".meta.json")] + ".jsonl").stat().st_mtime)
                except (OSError, ValueError, AttributeError):
                    pass
        except OSError:
            pass
    now = time.time()
    for t in tasks:
        if t["kind"] != "agent":
            continue
        t["state"] = "work"
        if t.get("pane") and _IDLE_WORD.search(t["desc"]):
            t["state"] = "rest"
            continue
        mt = names.get(str(t.get("name") or t["id"]))
        if mt is None and d and not t.get("pane"):
            try:
                mt = (d / f"agent-{t['id']}.jsonl").stat().st_mtime
            except OSError:
                pass
        if mt is not None and now - mt > AGENT_STALL:
            t["state"], t["age"] = "stall", now - mt
    return tasks


def _working(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in tasks if t.get("state", "work") == "work"]


def live_tasks(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """기록만 믿으면 틀린다 — 재시작으로 죽은 셸은 끝남 알림이 없다(실측). 셸은 화면의 'N shell' 수만큼(최근 것),
    에이전트는 지금 세션이 뜬 뒤 기록이 움직인 것만."""
    tr = _session_transcript(rec)
    if not tr:
        return _mark_agents(None, _pane_team(str(rec.get("tmux") or "")))
    started, done = _scan_tasks(tr)
    tasks = [t for i, t in started.items() if i not in done]
    n = _pane_shells(str(rec.get("tmux") or ""))
    shells = [t for t in tasks if t["kind"] == "shell"]
    keep = {t["id"] for t in (shells[-n:] if n else [])}
    born = _session_born(str(rec.get("tmux") or ""))
    for t in tasks:
        if t["kind"] == "agent":
            # 지금 세션(tmux)이 뜬 뒤에 움직인 에이전트만 — 그 전 것은 재시작으로 죽었다(알림이 안 와 있을 뿐)
            p = tr.parent / tr.stem / "subagents" / f"agent-{t['id']}.jsonl"
            try:
                if p.stat().st_mtime >= born:
                    keep.add(t["id"])
            except OSError:
                pass
    out = [t for t in tasks if t["id"] in keep]
    seen = {t["id"] for t in out}
    out += [t for t in _recent_agents(tr, born) if t["id"] not in seen and t["id"] not in done]
    return _mark_agents(tr, out + _pane_team(str(rec.get("tmux") or "")))


AGENT_FRESH = 300.0      # 빌드·긴 도구 호출로 몇 분 조용한 에이전트도 — 끝난 것은 끝남 알림으로 뺀다(리뷰 I2)


def _recent_agents(tr: Path, born: float = 0.0, fresh: float = AGENT_FRESH) -> list[dict[str, Any]]:
    """subagents/ 에서 최근 움직인 에이전트 = 도는 중. 띄운 줄이 기록 끝 2MB 밖이거나(긴 세션) 팀·중첩 에이전트라
    agentId 형식이 아니어도 잡힌다(실사용: ovation 19MB 기록, 팀장 에이전트가 띄운 손자 에이전트). 설명은 .meta.json."""
    d = tr.parent / tr.stem / "subagents"
    now, out = time.time(), []
    try:
        files = list(d.glob("agent-*.jsonl"))
    except OSError:
        return []
    for f in files:
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if now - m > fresh or m < born:
            continue
        try:
            meta = json.loads(f.with_suffix(".meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        out.append({"id": f.stem[len("agent-"):], "kind": "agent", "desc": str(meta.get("description") or meta.get("name") or "")[:80],
                    # 팀 에이전트의 agentType 은 붙인 이름이다 — 역할은 customAgentType 에(실측 2026-10-06)
                    "role": str(meta.get("customAgentType") or meta.get("agentType") or ""), "model": str(meta.get("model") or ""),
                    "name": str(meta.get("name") or "")})
    return out


def _has_recent_agents(rec: dict[str, Any]) -> bool:
    """4초 판정용 — 파일이 사라지는 경합 등으로 루프를 막지 않게 실패는 '없음'(리뷰 I3)."""
    try:
        tr = _session_transcript(rec)
        return bool(tr and _recent_agents(tr, _session_born(str(rec.get("tmux") or ""))))
    except Exception:
        return False


_PERM = re.compile(r"^\s*❯\s*1\.\s")


def _pane_permission(name: str) -> bool:
    """터미널 권한 창(Do you want to proceed? / ❯ 1. Yes)에서 멈춤 — 서브에이전트 것은 PermissionRequest 버튼이 안 와서
    형이 모른 채 '대기'로 보였다(실사용 2026-10-04)."""
    if not name or not ms.tmux_alive(name):
        return False
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-12:]
    return any("Do you want to " in l for l in lines) and any(_PERM.match(l) for l in lines)


def snapshot(full: bool = True) -> dict[str, Any]:
    """full=False: 4초마다 도는 가벼운 판정(작업 중 여부만). ctx·사용량·서버는 그릴 때만."""
    rows = []
    import marina_discord_wake as mw
    try:
        wake_on = mw.enabled(ms.load_config())
    except ms.SessionError:
        wake_on = False
    for rec in ms.load_sessions():
        if str(rec.get("kind") or "").endswith("lobby") or not rec.get("channelId"):
            continue
        alive, busy = _room_busy(rec)
        if busy and _hook_asking(rec):        # 질문 훅이 Discord 답을 기다리는 중 — 화면은 '훅 실행 중'이지만 일하는 게 아니다
            busy = False
        bg = alive and (_pane_shells(str(rec.get("tmux") or "")) > 0 or bool(_working(live_tasks(rec)))
                        or (not busy and _has_recent_agents(rec)))
        sdir = Path(str(rec.get("stateDir") or "/nonexistent"))
        act = ms._activity_state(sdir)
        rows.append({"ref": f"{rec.get('project')}/{rec.get('task')}", "channelId": str(rec["channelId"]),
                     "alive": alive, "busy": busy, "bg": bg, "emoji": str(act.get("emoji") or "") if busy else "",
                     "wakeable": (not alive) and wake_on and (Path(str(rec.get("root") or "/nonexistent")).is_dir() or bool(rec.get("archived"))),   # 글을 쓰면 깨어나는 방
                     "ctx": _ctx_percent(rec) if alive and full else None,
                     "tasks": live_tasks(rec) if alive and full else [],
                     "asking": alive and full and (Path(str(rec.get("stateDir") or "/nonexistent")) / "question.json").exists(),
                     "permission": alive and full and _pane_permission(str(rec.get("tmux") or "")),
                     "account": _row_account(rec, alive), "codex": ms.is_codex(rec),
                     **(_turn_info(act, sdir) if busy and full else {})})
        # (실사용 11-30) 답을 다 한 뒤 자동 압축이 돌면 지난 지시가 붙은 '작업 중'으로 보여 '아직 답변 중?'으로 읽혔다
        if busy and full and not ms.agent_mod(rec) and "Compacting conversation" in _status_line(str(rec.get("tmux") or "")):
            rows[-1].update(emoji="🗜", ask="", doing="대화 압축 중")
    if not full:
        # 뒤에서 도는 일(셸·팀 에이전트)도 '바쁨'으로 쳐서 #상태를 30초마다 — 끝나면 바로 보이게(입력 중 표시는 busy·도는 에이전트만)
        return {"sessions": rows, "anyBusy": any(r["busy"] or r["bg"] for r in rows)}
    try:
        free = shutil.disk_usage(str(Path.home())).free
    except OSError:
        free = 0
    try:
        load = os.getloadavg()[0]
    except OSError:
        load = 0.0
    use = _usage()
    try:
        ru = role_usage(_week_start(use))
    except Exception:
        ru = []
    try:
        stats = sys_stats()
    except Exception:
        stats = {}
    try:
        boxes = box_stats(ms.load_config())
    except Exception:
        boxes = []
    try:
        import marina_resources
        resources = marina_resources.cached_text(ms.load_sessions())
    except Exception:
        resources = ""
    try:
        expiry = login_expiry()
    except Exception:
        expiry = {}
    try:
        import marina_gemini
        gemini = marina_gemini.rate_windows()
        agy_claude = marina_gemini.claude_windows()
    except Exception:
        gemini, agy_claude = [], []
    try:
        images = marina_gemini.images_today()
    except Exception:
        images = {}
    return {**stats, "usage": use, "accountUsage": account_usage(), "loginExpiry": expiry, "roleUsage": ru, "geminiUsage": gemini, "agyClaudeUsage": agy_claude, "geminiImages": images, "diskFree": free, "load": load, "sessions": rows,
            "boxes": boxes, "resources": resources, "hostName": str(ms.load_config().get("statusHostName") or ""),
            "anyBusy": any(r["busy"] for r in rows)}


def _turn_info(act: dict[str, Any], sdir: Path) -> dict[str, Any]:
    """작업 중 줄에 붙일 것 — 받은 지시 첫 줄·시작 시각·지금 하는 일·마지막으로 도구를 쓴 뒤 지난 초(진행 훅이 activity-at 을 만진다)."""
    def num(name: str) -> float:
        try:
            return float((sdir / name).read_text())
        except (OSError, ValueError):
            return 0.0
    try:
        moved = (sdir / "activity-at").stat().st_mtime
    except OSError:
        moved = 0.0
    turn = num("turn-at")
    since = act.get("since") if isinstance(act.get("since"), (int, float)) else 0.0
    out = {"ask": str(act.get("ask") or ""), "since": since or None, "doing": str(act.get("doing") or "")}
    if turn and since < turn - 2:
        # 이번 턴은 디스코드에서 오지 않았다(이어받기·재촉·터미널) — 진행 훅이 안 돌아 지난 지시가 남아 있다(리뷰 I1)
        out = {"ask": "", "since": turn, "doing": ""}
    last = max(moved, turn)
    out["quiet"] = max(0.0, time.time() - last) if last else None
    return out


def _gemini_krw() -> float:
    try:
        import marina_gemini
        return float(marina_gemini.USD_KRW)
    except Exception:
        return 1450.0


def _bar(pct: float, width: int = 10) -> str:
    full = max(0, min(width, round(pct / 100 * width)))
    return "█" * full + "░" * (width - full)


COMPONENTS_V2 = 1 << 15
STOP_PREFIX = "marina-stop:"


def _text(content: str) -> dict[str, Any]:
    return {"type": 10, "content": content}


def _row(r: dict[str, Any], proj_w: int) -> str:
    """앞 칸(ctx·프로젝트)은 같은 너비의 고정폭으로 채우고, 길이가 제각각인 채널 링크는 맨 끝 — 세로 줄이 맞는다(형 요청)."""
    c = r.get("ctx")
    ctx = f"{round(c)}%" if isinstance(c, (int, float)) else "-"
    proj = r["ref"].split("/", 1)[0]
    warn = " ⚠" if isinstance(c, (int, float)) and c >= 70 else ""
    # 계정이 둘 이상이면 모든 줄에 계정 칸(고정폭 안 — 세로 줄이 맞게)
    acct = f"{ms.account_label(str(r.get('account') or ms.ACCOUNT_DEFAULT))}  " if len(ms.accounts()) > 1 else ""
    return f"`{ctx:>4}  {acct}{proj:<{proj_w}}` <#{r['channelId']}>{warn}"


VIEW_PREFIX = "marina-view:"


TOTAL_MAX = 3950           # 본체 + 꼬리말 합의 상한(메시지 한도 4000)
TEXT_MAX = 3700            # 한 메시지 text display 합 4000자 — 꼬리말 몫을 남긴다(리뷰 I2)


def _chars(cs: list[dict[str, Any]]) -> int:
    return sum(len(str(c.get("content") or "")) + _chars(c.get("components") or []) for c in cs)


def _count(cs: list[dict[str, Any]]) -> int:
    return sum(1 + _count(c.get("components") or []) + (1 if c.get("accessory") else 0) for c in cs)


def _tasks_tag(r: dict[str, Any]) -> str:
    t = _working(r.get("tasks") or [])
    sh, ag = sum(x["kind"] == "shell" for x in t), sum(x["kind"] == "agent" for x in t)
    tag = "  " + " ".join(([f"⏳{sh}"] if sh else []) + ([f"🤖{ag}"] if ag else [])) if t else ""
    # 본체는 쉬는데 에이전트가 멈춰 있으면 줄 끝에 ⏸ — 일하는 중으로 오해하지 않게
    return tag + ("  ⏸" if not r.get("busy") and not t and any(x.get("state") == "stall" for x in r.get("tasks") or []) else "")


def _ago(sec: float) -> str:
    return f"{int(sec // 86400)}d" if sec >= 86400 else f"{int(sec // 3600)}h" if sec >= 3600 else f"{int(sec // 60)}m"


def _agent_roles() -> dict[str, str]:
    """agent_id → '역할(모델)' — role-hook 시작 이벤트(끝 500KB). 역할 아닌 서브에이전트는 없음."""
    try:
        with open(_role_events_path(), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 500_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("ev") == "start" and ev.get("agent") and ev.get("role") not in (None, "-"):
            out[str(ev["agent"])] = f"{ev['role']}({ev.get('model')})"
    return out


def _agent_efforts() -> dict[str, str]:
    """agent_id → effort — role-hook 시작 이벤트(끝 500KB). 에이전트 기록·meta 에는 effort 가 없다."""
    try:
        with open(_role_events_path(), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 500_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("ev") == "start" and ev.get("agent") and ev.get("effort"):
            out[str(ev["agent"])] = str(ev["effort"])
    return out


def _tasks_desc(r: dict[str, Any]) -> str:
    """무슨 일인지 한 줄(설명만 — 명령 원문 아님). 역할 에이전트면 앞에 역할(모델)."""
    t = r.get("tasks") or []
    roles = _agent_roles() if any(x["kind"] == "agent" for x in t) else {}
    def one(x: dict[str, Any]) -> str:
        who = roles.get(x["id"], "") if x["kind"] == "agent" else ""
        nm = _clean(str(x.get("name") or x["id"]))[:30]
        if x.get("state") == "rest":
            return f"💤 {nm} 쉼"
        if x.get("state") == "stall":
            return f"⏸ {nm} · 멈춤 {_ago(x['age'])}"
        return f"{'⏳' if x['kind'] == 'shell' else '🤖'} " + (who + " " if who else "") + _clean(x["desc"] or x["id"])[:50]
    d = "\n-# ".join(one(x) for x in t[:4])      # 하위 일마다 한 줄(형 2026-11-06 "하위 애들 줄바꿈")
    return f"\n-# {d}" if d else ""


QUIET_WARN_S = 10 * 60      # 작업 중인데 도구를 이만큼 안 썼으면 ⚠ — 긴 빌드일 수도, 멈춘 것일 수도(형이 '계속 하냐'고 묻게 되던 것)


def _span(sec: float) -> str:
    m = int(sec // 60)
    return f"{m // 60}시간째" if m >= 120 else f"{m}분째"


def _turn_desc(r: dict[str, Any]) -> str:
    """작업 중 줄 밑에 '📝 지시 · N분째 · 지금 하는 일 · ⚠ M분째 조용' — 모르는 칸은 뺀다."""
    parts = []
    if r.get("ask"):
        parts.append(f"📝 {_clean(str(r['ask']))}")
    since = r.get("since")
    if isinstance(since, (int, float)) and since > 0:
        parts.append(_span(time.time() - since))
    if r.get("doing"):
        parts.append(_clean(str(r["doing"]))[:60])
    q = r.get("quiet")
    if isinstance(q, (int, float)) and q >= QUIET_WARN_S:
        parts.append(f"⚠ {int(q // 60)}분째 조용")
    return f"\n-# {' · '.join(parts)}" if parts else ""


def _view_button(r: dict[str, Any]) -> dict[str, Any]:
    return {"type": 2, "style": 2, "label": "보기", "custom_id": VIEW_PREFIX + r["channelId"]}


def render(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """글자 수가 넘치면 작업 줄의 설명(지시·도는 일)을 빼고 다시 그린다 — 넘친 채 PATCH 하면 400 으로 #상태가 멈춘다."""
    # 꼬리말(footer)도 같은 메시지의 4000자 안이다 — 본체 + 꼬리말로 따진다. lean 으로도 넘치면 자원 줄부터 뺀다(snap 에서 지워 그리는 쪽과 맞춘다)
    out = _render(snap, lean=False)
    if _chars(out) + len(footer(snap)) <= TOTAL_MAX:
        return out
    out = _render(snap, lean=True)
    if _chars(out) + len(footer(snap)) > TOTAL_MAX and snap.get("resources"):
        snap["resources"] = ""
    return out


def _render(snap: dict[str, Any], lean: bool) -> list[dict[str, Any]]:
    """#상태 메시지(Components V2). 섹션: 작업 중(줄마다 정지 버튼) · 대기 · 잠듦(글을 쓰면 깨어남) · 꺼짐. 같으면 고쳐 쓰지 않는다.
    디스크·부하·시각은 꼬리말로 따로 — 매번 바뀌는 값이 비교를 흔들지 않게."""
    expiry, now = snap.get("loginExpiry") or {}, time.time()
    def line(ws: list[dict[str, Any]], tag: str = "", acct: str = ms.ACCOUNT_DEFAULT) -> str:
        # 한 줄 = 주간 막대 + 괄호 안 5시간(형 2026-12-08 "주간(시간) 이런 느낌" — 막대 둘이면 폰에서 두 줄로 꺾였다).
        # 리셋은 각자 숫자 옆에(형 2026-12-08 "5시간 초기화 언제인지 안 나오잖아"): "주간 … 60% ↻ 5일 후 (5시간 62% ↻ 2시간 후)".
        # Discord 시간 표시(<t:…:R>)라 저절로 줄어든다
        by = {w.get("key"): w for w in ws if w.get("key") in ("fiveHour", "weekly")}
        pct = {k: round(float(w.get("usedPercent") or 0)) for k, w in by.items()}
        def rs(k: str) -> str:
            at = by[k].get("resetsAt")
            return f" ↻ <t:{int(at)}:R>" if isinstance(at, (int, float)) and at > 0 else ""
        use = ""
        if "weekly" in by:
            use = f"{tag}주간 `{_bar(pct['weekly'])}` {pct['weekly']}%{rs('weekly')}" + (
                f" (5시간 {pct['fiveHour']}%{rs('fiveHour')})" if "fiveHour" in by else "")
        elif "fiveHour" in by:
            use = f"{tag}5시간 `{_bar(pct['fiveHour'])}` {pct['fiveHour']}%{rs('fiveHour')}"
        exp = float(expiry.get(acct) or 0)
        warn = ("" if not exp or exp - now > LOGIN_WARN_S else
                "  ·  🔑 로그인 만료됨 — 갱신 필요" if exp <= now else f"  ·  🔑 로그인 만료 <t:{int(exp)}:R>")
        return (use or (tag + "알 수 없음")) + warn
    others = snap.get("accountUsage") or {}
    if others:      # 계정이 둘 이상이면 계정마다 한 줄(첫 줄 = 키체인 로그인 계정, 글자는 accounts/labels.json)
        body = "\n".join([line(snap["usage"], f"{ms.account_label(ms.ACCOUNT_DEFAULT)} ")]
                         + [line(ws, f"{ms.account_label(n)} ", n) for n, ws in sorted(others.items())])
    else:
        body = line(snap["usage"])
    if snap.get("geminiUsage"):     # 제미나이(agy) 구독 — 모든 방이 나눠 쓴다(형 2026-12-03)
        body += "\n" + line(snap["geminiUsage"], "제미나이 ", "")
    if snap.get("agyClaudeUsage"):  # agy 클로드 몫 — 조사자가 먼저 쓴다(형 2026-12-08 "사용량 상태에 찍어줄거지?")
        body += "\n" + line(snap["agyClaudeUsage"], "agy 클로드 ", "")
    imgs = snap.get("geminiImages") or {}
    if imgs.get("agy") or imgs.get("gcp"):     # 그림 한도는 글과 따로(5시간 13장쯤), 넘치면 GCP 장당 과금(형 2026-12-03)
        body += f"\n-# 제미나이 그림 오늘 {int(imgs.get('agy') or 0) + int(imgs.get('gcp') or 0)}장" + \
            (f" · GCP {int(imgs['gcp'])}장 ${float(imgs.get('gcpUsd') or 0):.2f}"
             f"(약 {round(float(imgs.get('gcpUsd') or 0) * _gemini_krw() / 10) * 10:,}원)" if imgs.get("gcp") else "")
    out: list[dict[str, Any]] = [_text("### 사용량\n" + body)]
    rows = sorted(snap["sessions"], key=lambda r: (r["ref"].split("/", 1)[0], r["ref"]))
    proj_w = max([len(r["ref"].split("/", 1)[0]) for r in rows] + [4])
    rows = [dict(r, busy=True, emoji="❓") if r.get("asking") and not r["busy"] else r for r in rows]   # 답 기다리는 질문
    rows = [dict(r, busy=True, emoji="🔐") if r.get("permission") and not r["busy"] else r for r in rows]   # 터미널 권한 창
    busy = [r for r in rows if r["busy"]]
    bg = [r for r in rows if r["alive"] and not r["busy"] and _working(r.get("tasks") or [])]
    idle = [r for r in rows if r["alive"] and not r["busy"] and not _working(r.get("tasks") or [])]
    asleep = [r for r in rows if not r["alive"] and r.get("wakeable")]
    off = [r for r in rows if not r["alive"] and not r.get("wakeable")]
    # 메시지당 구성요소 40개(중첩 포함) — 아래 백그라운드 머리·'외 N개'·대기·잠듦·꺼짐·꼬리말 몫(9)을 남기고 넘치면 '외 N개'(리뷰 I2)
    room = [40 - 9 - (2 if snap.get("roleUsage") else 0) - _count(out) - 4]
    def add(block: list[dict[str, Any]]) -> bool:
        if _count(block) > room[0]:
            return False
        out.extend(block); room[0] -= _count(block)
        return True
    out.append({"type": 14})
    out.append(_text(f"### 🔧 작업 중 {len(busy)}" + ("" if busy else "\n-# 없음")))
    left = [r for r in busy if not add(
        [{"type": 9, "components": [_text(f"{r['emoji'] or '🔧'} {_row(r, proj_w)}{_tasks_tag(r)}"
                                           + ("" if lean else _turn_desc(r) + _tasks_desc(r)))],
          "accessory": {"type": 2, "style": 4, "label": "정지", "custom_id": STOP_PREFIX + r["channelId"]}}]
        + ([{"type": 1, "components": [_view_button(r)]}] if r.get("tasks") else []))]
    if left:
        out.append(_text("-# 외 " + " ".join(f"<#{r['channelId']}>" for r in left)))
    if bg:
        out.append({"type": 14})
        out.append(_text(f"### ⏳ 백그라운드 {len(bg)}\n-# 턴은 끝났고 뒤에서 셸·에이전트가 도는 중 — 세션 재시작하면 같이 죽는다"))
        left = [r for r in bg if not add([{"type": 9, "components": [_text(f"{_row(r, proj_w)}{_tasks_tag(r)}{'' if lean else _tasks_desc(r)}")],
                                            "accessory": _view_button(r)}])]
        if left:
            out.append(_text("-# 외 " + " ".join(f"<#{r['channelId']}>" for r in left)))
    if snap.get("roleUsage"):
        out.append({"type": 14})
        out.append(_text(_role_block(snap["roleUsage"])))
    out.append({"type": 14})
    out.append(_text(f"### 💤 대기 {len(idle)}" + "".join("\n" + _row(r, proj_w) + _tasks_tag(r) + ("" if lean else _tasks_desc(r)) for r in idle)))
    if asleep:
        out.append({"type": 14})
        # 방마다 한 줄이면 스무 줄 넘게 화면을 덮는다(형 2026-10-29) — 링크만 한 줄로. 링크가 채널 이름을 보여 준다
        out.append(_text(f"### 🌙 잠듦 {len(asleep)}\n-# 글을 쓰면 깨어나\n" + " ".join(f"<#{r['channelId']}>" for r in asleep)))
    if off:
        out.append({"type": 14})
        out.append(_text(f"### ⚫ 꺼짐 {len(off)}" + "".join("\n" + _row(r, proj_w) for r in off)))
    return out


CRASH_GRACE_S = 20.0        # 꺼진 걸 본 뒤 이만큼 기다려 판단 — 스스로 끝난 방의 종료 알림(notify-exit)이 내림 표식을 남길 시간
CRASH_MAX_RESUME = 3        # 한 판에 다시 켜는 방 — 서버째 꺼졌을 때 열 방이 한꺼번에 claude 를 띄우지 않게(나머지는 다음 판)
CRASH_TEXT = ("[마리나] 이 방 세션이 일하던 중에 갑자기 꺼졌다가 방금 다시 켜졌어. 뒤에서 돌던 셸·에이전트도 같이 꺼졌어. "
              "하던 일이 어디까지 됐는지 확인하고 이어서 해 줘. 끝나면 Discord reply 로 보고해.")
CRASH_NOTICE = "⚠ 일하던 중에 이 방 세션이 갑자기 꺼졌어 — {how}"


def _spawn_bg(fn: Any) -> None:
    """다시 켜기(로그인 셸 환경·부팅 대기로 수 초~수십 초)는 데몬 루프 밖에서 — typing·#상태가 멈추지 않게(리뷰 I3)."""
    threading.Thread(target=fn, daemon=True).start()


def _crash_resume(rec: dict[str, Any], ref: str, ch: str, now: float) -> None:
    import marina_discord_wake as mw
    # 따로 도는 스레드라 판 캐시(스레드별)가 없다 — tmux 를 지금 새로 읽는다(리뷰 M2)
    if ms.tmux_alive(str(rec.get("tmux") or "")):
        return                              # 그사이 깨우기·재시작이 띄웠다
    try:
        ok = mw._resume_interrupted(rec, now, text=CRASH_TEXT)
    except Exception as exc:
        _log(f"crash {ref}: 다시 켜기 실패 {exc!r}")
        ok = False
    if not ok and ms.tmux_alive(str(rec.get("tmux") or "")):
        return                              # 잠금을 쥔 쪽이 띄웠다 — '못 켰어'라고 하지 않는다
    how = "다시 켜서 이어서 하라고 했어" if ok else "다시 켜지 못했어 — 여기에 글을 쓰면 다시 켜져"
    _log(f"crash {ref}: 일하던 중 꺼짐 · {how}")
    try:
        dc = _dc(ms.load_config())
        dc.send_message(ch, CRASH_NOTICE.format(how=how))
    except Exception as exc:
        _log(f"crash {ref}: 알림 실패 {exc!r}")
        dc = None
    try:                                    # 알림이 안 갔어도 지금 지시 글에는 끊김 태그를 단다(이어지면 progress 가 진행중으로)
        tid = ms.current_post(Path(str(rec.get("stateDir") or "/nonexistent")))
        if tid:
            ms.set_post_state(dc or _dc(ms.load_config()), tid, "끊김")
    except Exception as exc:
        _log(f"crash {ref}: 끊김 태그 실패 {exc!r}")


def crash_tick(rows: list[dict[str, Any]], mem: dict[str, dict[str, Any]], now: float) -> None:
    """(2026-10-29) tmux 서버째 꺼져 ovation 방이 세 시간 꺼져 있었는데 아무도 몰랐다 — 일하던(작업 중·백그라운드) 방이
    marina 가 내리지 않았는데 사라지면 그 방에 알리고 다시 켜서 잇게 한다. 쉬던 방은 조용히 둔다(글이 오면 깨어난다).
    marina 가 내린 방(멈춤·재시작·쉼·rm)과 claude 가 스스로 끝난 방(notify-exit 가 따로 알린다)은 내림 표식으로 거른다.
    사람이 tmux 를 직접 죽인 것도 끊김으로 본다."""
    for ch in [c for c in mem if c not in {str(r["channelId"]) for r in rows}]:
        mem.pop(ch, None)                   # 지워진 방(리뷰 M4)
    resumed = 0
    for r in rows:
        ch = str(r["channelId"])
        if r.get("alive"):
            mem[ch] = {"at": now, "working": bool(r.get("busy") or r.get("bg"))}
            continue
        seen = mem.get(ch)
        if not seen:
            continue
        if not seen["working"]:
            mem.pop(ch, None)
            continue
        dead = seen.setdefault("dead", now)  # 유예는 처음 꺼진 걸 본 때부터 — 루프가 멈췄다 돌아와도 종료 알림이 표식을 남길 틈(리뷰 M1)
        if now - dead < CRASH_GRACE_S:
            continue
        rec = next((x for x in ms.load_sessions() if str(x.get("channelId") or "") == ch), None)
        if not rec or ms.tmux_down_at(str(rec.get("tmux") or "")) >= seen["at"] - 5:
            mem.pop(ch, None)
            continue
        if resumed >= CRASH_MAX_RESUME:
            continue                        # 다음 판에
        mem.pop(ch, None)
        resumed += 1
        _spawn_bg(lambda rec=rec, ref=str(r.get("ref") or ""), ch=ch: _crash_resume(rec, ref, ch, now))


def _cmd_out(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=3).stdout or ""
    except Exception:
        return ""


def heavy_counts() -> "tuple[int, int] | None":
    """무거운 명령 줄(heavy — 맥 전체에서 빌드·테스트를 동시에 몇 개만)의 (실행, 대기) 수. 줄 장치가 없으면 None.
    상태 폴더의 파일만 읽는다(잠금은 건드리지 않는다): slot-N.json 은 자리를 쥔 동안만, waiting-<pid>.json 은 기다리는 동안만 있다.
    죽은 프로세스가 남긴 파일은 세지 않는다."""
    d = Path(os.environ.get("HEAVY_HOME") or Path.home() / ".local/state/heavy")
    if not d.is_dir():
        return None

    def alive(pid: Any) -> bool:
        try:
            os.kill(int(pid), 0)
            return True
        except PermissionError:
            return True
        except (OSError, ValueError, TypeError, OverflowError):
            return False
    running = waiting = 0
    for f in d.glob("slot-*.json"):
        try:
            running += alive(json.loads(f.read_text(encoding="utf-8")).get("pid"))
        except (OSError, ValueError, AttributeError):
            pass
    for f in d.glob("waiting-*.json"):
        waiting += alive(f.stem[len("waiting-"):])
    return running, waiting


def sys_stats() -> dict[str, Any]:
    """CPU·메모리 — 못 읽은 값은 None(그 항목은 안 그린다). 맥 기준이고 리눅스에서는 CPU 만 나온다."""
    out: dict[str, Any] = {"cpu": None, "ncpu": os.cpu_count() or None, "memUsed": None, "memLevel": None, "memTotal": None,
                           "swapUsed": None, "swapTotal": None, "heavy": heavy_counts()}
    try:                                   # 모든 프로세스의 %CPU 합 ÷ 코어 수 = 전체 중 몇 %
        out["cpu"] = sum(float(x) for x in _cmd_out(["ps", "-A", "-o", "%cpu="]).split()) / (out["ncpu"] or 1)
    except ValueError:
        pass
    m = re.search(r"free percentage:\s*(\d+)%", _cmd_out(["memory_pressure"]))
    if m:
        out["memUsed"] = 100.0 - float(m.group(1))
    lv = _cmd_out(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    if lv.isdigit():
        out["memLevel"] = int(lv)          # 1 정상 · 2 경고 · 4 위험(macOS 가 스스로 매긴다)
    t = _cmd_out(["sysctl", "-n", "hw.memsize"]).strip()
    if t.isdigit():
        out["memTotal"] = float(t)
    m = re.search(r"total = ([\d.]+)([MG]).*?used = ([\d.]+)([MG])", _cmd_out(["sysctl", "-n", "vm.swapusage"]))
    if m:
        unit = lambda u: 1 << 30 if u == "G" else 1 << 20
        out["swapTotal"] = float(m.group(1)) * unit(m.group(2))
        out["swapUsed"] = float(m.group(3)) * unit(m.group(4))
    return out


def _g(n: float) -> str:
    """바이트 → '21.3' / '36' (GB 단위, 소수 .0 은 뗀다)."""
    s = f"{n / (1 << 30):.1f}"
    return s[:-2] if s.endswith(".0") else s


def _gbar(pct: float) -> str:
    return "`" + _bar(max(0.0, min(100.0, pct))) + "`"


def cpu_line(cpu: "float | None", load: "float | None", ncpu: "int | None") -> str:
    """맥 전체 중 몇 % + 코어 몇 개 분량 + 코어보다 일이 많으면 '밀림 N배'(형 2026-10-06·11-06)."""
    if cpu is None or not ncpu:
        return ""
    pct = min(100, round(cpu))
    wait = (load or 0.0) / ncpu
    light = "🔴" if pct >= 90 or wait >= 2 else "🟡" if pct >= 70 or wait >= 1 else "🟢"
    return (f"CPU {light} {pct}% {_gbar(pct)} {ncpu}코어 중 {pct * ncpu / 100:.1f}개"
            + (f" · 밀림 {wait:.1f}배" if wait >= 1 else ""))


def mem_line(used: "float | None", level: "int | None", total: "float | None") -> str:
    """신호등은 macOS 가 스스로 매긴 압박 단계(모르면 사용률). 쓴 양 = 사용률 × 전체."""
    if used is None:
        return ""
    if level is None:
        light = "🔴" if used >= 90 else "🟡" if used >= 80 else "🟢"
    else:
        light = "🔴" if level >= 4 else "🟡" if level >= 2 else "🟢"
    amount = f"{_g(used / 100 * total)} / {_g(total)}GB ({round(used)}%)" if total else f"{round(used)}%"
    return f"메모리 {light} {amount} {_gbar(used)}"


def swap_line(used: "float | None", total: "float | None") -> str:
    """쓴/전체 비율 ≥50% 노랑 ≥80% 빨강, 1GB 미만이면 초록. 스왑이 없으면(전체 0) 줄을 뺀다."""
    if used is None or not total:
        return ""
    ratio = used / total * 100
    light = "🟢" if used < (1 << 30) else "🔴" if ratio >= 80 else "🟡" if ratio >= 50 else "🟢"
    return f"스왑 {light} {_g(used)} / {_g(total)}GB {_gbar(ratio)}"


def heavy_text(counts: "tuple[int, int] | None") -> str:
    if not counts or not (counts[0] or counts[1]):
        return ""
    return f"🧪 실행 {counts[0]}" + (f" · 대기 {counts[1]}" if counts[1] else "")


# ── 원격 박스(설정 statusBoxes: [{"name": "윈도우", "ssh": "win-wsl"}]) ── 형 2026-11-05
# 리눅스 박스의 CPU(1초 표본)·메모리·heavy-remote 컨테이너 수를 ssh 로 읽는다. #상태 갱신을 막지 않게 뒤에서 1분마다.
# 맥 박스(맥북, 형 2026-12-15)는 /proc/stat 이 없다 — ps 합계/코어 수 = CPU, vm_stat 의 active+wired+compressed = 메모리.
_MAC_BOX = ("n=$(sysctl -n hw.ncpu); c=$(ps -A -o %cpu= | awk '{s+=$1} END{print s+0}'); t=$(sysctl -n hw.memsize); "
            "u=$(vm_stat | awk '/page size of/{p=$8} /Pages active/{a=$3} /Pages wired/{w=$4} /occupied by compressor/{z=$5} END{print (a+w+z)*p}'); "
            "h=$(PATH=$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH docker ps -q --filter label=purpose=heavy-remote 2>/dev/null | wc -l); "
            "awk -v c=\"$c\" -v n=\"$n\" -v u=\"$u\" -v t=\"$t\" -v h=\"$h\" 'BEGIN{x=c/n; if(x>100)x=100; printf \"CPU=%.1f MEM=%.1f HEAVY=%d\\n\", x, u*100/t, h}'")
_BOX_SCRIPT = ("if [ ! -r /proc/stat ]; then " + _MAC_BOX + "; exit 0; fi; "
               "read -r _ a b c d e f g h _ < /proc/stat; sleep 1; read -r _ A B C D E F G H _ < /proc/stat; "
               "t=$(( (A+B+C+D+E+F+G+H) - (a+b+c+d+e+f+g+h) )); i=$(( (D+E) - (d+e) )); "
               "m=$(awk '/^MemTotal/{t=$2} /^MemAvailable/{a=$2} END{printf \"%.1f\", (t-a)*100/t}' /proc/meminfo); "
               "n=$(docker ps -q --filter label=purpose=heavy-remote 2>/dev/null | wc -l); "
               "awk -v t=$t -v i=$i -v m=$m -v n=$n 'BEGIN{printf \"CPU=%.1f MEM=%s HEAVY=%d\\n\", (t>0?(t-i)*100/t:0), m, n}'"
               # WSL 이면 윈도우 본체도 — 위 값은 WSL VM 몫(16GB·12코어)이라 게임 등 윈도우 쪽 부하가 안 보인다(형 2026-11-09).
               # CPU 는 작업 관리자와 같은 Processor Utility(부스트로 100 넘을 수 있음), 스왑 = 페이지 파일(MB)
               "; p=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe; [ -x $p ] && $p -NoProfile -NonInteractive "
               "-Command '$o=Get-CimInstance Win32_OperatingSystem; $c=(Get-CimInstance Win32_PerfFormattedData_Counters_ProcessorInformation"
               " | Where-Object {$_.Name -eq \"_Total\"}).PercentProcessorUtility; $f=Get-CimInstance Win32_PageFileUsage"
               " | Measure-Object AllocatedBaseSize,CurrentUsage -Sum; $n=(Get-CimInstance Win32_ComputerSystem).NumberOfLogicalProcessors;"
               # 가장 바쁜 프로세스(코어 하나=100) — 바쁠 때 #상태에 이름을 띄운다(형 2026-11-09 '낭비 경보': 켜 둔 에뮬이 93%)
               " $t=Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Where-Object {$_.Name -notmatch \"^(_Total|Idle)$\"}"
               " | Sort-Object PercentProcessorTime -Descending | Select-Object -First 1;"
               " \"WIN CPU=$c N=$n MT=$($o.TotalVisibleMemorySize) MF=$($o.FreePhysicalMemory) PT=$($f[0].Sum) PU=$($f[1].Sum) TOP=$($t.Name):$($t.PercentProcessorTime)\"'"
               " | tr -d '\\r'; true")
_BOX_TTL = 60.0
_BOX_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BOX_BUSY: set[str] = set()


def _box_probe(ssh: str) -> "str | None":
    try:
        # 접속 하나를 다시 쓴다(heavy-remote 와 같은 ControlPath) — 1분마다 새 ssh 를 열지 않게(형 2026-11-05)
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ControlMaster=auto",
                            "-o", "ControlPath=/tmp/hr-%C", "-o", "ControlPersist=300", ssh, _BOX_SCRIPT],
                           capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def parse_box(out: "str | None") -> "dict[str, Any] | None":
    m = re.search(r"CPU=([\d.]+)\s+MEM=([\d.]+)\s+HEAVY=(\d+)", out or "")
    if not m:
        return None
    v: dict[str, Any] = {"cpu": float(m.group(1)), "mem": float(m.group(2)), "heavy": int(m.group(3))}
    w = re.search(r"WIN CPU=([\d.]+) N=(\d+) MT=(\d+) MF=(\d+) PT=(\d*) PU=(\d*)", out or "")
    if w and int(w.group(3)):
        v["win"] = {"cpu": float(w.group(1)), "ncpu": int(w.group(2)),
                    "memTotal": int(w.group(3)) * 1024.0, "memFree": int(w.group(4)) * 1024.0,      # KB
                    "swapTotal": int(w.group(5) or 0) * float(1 << 20), "swapUsed": int(w.group(6) or 0) * float(1 << 20)}  # MB
        t = re.search(r"TOP=(\S+):(\d+)", out or "")
        if t:
            v["win"]["top"] = (t.group(1), float(t.group(2)))
    return v


BUSY_ALERT_PCT = 50.0      # 윈도우 전체가 이만큼 바쁘면 가장 바쁜 프로세스 이름을 띄운다


def _note_box_up(ssh: str) -> None:
    """붙었다는 사실만 marina 런타임의 접속 기록(<MARINA_HOME>/remote-health)에 남긴다 — 1분마다 보는 값이라
    기동이 '방금까지 붙던 박스'를 알고 순간 끊김에 맥으로 넘어가지 않는다(형 2026-11-05). 꺼짐 판정은 런타임이 직접 한다."""
    host = "ssh://" + ssh
    d = Path(os.environ.get("MARINA_HOME") or Path.home() / ".marina") / "remote-health"
    try:
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f".bot-{os.getpid()}.json"
        tmp.write_text(json.dumps({"ts": time.time(), "up": True}), encoding="utf-8")
        os.replace(tmp, d / (re.sub(r"[^A-Za-z0-9._-]+", "_", host) + ".json"))
    except OSError:
        pass


def _box_refresh(name: str, ssh: str) -> None:
    try:
        v = parse_box(_box_probe(ssh))
        _BOX_CACHE[ssh] = (time.time(), dict({"name": name, "up": True}, **v) if v else {"name": name, "up": False})
        if v:
            _note_box_up(ssh)
    finally:
        _BOX_BUSY.discard(ssh)


def box_stats(cfg: dict[str, Any], wait: bool = False) -> list[dict[str, Any]]:
    """설정된 박스마다 마지막으로 읽은 값. 1분 지난 것은 뒤에서 다시 읽는다(wait=True 면 기다린다 — 시험용)."""
    out = []
    for b in cfg.get("statusBoxes") or []:
        if not isinstance(b, dict) or not b.get("ssh"):
            continue
        name, ssh = str(b.get("name") or b["ssh"]), str(b["ssh"])
        got = _BOX_CACHE.get(ssh)
        if (not got or time.time() - got[0] > _BOX_TTL) and ssh not in _BOX_BUSY:
            _BOX_BUSY.add(ssh)
            if wait:
                _box_refresh(name, ssh)
            else:
                threading.Thread(target=_box_refresh, args=(name, ssh), name=f"box-{ssh}", daemon=True).start()
            got = _BOX_CACHE.get(ssh)
        if got and time.time() - got[0] <= _BOX_TTL * 3:     # 오래 쉬다 처음 그릴 때 묵은 값을 지금 값처럼 보이지 않는다(리뷰 I4)
            out.append(got[1])
    return out


def box_text(b: dict[str, Any]) -> str:
    if not b.get("up"):
        return f"{b.get('name')} 꺼짐"
    cpu = min(100, int(float(b.get("cpu") or 0) + 0.5))
    mem = int(float(b.get("mem") or 0) + 0.5)
    c = "🔴" if cpu >= 90 else "🟡" if cpu >= 70 else "🟢"
    m = "🔴" if mem >= 90 else "🟡" if mem >= 80 else "🟢"
    return f"{b.get('name')} CPU {c} {cpu}% · 메모리 {m} {mem}%" + (f" · 🧪 {b['heavy']}" if b.get("heavy") else "")


def box_lines(b: dict[str, Any]) -> list[str]:
    """윈도우 본체 값이 있으면 맥 섹션과 같은 꼴(제목 + CPU·메모리·스왑 바), 아래 작은 글씨로 WSL 값(형 2026-11-09).
    없으면(리눅스 박스·꺼짐·윈도우 줄 못 읽음) 옛 한 줄."""
    w = b.get("win") if b.get("up") else None
    if not w:
        return ["-# " + box_text(b)]
    total = w["memTotal"]
    used = (total - w["memFree"]) / total * 100
    rows = [cpu_line(min(100.0, w["cpu"]), None, w["ncpu"]), mem_line(used, None, total),
            swap_line(w["swapUsed"], w["swapTotal"])]
    wsl = box_text(dict(b, name="WSL"))
    top = w.get("top")
    if top and w["cpu"] >= BUSY_ALERT_PCT and w.get("ncpu"):
        rows.append(f"-# 🔥 가장 바쁜 것: {top[0]} {round(top[1] / w['ncpu'])}%")   # 코어 단위 → 전체 대비
    return [f"### 🪟 {b.get('name')}"] + [x for x in rows if x] + ["-# " + wsl]


def footer(snap: dict[str, Any]) -> str:
    """'### 🖥 맥'(CPU·메모리·스왑 줄 + 디스크·실행·시각 작은 글씨) → 원격 박스 줄 → '### 🔥 많이 쓰는 곳' 표(형 2026-11-06 "제대로").
    원격 박스는 자기 줄로 — 맥·윈도우가 섞이면 어느 기계 값인지 헷갈린다(형 2026-11-05)."""
    parts = [f"디스크 {snap.get('diskFree', 0) // (1 << 30)}GB 남음", heavy_text(snap.get("heavy")),
             f"<t:{int(time.time())}:R> 갱신"]
    mac = [cpu_line(snap.get("cpu"), snap.get("load"), snap.get("ncpu")),
           mem_line(snap.get("memUsed"), snap.get("memLevel"), snap.get("memTotal")),
           swap_line(snap.get("swapUsed"), snap.get("swapTotal"))]
    return "\n".join([f"### 🖥 {snap.get('hostName') or '맥'}"] + [x for x in mac if x] + ["-# " + " · ".join(p for p in parts if p)]
                     + [x for b in snap.get("boxes") or [] for x in box_lines(b)]
                     + ([snap["resources"]] if snap.get("resources") else []))


# ── Discord ─────────────────────────────────────────────────────────────────

def _dc(cfg: dict[str, Any]) -> ms.Discord:
    return ms.Discord(ms.read_token(cfg))


def _owner_channel(dc: ms.Discord, cfg: dict[str, Any], name: str, kind: int, position: int = 0, parent: str = "") -> str:
    """@everyone 은 막고 형·봇만 연다(만들 때 덮어쓰기 — 봇에 역할 관리 권한이 없어도 된다)."""
    guild = str(cfg["guildId"])
    if kind == 4:   # 빈 카테고리 = 숫자판: 보이기만(눌러도 접히기만 — 음성 채널은 서버 주인이 들어가졌다)
        owner = {"allow": str(ms._VIEW), "deny": "0"}
    else:           # #상태: 읽기만
        owner = {"allow": str(ms._VIEW | _HISTORY), "deny": str(_SEND)}
    bot = ms._TALK | (_MANAGE if kind == 4 else 0)
    ow = [{"id": guild, "type": 0, "allow": "0", "deny": str(ms._VIEW)},
          {"id": dc.me(), "type": 1, "allow": str(bot), "deny": "0"}]
    ow += [dict(owner, id=u, type=1) for u in owner_ids(cfg)]
    body = {"name": name, "type": kind, "position": position, "permission_overwrites": ow}
    if parent:
        body["parent_id"] = parent
    r = dc._req("POST", f"/guilds/{guild}/channels", body)
    return str(r["id"])


def board_snap(snap: dict[str, Any], codex: bool) -> dict[str, Any]:
    """판 하나가 그릴 스냅샷 — 방을 codex 여부로 거르고, 코덱스 판은 사용량을 그 계정의 rollout rate_limits 로 바꾼다(스펙 §7)."""
    rows = [r for r in snap["sessions"] if bool(r.get("codex")) == codex]
    out = dict(snap, sessions=rows, anyBusy=any(r["busy"] for r in rows))
    if codex:
        import marina_codex
        out.update(usage=marina_codex.rate_windows(ms.load_sessions(), marina_codex.codex_cfg(ms.load_config())["account"]),
                   accountUsage={}, loginExpiry={}, roleUsage=[], geminiUsage=[], agyClaudeUsage=[], geminiImages={})
    return out


def dashboard_tick(st: dict[str, Any], snap: dict[str, Any] | None = None, codex: bool = False) -> None:
    cfg = ms.load_config()
    key, parent = "dashboard", ""
    if codex:      # 코덱스 판 = chat-bot 카테고리 안의 #상태. 방을 한 번도 안 만들었으면(카테고리 id 없음) 할 일 없다
        import marina_codex
        parent = str(marina_codex.codex_cfg(cfg).get("categoryId") or "")
        if not parent:
            return
        key = "codexDashboard"
    dc = _dc(cfg)
    if not st:
        st.update(_load_state().get(key) or {})
    snap = board_snap(snap or snapshot(), codex)
    comps = render(snap)
    body = json.dumps(comps, ensure_ascii=False, sort_keys=True)
    if body == st.get("body") and st.get("messageId"):
        return
    msg = {"flags": COMPONENTS_V2, "components": comps + [_text(footer(snap))], "allowed_mentions": {"parse": []}}
    if st.get("messageId") and st.get("v") != 2:
        # 예전 글자 형식 메시지는 새 형식으로 고칠 수 없다 — 지우고 새로 올린다
        try:
            dc._req("DELETE", f"/channels/{st['channelId']}/messages/{st['messageId']}")
        except ms.SessionError:
            pass
        st.pop("messageId", None)
    for _ in range(2):
        if not st.get("channelId"):
            st.clear()
            st["channelId"] = _owner_channel(dc, cfg, DASHBOARD_NAME, 0, parent=parent)
            _save_section(key, dict(st))      # 다음 단계가 실패해도 채널을 또 만들지 않게(리뷰 M4)
        try:
            if st.get("messageId"):
                dc._req("PATCH", f"/channels/{st['channelId']}/messages/{st['messageId']}", msg)
            else:
                st["messageId"] = str(dc._req("POST", f"/channels/{st['channelId']}/messages", msg).get("id") or "")
            st.update(body=body, v=2)
            break
        except ms.DiscordError as exc:
            if exc.code != 404:
                raise
            # 메시지를 지웠으면 새로 올리고, 채널을 지웠으면 채널부터 다시 만든다
            if st.get("messageId"):
                st.pop("messageId", None)
                try:
                    dc._req("GET", f"/channels/{st['channelId']}")
                except ms.DiscordError as gone:
                    if gone.code != 404:      # 일시 오류로 채널을 새로 만들지 않는다(리뷰 M4)
                        raise
                    st.pop("channelId", None)
            else:
                st.pop("channelId", None)
    _save_section(key, dict(st))


def _meter_apply(dc: ms.Discord, cfg: dict[str, Any], meters: dict[str, dict[str, Any]], saved: dict[str, Any],
                 key: str, label: str, w: "dict[str, Any] | None", pos: int, name: "str | None" = None) -> None:
    """숫자판 하나(빈 카테고리 이름 `📊 라벨 N%`, name 을 주면 그 이름)를 맞춘다 — 클로드·코덱스 판이 같이 쓴다."""
    st = meters.setdefault(key, {})
    if not st:
        st.update(saved.get(key) or {})
    if st.get("channelId") and st.get("kind") != 4:
        # 예전 음성 숫자판(서버 주인은 눌러서 들어가졌다) — 지우고 카테고리로 다시 만든다
        try:
            dc._req("DELETE", f"/channels/{st['channelId']}")
        except ms.SessionError:
            pass
        st.clear()
    if w is None:
        return
    name = name or f"📊 {label} {round(float(w.get('usedPercent') or 0))}%"
    if st.get("channelId") and st.get("name") == name:
        return
    # 이름 변경은 10분 2회 제한 — 데몬을 연달아 재시작해도 넘지 않게 마지막 변경 시각을 저장해 둔다(리뷰 M5)
    if st.get("channelId") and time.time() - float(st.get("renamedAt") or 0) < WEEKLY_EVERY:
        return
    if st.get("channelId"):
        try:
            dc._req("PATCH", f"/channels/{st['channelId']}", {"name": name})
        except ms.DiscordError as exc:
            if exc.code not in (403, 404):     # 지워졌거나 봇이 못 만지게 됐다 → 새로 만든다
                raise
            _log(f"{key} meter {st.get('channelId')} gone/forbidden ({exc.code}), recreating")
            st.clear()
    if not st.get("channelId"):
        st.update(channelId=_owner_channel(dc, cfg, name, 4, pos), kind=4)
        _save_section(key, dict(st, name=name, renamedAt=time.time()))   # 다음 단계가 실패해도 또 만들지 않게
    st.update(name=name, renamedAt=time.time())
    _save_section(key, dict(st))


def _meter_drop(dc: ms.Discord, meters: dict[str, dict[str, Any]], saved: dict[str, Any], key: str) -> None:
    """더 안 쓰는 숫자판(합치기 전 5시간 칸)을 지운다. 이미 없으면 아무것도 안 한다."""
    cid = (meters.pop(key, None) or saved.get(key) or {}).get("channelId")
    if not cid:
        return
    try:
        dc._req("DELETE", f"/channels/{cid}")
    except ms.DiscordError as exc:
        if exc.code not in (403, 404):
            raise
    _save_section(key, {})


def _meter_pair(dc: ms.Discord, cfg: dict[str, Any], meters: dict[str, dict[str, Any]], saved: dict[str, Any],
                prefix: str, label: str, ws: "list[dict[str, Any]]", pos: int) -> None:
    """한 계정(엔진)의 5시간·주간을 한 칸으로 — `📊 라벨 주간 N% (5시간 M% ↻HH:MM)`(형 2026-12-08 "한칸인데 5시간 리셋 시간도 같이").
    리셋은 고정 시각 — 칸 이름은 10분 2회만 바뀌어 '몇 시간 후'는 금방 틀린다. 주간 창이 없으면 5시간 칸 하나."""
    by = {x.get("key"): x for x in ws}
    lab = f"{label} " if label else ""
    def pct(k: str) -> int:
        return round(float(by[k].get("usedPercent") or 0))
    five = ""
    if "fiveHour" in by:
        at = by["fiveHour"].get("resetsAt")
        five = f"5시간 {pct('fiveHour')}%" + (f" ↻{time.strftime('%H:%M', time.localtime(at))}" if isinstance(at, (int, float)) and at > 0 else "")
    # 칸은 계정당 `<prefix>weekly` 하나 — 주간 창이 잠깐 빠져도(파싱 실패) 같은 칸을 5시간으로 고쳐 쓴다(리뷰 I1)
    if "weekly" in by:
        _meter_apply(dc, cfg, meters, saved, f"{prefix}weekly", label, by["weekly"], pos,
                     f"📊 {lab}주간 {pct('weekly')}%" + (f" ({five})" if five else ""))
    elif five:
        _meter_apply(dc, cfg, meters, saved, f"{prefix}weekly", label, by["fiveHour"], pos, f"📊 {lab}{five}")
    else:
        return
    # 합치기 전 칸(5시간·코덱스 w<분> 창)은 지운다(리뷰 I2). 기본 계정은 접두사가 없어 'fiveHour' 만 — 다른 상태 키를 건드리지 않게
    stale = {f"{prefix}fiveHour"} | ({k for k in list(meters) + list(saved) if k.startswith(prefix)} - {f"{prefix}weekly"} if prefix else set())
    for k in sorted(stale):
        _meter_drop(dc, meters, saved, k)


def meter_tick(meters: dict[str, dict[str, Any]]) -> None:
    """사용량 숫자판 — 형만 보이는 빈 카테고리 이름에 5시간·주간 %."""
    cfg = ms.load_config()
    dc = _dc(cfg)
    others = account_usage()
    plan = [("", ms.account_label(ms.ACCOUNT_DEFAULT) if others else "", claude_usage())]      # 계정이 둘 이상이면 계정 글자를 붙인다
    plan += [(f"{n}:", ms.account_label(n), ws) for n, ws in sorted(others.items())]
    saved = _load_state()
    for pos, (prefix, label, ws) in enumerate(plan):
        _meter_pair(dc, cfg, meters, saved, prefix, label, ws, pos)


def codex_meter_tick(meters: dict[str, dict[str, Any]]) -> None:
    """코덱스 사용량 숫자판 — rollout 의 rate_limits 창마다 `📊 코덱스 주간 N%`. rollout 이 없으면(창 없음) 만들지 않는다."""
    import marina_codex
    cfg = ms.load_config()
    windows = marina_codex.rate_windows(ms.load_sessions(), marina_codex.codex_cfg(cfg)["account"])
    if not windows:
        return
    dc = _dc(cfg)
    saved = _load_state()
    _meter_pair(dc, cfg, meters, saved, "codex:", "코덱스", windows, 0)


def gemini_meter_tick(meters: dict[str, dict[str, Any]]) -> None:
    """제미나이 사용량 숫자판 — `📊 제미나이 주간 N%`. agy 가 없거나 창이 없으면 만들지 않는다."""
    import marina_gemini
    windows = marina_gemini.rate_windows()
    if not windows:
        return
    cfg = ms.load_config()
    dc = _dc(cfg)
    saved = _load_state()
    _meter_pair(dc, cfg, meters, saved, "gemini:", "제미나이", windows, 0)


def typing_tick(snap: dict[str, Any], ty: dict[str, float], now: float, agents: "set[str] | None" = None) -> None:
    # 뒤에서 서브에이전트가 도는 채널(agents)에도 켠다 — 채널만 봐선 멈춘 건지 도는 건지 몰랐다(형 2026-10-06).
    # snap 의 bg 는 안 쓴다: 끝난 에이전트가 5분 남고, 오래 떠 있는 셸·쉬는 팀원 목록에도 켜진다(리뷰 I1)
    busy = sorted({r["channelId"] for r in snap["sessions"] if r["busy"]} | (agents or set()))
    if not busy:
        return
    dc = _dc(ms.load_config())
    for ch in busy:
        if now - ty.get(ch, 0.0) >= TYPING_EVERY:
            ty[ch] = now
            try:
                dc._req("POST", f"/channels/{ch}/typing")
            except ms.SessionError:
                pass


# ── 🛑 정지 ─────────────────────────────────────────────────────────────────

def _session_transcript(rec: dict[str, Any]) -> Path | None:
    mod = ms.agent_mod(rec)
    if mod:                                    # 코덱스 방의 기록 = rollout, 제미나이 방 = transcript_full.jsonl
        try:
            return mod.rollout_of(rec)
        except OSError:                        # rollout 이 옮겨지거나 지워졌으면 기록 없음으로(#상태 전체를 깨뜨리지 않게)
            return None
    sid = str(rec.get("sessionId") or "")
    if sid:
        return ms.find_transcript(sid)
    d = ms.transcript_path(Path(str(rec.get("root") or "/nonexistent")), "x").parent
    hits = list(d.glob("*.jsonl")) if d.is_dir() else []
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def _allowed(rec: dict[str, Any], channel: str, user: str, dc: ms.Discord) -> bool:
    """허용 목록이 빈 채팅방은 역할로 보이는 사람이 곧 쓸 수 있는 사람이다. 봇 자신(미리 단 🛑)은 제외(리뷰 M8)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        allow = json.loads((sd / "access.json").read_text(encoding="utf-8"))["groups"][str(channel)].get("allowFrom") or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    return not (allow and str(user) not in [str(a) for a in allow]) and str(user) != dc.me()


def _words_line(text: str) -> str:
    """에이전트 마지막 말 → 첫 줄 한 줄 140자. 목록 기호·굵게·백틱은 풀고, 번역하지 않는다."""
    for ln in str(text).splitlines():
        ln = re.sub(r"^[\s>#*+\-•]+", "", ln).replace("**", "").replace("`", "")
        ln = " ".join(ln.split())
        if ln:
            return ln[:139] + "…" if len(ln) > 140 else ln
    return ""


_PANE_TAIL = re.compile(r"\s+(?:(\d+)m\s*)?\d+s\s*·.*$")


def _pane_now(text: str) -> str:
    """화면 상태 문구 끝의 '11m 30s · ↓ 194.7k tokens' 는 '· 11분' 으로 줄인다(초 단위만이면 뗀다)."""
    m = _PANE_TAIL.search(text)
    return text if not m else text[:m.start()] + (f" · {m.group(1)}분" if m.group(1) else "")


def _view_agents(tr: Path, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """[보기] 표시용 — 같은 에이전트는 한 번만. 화면 아래 팀 목록 줄('pane')은 기록의 에이전트와 같은 이름·같은 역할·같은 설명이면
    그 항목에 합친다(항목의 "now" = 화면 상태 문구) — 같은 역할이 여럿이면 순서대로 짝짓는다. 짝이 없는 줄만 남는다.
    개수 판정(live_tasks 를 쓰는 #상태·restart_blockers)은 이 목록을 안 쓴다 — 표시만 합친다."""
    def norm(x: str) -> str:
        return " ".join(str(x).split())
    recs = [t for t in tasks if not t.get("pane") and t["kind"] == "agent"]
    for t in recs:
        try:
            meta = json.loads((tr.parent / tr.stem / "subagents" / f"agent-{t['id']}.meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        t["name"] = str(t.get("name") or meta.get("name") or "")
        t["role"] = str(t.get("role") or meta.get("customAgentType") or meta.get("agentType") or "")
    free = list(recs)
    out = []
    for t in tasks:
        if not t.get("pane"):
            out.append(t)
            continue
        pair = next((r for r in free if r["name"] == t["id"]), None) or next((r for r in free if norm(r["desc"]) == norm(t["desc"])), None) \
            or next((r for r in free if r["role"] == t["id"]), None)      # 이름 → 설명 → 역할 — 같은 역할이 여럿일 때 엉뚱한 항목에 붙는 걸 줄인다
        if pair:
            free.remove(pair)
            pair["now"] = t["desc"]
        else:
            out.append(t)
    return out


def view(channel: str, user: str) -> str:
    """[보기]: 뒤에서 도는 셸의 출력 끝·에이전트의 마지막 말. 응답은 공개(#상태 채널을 보는 사람 누구나 — bot.ts 가 deferReply 를 공개로 한다).
    명령 원문은 안 보낸다(설명만)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    if not _allowed(rec, channel, user, _dc(ms.load_config())):
        return "볼 권한이 없어"
    tr = _session_transcript(rec)
    tasks = _view_agents(tr, live_tasks(rec)) if tr else []
    if not tasks or not tr:
        return "지금 뒤에서 도는 일은 없어"
    parts = []
    budget = max(120, 1800 // len(tasks))
    titles = [_clean(t["id"] if t.get("pane") else (t["desc"] or t["id"])).strip()[:80] for t in tasks]
    for t, title in zip(tasks[:12], titles):
        if t["kind"] == "agent" and titles.count(title) > 1:
            title += " #" + _agent_tag(t["id"], str(t.get("name") or ""))      # 같은 설명으로 둘 띄움 — 진행 줄과 같은 꼬리표
        head = f"{'⏳' if t['kind'] == 'shell' else '🤖'} **{title}**"
        room = max(40, budget - len(head) - 12)
        if t["kind"] == "agent" and not t.get("pane") and t.get("now"):
            room = max(40, room - len(f"\n지금: {_clean(_pane_now(t['now']))}"))      # 지금: 줄도 예산에 넣는다
        if t["kind"] == "shell":
            p = _task_output(tr, t["id"])
            try:
                tail = _clean(p.read_bytes()[-4000:].decode("utf-8", "replace")) if p else ""
            except OSError:
                tail = ""
            body = "\n".join(tail.rstrip().splitlines()[-8:])[-room:].replace("```", "ʼʼʼ")
            parts.append(head + ("\n```\n" + body + "\n```" if body else "\n-# 출력 없음"))
        elif t.get("pane"):
            parts.append(head + (f"\n지금: {_clean(_pane_now(t['desc']))}" if t["desc"] else "\n-# 아직 말 없음"))
        else:
            words = _clean(_words_line(_agent_last_words(tr, t["id"])))[:room]
            now = f"\n지금: {_clean(_pane_now(t['now']))}" if t.get("now") else ""
            parts.append(head + now + ("\n" + words if words else ("" if now else "\n-# 아직 말 없음")))
    if len(parts) == len(tasks) and len("\n".join(parts)) <= 1900:
        return "\n".join(parts)
    out, shown, cap = "", 0, 1900 - 16          # 16 = 맨 끝 "… 외 N개" 줄 자리
    for part in parts:                 # 조각 단위로 자른다 — 코드 펜스가 중간에 끊기지 않게(리뷰 M2)
        if len(out) + len(part) + 1 > cap:
            break
        out += ("\n" if out else "") + part
        shown += 1
    if not out:
        out, shown = parts[0][:cap], 1
    return out + f"\n… 외 {len(tasks) - shown}개"


def interrupt(channel: str, user: str, message: str) -> str:
    """🛑 → 그 세션에 Esc. 대상 지시 = 기록의 마지막 메시지(누른 메시지가 스레드 상태 줄·옛 메시지여도, 리뷰 I3).
    진행 훅과 같은 잠금 안에서 한다 — 떼자마자 진행 훅이 다시 달거나, 두 번 눌려 Esc 가 두 번 가지 않게(리뷰 I2·I4)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    dc = _dc(ms.load_config())
    if not _allowed(rec, channel, user, dc):
        return "멈출 권한이 없어"
    lockf = ms._wait_lock(sd / "activity.lock", timeout=3.0)
    try:
        alive, busy = _room_busy(rec)
        if not busy and not (sd / "question.json").exists():     # 질문 기다리는 중에도 멈출 수 있게
            return "지금 쉬고 있어"
        tr = _session_transcript(rec)
        ids = ms.inbound_messages(tr, ms.room_chans(rec)) if tr else []
        mid = ids[-1] if ids else ""
        mark = sd / "interrupted"
        try:
            last_mid, last_at = mark.read_text().split()
            if last_mid == mid and time.time() - float(last_at) < 10:
                return "이미 멈췄어"
        except (OSError, ValueError):
            pass
        ms.tmux_leave_mode(str(rec["tmux"]))        # 보기 모드면 Esc 가 보기 모드만 끈다
        ms._tmux("send-keys", "-t", str(rec["tmux"]), "Escape")
        if sd.is_dir():
            mark.write_text(f"{mid} {time.time()}\n")
        # Esc 로 끝난 턴엔 Stop 훅이 안 돈다 — 턴 끝과 같은 정리(달아 둔 표시 전부 떼기·끝 표시 전진)를 여기서(리뷰 B-I2)
        # 멈춤 표시를 달 채널 — 스레드 지시였으면 그 스레드(_clear_locked 가 장부를 비우기 전에 읽는다)
        och = str((ms._activity_state(sd).get("chans") or {}).get(mid) or channel) if mid else str(channel)
        ms._clear_locked(rec, sd, dc, ids)
        clear_perms(sd, str(channel))                 # 기다리던 권한 요청 버튼도
        if (sd / "question.json").exists():          # 질문 중에 멈췄으면 그 질문 메시지도 정리
            import marina_discord_ask
            marina_discord_ask.done(sd, str(channel), "멈춤")
        if mid:
            try:
                dc.add_reaction(och, mid, "⏹️")
            except ms.SessionError:
                pass
    finally:
        if lockf:
            lockf.close()
    mark_dirty()
    return "멈췄어"


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _clean(text: str) -> str:
    """Discord 로 내보내는 셸 출력: 제어문자 제거 + 흔한 비밀 모양 가리기(리뷰 I7)."""
    return ms.clean_output(text)
_DIM = re.compile(r"\x1b\[2m.*?(?:\x1b\[(?:22|0)?m|$)")


def _input_empty_text(line: str) -> bool:
    """입력창 줄(❯)이 비었나. 흐린 글씨(다음 입력 추천)는 빈 것으로 본다. '❯ 1. Yes' 같은 선택·권한 창은 아니다."""
    t = _ANSI.sub("", _DIM.sub("", line))
    i = t.find("❯")
    return i >= 0 and not t[i + 1:].strip()


def _input_empty(tmux: str) -> bool:
    lines = (ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or "").rstrip().splitlines()
    box = [ln for ln in lines if "❯" in _ANSI.sub("", ln)]
    return bool(box) and _input_empty_text(box[-1])


_GHOST = re.compile(r"❯[\s\xa0]*\x1b\[2m(.*?)(?:\x1b\[(?:22|0)?m|$)")
SAY_PREFIX = "marina-say:"
SUGGEST_MARK = "[Discord 추천 버튼] "


def ghost_text(line: str) -> str:
    """입력창의 흐린 글씨(ESC[2m) = Claude Code 의 다음 입력 추천(실측). 흐리지 않은 글은 쓰던 초안이라 아니다."""
    m = _GHOST.search(line)
    return _ANSI.sub("", m.group(1)).strip() if m else ""


def run_suggest(tmux: str, channel: str, msg: str, settle: float = 6.0, started: float | None = None) -> None:
    """턴 끝: 추천이 뜰 틈을 두고 입력창을 읽어, 있으면 마지막 답장에 [▶ 추천] 버튼을 단다.
    그 사이 새 지시가 와서 지웠으면(suggest-cleared-at) 단 것을 되돌린다(리뷰 I4)."""
    started = time.time() if started is None else started
    time.sleep(settle)
    if not ms.tmux_alive(tmux):
        return
    lines = (ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or "").rstrip().splitlines()
    box = [ln for ln in lines if "❯" in _ANSI.sub("", ln)]
    text = ghost_text(box[-1]) if box else ""
    rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(channel)), None)
    if not text or not rec or not rec.get("stateDir"):
        return
    sd = Path(str(rec["stateDir"]))
    def cleared() -> bool:
        try:
            return float((sd / "suggest-cleared-at").read_text()) > started
        except (OSError, ValueError):
            return False
    if cleared() or _pane_busy(tmux)[1]:
        return
    dc = _dc(ms.load_config())
    try:
        dc._req("PATCH", f"/channels/{channel}/messages/{msg}", {"components": [{"type": 1, "components": [
            {"type": 2, "style": 1, "label": ("▶ " + text)[:80], "custom_id": SAY_PREFIX + str(channel)}]}]})
    except ms.SessionError:
        return
    ms._write_json(sd / "suggest.json", {"text": text, "msg": str(msg)})
    if cleared():
        ms.clear_suggest(sd, str(channel), dc)


def _spawn_type(tmux: str, text: str, channel: str, mid: str, button: str = "") -> None:
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "type", tmux, text, channel, mid, button],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


SLEEPING_TEXT = "이 방은 잠들어 있어 — 글을 쓰면 깨어나"


def _term_rec(channel: str) -> "dict[str, Any] | None":
    """터미널을 요청한 개발 세션 기록 — 모르는 채널(지워진 방)·채팅 세션이면 None(ask_terminal 은 개발 세션 전용)."""
    rec = next((x for x in ms.load_sessions() if channel and str(x.get("channelId")) == channel), None)
    return None if not rec or rec.get("kind") in ms.CHAT_KINDS else rec


def notify_term_done(token: str, data: dict) -> None:
    """ask_terminal 로 넘긴 명령이 끝났다 — 켜진 세션엔 **내용 없는** 고정 문구만 입력창에(턴 중이면 기다렸다 친다), 꺼진 방은 깨우지 않고
    채널에 조용한 한 줄. 화면은 사람이 페이지에서 넘길 때만 간다(share_term_screen). 채널 POST 가 429 아닌 4xx 로 실패하면 다시 해도 같으니 닫는다."""
    channel = str(data.get("channel") or "")
    rec = _term_rec(channel)
    if not rec:
        return
    if ms.tmux_alive(str(rec.get("tmux") or "")):
        _spawn_type(str(rec["tmux"]), TERM_DONE_TEXT, channel, "")
        return
    try:
        _dc(ms.load_config())._req("POST", f"/channels/{channel}/messages",
                                   {"content": TERM_DONE_LINE, "flags": 4096, "allowed_mentions": {"parse": []}})
    except ms.DiscordError as exc:
        if exc.code == 429 or exc.code >= 500:
            raise
        _log(f"term done: 꺼진 방 알림을 못 올려 닫음({exc.code})")


def share_term_screen(token: str) -> dict[str, Any]:
    """페이지의 [화면 끝 40줄을 세션에 넘기기] — 호출 쪽(서버)이 쿠키 주인·Origin 을 이미 확인했다.
    끝 40줄을 `[보기]` 와 같은 비밀 가림으로 <상태 폴더>/term-last-<tmux id>.txt(0600)에 쓰고 세션에 두 번째 고정 문구를 친다.
    돌려줌: {"ok": True} | {"ok": False, "reason": "asleep"(세션 꺼짐) | "failed"}."""
    import marina_termbridge as tb
    data = tb._load(token) or {}
    rec = _term_rec(str(data.get("channel") or ""))
    if not rec or not rec.get("stateDir"):
        return {"ok": False, "reason": "failed"}
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return {"ok": False, "reason": "asleep"}
    dest = Path(str(rec["stateDir"])) / f"term-last-{str(data['tmux']).removeprefix('term-')}.txt"
    if not _TERM_PATH_RE.fullmatch(str(dest)):          # 허용 밖 문자가 든 경로는 입력창에 치지 않는다
        return {"ok": False, "reason": "failed"}
    if not tb.save_tail(token, dest, clean=ms.clean_output):
        return {"ok": False, "reason": "failed"}
    _spawn_type(str(rec["tmux"]), f"{TERM_SHARE_PRE}{dest}{TERM_SHARE_POST}", str(data["channel"]), "")
    return {"ok": True}


def say(channel: str, user: str, message: str = "") -> str:
    """[▶ 추천] 누름: 한 번만. 허용 명령은 그대로, 글은 '[Discord 추천 버튼]' 을 붙여 입력창에(답은 Discord 로 — 규칙).
    누른 버튼이 지금 추천의 메시지가 아니면(남은 옛 버튼) 치지 않고 그 버튼을 뗀다(리뷰 I3)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    dc = _dc(ms.load_config())
    if not _allowed(rec, channel, user, dc):
        return "누를 권한이 없어"
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return SLEEPING_TEXT
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        sug = json.loads((sd / "suggest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sug = {}
    if message and str(sug.get("msg") or "") != str(message):
        try:
            dc._req("PATCH", f"/channels/{channel}/messages/{message}", {"components": []})
        except ms.SessionError:
            pass
        return "지난 추천이라 뗐어" if sug else "지금 누를 추천이 없어"
    claim = sd / f"suggest.json.{os.getpid()}.{time.time_ns()}"
    try:
        os.rename(sd / "suggest.json", claim)      # 먼저 가져간 쪽만 친다 — 두 번 눌러도 한 번(리뷰 I5)
    except OSError:
        return "지금 누를 추천이 없어"
    try:
        sug = json.loads(claim.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sug = {}
    finally:
        claim.unlink(missing_ok=True)
    text = str(sug.get("text") or "")
    # 누른 게 채널에 남게 — 버튼을 '✓ 보냄: …' 회색(못 누름)으로 바꾼다(실사용: 비밀 답장만 떠서 뭘 보냈는지 몰랐다)
    try:
        dc._req("PATCH", f"/channels/{channel}/messages/{sug.get('msg')}", {"components": [{"type": 1, "components": [
            {"type": 2, "style": 2, "label": ("✓ 보냄: " + text)[:80], "custom_id": "marina-said", "disabled": True}]}]} if text
            else {"components": []})
    except ms.SessionError:
        pass
    if not text:
        return "지금 누를 추천이 없어"
    # 봇 답장엔 진행 반응을 달지 않는다(✅ 없음 결정과 맞춤, 리뷰 M5)
    _spawn_type(str(rec.get("tmux") or ""), text if ms.slash_allowed(text) else SUGGEST_MARK + text, str(channel), "",
                str(sug.get("msg") or ""))
    return "입력할게"


SLASH_MARK = "[Discord 슬래시] "
SLASH_COMMANDS = [   # 길드 명령(봇이 켜질 때 등록). 스킬 이름은 자동완성으로
    {"name": "compact", "description": "이 채널 세션 대화 압축(쉬는 순간 입력)", "type": 1},
    {"name": "model", "description": "모델 바꾸기", "type": 1, "options": [
        {"type": 3, "name": "name", "description": "opus · sonnet · haiku · fable …", "required": True, "autocomplete": True}]},
    {"name": "effort", "description": "생각 깊이 바꾸기", "type": 1, "options": [
        {"type": 3, "name": "level", "description": "단계", "required": True,
         "choices": [{"name": x, "value": x} for x in ("low", "medium", "high", "xhigh", "max")]}]},
    {"name": "stop", "description": "이 채널 세션 작업 멈춤(Esc)", "type": 1},
    {"name": "skill", "description": "스킬·명령 실행", "type": 1, "options": [
        {"type": 3, "name": "name", "description": "스킬 이름", "required": True, "autocomplete": True},
        {"type": 3, "name": "args", "description": "덧붙일 말", "required": False}]},
]
MODELS = ("opus", "sonnet", "haiku", "fable", "opusplan", "default")


def _claude_home() -> Path:
    return Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")


def list_skills(rec: dict[str, Any], query: str = "") -> list[str]:
    """그 세션에서 쓸 수 있는 스킬·명령 이름(사용자 · 설치된 플러그인 · 프로젝트). 자동완성 최대 25개."""
    home = _claude_home()
    names: set[str] = set()
    def scan(base: Path, prefix: str = "") -> None:
        for d in (base / "skills").glob("*/SKILL.md"):
            names.add(prefix + d.parent.name)
        for f in (base / "commands").glob("*.md"):
            names.add(prefix + f.stem)
    scan(home)
    try:
        installed = json.loads((home / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        installed = {}
    for key, entries in installed.items():
        for e in entries if isinstance(entries, list) else []:
            if isinstance(e, dict) and e.get("installPath"):
                scan(Path(str(e["installPath"])), str(key).split("@", 1)[0] + ":")
    root = Path(str(rec.get("root") or "/nonexistent"))
    scan(root / ".claude")
    q = query.strip().lower()
    hits = sorted(n for n in names if q in n.lower())
    return sorted(hits, key=lambda n: (not n.lower().startswith(q), n))[:25]


def slash_commands() -> list[dict[str, Any]]:
    """등록할 길드 명령 — /account 선택지는 지금 있는 계정(새 토큰을 넣으면 봇이 다시 뜰 때 반영)."""
    return SLASH_COMMANDS + [{"name": "account", "description": "이 방 구독 계정 바꾸기(쉬는 순간 같은 대화로 다시 띄움)", "type": 1,
                              "options": [{"type": 3, "name": "name", "description": "계정", "required": True,
                                           "choices": [{"name": ms.account_label(n), "value": n} for n in ms.accounts()]},
                                          {"type": 3, "name": "args", "description": "어디에", "required": False,
                                           "choices": [{"name": "이 방", "value": "room"},
                                                       {"name": "이 프로젝트 전체(따로 안 정한 방이 다음에 뜰 때)", "value": "project"},
                                                       {"name": "기본값(따로 안 정한 방이 다음에 뜰 때)", "value": "default"}]}]}]


def _spawn_account_restart(ref: str) -> None:
    """계정 바꿈 재시작을 뒤에서 — 진행 중 턴만 최대 3분 기다리고 나머지는 강제(account_switch_restart)."""
    log = ms.marina_home() / "account-restart.log"
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "restart", ref, "--account-switch"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def account_cmd(rec: dict[str, Any], name: str, scope: str = "") -> str:
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        if scope == "project":
            ms.set_project_account(str(rec.get("project") or ""), name)
            return (f"🔑 {rec.get('project')} 프로젝트 계정 = {ms.account_label(name)} — 따로 정하지 않은 방이 다음에 뜰 때부터"
                    "(지금 떠 있는 방은 그대로, 바로 바꾸려면 그 방에서 /account)")
        if scope == "default":
            ms.set_default_account(name)
            return f"🔑 기본 계정 = {ms.account_label(name)} — 따로 정하지 않은 방이 다음에 깨어날 때부터(지금 떠 있는 방은 그대로)"
        ms.set_account(sd, name)
    except ms.SessionError as exc:
        return str(exc)
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return f"🔑 이 방 계정 = {ms.account_label(name)} — 다음에 깨어날 때 {ms.account_label(name)} 로 떠"
    if ms.running_account(sd) == name:
        return f"🔑 이 방은 이미 {ms.account_label(name)} 로 떠 있어"
    if restart_status():
        return (f"🔑 이 방 계정 = {ms.account_label(name)} — 그런데 다른 재시작 대기가 돌고 있어 지금은 못 걸어. "
                "그게 끝난 뒤 /account 를 한 번 더 쳐 줘(아니면 다음에 깨어날 때 바뀐다)")
    _spawn_account_restart(f"{rec.get('project')}/{rec.get('task')}")
    return (f"🔑 이 방 계정 = {ms.account_label(name)} — 지금 턴이 끝나길 최대 3분만 기다리고(셸·대기·에이전트는 안 기다려) 같은 대화로 다시 띄울게. "
            "바꾼 뒤 첫 턴은 캐시가 없어 문맥을 한 번 다시 읽어")


def slash(channel: str, user: str, name: str, value: str = "", args: str = "", message: str = "") -> str:
    """Discord 슬래시 명령. 기본 명령은 쉬는 순간 입력창에 그대로, 스킬은 '[Discord 슬래시]' 를 붙여(Claude 가 Skill 도구로)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or rec.get("kind") in ms.CHAT_KINDS:
        return "이 채널은 세션 명령을 안 받아"
    if not _allowed(rec, channel, user, _dc(ms.load_config())):
        return "쓸 권한이 없어"
    if name == "account":
        if args.strip() in ("default", "project") and str(user) not in owner_ids(ms.load_config()):
            return "기본·프로젝트 계정은 형만 바꿀 수 있어"
        return account_cmd(rec, value.strip(), args.strip())
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return SLEEPING_TEXT
    if name == "stop":
        return interrupt(channel, user, "")
    if name == "skill":
        if value not in list_skills(rec, value):
            return f"없는 스킬이야: {value}"
        text = (SLASH_MARK + f"/{value} " + " ".join(args.split())[:1500]).strip()
    else:
        text = f"/{name}" + (f" {value.strip()}" if value.strip() else "")
        if not ms.slash_allowed(text):
            return "그 값은 못 넣어"
    # 보낸 명령을 채널에 남긴다 — 그 메시지에 ⚙️/🗜️ → 입력·실행 끝나면 ✅, 못 하면 ⚠️(실사용: 보냈는지 몰랐다)
    shown = text[len(SLASH_MARK):] if text.startswith(SLASH_MARK) else text
    mid = message                        # 봇이 공개로 남긴 명령 응답 — 거기에 ⚙️ → ✅/⚠️
    if not mid:
        try:
            mid = str(_dc(ms.load_config())._req("POST", f"/channels/{channel}/messages", {
                "content": f"⌨️ `{shown[:300]}` — 쉬는 순간 입력할게", "allowed_mentions": {"parse": []}}).get("id") or "")
        except ms.SessionError:
            mid = ""
    _spawn_type(str(rec.get("tmux") or ""), text, str(channel), mid)
    return f"⌨️ `{shown[:300]}` — 쉬는 순간 입력할게"


_YES = re.compile(r"^\s*❯\s*1\.\s*Yes\s*$")
_NO = re.compile(r"^\s*[23]\.\s*No\s*$")
PANE_PERM_TTL = 600.0
_COUNTDOWN = re.compile(r"\bin \d+:\d{2}\b")


def _cut_side_panel(lines: "list[str]") -> "list[str]":
    """오른쪽 패널(diff 등)이 열려 있으면 줄마다 같은 화면 칸에 '│' 가 서고 그 뒤에 패널 글자가 붙는다 — 그 칸부터 뗀다.
    칸은 글자 수가 아니라 화면 폭으로 센다(한글은 두 칸). 줄 절반 넘게 같은 칸(20칸 뒤)에 │ 가 있어야 패널로 본다(실사용 11-23)."""
    def cols(l: str) -> "list[tuple[int, int]]":
        out, w = [], 0
        for i, c in enumerate(l):
            if c == "│":
                out.append((w, i))
            w += 2 if unicodedata.east_asian_width(c) in "WF" else 1
        return out
    per = [cols(l) for l in lines]
    seen: dict[int, int] = {}
    for p in per:
        for w in {w for w, _ in p if w >= 20}:
            seen[w] = seen.get(w, 0) + 1
    filled = sum(1 for l in lines if l.strip())
    col = min((w for w, n in seen.items() if n * 2 > filled), default=-1)
    if col < 0:
        return lines
    return [next((l[:i] for w, i in p if w == col), l) for l, p in zip(lines, per)]


def _pane_prompt(name: str) -> "tuple[str, list[str], str, bool] | None | bool":
    """화면 아래 권한 창 → (서명, 머리말, 명령 앞부분, 누를 수 있나). 창이 없으면 None, 화면을 못 읽으면 False(판단 보류 — 리뷰 I7).
    머리말 = 질문 위로 구분선(─)까지의 설명 줄. 서명은 머리말~선택지 끝까지(다른 창·다른 선택지면 달라진다).
    누를 수 있음 = 1번이 정확히 '❯ 1. Yes', 끝이 'No' 인 2·3지선다 — 그 밖의 창(폴더 신뢰 등)엔 Enter 를 안 친다(리뷰 C1)."""
    if not name or not ms.tmux_alive(name):
        return None
    r = ms._tmux("capture-pane", "-p", "-t", f"={name}:")
    if r.returncode != 0:
        return False
    # 줄 끝 테두리(│)는 떼고 본다 — heredoc 경고 창은 줄마다 붙어 점선이 제목에 나오고 '2. No │' 라 버튼도 안 달렸다(실사용 11-19)
    lines = [l.rstrip().rstrip("│").rstrip() for l in _cut_side_panel((r.stdout or "").rstrip().splitlines()[-20:])]
    q = max((i for i, l in enumerate(lines) if "Do you want to " in l), default=-1)
    if q < 0 or not any(_PERM.match(l) for l in lines[q:]):
        return None
    head: list[str] = []
    expl: list[str] = []
    cmd = ""
    top = q
    # 점선(╌) 아래 '│ ' 줄은 명령이 아니라 경고 설명이다 — 점선 위가 명령 상자
    dash = next((i for i in range(q - 1, max(-1, q - 16), -1)
                 if lines[i].strip() and set(lines[i].strip()) <= set("╌┄")), -1)
    for i in range(q - 1, max(-1, q - 16), -1):
        t = lines[i].strip()
        top = i
        if t and set(t) <= set("─━"):
            break
        if t.startswith("│") and dash >= 0 and i > dash:
            if t.lstrip("│ ").strip():
                expl.append(t.lstrip("│ ").strip())
            continue
        if t.startswith("│"):
            cmd = t.lstrip("│ ").strip() or cmd       # 위로 올라가며 — 마지막에 남는 게 첫 줄
            continue
        if not t or set(t) <= set("╌┄-") or "automatically block this request" in t:      # 초읽기 줄 — 설명이 아니다
            continue
        head.append(t[:100])
    opts = [l for l in lines[q + 1:] if re.match(r"^\s*(❯\s*)?\d+\.", l)]
    # 2지선다(Yes/No) 또는 3지선다(Yes / Yes, and don't ask again… / No) — 어느 쪽이든 1번 평범한 Yes 에서 Enter = 이번 한 번
    ok = len(opts) in (2, 3) and bool(_YES.match(opts[0])) and bool(_NO.match(opts[-1]))
    # 초읽기(… block this request in 0:55)는 매초 바뀐다 — 서명에 넣으면 카드를 계속 새로 올리고 버튼도 안 먹는다(실사용 10-30)
    stable = [_COUNTDOWN.sub("", l) for l in lines[top:]]
    sig = hashlib.sha1("\n".join(stable).encode("utf-8", "replace")).hexdigest()[:16]
    shown = list(reversed(head))[-3:] + ([" ".join(reversed(expl))[:200]] if expl else [])
    return sig, shown, _clean(cmd)[:80], ok


def _perm_entries(sd: Path) -> "list[tuple[Path, dict[str, Any]]]":
    out = []
    for f in sd.glob("perm-*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out.append((f, d))
    return out


def _pane_perm_close(f: Path, d: dict[str, Any], channel: str, note: str) -> None:
    for x in (f, f.with_suffix(".answer")):
        try:
            x.unlink()
        except OSError:
            pass
    if d.get("msg"):
        try:
            _dc(ms.load_config())._req("PATCH", f"/channels/{channel}/messages/{d['msg']}",
                                       {"content": str(d.get("title") or "🔐 권한 요청") + f"\n-# {note}", "components": []})
        except ms.SessionError:
            pass


def pane_perm_tick(names: "set[str] | None" = None) -> None:
    """터미널 권한 창(서브에이전트 것은 훅 버튼이 안 온다) → 채널에 [허용][거부]. 풀리면 버튼을 거둔다(실사용 2026-10-04)."""
    for rec in ms.load_sessions():
        try:
            _pane_perm_one(rec, names)
        except Exception as exc:                      # 한 세션 오류가 나머지를 막지 않게(리뷰 I9)
            _log(f"pane_perm {rec.get('tmux')}: {exc!r}")


def _pane_perm_one(rec: dict[str, Any], names: "set[str] | None") -> None:
    name, ch = str(rec.get("tmux") or ""), str(rec.get("channelId") or "")
    if not ch or not rec.get("stateDir") or (names is not None and name not in names):
        return
    sd = Path(str(rec["stateDir"]))
    got = _pane_prompt(name)
    if got is False:
        return
    entries = _perm_entries(sd)
    mine = [(f, d) for f, d in entries if d.get("pane")]
    same = [(f, d) for f, d in mine if got and d.get("sig") == got[0] and d.get("msg")]
    if same:
        _pane_perm_nudge(rec, *same[0])
        return
    for f, d in mine:
        _pane_perm_close(f, d, ch, "터미널에서 처리됨" if not got else "창이 바뀜")
    if not got or any(not d.get("pane") for _, d in entries):     # 훅이 이미 버튼을 올린 요청(본 세션)
        return
    sig, head, cmd, ok = got
    token = uuid.uuid4().hex[:12]
    title = "🔐 **권한 창에서 멈춤** — " + (" · ".join(head) or "터미널 확인 필요") + (f"\n`{cmd}`" if cmd else "")
    tail = ("\n-# 누르면 터미널에 Yes(Enter)/취소(Esc)를 대신 쳐" if ok
            else "\n-# 평범한 Yes/No 창이 아니라 버튼을 안 달았어 — 터미널에서 골라 줘")
    body: dict[str, Any] = {"content": title + tail, "allowed_mentions": {"parse": []}}
    if ok:
        body["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 3, "label": "한 번만 허용", "custom_id": f"mperm:a:{ch}:{token}"},
            {"type": 2, "style": 4, "label": "거부", "custom_id": f"mperm:d:{ch}:{token}"}]}]
    try:
        msg = str(_dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body).get("id") or "")
    except ms.SessionError:
        return                                        # 파일을 안 남겨 다음 판에 다시 올린다(리뷰 I6)
    if msg:
        ms._write_json(sd / f"perm-{token}.json", {"token": token, "msg": msg, "pane": True, "sig": sig, "ok": ok,
                                                    "title": title, "at": time.time()})


PANE_PERM_NUDGE = 600.0     # 권한 창이 이만큼 안 풀리면 형을 한 번 부른다 — 카드만으론 몇 시간 몰랐다(실사용 11-19)


def _pane_perm_nudge(rec: dict[str, Any], f: Path, d: dict[str, Any]) -> None:
    if d.get("nudged") or time.time() - float(d.get("at") or 0) < PANE_PERM_NUDGE:
        return
    pc = (ms.load_config().get("projects") or {}).get(str(rec.get("project") or "")) or {}
    users = [str(u) for u in (pc.get("allow") or []) if str(u)] if isinstance(pc, dict) else []
    ch = str(rec.get("channelId") or "")
    mins = int((time.time() - float(d.get("at") or 0)) // 60)
    body = {"content": " ".join(f"<@{u}>" for u in users) + f" 🔐 {mins}분째 권한 창에서 멈춰 있어 — 위 카드 버튼이나 터미널에서 풀어 줘",
            "allowed_mentions": {"parse": [], "users": users}}
    try:
        _dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body)
    except ms.SessionError:
        return                                        # 다음 판에 다시
    ms._write_json(f, dict(d, nudged=True))


PANE_ASK_GRACE = 45.0       # 질문 훅이 카드를 올릴 틈 — 그 뒤에도 없으면 봇이 대신 올린다
PANE_MENU_ALERT = 180.0     # 모르는 선택창은 사람이 터미널을 보고 있을 수 있어 좀 더 기다린 뒤 알린다
_MENU_MARK = re.compile(r"Enter to (select|confirm)|Esc to cancel")
_MENU_SEEN: dict[str, dict[str, Any]] = {}      # tmux 이름 → {"since": 처음 본 시각, "done": 이번 창은 처리함}
_MENU_OPT = re.compile(r"^\s*([❯›])?\s*(\d{1,2})\.\s+(\S.*?)\s*$")


def _menu_parse(box: "list[str]") -> "tuple[str, str, list[str], int] | None":
    """마지막 구분선 아래 번호 선택창 → (서명, 질문 줄, 선택지 글자들, 커서 번호). 1부터 이어지는 2~9개 목록이 아니면, 커서(❯)가
    없으면 None. 질문 줄·선택지 글자만 뽑는다(화면 원문은 비밀이 있을 수 있어 밖으로 안 낸다)."""
    opts: list[str] = []
    cur = first = 0
    for i, l in enumerate(box):
        m = _MENU_OPT.match(l)
        if not m or int(m.group(2)) != len(opts) + 1:
            continue
        if not opts:
            first = i
        opts.append(_clean(m.group(3))[:60])
        if m.group(1):
            cur = len(opts)
    if not 2 <= len(opts) <= 9 or not cur:
        return None
    above = next((t.strip() for t in reversed(box[:first]) if t.strip() and not set(t.strip()) <= set("─━╌┄-")), "")
    q = _clean(above)[:200] if above.endswith(("?", "？")) else ""      # 질문(?) 줄만 — 아니면 그 위 화면 줄(비밀 가능)은 안 가져간다
    sig = hashlib.sha1(("\n".join([q] + opts)).encode("utf-8", "replace")).hexdigest()[:16]
    return sig, q, opts, cur


def _menu_files(sd: Path) -> "list[tuple[Path, dict[str, Any]]]":
    out = []
    for f in sd.glob("menu-*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out.append((f, d))
    return out


def _menu_close(sd: Path, ch: str, note: str, keep_sig: str = "") -> None:
    """떠 있던 선택 버튼을 거둔다(keep_sig 와 같은 창의 것은 둔다)."""
    for f, d in _menu_files(sd):
        if keep_sig and d.get("sig") == keep_sig:
            continue
        for x in (f, f.with_suffix(".answer")):
            try:
                x.unlink()
            except OSError:
                pass
        if d.get("msg"):
            try:
                _dc(ms.load_config())._req("PATCH", f"/channels/{ch}/messages/{d['msg']}",
                                           {"content": str(d.get("title") or "⏸ 터미널 선택창") + f"\n-# {note}", "components": []})
            except ms.SessionError:
                pass


def _menu_post(sd: Path, ch: str, menu: "tuple[str, str, list[str], int]") -> bool:
    sig, q, opts, _ = menu
    token = uuid.uuid4().hex[:12]
    title = "⏸ **터미널 선택창에서 멈춤** — " + (q or "선택 필요")
    rows = [[{"type": 2, "style": 1, "label": f"{i}. {o}"[:80], "custom_id": f"mperm:{i}:{ch}:{token}"}
             for i, o in enumerate(opts[s:s + 5], s + 1)] for s in range(0, len(opts), 5)]
    body = {"content": title + "\n-# 누르면 터미널에서 그 번호를 대신 골라 줘",
            "components": [{"type": 1, "components": r} for r in rows], "allowed_mentions": {"parse": []}}
    try:
        msg = str(_dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body).get("id") or "")
    except ms.SessionError:
        return False
    if msg:
        ms._write_json(sd / f"menu-{token}.json", {"token": token, "msg": msg, "sig": sig, "n": len(opts),
                                                    "title": title, "at": time.time()})
    return True


def _menu_answer(rec: dict[str, Any], sd: Path, token: str, d: dict[str, Any], pick: int) -> str:
    f = sd / f"menu-{token}.json"
    ch, name = str(rec.get("channelId")), str(rec.get("tmux") or "")
    if not 1 <= pick <= int(d.get("n") or 0):
        return "없는 번호야"
    try:                                              # 두 번 눌러도 한 번만 친다
        os.close(os.open(str(f.with_suffix(".answer")), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return "이미 결정됐어"
    got = None
    if name and ms.tmux_alive(name):
        r = ms._tmux("capture-pane", "-p", "-t", f"={name}:")
        lines = (r.stdout or "").rstrip().splitlines()[-30:] if r.returncode == 0 else []
        sep = max((i for i, l in enumerate(lines) if (t := l.strip()) and set(t) <= set("─━")), default=-1)
        got = _menu_parse(lines[sep + 1:])
    if not got or got[0] != d.get("sig"):
        _menu_close(sd, ch, "화면이 바뀌어서 안 눌렀어")
        return "화면이 바뀌어서 안 눌렀어 — 지금 창이 있으면 새 버튼이 와"
    ms.tmux_leave_mode(name)
    steps = pick - got[3]
    for k in ["Down"] * steps + ["Up"] * -steps + ["Enter"]:
        if ms._tmux("send-keys", "-t", f"={name}:", k).returncode != 0:
            return "터미널에 못 쳤어 — 터미널에서 직접 골라 줘"
    _menu_close(sd, ch, f"✅ {pick}번을 골랐어: {got[2][pick - 1]}")
    return f"{pick}번을 골랐어"


def pane_ask_tick(names: "set[str] | None" = None, now: "float | None" = None) -> None:
    """(실사용 2026-10-23) 질문 훅이 과부하로 시간초과에 죽어 버튼이 안 가고 ovation 이 3시간 선택창에서 멈췄다.
    화면에 선택창이 떠 있는데 질문 카드가 없으면: 답 안 된 AskUserQuestion 이면 카드를 대신 올리고, 모르는 창이면 알린다."""
    now = time.time() if now is None else now
    for rec in ms.load_sessions():
        try:
            _pane_ask_one(rec, names, now)
        except Exception as exc:                      # 한 세션 오류가 나머지를 막지 않게
            _log(f"pane_ask {rec.get('tmux')}: {exc!r}")


def _pane_ask_one(rec: dict[str, Any], names: "set[str] | None", now: float) -> None:
    import marina_discord_ask as ask
    name, ch = str(rec.get("tmux") or ""), str(rec.get("channelId") or "")
    if not name or not ch or not rec.get("stateDir") or ms.agent_mod(rec) or (names is not None and name not in names):
        return
    sd = Path(str(rec["stateDir"]))
    if not ms.tmux_alive(name):
        _MENU_SEEN.pop(name, None)
        _menu_close(sd, ch, "방이 꺼져서 거뒀어")
        return
    r = ms._tmux("capture-pane", "-p", "-t", f"={name}:")
    if r.returncode != 0:
        return
    lines = (r.stdout or "").rstrip().splitlines()[-30:]
    sep = max((i for i, l in enumerate(lines) if (t := l.strip()) and set(t) <= set("─━")), default=-1)
    box = lines[sep + 1:]                             # 마지막 구분선 아래 = 지금 떠 있는 창(위의 지난 출력은 안 본다, 리뷰 I4)
    if not _MENU_MARK.search("\n".join(lines[-4:])) or "Do you want to " in "\n".join(box[-12:]):   # 권한 창은 pane_perm 몫
        _MENU_SEEN.pop(name, None)
        _menu_close(sd, ch, "터미널에서 처리됨")
        return
    screen = "\n".join(lines)
    sig = hashlib.sha1("\n".join(l for l in box if not l.lstrip().startswith(("❯", "›"))).encode("utf-8", "replace")).hexdigest()[:16]
    seen = _MENU_SEEN.get(name)
    if not seen or seen["sig"] != sig:                # 다른 창이 이어서 떴으면 처음부터 다시 센다(리뷰 I3)
        seen = _MENU_SEEN[name] = {"since": now, "done": False, "sig": sig}
    menu = _menu_parse(box)
    _menu_close(sd, ch, "창이 바뀜", keep_sig=menu[0] if menu else "")
    if seen["done"] or now - seen["since"] < PANE_ASK_GRACE:
        return
    st = ask._load(sd)
    if st:
        if ask.hook_alive(st):
            return                                    # 질문 훅이 Discord 답을 기다리는 중 — 그 카드를 지우지 않는다
        if st["questions"] and ask._question_visible(screen, st["questions"][0]):
            return                                    # 훅 카드가 이 질문을 맡고 있다
        ask.done(sd, ch, "지나간 질문")               # 끝 훅까지 죽어 남은 지난 카드 — 새 창을 막지 않게(리뷰 I2)
    waited = now - seen["since"]
    q = None if rec.get("kind") in ms.CHAT_KINDS else ask.pending_input(_session_transcript(rec))
    if q and q.get("questions") and ask._question_visible(screen, q["questions"][0]):
        ask.post_question(str(sd), ch, q, started=time.time())     # 방금 걷은 지난 카드의 done 시각보다 뒤
        seen["done"] = True
        _log(f"pane_ask {name}: 훅이 못 올린 질문 카드를 대신 올림")
        return
    if menu:                                          # 번호 선택창이면 버튼으로 — 화면 원문 없이 질문 줄·선택지만
        if any(d.get("sig") == menu[0] and d.get("msg") for _, d in _menu_files(sd)) or _menu_post(sd, ch, menu):   # 앞엣것=재시작 뒤 중복 방지
            seen["done"] = True
        return
    if waited < PANE_MENU_ALERT:
        return
    head = f"⏸ **터미널 선택창에서 {int(waited // 60)}분째 멈춤** — 터미널에서 골라 줘"
    if rec.get("kind") not in ms.CHAT_KINDS:          # 채팅방(다른 사람이 있는 방)엔 화면을 붙이지 않는다
        tail = "\n".join(_clean(l)[:120] for l in lines[-12:] if l.strip()).replace("```", "\'\'\'")
        head += f"\n```\n{tail[:1500]}\n```"
    try:
        _dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", {"content": head, "allowed_mentions": {"parse": []}})
    except ms.SessionError:
        return                                        # 다음 판에 다시
    seen["done"] = True


CODEX_ERR_MAX_AGE = 6 * 3600     # 이보다 오래된 오류는 알리지 않는다(배포 직후 지난 기록을 쏟지 않게)
CODEX_ERR_FILE = "codex-turn-error.json"
_CODEX_ERR_MTIME: dict[str, float] = {}


def codex_error_tick(now: "float | None" = None) -> None:
    """(형 2026-10-28) 코덱스 주간 한도가 바닥나 방들이 형 메시지마다 429 로 튕겼는데 Discord 엔 아무것도 안 갔다.
    코덱스 턴이 오류로 끝나면 그 턴을 연 메시지에 답을 단다 — 한도면 사용률·리셋 시각. 턴마다 한 번."""
    now = time.time() if now is None else now
    for rec in ms.load_sessions():
        if not ms.is_codex(rec) or not rec.get("channelId") or not rec.get("stateDir"):
            continue
        try:
            _codex_error_one(rec, now)
        except Exception as exc:
            _log(f"codex_error {rec.get('tmux')}: {exc!r}")


def _codex_error_one(rec: dict[str, Any], now: float) -> None:
    import marina_codex
    ro = _session_transcript(rec)
    if not ro:
        return
    try:
        mt = ro.stat().st_mtime
    except OSError:
        return
    if _CODEX_ERR_MTIME.get(str(ro)) == mt:            # 기록이 안 바뀌었으면 다시 안 읽는다
        return
    err = marina_codex.last_turn_error(ro)
    _CODEX_ERR_MTIME[str(ro)] = mt
    sd, ch = Path(str(rec["stateDir"])), str(rec["channelId"])
    if not err or now - err["at"] > CODEX_ERR_MAX_AGE:
        return
    key = err["turn"] or f"{ro}:{err['at']}"           # fork 해도 turn_id 는 그대로(리뷰 I1)
    try:
        if json.loads((sd / CODEX_ERR_FILE).read_text()).get("key") == key:
            return
    except (OSError, ValueError, AttributeError):
        pass
    if err["limit"]:
        text = "⚠️ **코덱스 한도 초과로 답을 못 했어(429)**"
        try:
            wins = marina_codex.rate_windows(ms.load_sessions(), str(rec.get("codexAccount") or marina_codex.codex_cfg(ms.load_config())["account"]))
        except Exception:
            wins = []
        parts = []
        for w in wins:
            s = f"{w['label']} {round(float(w['usedPercent']))}%"
            if isinstance(w.get("resetsAt"), (int, float)):
                t = time.localtime(w["resetsAt"])
                s += f" · 리셋 {t.tm_mon}/{t.tm_mday}({'월화수목금토일'[t.tm_wday]}) {t.tm_hour:02d}:{t.tm_min:02d}"
            parts.append(s)
        if parts:
            text += " — " + ", ".join(parts)
        text += "\n풀릴 때까지 이 방은 답을 못 해. 급하면 다른 계정으로 바꾸거나 클로드 방에서 이어 가."
    else:
        text = f"⚠️ **코덱스가 오류로 답을 못 했어** — `{_clean(err['error'])[:300].replace('`', chr(39))}`\n다시 보내면 새로 해 봐."
    body: dict[str, Any] = {"content": text, "allowed_mentions": {"parse": []}}
    if err["mid"] and err["chat"] == ch:
        body["message_reference"] = {"message_id": err["mid"], "fail_if_not_exists": False}
    try:
        _dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body)
    except ms.DiscordError as exc:                     # 채널이 없거나 권한이 없으면 다시 해도 같다 — 이 턴은 포기(리뷰 I3)
        _log(f"codex_error {rec.get('tmux')}: 알림 거절 {exc!r}")
    except ms.SessionError:
        _CODEX_ERR_MTIME.pop(str(ro), None)            # 연결 실패는 다음 판에 다시
        return
    ms._write_json(sd / CODEX_ERR_FILE, {"key": key, "at": now})
    _log(f"codex_error {rec.get('tmux')}: 오류 턴 알림 ({err['error'][:60]})")
    me = f"{rec.get('project')}/{rec.get('task')}"
    why = "코덱스 한도 초과(429)" if err["limit"] else f"오류({_clean(err['error'])[:80]})"
    for room in err.get("rooms") or []:             # (형 2026-10-28) 보낸 방은 '전달했어'만 알고 기다렸다 — 못 받았다고 돌려준다
        _room_bounce(room, me, why, err["texts"].get(room, ""))


_BOUNCE_LOCK = threading.Lock()     # 같은 판의 반송들이 방 잠금에서 부딪혀 사라지지 않게 차례로(리뷰 I3)


def _room_bounce(sender: str, receiver: str, why: str, text: str, wait: bool = False, lost: bool = False) -> None:
    """room-send 로 보낸 글이 받는 방에서 처리되지 못했을 때 보낸 방에 한 줄 — 마리나 이름으로, 답 꼬리 없이.
    lost=True 는 입력창에 끝내 못 넣은 것(못 받음), 아니면 받은 턴이 오류로 끊긴 것(어디까지 했는지 모름, 리뷰 I4).
    보낸 방이 잠들어 있으면 깨우지 않고 그 방 채널에만 남긴다(리뷰 I2). 클로드 방은 쉬길 기다릴 수 있어 데몬 판을 막지 않게 따로 돈다.
    곧 끝나는 프로세스(type)에선 wait=True — 스레드가 같이 죽는다."""
    import marina_discord_wake as mw
    if sender in (mw.NOTICE_SENDER, "터미널", receiver):
        return
    for cut in (" (답은:", " (형이 메인", " (끝나면 보고:"):
        text = text.split(cut)[0]
    shown = " ".join(text.split())
    shown = shown[:150] + ("…" if len(shown) > 150 else "")
    if lost:
        msg = f"⚠️ {receiver} 방이 네가 보낸 글을 못 받았어 — {why}. 보낸 글: {shown} · 필요하면 다시 보내거나 형에게 알려."
    else:
        msg = (f"⚠️ {receiver} 방이 네 글을 받았지만 처리 중 {why}로 턴이 끊겼어 — 어디까지 했는지는 그 방 채널에서 확인해. "
               f"보낸 글: {shown}")

    def go() -> None:
        with _BOUNCE_LOCK:
            try:
                rec = ms.find_session(sender)
                if not ms.tmux_alive(str(rec.get("tmux") or "")):      # 깨우지 않고 그 방의 방끼리 스레드에만
                    mw.post_room_line(rec, _dc(ms.load_config()), f"📨 마리나: {msg}")
                    return
                mw.room_send(sender, msg, sender_ref=mw.NOTICE_SENDER, notice=True)
            except Exception as exc:
                _log(f"room bounce {sender}: {exc!r}")
    if wait:
        go()
        return
    threading.Thread(target=go, name=f"room-bounce-{sender}", daemon=True).start()


def _pane_answer(rec: dict[str, Any], sd: Path, token: str, d: dict[str, Any], allow: bool) -> str:
    f = sd / f"perm-{token}.json"
    ch, name = str(rec.get("channelId")), str(rec.get("tmux") or "")
    if not d.get("ok"):
        return "누를 수 있는 권한 창이 아니야 — 터미널에서 골라 줘"
    try:                                              # 두 번 눌러도 한 번만 친다
        os.close(os.open(str(f.with_suffix(".answer")), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return "이미 결정됐어"
    if time.time() - float(d.get("at") or 0) > PANE_PERM_TTL:
        _pane_perm_close(f, d, ch, "오래된 버튼이라 안 눌렀어")
        return "오래된 버튼이라 안 눌렀어 — 아직 창이 있으면 새 버튼이 와"
    got = _pane_prompt(name)
    if not got or got[0] != d.get("sig") or not got[3]:
        _pane_perm_close(f, d, ch, "화면이 바뀌어서 안 눌렀어")
        return "화면이 바뀌어서 안 눌렀어 — 지금 창이 있으면 새 버튼이 와"
    ms.tmux_leave_mode(name)
    r = ms._tmux("send-keys", "-t", f"={name}:", "Enter" if allow else "Escape")
    if r.returncode != 0:
        return "터미널에 못 쳤어 — 터미널에서 직접 골라 줘"
    _pane_perm_close(f, d, ch, "✅ 허용함" if allow else "⛔ 거부함")
    return "허용했어" if allow else "거부했어"


def _role_events_path() -> Path:
    return Path(os.environ.get("ROLE_EVENTS") or Path.home() / ".local/state/roles/events.jsonl")


def _fmt_secs(x: Any) -> str:
    if not isinstance(x, (int, float)):
        return ""
    x = int(x)
    if x < 60:
        return f"{x}초"
    if x < 3600:
        return f"{x // 60}분"
    return f"{x // 3600}시간 {x % 3600 // 60}분"


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    return f"{round(n / 1000)}k" if n >= 1000 else str(n)


def _agent_tag(agent_id: str, name: str = "") -> str:
    """에이전트 꼬리표 — 줄들이 같은 에이전트 것인지 새로 뜬 것인지 구분(형 2026-10-06). 붙인 이름이 있으면 그것, 없으면 id 끝 4자."""
    return _clean(name)[:24] if name else agent_id[-4:]


def _fmt_role_event(ev: dict[str, Any]) -> str:
    """역할 이벤트 한 줄(role-hook 형식). 비역할 서브에이전트는 '서브에이전트'. 진행 줄(agent_words_tick)과 같은 꼬리표를 붙인다."""
    role = str(ev.get("role") or "-")
    who = role if role != "-" else "서브에이전트"
    if ev.get("agent"):
        who += "#" + _agent_tag(str(ev["agent"]))
    desc = _clean(str(ev.get("desc") or ""))[:80]
    kind = ev.get("ev")
    if kind == "override_blocked":
        return f"⚠️ {who} 모델 지정({ev.get('asked')}) 무시 — 역할표대로 {ev.get('model')}"
    if kind == "start":
        parts = [f"🤖 {who} {'이어 씀' if ev.get('resumed') else '시작'}"]
        if role != "-":
            parts.append(f"{ev.get('model')}/{ev.get('effort')}" if ev.get("effort") else str(ev.get("model")))
            sk = [str(x).split(":")[-1] for x in ev.get("skills") or []]
            if sk:
                parts.append(", ".join(sk))
        if desc:
            parts.append(desc)
        return " · ".join(parts)
    if kind == "stop":
        t = ev.get("tokens") if isinstance(ev.get("tokens"), dict) else {}
        n = sum(int(t.get(k) or 0) for k in ("in", "out", "cache_write"))
        return " · ".join([f"✅ {who} 끝"] + [x for x in (_fmt_secs(ev.get("secs")), _fmt_tokens(n)) if x])
    return ""


ROLE_EVENTS_MAX = 20
ROLE_ROWS = 6


def _week_start(usage: list[dict[str, Any]]) -> float:
    """이번 주 시작 = 주간 한도 리셋 − 7일. 모르면 최근 7일."""
    for w in usage or []:
        if w.get("key") == "weekly" and isinstance(w.get("resetsAt"), (int, float)):
            return float(w["resetsAt"]) - 7 * 86400
    return time.time() - 7 * 86400


def role_usage(since: float) -> list[dict[str, Any]]:
    """역할별 호출 수·토큰(입력+출력+캐시 쓰기 — 캐시 읽기는 싸서 뺀다)·모델. 많은 순, 비역할·넘친 역할은 '기타'."""
    try:
        with open(_role_events_path(), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 4_000_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    agg: dict[str, dict[str, Any]] = {}
    last: dict[str, dict[str, Any]] = {}
    stops: list[dict[str, Any]] = []
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("ev") != "stop" or float(ev.get("ts") or 0) < since:
            continue
        aid = ev.get("agent")
        if aid:                                       # SendMessage 로 이어 쓰면 같은 id 로 stop 이 또 난다 — 토큰은 누적값이라 창 안 마지막 것만
            if str(aid) in last and float(last[str(aid)].get("ts") or 0) > float(ev.get("ts") or 0):
                continue
            last[str(aid)] = ev
            continue
        stops.append(ev)                              # agent 칸 없는 옛 이벤트는 줄마다
    stops.extend(last.values())
    for ev in stops:
        t = ev.get("tokens") if isinstance(ev.get("tokens"), dict) else {}
        n = sum(int(t.get(k) or 0) for k in ("in", "out", "cache_write"))
        if not n:
            continue                                  # 토큰 0 = 하네스 내부·기록 못 읽음 — 통계에서 뺀다
        role = str(ev.get("role") or "-")
        if role == "-":                               # 비역할은 종류(Explore·general-purpose …)로, 모르면 기타(형 2026-10-04)
            role = str(ev.get("type") or "-")
            role = "기타" if role == "-" else role
        a = agg.setdefault(role, {"role": role, "calls": 0, "tokens": 0, "models": []})
        a["calls"] += 1
        a["tokens"] += n
        for m in ev.get("models") or []:
            m = str(m).replace("claude-", "", 1)
            if m not in a["models"]:
                a["models"].append(m)
    rows = sorted((a for a in agg.values() if a["role"] != "기타"), key=lambda a: -a["tokens"])
    other = [agg["기타"]] if "기타" in agg else []
    if len(rows) > ROLE_ROWS - 1:
        extra = rows[ROLE_ROWS - 1:]
        rows = rows[:ROLE_ROWS - 1]
        o = other[0] if other else {"role": "기타", "calls": 0, "tokens": 0, "models": []}
        for a in extra:
            o["calls"] += a["calls"]; o["tokens"] += a["tokens"]
        other = [o]
    return rows + other


def _role_block(rows: list[dict[str, Any]]) -> str:
    w = max([12] + [len(r["role"]) + 1 for r in rows])     # general-purpose 같은 긴 종류 이름에도 줄이 맞게
    return "### 🤖 이번 주 역할별" + "".join(
        f"\n`{r['role']:<{w}}{r['calls']:>3}회  {_fmt_tokens(r['tokens']):>5}`" + (f" {','.join(r['models'])}" if r["models"] and r["role"] != "기타" else "")
        for r in rows)


def role_events_tick() -> None:
    """role-hook 이벤트 파일을 오프셋부터 읽어, Discord 세션이면 에이전트가 고정된 지시 메시지 스레드에 한 줄씩(역할 에이전트 2026-10-04).
    파일이 줄었으면(회전) 처음부터. 깨진 줄·남의 세션·지시 메시지 없는 세션은 건너뛰고 오프셋만 전진.
    새 줄이 없어도 붙잡은 끝 줄이 있는 세션은 때가 됐는지 본다."""
    path, off_f = _role_events_path(), ms.marina_home() / "role-events.offset"
    try:
        size = path.stat().st_size
    except OSError:
        return
    if not off_f.exists():                       # 처음(또는 지워짐) — 지난 일을 지금 스레드에 쏟지 않게 끝에서 시작(리뷰 I4)
        off_f.write_text(str(size))
        return
    try:
        off = int(off_f.read_text().strip() or 0)
    except (OSError, ValueError):
        off = size
    if off > size:
        off = 0
    lines: list[bytes] = []
    if off != size:
        with open(path, "rb") as fh:
            fh.seek(off)
            chunk = fh.read(256_000)
        lines = chunk.split(b"\n")[:-1][:ROLE_EVENTS_MAX]      # 끝나지 않은 마지막 줄은 다음 판에
    if not lines and _held_dirs is not None and not _held_dirs:
        return                                    # 새 줄도 붙잡은 것도 없다 — 세션 목록도 안 읽는다
    by_sid = {str(r.get("sessionId")): r for r in ms.load_sessions() if r.get("sessionId") and r.get("channelId")}
    try:
        _role_events_post(lines, off, by_sid, off_f)
    except Exception as exc:                      # 예상 밖 오류여도 오프셋은 보내기 전에 저장됨(리뷰 I5)
        _log(f"role event: {exc!r}")


ROLE_STOP_HOLD = 20.0        # 끝 줄을 최소 이만큼 붙잡는다 — 이어 쓰기의 start(또는 리드의 첫 자식 start)가 도착할 여유. 0 = 붙잡지 않고 즉시 게시(테스트 전용)
ROLE_HOLD_MAX = 6 * 3600.0   # 붙잡기 상한 — 자식 stop 이 유실돼도 끝 줄이 영영 안 나가는 일이 없게
ROLE_PIN_TTL = 86400.0       # 마지막 이벤트 후 이만큼 지난 고정 기록은 지운다
_held_dirs: "set[str] | None" = None    # 붙잡은 끝 줄이 있는 세션 상태 폴더(메모리). None = 아직 안 훑음(봇 시작 직후) — 첫 틱에 한 번 훑는다


def _now() -> float:
    return time.time()


def _load_json_dict(path: Path) -> dict[str, Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _meta_parent_at(meta_path: Path) -> str:
    """하네스 meta(subagents/agent-<id>.meta.json)의 parentAgentId. 시작 줄엔 부모 칸이 비어 있다. 없으면 빈 문자열."""
    try:
        meta = json.loads(meta_path.read_text())
        return str(meta.get("parentAgentId") or "") if isinstance(meta, dict) else ""
    except (OSError, ValueError):
        return ""


def _meta_parent(rec: dict[str, Any], aid: str) -> str:
    tr = _session_transcript(rec)
    return _meta_parent_at(tr.parent / tr.stem / "subagents" / f"agent-{aid}.meta.json") if tr else ""


_CHAN_MID = re.compile(r'<channel\b[^>]*?\bchat_id="(\d+)"[^>]*?\bmessage_id="(\d+)"')
_TASK_ID = re.compile(r"<task-id>([^<\s]+)</task-id>")
TURN_SCAN_TAIL = 4_000_000       # 턴 시작을 찾느라 읽는 세션 기록 끝쪽 크기


def _row_text(row: dict[str, Any]) -> str:
    """user 행의 글 — 문자열이거나 text 블록들. tool_result 만 있는 행은 빈 문자열(턴의 시작이 아니다)."""
    c = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _turn_mid(rec: dict[str, Any], pins: dict[str, Any], desc: Any, ts: Any) -> str:
    """부모 없는 에이전트를 띄운 Agent 호출(설명 일치, 시작 직전 가장 가까운 것)의 턴이 무엇으로 시작됐나 → 고정할 지시 메시지.
    채널 메시지 → 그 id(이 방 것만) · 끝난 에이전트의 task-notification → 그 에이전트의 고정 mid, 에이전트가 아니면 더 앞으로 ·
    못 찾거나 읽기 실패 → 빈 문자열(호출자가 지금 mid 로). 새 에이전트를 처음 볼 때 한 번만 부른다."""
    try:
        desc = _clean(str(desc or ""))
        tr = _session_transcript(rec)
        if not desc or not tr:
            return ""
        rows = []
        lines = _tail_text(tr, TURN_SCAN_TAIL).splitlines()
        for ln in lines[1:] if tr.stat().st_size > TURN_SCAN_TAIL else lines:      # 잘라 읽었으면 첫 줄은 잘렸을 수 있다
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and not r.get("isSidechain"):
                rows.append(r)
        t0 = float(ts) if isinstance(ts, (int, float)) and ts > 1e9 else 0.0
        hit = -1
        for i, r in enumerate(rows):
            if r.get("type") != "assistant" or (t0 and _row_time(r) > t0 + 30):
                continue
            c = (r.get("message") or {}).get("content") if isinstance(r.get("message"), dict) else None
            for b in c if isinstance(c, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task") \
                        and _clean(str((b.get("input") or {}).get("description") or "")) == desc:
                    hit = i
        for r in reversed(rows[:hit] if hit >= 0 else []):
            if r.get("type") != "user":
                continue
            text = _row_text(r)
            if not text.strip():
                continue                                                  # tool_result 등 — 턴의 시작이 아니다
            ch = _CHAN_MID.findall(text)
            if ch:
                chat, mid = ch[-1]
                return mid if chat == str(rec.get("channelId") or "") else ""
            m = _TASK_ID.search(text)
            if m and "<task-notification>" in text:
                pp = pins.get(m.group(1))
                if pp:
                    return str(pp["mid"])
                continue                                                  # 에이전트가 아닌 작업(셸 등) — 더 앞 입력으로
            return ""                                                     # 모르는 입력(터미널 등)
    except Exception as exc:
        _log(f"turn mid: {exc!r}")
    return ""


def _pin_mid(pins: dict[str, Any], aid: str, parent: Any, mid_now: str, now: float, turn: Any = None) -> str:
    """에이전트의 줄을 쓸 지시 메시지. 처음 보면 부모의 것(없으면 띄운 턴의 것 turn(), 그것도 없으면 지금 것)에 고정하고, 이후엔 계속 그것.
    parent·turn 은 값 또는 호출 가능. 정할 mid 가 없으면 고정을 만들지 않고 빈 문자열."""
    p = pins.get(aid)
    if not p:
        par = str((parent() if callable(parent) else parent) or "")
        pp = pins.get(par) if par else None
        mid = str(pp["mid"]) if pp else str((turn() if callable(turn) else turn) or "") or mid_now
        if not mid:
            return ""
        p = pins[aid] = {"mid": mid, "ts": now, "parent": par}
    p["ts"] = now
    return str(p["mid"])


def _pin_info(p: dict[str, Any], role: Any, desc: Any) -> bool:
    """스레드 이름의 종류를 정하는 데 쓰는 역할·설명을 고정 기록에 처음 한 번 적는다(role 은 '-'·빈 값이면 역할 없음). 바뀌었으면 True."""
    role = "" if str(role or "-") == "-" else str(role)
    desc = _clean(str(desc or ""))[:80]
    changed = False
    if "role" not in p:
        p["role"] = role; changed = True
    if desc and not p.get("desc"):
        p["desc"] = desc; changed = True
    return changed


def _save_pins(sd: Path, pins: dict[str, Any], now: float) -> None:
    if sd.is_dir():
        ms._write_json(sd / "agent-threads.json", {k: v for k, v in pins.items() if now - float(v.get("ts") or 0) < ROLE_PIN_TTL})


def _clean_held(raw: dict[str, Any]) -> dict[str, Any]:
    return {a: h for a, h in raw.items() if isinstance(h, dict) and isinstance(h.get("ev"), dict) and isinstance(h.get("at"), (int, float))}


def _rearchive(rec: dict[str, Any], mid: str, restore_tag: str = "") -> None:
    """접혀 있던 스레드에 늦게 나간 줄이 스레드를 다시 열었다 — 그 스레드만 다시 접는다(기존 접기 함수 재사용).
    포럼 글이 완료였다면 그 줄이 진행중으로 되돌린 태그를 완료로 다시 단다(restore_tag)."""
    threads = _load_json_dict(Path(str(rec["stateDir"])) / "threads.json")
    if not threads.get(mid):                      # 못 읽었거나 없는 스레드 — keep 이 비면 열린 스레드를 몽땅 접는다
        return
    dc = ms.Discord(ms.read_token(ms.load_config()))
    ms.finish_progress(Path(str(rec["stateDir"])), mid)     # 되살아난 ⏳ 를 닫기 전에 ✅ 로(방의 봇 토큰으로)
    if restore_tag and ms.set_post_state(dc, str(threads[mid]), restore_tag, archived=True):    # 닫은 뒤 태그만 고치면 Discord 가 거절한다 — 한 번에
        sd = Path(str(rec["stateDir"]))
        afile = sd / "threads-archived.json"
        ms._write_json(afile, sorted(set(ms._json_list(afile)) | {mid})[-200:])
        return
    ms._archive_threads(rec, dc, keep=set(threads) - {mid})


def _role_events_post(lines: list[bytes], off: int, by_sid: dict[str, Any], off_f: Path) -> None:
    """한 판의 줄들은 스레드마다 메시지 하나로 묶는다 — 서브에이전트가 몰려도 도배 안 함(리뷰 M3).
    줄은 지금 지시가 아니라 에이전트가 처음 시작된 때의 지시 스레드에 쓴다(자식은 부모 것) — 질문을 더 해도 줄이 흩어지지 않게.
    끝 줄은 붙잡는다: 같은 에이전트의 start 가 오면 이어 쓰기라 둘 다 버리고(구조 판정 — 시간과 무관),
    그 에이전트를 부모로 둔 자식이 아직 도는 동안은 계속 붙잡고, 자식이 없으면 ROLE_STOP_HOLD 뒤에 쓴다."""
    global _held_dirs
    now = _now()
    groups: dict[tuple[str, str], tuple[dict[str, Any], list[str]]] = {}
    state: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}     # stateDir → (rec, pins, held)
    dirty: set[str] = set()
    mixed: set[tuple[str, str]] = set()                      # 풀려난 끝 줄 말고 다른 줄도 간 그룹 — 재접기 대상 아님

    def sess(rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        sdk = str(rec.get("stateDir") or "")
        if sdk not in state:
            sd = Path(sdk or "/nonexistent")
            raw = _load_json_dict(sd / "role-held.json")
            held = _clean_held(raw)
            if len(held) != len(raw):
                dirty.add(sdk)                                # 모양 틀린 항목은 버린다
            state[sdk] = (rec, ms._agent_pins(sd), held)
        return state[sdk]

    def add(rec: dict[str, Any], mid: str, text: str, released: bool = False) -> None:
        if mid and text:
            groups.setdefault((str(rec.get("stateDir")), mid), (rec, []))[1].append(text)
            if not released:
                mixed.add((str(rec.get("stateDir")), mid))

    for raw in lines:
        off += len(raw) + 1
        try:
            ev = json.loads(raw.decode("utf-8", "replace"))
            rec = by_sid.get(str(ev.get("session") or "")) if isinstance(ev, dict) else None
            if not rec:
                continue
            mid_now = str(ms._activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("mid") or "")
            aid = str(ev.get("agent") or "")
            if not aid or ev.get("ev") not in ("start", "stop"):
                add(rec, mid_now, _fmt_role_event(ev))
                continue
            _, pins, held = sess(rec)
            dirty.add(str(rec.get("stateDir") or ""))
            mid = _pin_mid(pins, aid, lambda: str(ev.get("parent") or "") or _meta_parent(rec, aid), mid_now, now,
                           lambda: _turn_mid(rec, pins, ev.get("desc"), ev.get("ts")))
            if not mid:
                continue
            p = pins[aid]
            _pin_info(p, ev.get("role"), ev.get("desc"))
            if not p.get("parent") and ev.get("parent"):
                p["parent"] = str(ev["parent"])
            prev, p["last"] = p.get("last"), ev["ev"]
            if ev["ev"] == "stop":
                if ROLE_STOP_HOLD > 0:
                    held[aid] = {"ev": ev, "at": now}       # 곧 start(이어 쓰기)가 오거나 자식이 도는 중일 수 있다 — 일단 붙잡는다
                else:
                    add(rec, mid, _fmt_role_event(ev))
                continue
            if held.pop(aid, None):                          # 끝 직후 시작 = 한 에이전트가 계속 도는 것 — 둘 다 안 쓴다
                continue
            if prev == "stop":
                ev["resumed"] = True                         # 끝 줄이 이미 나간 뒤의 start — '시작' 대신 '이어 씀'
            add(rec, mid, _fmt_role_event(ev))
        except Exception as exc:                              # 줄 하나가 이후 줄을 막지 않게(오프셋은 이미 전진 중)
            _log(f"role event line: {exc!r}")
    for rec in by_sid.values():                              # 새 줄이 없는 세션도 붙잡은 끝 줄의 때가 됐는지 본다(붙잡은 게 있는 세션만)
        if _held_dirs is None or str(rec.get("stateDir") or "") in _held_dirs:
            try:
                sess(rec)
            except Exception as exc:
                _log(f"role held load: {exc!r}")
    if _held_dirs is None:
        _held_dirs = set()
    for sdk, (rec, pins, held) in state.items():
        sd = Path(sdk or "/nonexistent")
        try:                                                  # 세션 하나의 모양 틀린 상태가 다른 세션 줄을 막지 않게
            before = set(held)
            if held:
                for k, v in pins.items():                    # 시작 때 meta 가 아직 없어 부모가 빈 채 고정된 자식 — 다시 읽어 채운다(에이전트당 최대 3번)
                    if not v.get("parent") and v.get("last") == "start" and int(v.get("pr") or 0) < 3:
                        v["pr"] = int(v.get("pr") or 0) + 1
                        v["parent"] = _meta_parent(rec, k)
                        dirty.add(sdk)
            for aid in list(held):
                kids = {k: v for k, v in pins.items() if v.get("parent") == aid}
                # 자식이 도는 중 — 마지막 이벤트가 start 이거나, 그 자식의 끝 줄도 아직 붙잡혀 있음(3단 중첩)
                live = any((v.get("last") == "start" and now - float(v.get("ts") or 0) < ROLE_HOLD_MAX) or k in held for k, v in kids.items())
                age = now - float(held[aid]["at"])
                quiet = now - max([float(held[aid]["at"])] + [float(v.get("ts") or 0) for v in kids.values()])   # 마지막 자식 이벤트 뒤에도 start 가 올 여유
                if age >= ROLE_HOLD_MAX or (quiet >= ROLE_STOP_HOLD and not live):
                    h = held.pop(aid)
                    add(rec, str(pins.get(aid, {}).get("mid") or ms._activity_state(sd).get("mid") or ""), _fmt_role_event(h["ev"]), released=True)
        except Exception as exc:
            _log(f"role held judge {sdk}: {exc!r}")
        try:
            if sdk in dirty or set(held) != before:
                if sd.is_dir():
                    ms._write_json(sd / "role-held.json", held)
                _save_pins(sd, pins, now)
        except Exception as exc:
            _log(f"role held save {sdk}: {exc!r}")
        (_held_dirs.add if held else _held_dirs.discard)(sdk)
    if lines:
        off_f.write_text(str(off))                # 보내기 전에 — 보내다 죽어도 같은 줄을 다시 안 보낸다
    for (_, mid), (rec, texts) in groups.items():
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        was_archived = mid in _load_json_dict_list(sd / "threads-archived.json")
        tid0 = str(_load_json_dict(sd / "threads.json").get(mid) or "")
        was_done = (ms._forum_posts().get(tid0) or {}).get("tag") == "완료"       # 완료 글에 늦게 간 줄이 완료를 풀지 않게
        chunks, cur = [], ""
        cap = ms.PROGRESS_LINE_MAX                    # 진행 메시지의 머리 줄 한도 — 넘으면 _progress 가 자른다
        for t in texts:                               # 한도에서 잘리지 않게 줄 경계로 나눈다(리뷰 I1)
            if cur and len(cur) + 1 + len(t) > cap:
                chunks.append(cur); cur = ""
            cur = (cur + "\n" + t) if cur else t[:cap]
        if cur:
            chunks.append(cur)
        for c in chunks:
            try:
                ms._progress(rec, {"message_id": mid, "text": c})
            except Exception as exc:                  # 한 그룹 실패가 나머지를 막지 않게(리뷰 M3)
                _log(f"role event: {exc!r}")
        pins = state.get(str(rec.get("stateDir") or ""), (None, {}, {}))[1]
        if was_archived and (str(rec.get("stateDir")), mid) not in mixed and not any(
                v.get("mid") == mid and v.get("last") == "start" for v in pins.values()):
            try:
                _rearchive(rec, mid, "완료" if was_done else "")
            except Exception as exc:
                _log(f"role rearchive: {exc!r}")


def _load_json_dict_list(path: Path) -> list[Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return d if isinstance(d, list) else []


AGENT_WORDS_EVERY = 120.0    # 에이전트마다 — 하는 일이 바뀌어도 이보다 자주는 안 올린다(도배 방지)
AGENT_WORDS_MAX = 6          # 한 판에 올리는 줄 수 — 메시지 길이 제한(1900자) 안쪽


def _agent_ends(path: Path) -> tuple[bytes, bytes]:
    """기록의 앞 20KB · 끝 300KB 만 — 수십 MB 기록을 30초마다 통째로 읽지 않게(리뷰 M2)."""
    with open(path, "rb") as fh:
        head = fh.read(20_000)
        size = fh.seek(0, 2)
        fh.seek(max(0, size - 300_000))
        return head, fh.read()


def _agent_finished(tail: bytes) -> bool:
    """마지막 줄이 end_turn 인 assistant = 끝난 에이전트. 동기·중첩·팀 에이전트는 끝남 알림이 본 기록에 안 찍힌다(리뷰 I2)."""
    for raw in reversed(tail.decode("utf-8", "replace").splitlines()):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            return False
        return (isinstance(row, dict) and row.get("type") == "assistant"
                and (row.get("message") or {}).get("stop_reason") == "end_turn")
    return False


_MODEL_USED = re.compile(r'"model"\s*:\s*"(claude-[\w.-]+)"')


def _short_model(model: str) -> str:
    """claude-sonnet-5-5 → 'sonnet 5.5' · claude-haiku-4-5-20251001 → 'haiku 4.5'. 이미 짧은 이름(sonnet · inherit)은 그대로."""
    m = re.match(r"claude-([a-z]+)(?:-(\d+)(?:-(\d{1,2}))?(?!\d))?", model)
    if not m:
        return model
    ver = ".".join(x for x in (m.group(2), m.group(3)) if x)
    return m.group(1) + (f" {ver}" if ver else "")


def _agents_running(rec: dict[str, Any], fresh: float = AGENT_FRESH) -> list[dict[str, Any]]:
    """지금 도는 서브에이전트 + 그 기록 파일. 끝남 알림이 왔거나 기록이 end_turn 으로 끝난 것은 뺀다.
    채팅방 세션은 Agent 도구가 없다 — 보지 않는다(혼잣말이 방 사람들에게 나가지 않게, 리뷰 M3)."""
    name = str(rec.get("tmux") or "")
    if rec.get("kind") in ms.CHAT_KINDS or not name or not ms.tmux_alive(name):
        return []
    tr = _session_transcript(rec)
    recent = _recent_agents(tr, _session_born(name), fresh) if tr else []
    if not tr or not recent:
        return []
    done = _scan_tasks(tr)[1]
    d = tr.parent / tr.stem / "subagents"
    out = []
    for a in recent:
        p = d / f"agent-{a['id']}.jsonl"
        try:
            tail = _agent_ends(p)[1]
        except OSError:
            continue
        if a["id"] in done or _agent_finished(tail):
            continue
        used = _MODEL_USED.findall(tail.decode("utf-8", "replace"))      # meta 는 지정값(sonnet) — 실제 쓴 모델·버전은 기록에
        out.append(dict(a, path=p, model=_short_model(used[-1] if used else str(a.get("model") or ""))))
    return out


def _one_line(text: Any) -> str:
    """첫 줄만 · 코드 펜스가 묶음 메시지를 깨지 않게(리뷰 M8)."""
    lines = str(text).strip().splitlines()
    return _clean(lines[0] if lines else "").replace("`" * 3, "'")


def _agent_now(path: Path) -> tuple[str, float]:
    """(지금 하는 일 한 줄, 시작 시각). 마지막 assistant 줄의 마지막 조각 — 글이면 첫 줄, 도구면 설명(명령 원문은 안 쓴다)."""
    try:
        head, tail = _agent_ends(path)
    except OSError:
        return "", 0.0
    born = 0.0
    try:
        first = json.loads(head.split(b"\n", 1)[0].decode("utf-8", "replace"))
        born = datetime.datetime.fromisoformat(str(first.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        pass
    doing = ""                                        # 설명 없는 도구 호출(예: '명령 실행 중') — 직전에 한 말을 찾아 붙인다
    for raw in reversed(tail.decode("utf-8", "replace").splitlines()):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "assistant":
            continue
        content = (row.get("message") or {}).get("content")
        for b in reversed(content if isinstance(content, list) else []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and not doing:
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                # 설명은 '하는 일'을 적는 도구 것만 — 다른 도구의 description 은 본문일 수 있다(리뷰 M3)
                desc = str(inp.get("description") or "").strip() if b.get("name") in ("Bash", "Agent", "Task") else ""
                if desc:
                    return _one_line(desc)[:140], born
                _, label, what = ms.tool_activity(str(b.get("name") or ""), inp)
                doing = _clean(label + (f" {what}" if what else ""))[:60]
            elif b.get("type") == "text" and str(b.get("text") or "").strip():
                said = _one_line(b["text"])[:140]
                return (f"{said} ({doing})" if doing else said), born
    return doing, born


def agent_words_tick(st: dict[str, tuple[str, float]], now: float) -> set[str]:
    """뒤에서 도는 서브에이전트가 지금 뭘 하는지 지시 스레드에 한 줄씩 쌓는다 — 시작·끝 줄만으론 그 사이가 비었다
    (형 2026-10-06 "작업중인거 안 보이니까 답답"). 하는 일이 바뀐 에이전트만, 에이전트마다 AGENT_WORDS_EVERY 에 한 번.
    돌려주는 것 = 에이전트가 도는 채널들('입력 중…' 을 켤 곳)."""
    seen: set[str] = set()
    live: set[str] = set()
    failed = False
    efforts: "dict[str, str] | None" = None           # 올릴 줄이 있을 때만 읽는다
    for rec in ms.load_sessions():
        if not rec.get("channelId") or not rec.get("stateDir"):
            continue
        try:
            agents = _agents_running(rec)
        except Exception as exc:
            failed = True
            _log(f"agent_words {rec.get('tmux')}: {exc!r}")
            continue
        if agents:
            live.add(str(rec["channelId"]))
        seen.update(str(a["id"]) for a in agents)
        sd = Path(str(rec["stateDir"]))
        mid_now = str(ms._activity_state(sd).get("mid") or "")
        if not mid_now:
            continue
        pins = ms._agent_pins(sd)
        pinned_before = set(pins)
        pins_changed = False
        by_mid: dict[str, list[str]] = {}            # 줄은 에이전트가 고정된 지시 스레드로(없으면 지금 지시)
        for a in agents:
            aid = str(a["id"])
            words, born = _agent_now(Path(str(a["path"])))
            old = st.get(aid)
            if not words or (old and (old[0] == words or now - old[1] < AGENT_WORDS_EVERY)):
                continue
            if sum(len(v) for v in by_mid.values()) >= AGENT_WORDS_MAX:     # 넘치는 건 기록하지 않고 다음 판에(리뷰 M5)
                break
            mid = _pin_mid(pins, aid, lambda: _meta_parent_at(Path(str(a["path"])).with_suffix(".meta.json")), mid_now, now,
                           lambda: _turn_mid(rec, pins, a.get("desc"), None))
            if not mid:
                continue
            pins_changed |= _pin_info(pins[aid], a.get("role"), a.get("desc"))
            st[aid] = (words, now)
            age = f" · {_fmt_secs(max(0.0, now - born))}" if born else ""
            if efforts is None:
                efforts = _agent_efforts()
            model = "/".join(x for x in (str(a.get("model") or ""), efforts.get(aid, "")) if x)
            who = " · ".join(x for x in ((str(a.get("role") or "") + "#" + _agent_tag(aid, str(a.get("name") or ""))) if a.get("role") else "",
                                         model) if x)
            by_mid.setdefault(mid, []).append(f"🤖 {f'`{_clean(who)}` ' if who else ''}{_clean(str(a.get('desc') or aid))}{age} — {words}")
        if set(pins) != pinned_before or pins_changed:
            _save_pins(sd, pins, now)
        for mid, lines in by_mid.items():
            try:
                ms._progress(rec, {"message_id": mid, "text": "\n".join(lines)})
            except Exception as exc:
                _log(f"agent_words: {exc!r}")
    if not failed:                                    # 한 번 못 읽었다고 지우면 다음 판에 같은 줄을 또 올린다(리뷰 M4)
        for aid in [k for k in st if k not in seen]:
            del st[aid]
    return live


def perm(channel: str, user: str, token: str, allow: bool, pick: int = 0) -> str:
    """권한 요청 [허용]/[거부] — 기다리는 훅이 읽어 결정한다. 먼저 누른 것만(O_EXCL, 리뷰 I1).
    허용 목록이 빈 채널(역할로 보이는 누구나)은 승인 못 한다 — 메시지와 달리 실행 권한이다(리뷰 I6)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or not re.fullmatch(r"[0-9a-f]{12}", token or ""):
        return "모르는 요청이야"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        allow_from = json.loads((sd / "access.json").read_text(encoding="utf-8"))["groups"][str(channel)].get("allowFrom") or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        allow_from = []
    if not allow_from or not _allowed(rec, channel, user, _dc(ms.load_config())):
        return "누를 권한이 없어"
    if pick:                                          # 번호 선택창 버튼(menu-*.json) — 같은 권한 확인을 거친 뒤 화면을 다시 보고 친다
        try:
            md = json.loads((sd / f"menu-{token}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "이미 끝났거나 없는 요청이야"
        return _menu_answer(rec, sd, token, md, pick) if isinstance(md, dict) else "이미 끝났거나 없는 요청이야"
    if not (sd / f"perm-{token}.json").exists():
        return "이미 끝났거나 없는 요청이야"
    try:
        pd = json.loads((sd / f"perm-{token}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pd = {}
    if isinstance(pd, dict) and pd.get("pane"):       # 화면 권한 창 — 기다리는 훅이 없다, 여기서 친다(리뷰 I8: 선점 전에 판정)
        return _pane_answer(rec, sd, token, pd, allow)
    try:
        fd = os.open(str(sd / f"perm-{token}.answer"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return "이미 결정됐어"
    except OSError:
        return "이미 끝났거나 없는 요청이야"
    with os.fdopen(fd, "w") as fh:
        fh.write("allow" if allow else "deny")
    return "허용했어" if allow else "거부했어"


def clear_perms(sd: Path, channel: str) -> None:
    """멈춤(🛑) 등으로 기다리던 권한 요청이 끝났다 — 버튼과 기록을 정리(리뷰 I2)."""
    dc = None
    for f in sd.glob("perm-*.json"):
        try:
            msg = str(json.loads(f.read_text(encoding="utf-8")).get("msg") or "")
        except (OSError, ValueError):
            msg = ""
        for x in (f, f.with_suffix(".answer")):
            try:
                x.unlink()
            except OSError:
                pass
        if msg:
            dc = dc or _dc(ms.load_config())
            try:
                dc._req("PATCH", f"/channels/{channel}/messages/{msg}", {"components": []})
            except ms.SessionError:
                pass


# 터미널 끝 알림은 내용 없는 고정 문구 — 화면(prod 조회 결과·토큰이 있을 수 있다)은 사람이 넘길 때만 세션에 간다
TERM_DONE_TEXT = "[마리나] 터미널에서 넘긴 명령이 끝났어 — 결과는 형이 넘겨 주거나 말해 줄 때까지 기다려."
TERM_SHARE_PRE = "[마리나] 형이 터미널 화면을 넘겼어: "
TERM_SHARE_POST = " — 읽고 이어서 해. 내용을 Discord 에 그대로 옮기지 마."
TERM_SHARE_RE = re.compile(re.escape(TERM_SHARE_PRE) + r"(/[A-Za-z0-9._/-]+/term-last-[0-9a-f]+\.txt)" + re.escape(TERM_SHARE_POST))
_TERM_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]+/term-last-[0-9a-f]+\.txt")
TERM_DONE_LINE = "🖥️ 터미널 명령이 끝났어"
TERM_WATCH_EVERY = 5.0


def _room_send_lost(channel: str, text: str) -> None:
    shown = text[:120] + ("…" if len(text) > 120 else "")
    try:
        _dc(ms.load_config()).send_message(channel, f"⚠️ 다른 방이 보낸 글을 끝내 입력창에 못 넣었어(방이 꺼졌거나 오래 바빴어): {shown}")
    except ms.SessionError as exc:
        _log(f"room-send 유실 알림 실패 {channel}: {exc}")
    import marina_discord_wake as mw
    m = mw.ROOM_FROM.match(text)
    rec = next((r for r in ms.load_sessions() if str(r.get("channelId")) == str(channel)), None)
    if m and rec:                                   # 보낸 방에도 — 못 받은 줄 모르고 기다리지 않게
        _room_bounce(m.group(1), f"{rec.get('project')}/{rec.get('task')}", "끝내 입력창에 못 넣었어(꺼졌거나 오래 바빴어)",
                     text[m.end():], wait=True, lost=True)


def typeable(text: str, channel: str = "") -> bool:
    """`type` 하위명령이 입력창에 칠 수 있는 글 — 추천 버튼·슬래시 표시가 붙은 글, 이어받기·다시 깨우기 안내, 터미널 끝 안내(고정 문구 정확 일치),
    화면 넘김 안내(고정 앞뒤 + 그 채널 상태 폴더 아래 term-last-<id>.txt 정확 경로 — channel 을 모르면 거절), 허용 명령만."""
    import marina_discord_wake as mw
    if text in (TERM_DONE_TEXT, ms.RESUME_TEXT, ms.NUDGE_TEXT, mw.WAKE_LATE_TEXT, ms.KEEPALIVE_TEXT, ms.COMPACT_KEEP_TEXT, ms.CONTINUE_TEXT, ms.FLUSH_TEXT):
        return True
    m = TERM_SHARE_RE.fullmatch(text)
    if m:
        rec = next((x for x in ms.load_sessions() if channel and str(x.get("channelId")) == str(channel)), None)
        return bool(rec and rec.get("stateDir")) and os.path.dirname(m.group(1)) == str(rec["stateDir"])
    if text.startswith(mw.ROOM_SEND_PREFIX):       # room-send 가 바빠서 넘긴 글 — 개발 방(채팅방·로비 아님)에만
        rec = next((x for x in ms.load_sessions() if channel and str(x.get("channelId")) == str(channel)), None)
        return bool(rec) and rec.get("kind") not in ms.CHAT_KINDS
    return ms.slash_allowed(text) or text.startswith((SUGGEST_MARK, SLASH_MARK))


RESTART_AGENT_FRESH = 1800.0     # 재시작 판정: 안 끝난 에이전트는 30분 조용해야 죽은 것으로 본다(긴 빌드·녹화로 5분 넘게 조용한 에이전트가 있었다, 2026-10-07 사고)
WAKEUP_GRACE = 120.0             # 예약 시각이 이만큼 지나도 안 울렸으면 죽은 예약
RESTART_QUIET = 60.0             # 막는 이유 없는 상태가 이만큼 이어져야 재시작한다


def _tail_text(path: Path, size: int = 2_000_000) -> str:
    """파일 끝 size 바이트만(seek) — 수십 MB 기록을 통째로 읽지 않는다."""
    with open(path, "rb") as fh:
        end = fh.seek(0, 2)
        fh.seek(max(0, end - size))
        return fh.read().decode("utf-8", "replace")


def _row_time(row: dict[str, Any]) -> float:
    try:
        return datetime.datetime.fromisoformat(str(row.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _live_monitors(tr: Path, born: float) -> list[str]:
    """Monitor 도구로 건 감시 중 안 끝난 것 — 끝남 알림(status)·TaskStop·만료 시각 경과로 끝난 것은 뺀다. 세션이 뜨기 전 것은 그 세션과 함께 죽었다.
    시작 시각을 못 읽으면 끝났는지 모르니 막는다."""
    mons: dict[str, dict[str, Any]] = {}
    _started, done = _scan_tasks(tr, mons)
    now = time.time()
    out = []
    for tid, m in mons.items():
        if tid in done:
            continue
        at = m["at"]
        if at and at < born:
            continue
        if at and at + m["ttl"] < now:
            continue
        out.append(tid)
    return out


_CRON_JOB = re.compile(r"\bjob (\w+)")


CRON_EXPIRE_S = 7 * 86400.0         # 결과 문구 "Auto-expires after 7 days" — 만든 지 이만큼 지난 예약은 이미 사라졌다


def _cron_next(expr: str, after: float) -> float:
    """숫자로만 적힌 5필드 크론 식(분 시 일 월 요일, 일·월·요일은 *도 가능)의 after 다음 발화 시각(로컬). 못 풀면 0."""
    f = str(expr).split()
    if len(f) != 5 or not f[0].isdigit() or not f[1].isdigit() or any(not (x == "*" or x.isdigit()) for x in f[2:]):
        return 0.0
    minute, hour = int(f[0]), int(f[1])
    base = datetime.datetime.fromtimestamp(after)
    for d in range(0, 400):
        day = (base + datetime.timedelta(days=d)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if f[2] != "*" and day.day != int(f[2]) or f[3] != "*" and day.month != int(f[3]):
            continue
        if f[4] != "*" and (day.weekday() + 1) % 7 != int(f[4]) % 7:
            continue
        if day.timestamp() > after:
            return day.timestamp()
    return 0.0


def _pending_crons(tr: Path | None, born: float = 0.0) -> list[str]:
    """세션이 뜬(born) 뒤 CronCreate 로 걸었고 아직 끝나지 않은 예약들(세션 안에만 사는 작업 — 세션을 끄면 같이 죽는다).
    끝난 것: 그 job 의 CronDelete · 만든 지 7일 · recurring:false 인데 예정 시각이 지났거나 그 뒤 scheduled_task_fire 가 있음.
    job id 를 못 찾거나 시각·식을 못 읽으면 살아 있다고 본다. 기록 전체를 줄 단위로 훑는다(예약은 오래전에 걸렸을 수 있다)."""
    if not tr:
        return []
    created: dict[str, dict[str, Any]] = {}    # CronCreate tool_use id → {job, at, once, cron}
    deleted: set[str] = set()
    fires: list[float] = []
    with open(tr, "rb") as fh:
        for rawb in fh:
            if b"Cron" not in rawb and b"Scheduled" not in rawb and b"scheduled_task_fire" not in rawb:
                continue
            try:
                row = json.loads(rawb)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("type") == "system" and row.get("subtype") == "scheduled_task_fire":
                fires.append(_row_time(row))
                continue
            content = (row.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") == "CronCreate":
                    at = _row_time(row)
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    if not at or at >= born:
                        created[str(b.get("id") or "")] = {"job": "", "at": at, "once": inp.get("recurring") is False, "cron": inp.get("cron") or ""}
                elif b.get("type") == "tool_use" and b.get("name") == "CronDelete":
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    deleted.add(str(inp.get("id") or ""))
                elif b.get("type") == "tool_result" and str(b.get("tool_use_id") or "") in created:
                    res = b.get("content")
                    text = res if isinstance(res, str) else " ".join(str(x.get("text") or "") for x in res or [] if isinstance(x, dict))
                    m = _CRON_JOB.search(text)
                    if m:
                        created[str(b["tool_use_id"])]["job"] = m.group(1)
    now = time.time()
    live = []
    for tid, c in created.items():
        if c["job"] and c["job"] in deleted:
            continue
        at = c["at"]
        if at and now - at > CRON_EXPIRE_S:
            continue
        if c["once"] and at:
            if any(f > at for f in fires if f):
                continue
            nxt = _cron_next(c["cron"], at)
            if nxt and nxt < now:
                continue
        live.append(tid)
    return live


def _pending_wakeup(tr: Path | None, born: float = 0.0) -> float:
    """기록 끝에서 아직 안 울린 ScheduleWakeup 의 예정 시각(epoch). 없으면 0.
    마지막 ScheduleWakeup 이 {stop:true} 면 없음 · 그 뒤 scheduled_task_fire 가 있으면 없음 ·
    세션이 뜨기(born) 전에 건 예약은 재시작으로 죽었다. 읽기 실패는 예외로 올린다."""
    if not tr:
        return 0.0
    due = 0.0
    for raw in _tail_text(tr).splitlines():
        if '"ScheduleWakeup"' not in raw and '"scheduled_task_fire"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "system" and row.get("subtype") == "scheduled_task_fire":
            due = 0.0
            continue
        content = (row.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "ScheduleWakeup"):
                continue
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            if inp.get("stop"):
                due = 0.0
                continue
            at = _row_time(row)
            if not at:
                due = time.time() + WAKEUP_GRACE      # 시각을 못 읽으면 막는 쪽
            elif at < born:
                due = 0.0
            else:
                try:
                    due = at + float(inp.get("delaySeconds") or 0)
                except (ValueError, TypeError):
                    due = time.time() + WAKEUP_GRACE
    return due


TURN_STALE = 1800.0              # 마지막 줄이 이보다 오래됐으면(Esc·오류로 끝난 턴) 진행 중으로 안 본다
_TURN_END = ("stop_hook_summary", "turn_duration")


def _turn_in_progress(tr: Path | None, after: float = 0.0) -> bool:
    """작업 기록으로 본 턴 진행 중 — 마지막 의미 있는 줄이 턴 끝 표시(system stop_hook_summary·turn_duration)나
    Esc 표시가 아니고 user(tool_result 포함)·assistant 면 진행 중. 그 줄이 30분 넘게 오래됐으면 아님.
    attachment·queue-operation·bridge_status 등은 건너뛴다. 읽기 실패는 예외로 올린다."""
    if not tr:
        return False
    if tr.name == "transcript_full.jsonl":            # 제미나이 transcript
        import marina_gemini
        return marina_gemini.turn_busy(tr, after=after)
    if tr.name.startswith("rollout-"):                # 코덱스 rollout — 열린 턴(task_started 뒤 끝 표시 없음)
        import marina_codex
        return marina_codex.turn_busy(tr, after=after)
    for raw in reversed(_tail_text(tr, 300_000).splitlines()):
        try:
            row = json.loads(raw)
        except ValueError:
            continue                                  # 끝에서 자른 첫 줄 등
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        if kind == "system" and row.get("subtype") in _TURN_END:
            return False
        if kind not in ("user", "assistant"):
            continue
        if kind == "user" and "[Request interrupted by user" in raw:
            return False
        at = _row_time(row) or tr.stat().st_mtime
        return time.time() - at < TURN_STALE
    return False


def _restart_blockers(rec: dict[str, Any]) -> list[str]:
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    def num(name: str) -> float:
        try:
            return float((sd / name).read_text())
        except (OSError, ValueError):
            return 0.0
    out = []
    name = str(rec.get("tmux") or "")
    alive = bool(name) and ms.tmux_alive(name)
    tr = _session_transcript(rec)
    # 턴 끝 기록은 Esc·API 오류로 끝난 턴엔 안 남는다 — 10분 지난 턴은 화면만 본다(리뷰 I1)
    turn = num("turn-at")
    if (turn > num("stopped-at") and time.time() - turn < 600) or _room_busy(rec)[1]:
        out.append("작업 중")
    if _turn_in_progress(tr, _session_born(name) if ms.agent_mod(rec) else 0.0):                        # 화면·turn-at 이 놓친 긴 턴(2026-10-07 사고)
        out.append("턴 진행 중")
    t = live_tasks(rec) if alive else []
    if t:
        out.append(f"백그라운드 {len(t)}")
    shells = (0 if ms.is_gemini(rec) else marina_codex_terms(name) if ms.is_codex(rec) else _pane_shells(name)) if alive else 0     # 기록(끝 2MB)이 놓친 셸도 — 화면에 N shell 이 보이면 그것으로 막는다
    if shells > 0:
        out.append(f"백그라운드 셸 {shells}")
    if alive:
        tail = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-8:]
        if any(l.strip() == "⏺ main" for l in tail):    # 아래 에이전트 목록 = SendMessage 로 맡긴 팀 에이전트(재시작하면 같이 죽는다, 실사용)
            out.append("팀 에이전트 일하는 중")
        if _pane_permission(name):                   # 서브에이전트 권한 창은 perm-*.json 이 안 생긴다
            out.append("권한 창 기다림")
    # 화면 말고 작업 기록으로도 — 백그라운드·이름 붙은 팀 에이전트, 안 끝났으면 30분까지 조용해도 일하는 중
    agents = _agents_running(rec, RESTART_AGENT_FRESH)
    if agents:
        out.append(f"에이전트 {len(agents)}개 일하는 중")
    due = _pending_wakeup(tr, _session_born(name) if alive else 0.0)
    if due and due + WAKEUP_GRACE > time.time():
        out.append("예약 기다림")
    if alive and _pending_crons(tr, _session_born(name)):
        out.append("예약 기다림(cron)")
    if alive and tr and _live_monitors(tr, _session_born(name)):
        out.append("감시 중(Monitor)")
    if (sd / "question.json").exists():
        out.append("질문 답 기다림")
    if list(sd.glob("perm-*.json")):
        out.append("권한 버튼 기다림")
    try:
        if tr and time.time() - tr.stat().st_mtime < 30:
            out.append("방금 메시지·작업 기록이 움직임")
    except OSError:
        pass
    return out


def restart_blockers(rec: dict[str, Any]) -> list[str]:
    """안전 재시작을 막는 이유(훅·작업 기록 기준). 빈 목록이면 지금 재시작해도 된다.
    판정 중 예외(기록 못 읽음 등)는 '막는다' — 모르면 죽이지 않는다."""
    try:
        return _restart_blockers(rec)
    except Exception as exc:
        return [f"판정 실패({type(exc).__name__}: {str(exc)[:80]})"]


def _restart_lock_path() -> Path:
    return ms.marina_home() / "restart-wait.lock"


def _write_restart_status(fh: Any, remaining: list[str], started: float) -> None:
    fh.seek(0)
    fh.truncate()
    fh.write(json.dumps({"pid": os.getpid(), "startedAt": started, "remaining": remaining}, ensure_ascii=False))
    fh.flush()


def _acquire_restart_lock(remaining: list[str]) -> Any:
    """재시작 대기는 한 번에 하나 — flock. 이미 있으면 SessionError(pid). 잠금 파일에 pid·시작·남은 세션을 적는다."""
    import fcntl
    path = _restart_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        st = restart_status(_locked=True)
        raise ms.SessionError(f"이미 재시작 대기가 돌고 있다(pid {st['pid'] if st else '?'}) — 끝내려면 marina session restart --cancel")
    _write_restart_status(fh, remaining, time.time())
    return fh


def _release_restart_lock(fh: Any) -> None:
    import fcntl
    try:
        fh.seek(0)
        fh.truncate()
        fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


def restart_status(_locked: bool = False) -> dict[str, Any] | None:
    """돌고 있는 재시작 대기의 {pid, startedAt, remaining}. 없으면 None(잠금이 안 잡혀 있으면 남은 파일은 낡은 것)."""
    import fcntl
    try:
        fh = open(_restart_lock_path(), "a+")
    except OSError:
        return None
    try:
        if not _locked:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                pass                                   # 누가 쥐고 있다 = 돌고 있다
            else:
                fcntl.flock(fh, fcntl.LOCK_UN)
                return None
        fh.seek(0)
        try:
            st = json.loads(fh.read() or "null")
        except ValueError:
            return None
        return st if isinstance(st, dict) and st.get("pid") else None
    finally:
        fh.close()


def restart_cancel() -> int | None:
    """돌고 있는 재시작 대기 프로세스를 끝낸다. 끝낸 pid, 없으면 None."""
    import signal
    st = restart_status()
    if not st:
        return None
    try:
        os.kill(int(st["pid"]), signal.SIGTERM)
    except (OSError, ValueError):
        return None
    return int(st["pid"])


def safe_restart(refs: list[str], wait: float = 30 * 60.0, poll: float = 15.0,
                 log: Any = None, quiet: float = RESTART_QUIET,
                 reasons: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """막는 이유가 없는 상태가 quiet 초 연속으로 이어질 때만(폴링마다 다시 확인, 중간에 막히면 처음부터) 하나씩 재시작한다.
    tmux_stop 직전에도 한 번 더 확인(살아 있는 세션만 — 꺼진 세션은 그냥 시작). 풀릴 때까지 기다리다 시간이 지나면 남은 것을 돌려준다.
    reasons 를 주면 못 한 세션의 마지막 막은 이유를 채운다. 재시작 대기는 한 번에 하나(잠금)."""
    lock = _acquire_restart_lock(list(dict.fromkeys(refs)))
    try:
        return _safe_restart(refs, wait, poll, log, quiet, reasons if reasons is not None else {}, lock)
    finally:
        _release_restart_lock(lock)


def _stop_start(ref: str, rec: dict[str, Any], stop: bool, on_stop: Any = None) -> tuple[list[str], list[str], bool]:
    """(started, failed, up) — 방 잠금을 쥔 채 stop → start. 그 사이에 글이 와도 깨우기(wake)는 busy 로 물러난다.
    잠금을 기다리는 사이 깨우기가 먼저 띄웠으면 cmd_start 는 아무것도 안 하고 돌아온다 — 떠 있으면 up(실패 아님)."""
    name, sd, t0 = str(rec.get("tmux") or ""), Path(str(rec.get("stateDir") or "/nonexistent")), time.time()
    t_start = t0
    with ms.room_lock(sd, wait=ms.ROOM_LOCK_WAIT) as got:
        if not got:
            _log(f"restart {ref}: 방 잠금을 못 잡고 진행(깨우기와 겹칠 수 있다)")
        killed_at = 0.0
        if stop and ms.tmux_alive(name):
            killed_at = time.time()
            ms.tmux_stop(name)
            if on_stop:
                on_stop()
        t_start = time.time()                  # 실제 기동 시각 — 잠금을 기다린 시간은 빼고
        started, failed = ms.start_with_launch_env(ref, sd) if ms.launched_by() == "daemon" else ms.cmd_start(ref)
        if started:
            up = True
        elif failed:
            up = False
        else:                                  # 아무것도 안 했다 = 이미 떠 있다. 죽인 방이면 '새로 뜬' 세션일 때만 성공(kill 이 안 먹은 옛 세션을 가리지 않게)
            up = ms.tmux_alive(name) and (not killed_at or _session_born(name) >= int(killed_at))
    _settle_after_restart(rec, sd, t0, t_start)
    return started, failed, up


def _settle_after_restart(rec: dict[str, Any], sd: Path, t0: float, started: "float | None" = None) -> None:
    """재시작한 방은 항상 — 새 세션이 못 받은 글이 있는지 한 번 보게 한다(깨우기가 busy 표식을 못 남기고 지나간 경합도 덮는다).
    기준은 실제 기동 시각. 재시작 중에 온 글을 깨우기가 busy 로 돌려보냈다면(표식) 그 글까지 닿게 t0(재시작 시작)부터."""
    base = time.time() if started is None else started
    try:
        if float((sd / "wake-busy-at").read_text()) >= t0:
            base = t0
            (sd / "wake-busy-at").unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    if rec.get("channelId") and ms.tmux_alive(str(rec.get("tmux") or "")):
        import marina_discord_wake as mw
        mw._spawn_settle(str(rec["channelId"]), base)


def force_restart(refs: list[str], log: Any = None) -> tuple[list[str], list[str]]:
    """사람이 시킨 강제 재시작 — 막는 이유는 찍기만 하고 무시, 대기·조용한 시간 없이 바로 stop → start.
    재시작 대기 잠금은 그대로 지킨다(다른 대기가 돌고 있으면 SessionError). 못 켠 세션은 사유와 켜는 법을 담은 줄로 돌려준다.
    세션 하나가 예외로 실패해도 나머지는 계속한다."""
    lock = _acquire_restart_lock(list(dict.fromkeys(refs)))
    try:
        done, failed = [], []
        for ref in dict.fromkeys(refs):
            try:
                rec = ms.find_session(ref)
                name = str(rec.get("tmux") or "")
                alive = ms.tmux_alive(name)
                why = restart_blockers(rec) if alive else []
                if log:
                    log(f"강제 재시작: {ref} — 무시한 것: {'·'.join(why) if why else '막는 이유 없음'}")
                started, why_not, up = _stop_start(ref, rec, alive, on_stop=lambda r=rec: _drop_pending_prompts(r))
                if up:
                    done.append(ref)
                    if log:
                        log(f"✓ 재시작: {ref}" if started else f"✓ 이미 떠 있음: {ref}")
                    continue
                detail = "; ".join(why_not) or "시작되지 않았다"
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
            failed.append(f"✗ {detail} — 지금 꺼져 있다: marina session start {ref}")
        return done, failed
    finally:
        _release_restart_lock(lock)


ACCOUNT_TURN_GRACE = 180.0
_LIMIT_DIALOG = re.compile(r"Stop and wait for limit|Usage limit reached|hit your .{0,30}limit", re.I)


def _pane_limit(name: str) -> bool:
    """Claude Code 사용량 한도 선택 창('Stop and wait for limit to reset' 등)에 멈춰 있나 — 이건 바쁨이 아니라 먹통이다."""
    if not name or not ms.tmux_alive(name):
        return False
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-25:]
    return any(_LIMIT_DIALOG.search(l) for l in lines)


def account_switch_restart(ref: str, grace: float = ACCOUNT_TURN_GRACE, poll: float = 5.0) -> bool:
    """/account 로 계정이 바뀐 방을 다시 띄운다 — 뒤에서 도는 일(셸·대기 루프·에이전트)은 기다리지 않고 끊는다.
    지금 턴이 진행 중(화면 스피너)일 때만 그 끝을 grace 초까지 기다리고, 넘기거나 한도 창이면 바로 강제 재시작.
    방 채널에 기다리는 것·끊은 것·결과를 알린다(조용히 포기하는 경로 없음)."""
    try:
        rec = ms.find_session(ref)
    except ms.SessionError as exc:
        _log(f"account_switch_restart {ref}: {exc}")
        return False
    name = str(rec.get("tmux") or "")
    ch = str(rec.get("channelId") or "")
    def say(text: str) -> None:
        if not ch:
            return
        try:
            _dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", {"content": text[:1900], "allowed_mentions": {"parse": []}})
        except ms.SessionError as exc:
            _log(f"account_switch_restart say {ref}: {exc}")
    alive = ms.tmux_alive(name)
    note = ""
    if alive and _pane_limit(name):
        note = "사용량 한도 창에 멈춰 있어 바로 "
    elif alive and _room_busy(rec)[1]:
        say(f"🔑 계정을 바꾸려고 지금 턴이 끝나길 최대 {int(grace)}초 기다릴게(셸·대기·에이전트는 안 기다려)")
        end = time.time() + grace
        while time.time() < end and _room_busy(rec)[1] and not _pane_limit(name):
            time.sleep(poll)
        if _room_busy(rec)[1] and not _pane_limit(name):
            note = f"{int(grace)}초가 지나도 턴이 안 끝나 강제로 "
        else:
            note = "턴이 끝나서 "
    else:
        note = "기다리지 않고 "
        say("🔑 계정을 바꾸려고 기다리지 않고 바로 다시 띄울게")
    cut = restart_blockers(rec) if alive else []
    try:
        _done, failed = force_restart([ref])
    except Exception as exc:
        _done, failed = [], [f"✗ {str(exc) or type(exc).__name__}"]
    if failed:
        say(f"🔑 계정 바꾸는 재시작 실패 — {'; '.join(failed)}")
        return False
    if note.startswith("사용량 한도") and _recent_failover(Path(str(rec.get("stateDir") or "/nonexistent"))):
        return True       # 한도 바꿈은 failover 가 이미 한 줄로 알렸다 — 한도 창에선 '끊은 것' 신호도 다 낡은 값이라 덧붙이면 헷갈린다(형 2026-11-17)
    say(f"🔑 {note}다시 띄웠어 ✓" + (f" (끊은 것: {'·'.join(cut)})" if cut else ""))
    return True


def _recent_failover(sd: Path, within: float = 600.0) -> bool:
    """한도로 계정을 바꾼 지 within 초 안인가(account-failover-at)."""
    try:
        return time.time() - float((sd / "account-failover-at").read_text(encoding="utf-8").strip() or 0) < within
    except (OSError, ValueError):
        return False


ACCOUNT_FAILOVER_COOLDOWN = 1800.0     # 같은 방은 30분에 한 번 — 둘 다 바닥인 두 계정 사이를 오가지 않게
_FAILOVER_KEYS = ("fiveHour", "weekly")  # 모델 전용 창(fableWeekly 등)은 다른 모델로 돌면 상관없어 판정에서 뺀다


_SENT_PROMPT = re.compile(r"^❯\s+\S")


def limit_is_latest(lines: list[str]) -> bool:
    """한도 문구가 마지막으로 보낸 입력(❯ …) **뒤에** 있나 — 다시 띄운 뒤 대화 기록에 남은 옛 한도 문구로 또 바꾸지 않게."""
    hit = max((i for i, l in enumerate(lines) if _LIMIT_DIALOG.search(l)), default=-1)
    sent = max((i for i, l in enumerate(lines) if _SENT_PROMPT.match(l)), default=-1)
    return hit > sent


def _pane_limit_latest(name: str) -> bool:
    if not name or not ms.tmux_alive(name):
        return False
    return limit_is_latest((ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-40:])


def _exhausted(windows: "list[dict[str, Any]] | None") -> bool:
    return any(str(w.get("key")) in _FAILOVER_KEYS and float(w.get("usedPercent") or 0) >= 98.0 for w in windows or [])


def _all_account_usage() -> dict[str, list[dict[str, Any]]]:
    return dict(account_usage(), **{ms.ACCOUNT_DEFAULT: _usage()})


def _say_channel(ch: str, text: str) -> None:
    if not ch:
        return
    try:
        _dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", {"content": text[:1900], "allowed_mentions": {"parse": []}})
    except ms.SessionError as exc:
        _log(f"account_failover say {ch}: {type(exc).__name__}")


def _free_at(windows: "list[dict[str, Any]] | None") -> float:
    """이 계정을 다시 쓸 수 있는 때 = 바닥난 창들 중 가장 늦게 풀리는 것(5시간 창이 풀려도 주간이 바닥이면 못 쓴다)."""
    ts = [float(w.get("resetsAt") or 0) for w in windows or []
          if str(w.get("key")) in _FAILOVER_KEYS and float(w.get("usedPercent") or 0) >= 98.0 and w.get("resetsAt")]
    return max(ts) if ts else 0.0


def write_account_state(by: "dict[str, list[dict[str, Any]]]", now: float) -> None:
    """계정마다 '다시 쓸 수 있는 때'(바닥 아니면 0)를 accounts/state.json 에 — 방을 띄울 때 바닥난 계정을 피하려고 읽는다."""
    d = {"at": now, "freeAt": {n: ((_free_at(w) or now + 3600.0) if _exhausted(w) else 0.0) for n, w in by.items()}}
    try:
        ms.accounts_dir().mkdir(parents=True, exist_ok=True)
        tmp = ms.accounts_dir() / "state.json.tmp"
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(ms.accounts_dir() / "state.json")
    except OSError as exc:
        _log(f"account state write: {type(exc).__name__}")


def _spawn_account_restart_many(refs: list[str]) -> None:
    """한 tick 에 바꾼 방들을 재시작 한 번으로 — 방마다 따로 띄우면 재시작 잠금 하나를 두고 서로 실패한다(리뷰 I1)."""
    log = ms.marina_home() / "account-restart.log"
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "restart", *refs, "--account-switch"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def account_failover_tick(now: "float | None" = None, limited=None, usage=None, spawn=None, say=None,
                          busy=None, restarting=None) -> list[str]:
    """계정 상호보완(형 2026-11-12): 사용량 한도에 멈춘 클로드 방을 여유 있는 다른 계정으로 바꿔 같은 대화로 다시 띄운다.
    화면 문구만 믿지 않는다 — 지금 계정의 사용량이 실제로 바닥이고, 방이 일하는 중이 아닐 때만(리뷰 C1·C2: 코드·로그에
    찍힌 같은 문구나 다시 띄운 뒤 남은 옛 문구로 멀쩡한 방을 끊지 않게). 다른 계정도 바닥이면 바꾸지 않고 풀리는 때만,
    그 시각이 바뀔 때만 알린다. 바꾼 계정은 잠시다 — 원래 계정이 풀리면 account_return_tick 이 방이 쉴 때 되돌린다."""
    now = time.time() if now is None else now
    limited = limited or _pane_limit_latest
    spawn = spawn or _spawn_account_restart_many
    say = say or _say_channel
    busy = busy or (lambda name: _pane_busy(name)[1])
    restarting = restarting or restart_status
    if restarting():
        return []                 # 다른 재시작(안전 재시작 대기 등)이 잠금을 쥐고 있다 — 다음 tick 에
    by: "dict[str, list[dict[str, Any]]] | None" = None
    moved: list[str] = []
    for rec in ms.load_sessions():
        if ms.agent_mod(rec):
            continue
        sd, name = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("tmux") or "")
        if not sd.is_dir() or not limited(name) or busy(name):
            continue
        mark = sd / "account-failover-at"
        try:
            last = float(mark.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            last = 0.0
        if now - last < ACCOUNT_FAILOVER_COOLDOWN:
            continue
        if by is None:
            by = (usage or _all_account_usage)() or {}
        cur, ch = ms.running_account(sd), str(rec.get("channelId") or "")
        if not _exhausted(by.get(cur)):
            continue              # 화면엔 한도 문구가 보여도 지금 계정은 여유 — 옛 문구거나 출력 속 같은 글자다
        mark.write_text(f"{now}\n", encoding="utf-8")
        others = ms.failover_order(cur)
        free = [n for n in others if not _exhausted(by.get(n))]
        if not free:
            ats = [t for t in (_free_at(by.get(n)) for n in [cur] + others) if t]
            when = time.strftime("%m-%d %H:%M", time.localtime(min(ats))) if ats else "알 수 없음"
            wait = sd / "account-failover-wait"
            try:
                told = wait.read_text(encoding="utf-8").strip()
            except OSError:
                told = ""
            if told != when:
                say(ch, f"⏳ {ms.account_label(cur)} 계정 한도에 걸렸는데 다른 계정도 바닥이야 — 다시 쓸 수 있는 가장 빠른 때: {when}"
                        " (풀리면 내가 이 방을 깨워 이어서 하게 할게)")
                wait.write_text(when + "\n", encoding="utf-8")
            _mark_stalled(sd, min(ats) if ats else now + 3600.0)
            continue
        to = free[0]
        ms.fallback_account(sd, to)
        ref = f"{rec.get('project')}/{rec.get('task')}"
        say(ch, f"🔑 {ms.account_label(cur)} 계정 한도라 {ms.account_label(to)} 계정으로 바꿔 같은 대화를 이어 띄울게")
        _mark_stalled(sd, 0.0, restarted=True)   # 다시 뜬 뒤 '이어서 해' 를 넣는다 — 재시작만으론 멈췄던 일이 다시 안 굴러간다
        moved.append(ref)
        _log(f"account_failover {ref}: {cur} → {to}")
    if moved:
        spawn(moved)
    return moved


# 원래 계정이 이만큼 아래여야 되돌린다 — 막 풀려 거의 찬 계정으로 갔다 또 넘어오지 않게. 주간은 더 낮게: 남은 몇 %는
# 바쁜 날 반나절이면 닳아 되돌림 한 번이 한도 한 번을 부른다(리뷰 I4).
ACCOUNT_RETURN_MAX_USED = {"fiveHour": 90.0, "weekly": 80.0}


def _roomy(windows: "list[dict[str, Any]] | None") -> bool:
    ws = [w for w in windows or [] if str(w.get("key")) in _FAILOVER_KEYS]
    return bool(ws) and all(float(w.get("usedPercent") or 0) < ACCOUNT_RETURN_MAX_USED[str(w.get("key"))] for w in ws)


def _spawn_safe_restart(refs: list[str]) -> None:
    """되돌림은 급하지 않다 — 안전 재시작(조용한 시간을 재고 죽이기 직전에 다시 본다)으로, 2분 안에 안 쉬면 포기한다
    (리뷰 I2: 강제 경로는 그 사이 시작된 일을 끊는다). 오래 쥐면 한도 재시작이 잠금을 못 잡으니 짧게."""
    log = ms.marina_home() / "account-restart.log"
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "restart", *refs, "--wait", "120"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def account_return_tick(now: "float | None" = None, usage=None, blockers=None, limited=None, spawn=None, say=None,
                        restarting=None) -> list[str]:
    """한도로 잠시 옮긴 방을 원래 계정이 풀리면 되돌린다(2026-11-15 형: b 가 풀렸는데 한도 때 옮긴 a 에 박혀 a 만 닳았다).
    떠 있는 방은 일을 안 할 때만(뒤 셸·에이전트도 없을 때) 같은 대화로 다시 띄운다 — 급한 일이 아니라 끊지 않는다.
    잠든 방은 고정만 되돌린다(깰 때 원래 계정으로 뜬다). 사용량을 모르거나 거의 찼으면 그대로."""
    now = time.time() if now is None else now
    blockers = blockers or restart_blockers
    limited = limited or _pane_limit_latest
    spawn = spawn or _spawn_safe_restart
    say = say or _say_channel
    restarting = restarting or restart_status
    by: "dict[str, list[dict[str, Any]]] | None" = None
    back: list[str] = []
    recs = [r for r in ms.load_sessions() if not ms.agent_mod(r)]
    if any(Path(str(r.get("stateDir") or "/nonexistent"), LIMIT_STALLED).is_file() for r in recs):
        return back                       # 한도 처리(바꿔 띄우기·깨우기) 중인 방이 있다 — 재시작 잠금을 두고 다투지 않게 미룬다(리뷰 I1)
    for rec in recs:
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        origin = ms.account_origin(sd, chat=str(rec.get("kind") or "") in ms.CHAT_KINDS) if sd.is_dir() else ""
        if not origin:
            continue
        cur = ms.account_of(sd)
        if origin == cur:
            ms.restore_account(sd)        # 그새 원래 계정으로 다시 옮겨졌다 — 기억만 정리
            continue
        try:
            last = float((sd / "account-failover-at").read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            last = 0.0
        if now - last < ACCOUNT_FAILOVER_COOLDOWN:
            continue                      # 막 옮겼다
        if by is None:
            by = (usage or _all_account_usage)() or {}
        if not _roomy(by.get(origin)):
            continue
        name = str(rec.get("tmux") or "")
        ref, ch = f"{rec.get('project')}/{rec.get('task')}", str(rec.get("channelId") or "")
        if not (name and ms.tmux_alive(name)):
            ms.restore_account(sd)
            _log(f"account_return {ref}: {cur} → {origin} (잠든 방, 고정만)")
            continue
        if back or restarting() or limited(name) or blockers(rec):
            continue                      # 한 tick 에 한 방만 — 재시작 잠금 하나를 두고 다투지 않게
        ms.restore_account(sd)
        say(ch, f"🔑 원래 {ms.account_label(origin)} 계정이 풀려서 {ms.account_label(cur)} 에서 되돌려 같은 대화로 다시 띄울게")
        back.append(ref)
        _log(f"account_return {ref}: {cur} → {origin}")
    if back:
        spawn(back)
    return back


LIMIT_STALLED = "limit-stalled"
LIMIT_REVIVE_TAIL = ("한도로 멈췄던 일을 바로 이어서 해 줘 — 한도로 끊긴 서브에이전트가 있으면 "
                     "SendMessage 로 이어 가거나 다시 맡겨. 할 일이 없으면 아무것도 하지 마.")


def _revive_texts(acct: str) -> "tuple[str, str]":
    """(방 안 글, 방 채널 한 줄). acct = 떠 있는 방이 쓰는 계정(잠든 방은 '' — 깨울 때 여유 계정을 고른다).
    2026-11-20 형: '한도 풀려서 이어서 하게 했대' 를 보고 B 로 넘어간 줄 알았다 — 어느 계정이 풀렸는지·계정은 그대로인지 밝힌다."""
    if acct:
        who = f"이 방이 쓰는 {ms.account_label(acct)} 계정 한도가 다시 풀렸어(계정은 그대로야)"
        return f"[마리나] {who}. {LIMIT_REVIVE_TAIL}", f"🔄 {who}. 한도로 멈췄던 이 방을 깨워 이어서 하게 했어"
    return (f"[마리나] 한도로 멈춰 잠들었던 방이라 지금 여유 있는 계정으로 다시 띄웠어. {LIMIT_REVIVE_TAIL}",
            "🔄 한도로 멈춰 잠들었던 방을 지금 여유 있는 계정으로 깨워 멈췄던 일을 이어서 하게 했어")


def _mark_stalled(sd: Path, free_at: float, restarted: bool = False) -> None:
    """restarted: 이미 같은 대화로 다시 띄웠다 — 다시 뜬 화면엔 대화 기록의 옛 한도 문구가 그대로 보여
    '한도 창이 남았다'로 또 띄우면 1분마다 되풀이한다(2026-11-13 00:20 qwen 방 B→A 뒤 세 번)."""
    try:
        (sd / LIMIT_STALLED).write_text(json.dumps({"freeAt": free_at, "restarted": restarted}), encoding="utf-8")
    except OSError:
        pass


REVIVE_RETRY_S = 120.0         # 깨우기 글을 뒤에서 보내는 동안 다시 안 보내고, 실패하면 이만큼 뒤에 다시


def revive_deliver(sd: str, ref: str, kind: str, text: str) -> None:
    """뒤 프로세스: 글을 넣고 **성공했을 때만** 표시를 지운다 — 재시작이 방 잠금을 쥐고 있어 실패하면 표시가 남아 다음에 다시(리뷰 I1)."""
    os.environ["PATH"] = ms.daemon_path() + ":" + os.environ.get("PATH", "")
    import marina_discord_wake as mw
    try:
        how = mw.say(ref, text, source="say") if kind == "chat" else mw.room_send(ref, text, wake=True)
    except Exception as exc:
        _log(f"limit_revive {ref}: 전달 실패 — {exc}")
        return
    Path(sd, LIMIT_STALLED).unlink(missing_ok=True)
    _log(f"limit_revive {ref}: {how}")


def _spawn_revive(rec: dict[str, Any], text: str) -> None:
    """깨우기는 뒤에서 — 방이 바쁘면 쉬는 틈을 기다리므로 봇 루프를 막지 않게. 채팅방은 say, 개발 방은 room-send --wake."""
    here = str(Path(__file__).resolve().parent)
    args = [str(rec.get("stateDir")), f"{rec.get('project')}/{rec.get('task')}", str(rec.get("kind") or ""), text]
    with open(ms.marina_home() / "account-restart.log", "a") as fh:
        subprocess.Popen([sys.executable, "-c", "import sys, marina_discord_bot as mb; mb.revive_deliver(*sys.argv[1:])", *args],
                         cwd=here, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def limit_revive_tick(now: "float | None" = None, free_at=None, busy=None, send=None, limited=None, restart=None,
                      say=None) -> list[str]:
    """한도로 멈춘 방을 한도가 풀리면 깨워 이어서 하게 한다(형 2026-11-12: 멈춘 방이 사람이 말 걸 때까지 하루를 놀았다).
    표시(limit-stalled)는 account_failover_tick 이 남긴다.
    - 떠 있는 방: 지금 계정이 풀렸을 때. 화면에 한도 창이 남아 있으면 글이 안 들어가니 먼저 다시 띄우고 다음에(리뷰 I3).
    - 잠든 방: 어느 계정이든 풀리면 — 깨울 때 launch_account 가 여유 계정을 고른다(리뷰 I2).
    - 이미 일하는 중이면 표시만 지운다. 보낸 표시는 뒤 프로세스가 성공했을 때 지운다(리뷰 I1)."""
    now = time.time() if now is None else now
    fa = (free_at or ms._account_free_at)() or {}
    busy = busy or (lambda name: _pane_busy(name)[1])
    send = send or _spawn_revive
    limited = limited or _pane_limit_latest
    restart = restart or _spawn_account_restart_many
    def usable(n: str) -> bool:
        return fa.get(n, 0.0) <= now and (n == ms.ACCOUNT_DEFAULT or ms.account_token_file(n) is not None)
    woke: list[str] = []
    for rec in ms.load_sessions():
        kind = str(rec.get("kind") or "")
        if ms.agent_mod(rec) or kind.endswith("lobby"):
            continue
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        mark = sd / LIMIT_STALLED
        if not mark.is_file():
            continue
        try:
            info = json.loads(mark.read_text(encoding="utf-8"))
            at, restarted = float(info.get("freeAt") or 0), bool(info.get("restarted"))
        except (OSError, ValueError, AttributeError, TypeError):
            at, restarted = 0.0, False
        if now < at:
            continue
        name = str(rec.get("tmux") or "")
        alive = ms.tmux_alive(name) if name else False
        ref = f"{rec.get('project')}/{rec.get('task')}"
        if alive:
            if not usable(ms.running_account(sd)):
                continue              # 떠 있는 계정이 아직 바닥 — 다른 계정이 풀렸으면 failover 가 바꿔 띄운다
            if busy(name):
                mark.unlink(missing_ok=True)
                continue              # 누가 먼저 말을 걸어 이미 굴러간다
            if not restarted and limited(name):
                _mark_stalled(sd, now + 60.0, restarted=True)
                restart([ref])        # 한도 창이 남아 있다 — 같은 대화로 다시 띄우고 다음 tick 에 글을 넣는다
                _log(f"limit_revive {ref}: 한도 창이 남아 다시 띄움")
                continue
        elif not any(usable(n) for n in ms.accounts()):
            continue
        _mark_stalled(sd, now + REVIVE_RETRY_S)
        msg, line = _revive_texts(ms.running_account(sd) if alive else "")
        send(rec, msg)
        # 형이 방 채널만 봐도 알게 — 방 안 입력창 글은 Discord 에 안 보인다(2026-11-12 "도는데 도는지도 모르겠고").
        # 계정을 바꿔 띄운 방은 한도가 풀린 게 아니고 failover 가 이미 알렸다 — 안 붙인다(2026-11-17)
        if not restarted:
            (say or _say_channel)(str(rec.get("channelId") or ""), line)
        woke.append(ref)
        _log(f"limit_revive {ref}: 깨우기 보냄")
    return woke


# ── 끝난 자식을 못 본 부모 ── 형 2026-11-18 "넣어야지"
# mdc 방: 리드(배경 팀원)가 시킨 개발자가 끝났는데 완료 알림이 리드에게 안 가서 리드가 안 깨어났고, 리드를 기다리던 방도
# 형이 글을 쓸 때까지 아홉 시간을 섰다. 자식이 끝난 뒤로 부모 기록이 그대로이고 부모가 턴을 끝낸 채면 방을 깨운다.
ORPHAN_WAIT_S = 600.0         # 자식이 끝나고 이만큼 지나도 부모가 그대로면 — 알림이 오는 중일 수 있는 틈
ORPHAN_MAX_AGE_S = 86400.0    # 이보다 오래된 자식은 안 본다(지난 일)
ORPHAN_SEEN = "orphan-wake.json"
ORPHAN_MSG = ("[마리나] 하위 에이전트가 끝났는데 그걸 맡긴 쪽이 그 뒤로 안 깨어났어(완료 알림을 못 받은 것 같아):\n{lines}\n"
              "맡긴 쪽에게 SendMessage 로 결과를 확인하고 이어 가라고 하거나, 네가 직접 이어 가. 이미 처리했으면 아무것도 하지 마.")
ORPHAN_LINE = "- '{parent}' ← '{child}'({ago}분 전 끝남) · 결과 기록: {path}"


def _room_started(rec: dict[str, Any]) -> "float | None":
    """방 tmux 창의 프로세스가 뜬 시각. 다시 뜬 방엔 예전 팀원(in-process)이 없다 — 그 전에 멈춘 짝은 깨울 대상이 아니다(리뷰 I1)."""
    name = str(rec.get("tmux") or "")
    try:
        pid = (ms._tmux("display", "-p", "-t", name, "#{pane_pid}").stdout or "").strip()
        out = subprocess.run(["ps", "-o", "lstart=", "-p", pid], capture_output=True, text=True, timeout=5).stdout.strip()
        return time.mktime(time.strptime(out, "%a %b %d %H:%M:%S %Y")) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _ended_turn(p: Path) -> bool:
    """기록 끝쪽의 마지막 assistant 줄이 end_turn 이면 쉬는 중(도구를 기다리는 중이 아님)."""
    try:
        with open(p, "rb") as fh:
            fh.seek(max(0, p.stat().st_size - 65536))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            m = (json.loads(line).get("message") or {})
        except (ValueError, AttributeError):
            continue
        if isinstance(m, dict) and m.get("role") == "assistant":
            return m.get("stop_reason") == "end_turn"
    return False


def orphan_waits(tr: Path, now: float) -> list[dict[str, Any]]:
    """끝난 자식(meta finished) 뒤로 부모 기록이 안 움직였고 부모가 턴을 끝낸 채인 짝."""
    d = tr.parent / tr.stem / "subagents"
    out: list[dict[str, Any]] = []
    for mp in sorted(d.glob("agent-*.meta.json")) if d.is_dir() else []:
        try:
            if mp.stat().st_mtime < now - ORPHAN_MAX_AGE_S:
                continue              # 끝날 때 meta 도 써진다 — 오래된 건 열지 않는다(방마다 meta 가 백 개 넘음, 리뷰 S1)
        except OSError:
            continue
        meta = _load_json_dict(mp)
        parent = str(meta.get("parentAgentId") or "")
        if not parent or meta.get("finished") is not True:
            continue
        child = mp.name[len("agent-"):-len(".meta.json")]
        cp, pp = d / f"agent-{child}.jsonl", d / f"agent-{parent}.jsonl"
        try:
            c_at, p_at = cp.stat().st_mtime, pp.stat().st_mtime
        except OSError:
            continue
        if not (ORPHAN_WAIT_S <= now - c_at <= ORPHAN_MAX_AGE_S) or p_at >= c_at:
            continue
        pmeta = _load_json_dict(d / f"agent-{parent}.meta.json")
        if pmeta.get("finished") is True or not _ended_turn(pp):
            continue
        out.append({"parent": parent, "parentName": str(pmeta.get("name") or pmeta.get("description") or parent),
                    "child": child, "childDesc": str(meta.get("description") or child), "at": c_at, "parentAt": p_at,
                    "path": str(cp)})
    return out


def orphan_wait_tick(now: "float | None" = None, transcript=None, busy=None, send=None, started=None) -> list[str]:
    """쉬고 있는 클로드 방마다 orphan_waits 를 보고, 처음 보는 짝을 한 글로 모아 방을 깨운다(같은 자식은 한 번만)."""
    now = time.time() if now is None else now
    transcript = transcript or _session_transcript
    busy = busy or _room_busy
    send = send or _spawn_revive
    started = started or _room_started
    woke: list[str] = []
    for rec in ms.load_sessions():
        if ms.agent_mod(rec) or str(rec.get("kind") or "").endswith("lobby"):
            continue
        sd = Path(str(rec.get("stateDir") or ""))
        if not str(rec.get("stateDir") or "") or (sd / LIMIT_STALLED).is_file():
            continue                  # 한도로 멈춘 방은 limit_revive 몫 — 이 글이 들어가면 한도 표시가 지워진다(리뷰 I3)
        tr = transcript(rec)
        waits = orphan_waits(tr, now) if tr else []
        if not waits:
            continue
        seen_p = sd / ORPHAN_SEEN
        seen = set(_load_json_dict(seen_p).get("children") or [])
        new = [w for w in waits if w["child"] not in seen]
        if not new:
            continue
        alive, working = busy(rec)
        if not alive or working:
            continue                  # 꺼진 방은 깨우지 않는다 · 일하는 방은 쉬는 틈에(다음 tick)
        born = started(rec)
        live = [w for w in new if born is None or born < w["parentAt"]]   # 방이 다시 뜨기 전에 멈춘 부모는 이미 없다
        if live:
            send(rec, ORPHAN_MSG.format(lines="\n".join(
                ORPHAN_LINE.format(parent=w["parentName"], child=w["childDesc"], ago=int((now - w["at"]) // 60), path=w["path"])
                for w in live)))
        try:                          # 지금 걸린 것만 남긴다 — 지난 id 가 쌓이지 않게(리뷰 S3)
            keep = {w["child"] for w in waits} & (seen | {w["child"] for w in new})
            seen_p.write_text(json.dumps({"children": sorted(keep)}), encoding="utf-8")
        except OSError:
            pass
        if live:
            ref = f"{rec.get('project')}/{rec.get('task')}"
            woke.append(ref)
            _log(f"orphan_wait {ref}: " + ", ".join(f"{w['parentName']}←{w['childDesc']}" for w in live) + " 끝난 걸 못 봄 — 깨움")
    return woke


def _drop_pending_prompts(rec: dict[str, Any]) -> None:
    """죽은 세션이 남긴 질문·권한 버튼과 기록을 정리한다(기존 정리 함수 — 버튼은 늦게 눌러도 소용없다)."""
    sd, ch = Path(str(rec.get("stateDir") or "/nonexistent")), str(rec.get("channelId") or "")
    if not sd.is_dir():
        return
    try:
        import marina_discord_ask
        marina_discord_ask.done(sd, ch, "재시작으로 취소")
        (sd / "question.json").unlink(missing_ok=True)
    except Exception:
        pass
    try:
        clear_perms(sd, ch)
    except Exception:
        pass


def _safe_restart(refs: list[str], wait: float, poll: float, log: Any, quiet: float,
                  reasons: dict[str, str], lock: Any) -> tuple[list[str], list[str]]:
    pending, done, failures = list(dict.fromkeys(refs)), [], []
    started_at = time.time()
    end = started_at + wait
    clear_since: dict[str, float] = {}
    while pending:
        for ref in list(pending):
            try:
                rec = ms.find_session(ref)
            except ms.SessionError:
                pending.remove(ref)          # 기다리는 사이 지워진 세션 — 나머지는 계속(리뷰 S3)
                continue
            if ms.tmux_alive(str(rec.get("tmux") or "")):
                why = restart_blockers(rec)
                if not why:
                    since = clear_since.setdefault(ref, time.time())
                    if time.time() - since < quiet:
                        reasons[ref] = "조용한 시간 재는 중"
                        continue
                    why = restart_blockers(rec)      # 죽이기 직전 한 번 더
                if why:
                    clear_since.pop(ref, None)
                    reasons[ref] = "·".join(why)
                    continue
                stop = True
            else:
                stop = False                 # 꺼진 세션은 막는 이유 없이 시작만
            started, failed, up = _stop_start(ref, rec, stop)
            pending.remove(ref)
            reasons.pop(ref, None)
            if up:
                done.append(ref)             # 그 사이 깨우기가 먼저 띄웠어도(이미 떠 있음) 떠 있으니 성공
            else:
                failures.append(ref)         # 꺼진 채 남았다 — 성공으로 세지 않는다(리뷰 I4)
            if log:
                log((f"✓ 재시작: {ref}" if started else f"✓ 이미 떠 있음: {ref}") if up else f"✗ {failed}")
        _write_restart_status(lock, list(pending), started_at)
        if not pending or time.time() >= end:
            break
        if log:
            log("기다리는 중: " + ", ".join(f"{r}({reasons.get(r, '')})" for r in pending))
        time.sleep(poll)
    return done, pending + failures


def room_send_busy_after(text: str) -> float:
    """room-send 글은 상대가 계속 바빠도 이만큼 뒤엔 친다(대기열로 들어간다). 그 밖의 글(슬래시·추천)은 쉴 때만."""
    import marina_discord_wake as mw
    return mw.ROOM_SEND_BUSY_TYPE_S if text.startswith(mw.ROOM_SEND_PREFIX) else 0.0


def type_timeout(text: str) -> float:
    """추천은 금방 안 쉬면 포기(옛 추천을 나중에 치지 않게), 슬래시·명령은 끝날 때까지 기다린다(리뷰 I5)."""
    return 120.0 if text.startswith(SUGGEST_MARK) or ms.is_keep_prompt(text) or text == ms.CONTINUE_TEXT else 1800.0


def _restore_suggest(channel: str, msg: str, text: str) -> None:
    """누른 추천을 못 쳤다(세션이 계속 바쁨) — 조용히 사라지지 않게 버튼을 '⚠️ 다시' 로 되살린다(실사용: '둘다해' 유실)."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or not rec.get("stateDir"):
        return
    try:
        _dc(ms.load_config())._req("PATCH", f"/channels/{channel}/messages/{msg}", {"components": [{"type": 1, "components": [
            {"type": 2, "style": 1, "label": ("⚠️ 못 보냄 · 다시: " + text)[:80], "custom_id": SAY_PREFIX + str(channel)}]}]})
    except ms.SessionError:
        return
    ms._write_json(Path(str(rec["stateDir"])) / "suggest.json", {"text": text, "msg": str(msg)})


def input_holds(screen: str, text: str) -> "bool | None":
    """친 글이 입력창에 그대로 남았나 — 마지막 ❯ 줄부터 그 아래 구분선(─) 앞까지(줄바꿈으로 이어진 칸 포함)에 글 머리·꼬리나
    붙여넣기 표시('[Pasted text')가 있으면 True. 입력창(❯)을 못 찾으면 None(모른다 — 호출자가 '갔다'고 단정하지 않는다).
    흐린 글씨(ESC[2m = Claude Code 의 다음 입력 추천)는 내가 친 글이 아니다 — 빼고 본다. 방금 보낸 글이 추천으로 되비치면
    안 들어갔다고 오해해 Enter 를 또 치고, say 는 '넣었는지 모르겠다'로 끝났다(2026-10-16 실측). 화면은 `-e` 로 받아야 한다."""
    box = _input_box_lines(screen)
    if box is None:
        return None
    if "[Pastedtext" in "".join(_ANSI.sub("", ln).strip() for ln in box).replace(" ", ""):
        return True                                   # 접힌 긴 글은 흐리든 아니든 남아 있는 것
    squeezed = "".join(_ANSI.sub("", _DIM.sub("", ln)).strip() for ln in box).replace(" ", "")
    return any(k in squeezed for k in (text[:12].replace(" ", ""), text[-12:].replace(" ", "")))


def _input_box_lines(screen: str) -> "list[str] | None":
    """마지막 ❯ 줄부터 그 아래 구분선(─) 앞까지(줄바꿈으로 이어진 칸 포함). 입력창이 없으면 None."""
    lines = screen.splitlines()
    idx = [i for i, ln in enumerate(lines) if "❯" in _ANSI.sub("", ln)]
    if not idx:
        return None
    tail = lines[idx[-1]:]
    end = next((i for i, ln in enumerate(tail) if i and _ANSI.sub("", ln).lstrip().startswith("─")), len(tail))  # 구분선 아래는 상태줄
    return tail[:end]


def input_box_text(screen: str) -> "str | None":
    """입력창에 쓰여 있는 글(흐린 추천 빼고, 줄 앞뒤 공백 정리해 이음). 입력창이 없으면 None."""
    box = _input_box_lines(screen)
    if box is None:
        return None
    joined = " ".join(_ANSI.sub("", _DIM.sub("", ln)).strip() for ln in box).strip()
    return joined[joined.find("❯") + 1:].strip() if "❯" in joined else joined


STUCK_INPUT = "stuck-input.json"
STUCK_INPUT_S = 60.0


def _human_at_pane(tmux: str, now: float) -> bool:
    """사람이 그 창을 보고 있나 — 보기·복사 모드이거나, 붙은 터미널에서 최근 STUCK_INPUT_S 안에 키를 쳤으면 True."""
    if (ms._tmux("display-message", "-p", "-t", tmux, "#{pane_in_mode}").stdout or "").strip() == "1":
        return True
    for ln in (ms._tmux("list-clients", "-t", tmux, "-F", "#{client_activity}").stdout or "").split():
        try:
            if now - float(ln) < STUCK_INPUT_S:
                return True
        except ValueError:
            continue
    return False


def _stopped_at(sd: Path) -> float:
    """Discord /stop 이 남긴 멈춘 시각(없으면 0)."""
    try:
        return float((sd / "interrupted").read_text().split()[1])
    except (OSError, ValueError, IndexError):
        return 0.0


def stuck_input_tick(now: "float | None" = None, screen=None, busy=None, enter=None, human=None) -> list[str]:
    """쉬는 클로드 방 입력창에 마리나가 친 글('[마리나 …')이 60초 넘게 그대로 남아 있으면 Enter 로 보낸다.
    남아 있으면 입력창이 안 비어 뒤 글이 전부 '못 침'으로 막힌다(2026-11-18 ppojji-launch-dev: 일하는 중 친 글이 대기열에서
    입력창으로 되돌아와 1시간 넘게 남음). 사람이 쓰던 초안(마리나 머리 없음)·일하는 중·꺼진 방·사람이 보고 치는 창은 건드리지 않는다.
    /stop 직후(10분 안) 되돌아온 글은 형이 멈춘 것이라 그 글이 바뀔 때까지 보내지 않는다(리뷰 I1)."""
    now = time.time() if now is None else now
    screen = screen or (lambda r: ms._tmux("capture-pane", "-p", "-e", "-t", str(r.get("tmux") or "")).stdout or "")
    busy = busy or _room_busy
    enter = enter or (lambda r: ms._tmux("send-keys", "-t", str(r.get("tmux") or ""), "Enter"))
    human = human or (lambda r: _human_at_pane(str(r.get("tmux") or ""), now))
    sent: list[str] = []
    for rec in ms.load_sessions():
        if ms.agent_mod(rec) or not str(rec.get("stateDir") or "") or not str(rec.get("tmux") or ""):
            continue
        ref = f"{rec.get('project')}/{rec.get('task')}"
        try:                          # 방 하나의 예외가 뒤 방을 막지 않게(리뷰 S3)
            sd = Path(str(rec["stateDir"]))
            p = sd / STUCK_INPUT
            alive, working = busy(rec)
            text = input_box_text(screen(rec)) if alive and not working else None
            if not text or not text.startswith("[마리나"):
                p.unlink(missing_ok=True)
                continue
            last = _load_json_dict(p)
            if last.get("text") != text or human(rec):     # 새 글이거나 사람이 만지는 중 — 처음부터 다시 잰다(리뷰 I2·S2)
                held = last.get("held") if last.get("text") == text else 0 <= now - _stopped_at(sd) < 600
                ms._write_json(p, {"text": text, "since": now, "held": bool(held)})
                continue
            if last.get("held") or now - float(last.get("since") or now) < STUCK_INPUT_S:
                continue
            enter(rec)
            p.unlink(missing_ok=True)
            sent.append(ref)
            _log(f"stuck_input {ref}: 입력창에 남은 마리나 글 보냄 {text[:60]!r}")
        except Exception as exc:
            _log(f"stuck_input {ref} failed: {type(exc).__name__}: {exc}")
    return sent


def run_slash(tmux: str, cmd: str, channel: str, mid: str, poll: float = 2.0, settle: float = 3.0,
              timeout: float = 1800.0, return_after_type: bool = False, busy_after: float = 0.0,
              guard: "Callable[[], bool] | None" = None) -> bool:
    """Discord 로 온 /compact·/model X·/effort X: 세션이 쉬고 입력창이 정말 비었을 때만 직접 친다(허용 목록은 훅이 거른다).
    권한·선택 창이 떠 있으면 Enter 가 '승인'이 되므로 치지 않는다(리뷰 I1). 대기자끼리는 잠금으로 하나씩(리뷰 I6).
    🗜️/⚙️ → 끝나면 ✅, 못 하면 ⚠️ — 어떤 길로 끝나도 표시가 남지 않게(리뷰 I4).
    busy_after>0(room-send 글): 그만큼 기다려도 안 쉬면 바빠도 빈 입력창에 친다 — 클로드는 일하는 중 친 글을 대기열로 받아 다음 틈에 읽는다.
    쉬길 30분 기다리다 버리면 긴 서브에이전트를 돌리는 방엔 메인 방 지시가 영영 안 들어간다(2026-11-04 image-admin-assets 10건 유실)."""
    import fcntl
    emoji, ok, lockf = ms.slash_emoji(cmd), False, None
    dc = None
    try:
        dc = _dc(ms.load_config()) if mid else None
        if dc is not None:
            try:
                dc.add_reaction(channel, mid, emoji)
            except ms.SessionError:
                pass
        end = time.time() + timeout
        rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(channel)), {})
        sd = Path(str(rec.get("stateDir") or ms.marina_home()))
        lockf = open(sd / "slash.lock", "w")
        codex = ms.agent_mod(rec)         # 코덱스·제미나이 방은 화면·입력창 판정만 그 엔진 것(S2)
        if codex:
            marina_codex = codex

        while True:
            try:
                fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > end:
                    return False
                time.sleep(poll)
        time.sleep(settle)                   # Claude 가 '실행할게' 답하고 턴을 끝낼 틈
        typed, waited_from = False, time.time()
        while time.time() < end:
            alive, busy = (_room_busy(rec) if codex else _pane_busy(tmux))
            if not alive:
                return False
            ms.tmux_leave_mode(tmux)
            if busy and busy_after > 0 and time.time() - waited_from >= busy_after:
                busy = False                 # 빈 입력창(❯ 뒤 공백 — 권한·선택 창 '❯ 1. Yes' 는 아님)에만 친다
            if not busy and (marina_codex.input_empty(tmux) if codex else _input_empty(tmux)):
                if guard is not None and not guard():
                    _log(f"type {tmux}: 정할 때와 달라져 포기 {cmd[:40]!r}")
                    return False             # 치기 직전 마지막 확인(사람이 말했거나 터미널로 봄)
                ms._tmux("send-keys", "-t", tmux, "-l", cmd)
                # 글과 Enter 가 한꺼번에 들어가면 붙여넣기로 보고 Enter 를 줄바꿈으로 먹는다(실사용: '입력함' 인데 안 보내짐)
                time.sleep(float(os.environ.get("MARINA_ENTER_DELAY") or 0.6))
                ms._tmux("send-keys", "-t", tmux, "Enter")
                typed = True
                time.sleep(1.5)
                after = ms._tmux("capture-pane", "-p", *(() if ms.is_gemini(rec) else ("-e",)), "-t", tmux).stdout or ""
                for _ in range(3):                       # Enter 가 붙여넣기 줄바꿈으로 먹히면 글이 입력창에 남는다 — 남아 있는 동안 Enter 를 다시(최대 3번)
                    if (marina_codex.input_holds_text(after) if codex else input_holds(after, cmd)) is not True:
                        break
                    ms._tmux("send-keys", "-t", tmux, "Enter")
                    _log(f"type {tmux}: 입력창에 남아 Enter 다시")
                    time.sleep(1.5)
                    after = ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or ""
                _log(f"type {tmux}: 입력함 {cmd[:60]!r} · 화면 끝: "
                     f"{' | '.join(_ANSI.sub('', after).rstrip().splitlines()[-6:])[:400]!r}")
                if return_after_type:            # room-send: 상대 턴이 끝나길 기다리면 보낸 방의 도구 호출이 그동안 묶인다
                    ok = True
                    return True
                break
            time.sleep(poll)
        if not typed:
            _log(f"type {tmux}: 못 침(쉬는 순간이 안 옴) {cmd[:60]!r}")
            return False
        seen, start = False, time.time()
        while time.time() < end:             # 명령이 돌기 시작했다가(짧으면 못 볼 수도) 끝날 때까지
            time.sleep(poll)
            alive, busy = (_room_busy(rec) if codex else _pane_busy(tmux))
            if not alive:
                return typed
            seen = seen or busy
            if not busy and (seen or time.time() - start > 10 * poll):
                ok = True
                break
        return typed          # 친 것까지가 성공 — 그 턴이 길어 끝을 못 봐도 입력은 들어갔다(리뷰 C1)
    finally:
        if dc is not None:
            for fn, e in ((dc.remove_reaction, emoji), (dc.add_reaction, "✅" if ok else "⚠️")):
                try:
                    fn(channel, mid, e)
                except ms.SessionError:
                    pass
        if lockf:
            lockf.close()
        mark_dirty()


# ── 봇 프로세스·데몬 루프 ────────────────────────────────────────────────────

def _bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/bun", str(Path.home() / ".bun/bin/bun"), "/usr/local/bin/bun"):
        if os.access(cand, os.X_OK):
            return cand
    return ""


def bot_command(cfg: dict[str, Any]) -> dict[str, Any] | None:
    bun = _bun()
    if not bun:
        return None
    env = {k: v for k, v in os.environ.items() if k.startswith("MARINA_") or k in ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "SSH_AUTH_SOCK")}
    env.update(PATH=f"{Path(bun).parent}:/usr/bin:/bin", DISCORD_BOT_TOKEN=ms.read_token(cfg),
               MARINA_GUILD=str(cfg["guildId"]), MARINA_PY=sys.executable, MARINA_BOT_PY=str(Path(__file__).resolve()),
               MARINA_PARENT_PID=str(os.getpid()), **{ms.BOT_MARK: "1"})     # 자식(new-from-text 등)이 '데몬이 띄운다'를 알게
    try:        # 멘션 봇(@클로드·@코덱스·@제미나이) 토큰 — 있는 것만. bot.ts 가 자식에게는 안 물려준다
        import marina_mention
        tokens = marina_mention.available()
    except Exception:
        tokens = {}
    if tokens:
        env["MARINA_MENTION_TOKENS"] = "\n".join(f"{k}={v}" for k, v in sorted(tokens.items()))
    return {"argv": [bun, "bot.ts"], "cwd": str(BOT_DIR), "env": env, "bun": bun}


def _log(msg: str) -> None:
    p = ms.marina_home() / "discord-bot.log"
    try:
        if p.exists() and p.stat().st_size > 1 << 20:
            p.unlink()
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def _plain(text: str) -> str:
    """Discord 에 그대로 보일 글 — 백틱(코드 블록 깨기)·멘션을 무력화."""
    return text.replace("`", "ʼ").replace("@", "@\u200b")


def new_from_text(project: str, user: str, text: str, channel: str, name: str = "형") -> str:
    """[🛠 새 작업 열기] 모달 제출: 글 한 덩이로 워크트리·채널·세션을 연다. 결과는 누른 사람에게 보일 한 줄.
    channel = 버튼이 눌린 채널(그 프로젝트 로비여야 한다)."""
    text = (text or "").strip()
    if not 1 <= len(text) <= 500:
        return "글은 1~500자로 적어 줘"
    try:
        cx = ms.load_config().get("codex")
        panel = cx.get("newPanel") if isinstance(cx, dict) else None
        panel = panel if isinstance(panel, dict) else {}
        if isinstance(cx, dict) and str(channel) in (str(panel.get("channelId")), str(cx.get("newChannelId"))):
            return _codex_new_from_text(project, user, text, name, panel)       # 코덱스 #새-작업 패널 — 로비 세션 없음
        lobby = next((s for s in ms.load_sessions() if s.get("project") == project and s.get("kind") == "dev-lobby"), None)
        if not lobby:
            return "이 프로젝트엔 로비가 없어"
        if str(lobby.get("channelId")) != str(channel):
            return "이 채널의 새 작업 패널이 아니야"
        cfg = ms.load_config()
        dc = _dc(cfg)
        if not _allowed(lobby, str(lobby.get("channelId")), user, dc):
            return "새 작업을 열 권한이 없어"
        return _open_new_task(project, text, name, dc, codex=False)
    except ms.SessionError as exc:
        return str(exc)[:1500]
    except Exception as exc:        # 예상 밖 오류의 원문은 Discord 에 안 보인다 — 로그에만
        _log(f"new-from-text {project} 실패: {exc!r}")
        return "못 열었어 — 마리나 로그를 확인해 줘"


def _open_new_task(project: str, text: str, name: str, dc: ms.Discord, codex: bool) -> str:
    who = (name or "형").strip() or "형"

    def first(ch: str) -> str:
        """채널이 생긴 뒤·세션이 뜨기 전에 📝 를 올려 그 메시지 ID 를 첫 지시에 넣는다(세션이 자기 채널을 알게)."""
        mid = ""
        try:
            mid = dc.post_message(ch, f"📝 {_plain(who)[:40]}: " + _plain(text)[:1800])
        except ms.SessionError:
            pass
        return ms.new_task_first_prompt(text, who, ch, mid)

    slug = ms.unique_slug(project, ms.suggest_slug(text))
    with ms.launch_env_scope(None):        # 새 세션도 사람의 환경(로그인 셸)으로 — 봇의 짧은 PATH 로 뜨지 않게
        extra = {"codex": True} if codex else {}     # 클로드 경로는 예전 호출 그대로
        r = ms.cmd_new(project, slug, ms.extract_base(project, text), start=False, title=ms.task_title(text), first=first, **extra)
    return f"열었어: <#{r['channelId']}>"


def _codex_new_from_text(project: str, user: str, text: str, name: str, panel: dict[str, Any]) -> str:
    """코덱스 #새-작업 패널의 모달 제출. 권한 = 그 프로젝트 allow(로비 세션이 없어 access.json 이 없다)."""
    cfg = ms.load_config()
    if project not in (panel.get("projects") or []) or not isinstance(cfg["projects"].get(project), dict):
        return "이 패널의 프로젝트가 아니야"
    dc = _dc(cfg)
    allow = [str(a) for a in cfg["projects"][project].get("allow") or []]
    if str(user) not in allow or str(user) == dc.me():
        return "새 작업을 열 권한이 없어"
    return _open_new_task(project, text, name, dc, codex=True)


PANEL_EVERY = 600.0
FORUM_ARCHIVE_EVERY = 600.0


def forum_archive_tick(last: float, now: float) -> float:
    """하루 지난 완료 글을 '완료' 보관 포럼으로 옮긴다(10분마다). 실패해도 데몬은 계속 — 새로 확인한 시각을 돌려준다."""
    if now - last < FORUM_ARCHIVE_EVERY:
        return last
    try:
        ms.move_done_posts()
    except Exception as exc:
        _log(f"forum archive 실패: {exc!r}")
    return now


def panel_tick(last: float, now: float) -> float:
    """로비마다 새 작업 패널을 보장(10분마다 + 봇이 뜰 때). 새로 확인한 시각을 돌려준다."""
    if now - last < PANEL_EVERY:
        return last
    for s in ms.load_sessions():
        if s.get("kind") == "dev-lobby":
            try:
                ms.ensure_new_panel(str(s.get("project")))
            except Exception as exc:
                _log(f"new panel {s.get('project')} 실패: {exc!r}")
    try:
        ms.ensure_codex_hub()
    except Exception as exc:
        _log(f"codex hub 실패: {exc!r}")
    return now


_spawn = subprocess.Popen


class Loop:
    """마리나 데몬 스레드 한 바퀴(4초). discord.json 이 없으면 봇을 내리고 아무것도 안 한다(생기면 그때 시작)."""

    def __init__(self) -> None:
        self.dash: dict[str, Any] = {}
        self.codex_dash: dict[str, Any] = {}
        self.meters: dict[str, dict[str, Any]] = {}
        self.codex_meters: dict[str, dict[str, Any]] = {}
        self.gemini_meters: dict[str, dict[str, Any]] = {}
        self.ty: dict[str, float] = {}
        self.words: dict[str, tuple[str, float]] = {}
        self.crashed: dict[str, dict[str, Any]] = {}      # 방 → 마지막으로 떠 있던 시각·그때 일하던 중이었나(crash_tick)
        self.last_words = 0.0
        self.live: set[str] = set()
        self.last_render = -1.0          # 데몬이 막 떴으면 한 번은 그린다
        self.last_weekly = -WEEKLY_EVERY
        self.last_panel = -PANEL_EVERY
        self.last_forum_archive = -FORUM_ARCHIVE_EVERY
        self.last_reconcile = -RECONCILE_EVERY
        self.proc: subprocess.Popen | None = None
        self.next_start, self.backoff, self.started = 0.0, 5.0, 0.0
        self.lockf: Any = None
        self.last_err = ""
        self.vsrv: Any = None            # 결과물 보기 서버(marina_view.ViewServer) — discord.json 의 view 가 있을 때만
        self.last_vsweep = -3600.0       # 보기 기록 정리(원본이 7일 넘게 없는 것) — 한 시간마다
        self.vnext = 0.0                 # 포트를 못 열었으면 이 시각 전엔 다시 안 시도
        self.last_tsweep = -60.0         # 터미널 넘기기 정리(미개봉 10분·무활동 30분) — 1분마다
        self.last_twatch = -TERM_WATCH_EVERY   # 터미널 넘기기 끝 감지 — 5초마다
        self.idler: Any = None           # 쉰 방 내리기(marina_discord_idle.Idler) — 속도 제한(20초 표본·1분에 하나)은 Idler 안
        self.born = time.time()          # 이 데몬이 뜬 시각 — 쉰 방 내리기는 그 뒤 글 이벤트를 받은 표식이 있어야 동작

    def own(self) -> bool:
        """같은 마리나 홈에선 한 인스턴스만(프리뷰 데몬이 실 ~/.marina 를 공유해도 봇이 둘 뜨지 않게, 리뷰 I1)."""
        if self.lockf:
            return True
        import fcntl
        try:
            f = open(ms.marina_home() / "discord-bot.lock", "w")
        except OSError:
            return False
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self.lockf = f
        return True

    def stop_bot(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def supervise(self, cfg: dict[str, Any], now: float) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        if self.proc is not None:        # 죽었다 — 1분 안에 또 죽으면 간격을 늘린다
            self.backoff = min(self.backoff * 2, 300.0) if now - self.started < 60 else 5.0
            _log(f"bot exited {self.proc.returncode}, restart in {self.backoff:.0f}s")
            self.proc = None
            self.next_start = now + self.backoff
            return
        if now < self.next_start:
            return
        cmd = bot_command(cfg)
        if not cmd:
            return
        if not (BOT_DIR / "node_modules").is_dir():
            # 설치 스크립트엔 토큰을 넘기지 않고, 잠금 파일에 적힌 버전만 받는다(리뷰 M2)
            env = {k: v for k, v in cmd["env"].items() if k not in ("DISCORD_BOT_TOKEN", "MARINA_MENTION_TOKENS")}
            subprocess.run([cmd["bun"], "install", "--no-summary", "--frozen-lockfile"], cwd=cmd["cwd"], env=env,
                           capture_output=True, timeout=300)
        with open(ms.marina_home() / "discord-bot.log", "a") as logf:
            self.proc = _spawn(cmd["argv"], cwd=cmd["cwd"], env=cmd["env"], stdout=logf, stderr=logf,
                                         stdin=subprocess.DEVNULL)
        self.started = now

    def view_server(self, cfg: dict[str, Any], now: float) -> None:
        """결과물 보기 서버(스레드). 설정 view 가 있어야 띄우고(없거나 사라지면 내림), 포트가 바뀌면 다시 띄운다.
        포트 충돌은 데몬을 죽이지 않고 60초 뒤 다시 시도한다."""
        import marina_view as mv
        view = cfg.get("view")
        if not isinstance(view, dict):
            self.stop_view()
            return
        try:
            port = int(view.get("port") or mv.DEFAULT_PORT)
        except (TypeError, ValueError):
            port = mv.DEFAULT_PORT
        base = str(view.get("publicBase") or "").strip().rstrip("/")
        if self.vsrv is not None and self.vsrv.want == port and self.vsrv.public_base == base:
            return
        self.stop_view()
        if now < self.vnext:
            return
        srv = mv.ViewServer(port, base, on_share=share_term_screen)
        if srv.start():
            self.vsrv = srv
            _log(f"view server: 127.0.0.1:{srv.port}")
        else:
            self.vnext = now + 60.0
            _log(srv.error)

    def sweep_view(self, now: float) -> None:
        if now - self.last_vsweep < 3600.0:
            return
        self.last_vsweep = now
        import marina_view as mv
        mv.sweep()

    def sweep_term(self, now: float) -> None:
        if now - self.last_tsweep < 60.0:
            return
        self.last_tsweep = now
        import marina_termbridge as tb
        try:
            tb.sweep()
        except Exception as exc:         # 정리가 실패해도 데몬은 계속(토큰은 로그에 안 남는다)
            _log(f"term sweep failed: {exc!r}")

    def watch_term(self, now: float) -> None:
        """넘긴 명령이 끝났는지 5초마다 본다(페이지가 안 열려 있어도). 끝났으면 요청한 세션에 한 번 알린다."""
        if now - self.last_twatch < TERM_WATCH_EVERY:
            return
        self.last_twatch = now
        import marina_termbridge as tb
        for token, data in tb.watch(now):
            try:
                notify_term_done(token, data)
                tb.mark_notified(token)
            except Exception as exc:     # 한 터미널의 실패가 나머지를 막지 않는다 — 알렸다고 안 적었으니 다음 훑기에 다시
                _log(f"term done notify failed: {exc!r}")

    def stop_view(self) -> None:
        srv, self.vsrv = self.vsrv, None
        if srv is not None:
            srv.stop()

    def step(self, now: float) -> bool:
        """설정이 있으면 True."""
        try:
            cfg = ms.load_config()
        except ms.SessionError:
            self.stop_bot()
            self.stop_view()
            return False
        if not self.own():
            return False
        for name, fn in (("bot", lambda: self.supervise(cfg, now)), ("viewsrv", lambda: self.view_server(cfg, now)), ("viewsweep", lambda: self.sweep_view(now)), ("termsweep", lambda: self.sweep_term(now)), ("termwatch", lambda: self.watch_term(now)),
                         ("view", lambda: self.view(now))):
            try:
                fn()
            except Exception as exc:     # 데몬 스레드는 죽으면 안 된다 — 남기되 같은 오류는 한 번만(리뷰 M3)
                err = f"{name} failed: {exc!r}"
                if err != self.last_err:
                    _log(err)
                self.last_err = err
        return True

    def view(self, now: float) -> None:
        with ms.tmux_tick_cache():        # 이 판에서 같은 tmux 조회는 한 번만(데몬 CPU 상시 20~40%, 2026-10-23)
            self._view(now)

    def _view(self, now: float) -> None:
        # 사라진 워크트리 정리·세션 잠금은 그리기보다 먼저 — #상태가 계속 실패해도 돌아야 한다(리뷰 M6)
        if now - self.last_reconcile >= RECONCILE_EVERY:
            self.last_reconcile = now
            try:
                gone = ms.reconcile_gone(now)      # 밖에서 지워진 워크트리의 채널 정리(runtime 은 Discord 를 모른다)
                if gone:
                    _log(f"reconcile: 워크트리가 사라진 세션 정리 {gone}")
            except Exception as exc:
                _log(f"reconcile 실패: {exc!r}")
        try:                              # import 도 안에서 — 내리기 모듈이 깨져도 아래 #상태·typing·권한 창은 계속
            import marina_discord_idle as mi
            self.idler = self.idler or mi.Idler(started=self.born)
            self.idler.tick(now, bot_up=self.proc is not None and self.proc.poll() is None)
        except Exception as exc:          # 내리기가 실패해도 데몬은 계속(모르면 안 내린다)
            _log(f"idle 실패: {exc!r}")
        self.last_panel = panel_tick(self.last_panel, now)
        self.last_forum_archive = forum_archive_tick(self.last_forum_archive, now)
        light = snapshot(full=False)
        typing_tick(light, self.ty, now, self.live)
        try:
            crash_tick(light["sessions"], self.crashed, now)
        except Exception as exc:
            _log(f"crash_tick failed: {exc!r}")
        try:
            pane_perm_tick()
        except Exception as exc:
            _log(f"pane_perm failed: {exc!r}")
        try:
            pane_ask_tick(now=now)
        except Exception as exc:
            _log(f"pane_ask failed: {exc!r}")
        try:
            codex_error_tick(now)
        except Exception as exc:
            _log(f"codex_error failed: {exc!r}")
        try:
            role_events_tick()
        except Exception as exc:
            _log(f"role_events failed: {exc!r}")
        if now - self.last_words >= 30.0:
            self.last_words = now
            try:
                self.live = agent_words_tick(self.words, now)
            except Exception as exc:
                _log(f"agent_words failed: {exc!r}")
            try:
                account_tick()
            except Exception as exc:
                _log(f"account_tick failed: {type(exc).__name__}")
            try:
                write_account_state(_all_account_usage(), now)    # 깨는 방이 바닥난 계정을 피하게(사용량은 캐시라 싸다)
            except Exception as exc:
                _log(f"account_state failed: {type(exc).__name__}")
            moved: "list[str] | None" = None
            try:
                moved = account_failover_tick(now)
            except Exception as exc:
                _log(f"account_failover failed: {type(exc).__name__}: {exc}")
            try:
                if not moved:             # 같은 tick 에 바꿔 띄운 방이 있으면 다음에 — 재시작 잠금 다툼(리뷰 I1)
                    account_return_tick(now)
            except Exception as exc:
                _log(f"account_return failed: {type(exc).__name__}: {exc}")
            try:
                limit_revive_tick(now)
            except Exception as exc:
                _log(f"limit_revive failed: {type(exc).__name__}: {exc}")
            try:
                login_renew_tick(now)
            except Exception as exc:
                _log(f"login_renew failed: {type(exc).__name__}: {exc}")
            try:
                orphan_wait_tick(now)
            except Exception as exc:
                _log(f"orphan_wait failed: {type(exc).__name__}: {exc}")
            try:
                stuck_input_tick(now)
            except Exception as exc:
                _log(f"stuck_input failed: {type(exc).__name__}: {exc}")
        if should_render(now, self.last_render, dirty_mtime(), light["anyBusy"]):
            self.last_render = now
            dashboard_tick(self.dash)
            try:
                dashboard_tick(self.codex_dash, codex=True)      # 코덱스 판 — 실패해도 클로드 판은 이미 그렸다
            except Exception as exc:
                _log(f"codex dashboard failed: {type(exc).__name__}: {exc}")
        if now - self.last_weekly >= WEEKLY_EVERY:
            self.last_weekly = now
            meter_tick(self.meters)
            try:
                codex_meter_tick(self.codex_meters)
            except Exception as exc:
                _log(f"codex meter failed: {type(exc).__name__}: {exc}")
            try:
                gemini_meter_tick(self.gemini_meters)
            except Exception as exc:
                _log(f"gemini meter failed: {type(exc).__name__}: {exc}")


def beat_path() -> Path:
    return ms.marina_home() / "discord-daemon.beat"


def _boot_time() -> float:
    """맥이 부팅한 시각(kern.boottime). 못 읽으면 0 — 모르면 '재부팅 아님'으로 본다(끊긴 방을 켜지 않는 쪽)."""
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"sec\s*=\s*(\d+)", out)
        return float(m.group(1)) if m else 0.0
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0


def _spawn_sweep(since: float, resume: bool = False) -> None:
    wake_py = Path(__file__).resolve().with_name("marina_discord_wake.py")
    subprocess.Popen([sys.executable, str(wake_py), "sweep", str(since), *(["--resume"] if resume else [])], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _spawn_reminders() -> None:
    """때가 된 알림이 있으면 떼어 낸 프로세스로 보낸다. 여기서 직접 보내면 안 된다 —
    say 는 방이 쉬는 순간까지 기다리므로 데몬 루프가 그동안 멈춘다."""
    import marina_discord_brief as mbr
    rows = ms.load_reminders()
    if not rows or not mbr.due_reminders(rows, datetime.datetime.now()):
        return
    me = Path(ms.__file__).resolve()
    subprocess.Popen([sys.executable, str(me), "remind-run"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def run_forever(stop: "Callable[[], bool] | None" = None, max_steps: "int | None" = None) -> None:
    """stop() 이 참이면 끝낸다 — discord 데몬은 플러그인이 업데이트되면 스스로 끝나고 다음 훅이 새 코드로 다시 띄운다(분리 B).
    max_steps 는 테스트용(기본 None = 끝없이)."""
    loop = Loop()
    try:
        prev = beat_path().stat().st_mtime     # 지난 데몬이 마지막으로 살아 있던 때 — 그 뒤 온 글은 이벤트로 못 받았다
    except OSError:
        prev = 0.0                             # 첫 배포: 훑지 않는다(옛 글로 방들이 한꺼번에 깨지 않게)
    swept, last_beat, steps = False, 0.0, 0
    last_check = last_remind = time.time()
    while True:
        ok = loop.step(time.time())
        if ok and not swept:
            swept = True
            if prev:
                try:
                    _spawn_sweep(prev, resume=_boot_time() > prev)     # 일하던 방 다시 켜기는 재부팅 뒤 첫 훑기만(업데이트·크래시 재시작은 아님)
                except OSError as exc:
                    _log(f"sweep 띄우기 실패: {exc!r}")
        if ok and time.time() - last_beat >= 60:
            last_beat = time.time()
            try:
                beat_path().touch()
            except OSError:
                pass
        if time.time() - last_remind >= ms.REMIND_POLL_S:   # 예약 알림 — 봇이 떠 있는지와 무관하게(say 는 tmux 경로)
            last_remind = time.time()
            try:
                _spawn_reminders()
            except Exception as exc:        # 알림 때문에 데몬이 끝나면 안 된다(Loop.step 과 같은 범위)
                _log(f"알림 띄우기 실패: {exc!r}")
        steps += 1
        if max_steps is not None and steps >= max_steps:
            return
        time.sleep(4 if ok else 30)
        if stop and time.time() - last_check >= 60:
            last_check = time.time()
            if stop():
                loop.stop_bot()      # bun 봇도 기다려 끝낸다 — 새 데몬의 봇과 겹치지 않게(리뷰 M2)
                loop.stop_view()     # 보기 서버 포트도 놓는다 — 새 데몬이 같은 포트를 잡게
                return


def main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="marina_discord_bot")
    sub = p.add_subparsers(dest="cmd", required=True)
    it = sub.add_parser("interrupt")
    it.add_argument("--channel", required=True)
    it.add_argument("--user", required=True)
    it.add_argument("--message", required=True)
    pm = sub.add_parser("perm")
    pm.add_argument("--channel", required=True); pm.add_argument("--user", required=True)
    pm.add_argument("--token", required=True); pm.add_argument("--allow", action="store_true"); pm.add_argument("--pick", type=int, default=0)
    sc = sub.add_parser("slash-cmd")
    sc.add_argument("--channel", required=True); sc.add_argument("--user", required=True); sc.add_argument("--name", required=True)
    sc.add_argument("--value", default=""); sc.add_argument("--args", default=""); sc.add_argument("--message", default="")
    sk = sub.add_parser("skills")
    sk.add_argument("--channel", required=True); sk.add_argument("--query", default="")
    sub.add_parser("commands")
    sy = sub.add_parser("say")
    sy.add_argument("--channel", required=True); sy.add_argument("--user", required=True); sy.add_argument("--message", default="")
    sg = sub.add_parser("suggest")
    sg.add_argument("tmux"); sg.add_argument("channel"); sg.add_argument("msg"); sg.add_argument("started", type=float)
    ty = sub.add_parser("type")
    ty.add_argument("tmux"); ty.add_argument("text"); ty.add_argument("channel"); ty.add_argument("mid")
    ty.add_argument("button", nargs="?", default="")
    nt = sub.add_parser("new-from-text")
    nt.add_argument("--project", required=True); nt.add_argument("--user", required=True); nt.add_argument("--text", required=True)
    nt.add_argument("--channel", required=True); nt.add_argument("--name", default="형")
    vw = sub.add_parser("view")
    vw.add_argument("--channel", required=True)
    vw.add_argument("--user", required=True)
    sl = sub.add_parser("slash")
    sl.add_argument("tmux")
    sl.add_argument("command")
    sl.add_argument("channel")
    sl.add_argument("message")
    a = p.parse_args(argv)
    if a.cmd in ("interrupt", "perm", "slash-cmd", "skills", "say", "view"):
        a.channel = ms.room_channel(a.channel)        # 포럼 글 안에서 누른 것 — 봇은 글 id 를 넘기고 방은 장부가 안다
    if a.cmd == "perm":
        try:
            print(perm(a.channel, a.user, a.token, a.allow, a.pick))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "slash-cmd":
        try:
            print(slash(a.channel, a.user, a.name, a.value, a.args, a.message))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "skills":
        rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(a.channel)), None)
        print(json.dumps(list_skills(rec, a.query) if rec and rec.get("kind") not in ms.CHAT_KINDS else [], ensure_ascii=False))
        return 0
    if a.cmd == "commands":
        print(json.dumps(slash_commands(), ensure_ascii=False))
        return 0
    if a.cmd == "say":
        try:
            print(say(a.channel, a.user, a.message))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "suggest":
        run_suggest(a.tmux, a.channel, a.msg, started=a.started)
        return 0
    if a.cmd == "type":
        if typeable(a.text, a.channel):
            keep = ms.is_keep_prompt(a.text) or a.text == ms.CONTINUE_TEXT     # 이어서는 사람 글처럼 다루지만 입력은 같은 확인·기록 경로
            krec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(a.channel)), None) if keep else None
            if keep:
                import marina_discord_idle as mi
            typed = run_slash(a.tmux, a.text, a.channel, a.mid,
                              timeout=float(os.environ.get("MARINA_TYPE_TIMEOUT") or type_timeout(a.text)),
                              busy_after=room_send_busy_after(a.text),
                              return_after_type=keep,       # 캐시 손쓰기는 치기만 하고 끝을 기다리지 않는다(slash.lock 을 오래 쥐지 않게)
                              guard=(lambda: bool(krec) and mi.keep_guard(krec, a.text)) if keep else None)
            if keep and typed and krec:
                mi.keep_done(krec)                          # 친 것까지가 성공 — 그제야 기준 시각을 적는다
            import marina_discord_wake as mw
            if not typed and a.text.startswith(mw.ROOM_SEND_PREFIX):        # room-send 글이 끝내 안 들어갔다 — 조용히 사라지지 않게 대상 채널에 알린다
                _room_send_lost(a.channel, a.text)
            if not typed and a.button:
                _restore_suggest(a.channel, a.button, a.text[len(SUGGEST_MARK):] if a.text.startswith(SUGGEST_MARK) else a.text)
        return 0
    if a.cmd == "new-from-text":
        # 봇이 띄운 python 의 PATH 는 짧다(<bun>:/usr/bin:/bin) — claude·tmux·git 을 찾게 데몬과 같은 경로로 보강
        os.environ["PATH"] = ms.daemon_path() + ":" + os.environ.get("PATH", "")
        print(new_from_text(a.project, a.user, a.text, a.channel, a.name))
        return 0
    if a.cmd == "view":
        try:
            print(view(a.channel, a.user))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "slash":
        if ms.slash_allowed(a.command):
            run_slash(a.tmux, a.command, a.channel, a.message)
        return 0
    try:
        print(interrupt(a.channel, a.user, a.message))
        return 0
    except ms.SessionError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
