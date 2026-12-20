"""제미나이(agy, 형 구독) 사용량 창 — `agy usage` 를 읽어 #상태·숫자판이 쓰는 창 모양으로 바꾼다.
출력(실측 2026-12-03, 탭 구분): `Gemini Models\tWeekly Limit Remaining\t99%\t2026-12-10T04:54:57Z`.
'Claude and GPT models' 줄(agy 클로드 몫)은 claude_windows 로 따로 낸다 — 리셋이 1970(= 안 씀)이면 리셋 시각 없음.

같은 모듈에 대화형 agy 방(kind "gemini") 코드도 둔다 — 아래 "대화형 방" 절. 함수 이름·시그니처는 marina_codex 와 같다(스펙 4.10).
"""
import json
import re
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import marina_session as ms

TTL = 600            # agy 를 매 틱 부르지 않게 10분 캐시(숫자판 이름 변경 주기와 같다)
_cache: Dict[str, Any] = {}
_KINDS = (("Five Hour", "fiveHour", "5시간"), ("Weekly", "weekly", "주간"))


def parse_usage(text: str, group: str = "Gemini") -> List[Dict[str, Any]]:
    """group = 'Gemini' 또는 'Claude'(= 'Claude and GPT models', agy 클로드 몫 — 형 2026-12-08). 리셋이 1970 이면(안 씀) 리셋 시각을 뺀다."""
    found: Dict[str, Dict[str, Any]] = {}
    for line in (text or "").splitlines():
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) < 4 or not cols[0].startswith(group):
            continue
        for head, key, label in _KINDS:
            if cols[1].startswith(head):
                try:
                    left = float(cols[2].rstrip("%"))
                except ValueError:
                    break
                w: Dict[str, Any] = {"key": key, "label": label, "usedPercent": round(100.0 - left, 1)}
                try:
                    at = datetime.fromisoformat(cols[3].replace("Z", "+00:00")).timestamp()
                    if at > 0:
                        w["resetsAt"] = at
                except ValueError:
                    pass
                found[key] = w
                break
    return [found[k] for _, k, _ in _KINDS if k in found]


def _agy() -> Optional[str]:
    path = os.environ.get("PATH", "") + os.pathsep + "/opt/homebrew/bin" + os.pathsep + "/usr/local/bin"
    return shutil.which("agy", path=path)


def _run_usage() -> str:
    agy = _agy()
    if not agy:
        raise OSError("agy 없음")
    got = subprocess.run([agy, "usage"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    return got.stdout or ""


def _log(msg: str) -> None:
    try:
        import marina_discord_bot
        marina_discord_bot._log(msg)
    except Exception:
        pass


def _refresh(run: Callable[[], str]) -> None:
    """agy usage 를 한 번 읽는다(4~5초, 실측). 실패하면 마지막 성공값을 두고 시도 시각만 남긴다(줄이 깜빡이지 않게)."""
    try:
        out = run()
        val, claude = parse_usage(out), parse_usage(out, group="Claude")
        if not val:
            _log(f"gemini usage: 창 없음 — {(out or '').strip().splitlines()[:1]}")
    except (OSError, subprocess.SubprocessError) as exc:
        val, claude = [], []
        _log(f"gemini usage failed: {type(exc).__name__}: {exc}")
    now = time.time()
    if val:
        _cache.update(ok=now, val=val, claude=claude)
    _cache.update(tried=now, busy=False)


GCP_USD_PER_IMAGE = 0.067   # 금액 없는 기록 — Vertex gemini-3.1-flash-image 1K 그림(1,120 토큰 × $60/1M, 2026-12-03 가격표)
USD_KRW = 1450              # #상태 '약 N원' 어림용 고정 환율(정산값 아님)


def images_today() -> Dict[str, Any]:
    """오늘(한국 날짜) 그린 그림 장수 — shared/bin/gemini-image(-gcp) 가 한 장마다 남기는 기록.
    agy = 형 구독 한도 안, gcp = 한도가 끝나 오베이션 개인 GCP 로 넘긴 것(장당 과금)."""
    from datetime import timedelta, timezone
    day = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    home = os.environ.get("MARINA_HOME") or os.path.expanduser("~/.marina")
    got: Dict[str, Any] = {"agy": 0, "gcp": 0, "gcpUsd": 0.0}
    try:
        with open(os.path.join(home, "state", "gemini-image.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and str(e.get("ts", "")).startswith(day) and e.get("via") in ("agy", "gcp"):
                    got[e["via"]] += 1
                    if e["via"] == "gcp":
                        try:
                            got["gcpUsd"] += float(e.get("usd", GCP_USD_PER_IMAGE))
                        except (TypeError, ValueError):
                            got["gcpUsd"] += GCP_USD_PER_IMAGE
    except OSError:
        pass
    return got


def rate_windows(run: Optional[Callable[[], str]] = None, wait: bool = False) -> List[Dict[str, Any]]:
    """Gemini 5시간·주간 창 — 마지막으로 읽은 값. 10분 지나면 뒤에서 다시 읽는다(데몬 틱을 막지 않게, wait=True 면 기다린다 — 시험용).
    TTL×3 넘게 못 읽었으면(agy 없음·로그인 풀림) 빈 목록 — 묵은 값을 지금 값처럼 보이지 않는다."""
    now = time.time()
    if now - float(_cache.get("tried") or 0) >= TTL and not _cache.get("busy"):
        _cache["busy"] = True
        if wait:
            _refresh(run or _run_usage)
        else:
            threading.Thread(target=_refresh, args=(run or _run_usage,), name="gemini-usage", daemon=True).start()
    if now - float(_cache.get("ok") or 0) <= TTL * 3:
        return list(_cache.get("val") or [])
    return []


def claude_windows(run: Optional[Callable[[], str]] = None, wait: bool = False) -> List[Dict[str, Any]]:
    """agy 클로드 몫('Claude and GPT models') 5시간·주간 창 — 같은 `agy usage` 한 번에서 읽은 값(따로 부르지 않는다)."""
    rate_windows(run=run, wait=wait)
    if time.time() - float(_cache.get("ok") or 0) <= TTL * 3:
        return list(_cache.get("claude") or [])
    return []


# ── 대화형 방(kind "gemini") — 화면 문자열·transcript 줄 모양은 스펙 4.9 실측(agy 1.5.22) ──

KIND = "gemini"

# 이 화면이 남아 있으면 입력이 조용히 삼켜진다. 신뢰 화면만 Enter(기본 Yes)로 넘기고 나머지는 사람 몫.
PANE_BLOCKING = ("Do you trust the contents of this project?", "Choose your color scheme", "Terms of Service")

# 클로드 방 규칙 한 벌에서 도구 이름만 바꾼 것(형 2026-12-05 — 축소판 복사본 폐지)
GEMINI_RULES = ms.channel_rules("gemini")


def gemini_argv(rec: "dict[str, Any]", resume: bool = False, first: str = "") -> "list[str]":
    """agy 는 sid 를 미리 못 정한다 — sid 가 있고 resume 일 때만 `--conversation <sid>`. 방 규칙은 첫 지시 앞에 붙인다
    (이어가기에선 SessionStart 훅이 넣는다 — Task 3)."""
    sid = str(rec.get("sessionId") or "")
    argv = ["agy", "--dangerously-skip-permissions"]
    if rec.get("model"):
        argv += ["--model", str(rec["model"])]
    if resume and sid:
        argv += ["--conversation", sid]
    if first:
        text = GEMINI_RULES + "\n" + first
        tmux = str(rec.get("tmux") or "")
        if tmux:      # -i 로 넣으면 첫 턴에 marina MCP(reply)가 아직 안 붙어 있다(실측 2026-12-04) → 입력창이 뜬 뒤 boot_check 가 친다
            f = _pending_first(tmux)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        else:
            argv += ["-i", text]
    return argv


def _pending_first(tmux: str) -> Path:
    return ms.marina_home() / "state" / f"gemini-first-{re.sub(r'[^A-Za-z0-9_.-]', '_', tmux)}"


def _deliver_pending_first(tmux: str) -> None:
    f = _pending_first(tmux)
    try:
        text = f.read_text(encoding="utf-8")
        f.unlink()
    except OSError:
        return
    time.sleep(float(os.environ.get("MARINA_GEMINI_MCP_WAIT") or 6.0))     # MCP 가 붙을 틈
    type_text(tmux, text)


def gemini_env(sdir: Path) -> "dict[str, str]":
    """전역 agy 플러그인의 MCP·훅이 이 변수로 방을 안다 — 방 밖 agy 실행엔 없으니 아무것도 안 한다."""
    env = {"DISCORD_STATE_DIR": str(sdir), "MARINA_HOME": str(ms.marina_home()), "MARINA_ROOM_KIND": KIND}
    for k in ("MARINA_DISCORD_API", "MARINA_CHANNELS_DIR", "MARINA_AGY_BRAIN"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def install_rules(rec: "dict[str, Any]") -> None:
    """워크트리에 GEMINI.md 를 쓰지 않는다(레포 오염) — 규칙은 gemini_argv 의 첫 지시 앞, 이어가기는 훅이 넣는다."""
    return None


# ── 엔진 어댑터 계약(marina_engine.REQUIRED) — 기존 함수에 맡기는 이름들. boot_check 는 아래 것이 그대로 계약을 채운다 ──
NAME = KIND
PROGRAM = "agy"
PROC_NAMES = ("agy",)        # liveness 가 ps comm 으로 찾을 이름


def argv(rec: "Dict[str, Any]", *, first: str = "", resume: Any = False, new_sid: str = "") -> "List[str]":
    """new_sid 는 안 쓴다 — agy 는 sid 를 미리 못 정한다."""
    return gemini_argv(rec, bool(resume), first)


def launch(rec: "Dict[str, Any]", *, resume: Any = False, first: str = "") -> "Tuple[Path, List[str]]":
    return Path(str(rec.get("root") or "")), argv(rec, first=first, resume=resume)


def env(rec: "Dict[str, Any]") -> "Dict[str, str]":
    return gemini_env(Path(str(rec.get("stateDir") or "")))


def install(rec: "Dict[str, Any]", sdir: Path) -> None:
    install_rules(rec)


# 바쁠 때 넣은 글은 대기열로 간다(스펙 4.9 실측): `▸ <글> (alt+m to send immediately)` 줄들, 바닥 `Press up to edit queued messages`
QUEUED_HINT = "Press up to edit queued messages"
QUEUED_LINE = "alt+m to send immediately"


def _is_queue_line(ln: str) -> bool:
    return ln.lstrip().startswith("\u25b8") or QUEUED_HINT in ln


def room_token_file(cfg: "dict[str, Any]", project: str) -> Path:
    """방 .env 가 가리킬 봇 토큰 — @제미나이 봇(멘션 봇 설정의 그 토큰, SSOT). 없으면 프로젝트 기본 봇으로 되돌아간다.
    discord_tool 이 방 .env 의 토큰으로 말하므로 이게 곧 방의 답이 나가는 봇 이름이다(리뷰 I4)."""
    import marina_mention
    p = marina_mention.token_file(KIND); import sys
    return p if p.is_file() else ms.token_file(cfg, project)


def _bottom(screen: str) -> str:
    """바닥 3줄 — 대기열 줄(▸·안내)은 빼고 센다: 대기열이 길어져도 쉼·바쁨 줄이 창 밖으로 밀리지 않게."""
    return "\n".join([ln for ln in screen.splitlines() if ln.strip() and not _is_queue_line(ln)][-3:])


def screen_idle(screen: str) -> bool:
    return "? for shortcuts" in _bottom(screen)


def screen_busy(screen: str) -> bool:
    return "esc to cancel" in _bottom(screen) or queued_count(screen) > 0     # 대기열에 글이 있다 = 일하는 중


_DIM = re.compile(r"\x1b\[(?:90|2)m.*?(?:\x1b\[(?:39|22|0)m|$)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clean_screen(raw: str) -> str:
    """capture-pane -e 원문 → 판정용 글. 입력창(`>` 로 시작하는 줄)의 흐린 안내문은 빈 칸으로 지운다 —
    빈 입력창에 'Auto mode: …' 안내가 흐리게 떠 있어 '쓰던 글'로 오인했다(실측 2026-12-04 e2e)."""
    out = []
    for ln in raw.splitlines():
        if _ANSI.sub("", ln).startswith(">"):
            ln = _DIM.sub("", ln)
        out.append(_ANSI.sub("", ln))
    return "\n".join(out) + ("\n" if raw.endswith("\n") else "")


def input_holds_text(screen: str, text: str = "") -> bool:
    """(text 는 클로드와 호출 꼴을 맞추려는 자리 — 안 쓴다) 마지막 `────` 두 줄 사이 `> ` 줄에 글이 남아 있나(placeholder 가 있다면 그것도 글로 본다 — 실측 못 함)."""
    lines = screen.splitlines()
    seps = [i for i, ln in enumerate(lines) if ln.startswith("────")]
    if len(seps) < 2:
        return False
    for ln in lines[seps[-2] + 1:seps[-1]]:
        if ln.startswith(">"):
            return bool(ln[1:].strip())
    return False


def boot_check(tmux: str, timeout: "Optional[float]" = None) -> str:
    """신뢰 화면이면 Enter 를 한 번만 보내고 다시 본다. 색·약관 화면이면 그 문구(사람 몫). 입력창이 뜨면 ""."""
    wait = float(os.environ.get("MARINA_GEMINI_BOOT_WAIT") or 8.0) if timeout is None else timeout
    deadline = time.time() + wait
    sent = False
    while True:
        screen = _screen(tmux)
        if screen_idle(screen) or screen_busy(screen):      # 입력창이 떠 있으면 문구는 지난 대화일 뿐이다
            _deliver_pending_first(tmux)
            return ""
        phrase = next((p for p in PANE_BLOCKING if p in screen), "")
        if phrase == PANE_BLOCKING[0] and not sent:
            ms._tmux("send-keys", "-t", tmux, "Enter")
            sent = True
        elif phrase and phrase != PANE_BLOCKING[0]:
            return phrase
        if time.time() >= deadline:
            return phrase
        time.sleep(0.3)


def type_text(tmux: str, text: str) -> None:
    """한 줄은 send-keys -l, 여러 줄은 붙여넣기 버퍼(줄바꿈이 Enter 로 먹히지 않게) — 그 뒤 Enter 는 따로."""
    ms.tmux_leave_mode(tmux)
    if "\n" in text:
        buf = f"marina-gemini-{os.getpid()}"
        subprocess.run(ms._tmux_base() + ["load-buffer", "-b", buf, "-"], input=text, text=True, capture_output=True)
        ms._tmux("paste-buffer", "-p", "-d", "-b", buf, "-t", tmux)
    else:
        ms._tmux("send-keys", "-t", tmux, "-l", text)
    time.sleep(float(os.environ.get("MARINA_ENTER_DELAY") or 0.6))
    ms._tmux("send-keys", "-t", tmux, "Enter")


# ── transcript 읽기 — 파일은 끝에서부터 잘라 읽는다(전체 읽기 금지) ──

def brain_root() -> Path:
    return Path(os.environ.get("MARINA_AGY_BRAIN") or Path.home() / ".gemini" / "antigravity-cli" / "brain")


def _transcript_raw(rec: "dict[str, Any]") -> "Optional[Path]":
    sid = str(rec.get("sessionId") or "")
    if not sid:
        return None
    p = brain_root() / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
    return p if p.is_file() else None


TAIL = 2 * 1024 * 1024
BUSY_STALE_S = 1800.0


def _objs(path: Path) -> "list[dict[str, Any]]":
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - TAIL)
            fh.seek(start)
            raw = fh.read()
    except OSError:
        return []
    lines = raw.decode("utf-8", "ignore").split("\n")
    out = []
    for ln in (lines[1:] if start > 0 else lines):      # 잘린 첫 줄은 버린다
        if ln.startswith("{"):
            try:
                o = json.loads(ln)
            except ValueError:
                continue
            if isinstance(o, dict):
                out.append(o)
    return out


def _epoch(stamp: Any) -> float:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def turn_busy(transcript: Path, now: "Optional[float]" = None, after: float = 0.0) -> bool:
    """마지막 줄이 USER_INPUT 이거나 status 가 DONE 이 아니면 바쁨. 마지막 줄이 30분 넘었거나, after(이 tmux 가 뜬 때)
    이전에 끝난 줄이면 재시작으로 끊겨 열린 채 남은 옛 턴이라 바쁨이 아니다."""
    objs = _objs(transcript)
    if not objs:
        return False
    last = objs[-1]
    if last.get("type") != "USER_INPUT" and last.get("status") == "DONE":
        return False
    at = _epoch(last.get("created_at"))
    if at < after:
        return False
    return (time.time() if now is None else now) - at <= BUSY_STALE_S


def context_percent(transcript: Path, window: int = 1_000_000) -> "Optional[int]":
    for o in reversed(_objs(transcript)):
        if o.get("type") == "PLANNER_RESPONSE":
            used = int(o.get("input_tokens") or 0) + int(o.get("cache_read_tokens") or 0)
            return used * 100 // window
    return None


def inbound_pairs(transcript: Path, channel: Any) -> "list[tuple[str, str]]":
    """이 방(채널 하나, 또는 방+스레드 집합)으로 받은 지시의 (message_id, 그 글의 chat_id) — USER_INPUT 만, 순서대로, 중복 없이."""
    chans = ms._chans(channel)
    out: "list[tuple[str, str]]" = []
    seen: "set[str]" = set()
    for o in _objs(transcript):
        if o.get("type") != "USER_INPUT":
            continue
        for m in ms._CHANNEL_TAG.finditer(json.dumps(str(o.get("content") or ""))):
            if m.group(1) in chans and m.group(2) not in seen:
                seen.add(m.group(2))
                out.append((m.group(2), m.group(1)))
    return out


def inbound_ids(transcript: Path, channel: Any) -> "list[str]":
    return [mid for mid, _ in inbound_pairs(transcript, channel)]


# ── 방 입력창 전달 — 코덱스와 같은 이름(marina_discord_wake·bot·session 이 engine_of 로 부른다) ──

rollout_of = _transcript_raw          # 코덱스의 rollout_of 와 같은 이름


def _screen(tmux: str) -> str:
    return clean_screen(ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or "")


def pane_busy(tmux: str) -> bool:
    return screen_busy(_screen(tmux))


def input_empty(tmux: str) -> bool:
    screen = _screen(tmux)
    return (screen_idle(screen) or screen_busy(screen)) and not input_holds_text(screen)


def selecting(tmux: str) -> bool:
    return any(p in _screen(tmux) for p in PANE_BLOCKING)


def queued_count(screen: str) -> int:
    """대기열에 쌓인 글 수 = `▸` 줄 수. 대기열 문구(안내·alt+m)가 화면에 있을 때만 센다(본문 속 ▸ 오탐 방지).
    긴 글은 한 줄로 잘리거나 접힐 수 있어, 접수 판정을 글자 매칭에 기대지 않고 넣기 전후 개수로 비교한다."""
    if QUEUED_HINT not in screen and QUEUED_LINE not in screen:
        return 0
    return sum(1 for ln in screen.splitlines() if ln.lstrip().startswith("\u25b8"))


def _taken_sids(rec: "dict[str, Any]") -> "set[str]":
    return {str(r.get("sessionId")) for r in ms.load_sessions() if r.get("sessionId") and r.get("stateDir") != rec.get("stateDir")}


def _fresh_rec(rec: "dict[str, Any]") -> "dict[str, Any]":
    """방 기록을 다시 읽는다 — 새 방의 sessionId 는 SessionStart 훅이 나중에 적는다."""
    for r in ms.load_sessions():
        if r.get("stateDir") and r.get("stateDir") == rec.get("stateDir"):
            return r
    return rec


def type_and_confirm(rec: "dict[str, Any]", name: str, text: str, marker: str, timeout: "Optional[float]" = None) -> bool:
    """입력창에 text 를 넣고 접수를 확인한다: transcript 에 marker 가 나오거나, 화면 대기열의 글 수가 넣기 전보다 늘고 입력창이 비면 True
    (바쁠 때는 transcript 가 늦다). 입력창이 비었다는 것만으로는 접수로 보지 않는다 — 붙여넣기가 씹혀도 비어 있다. 다만 transcript 를
    아직 못 찾는 방(첫 글 전)은 다른 확인 수단이 없어 1초 뒤 입력창이 비면 접수로 본다. 입력창에 글이 남아 있으면 Enter 를 다시(최대 3번).
    호출자가 방 잠금을 쥐고 있어야 한다."""
    tr = _transcript_raw(rec)
    offset = tr.stat().st_size if tr else 0
    queued_before = queued_count(_screen(name))
    type_text(name, text)
    wait = float(os.environ.get("MARINA_GEMINI_CONFIRM_TIMEOUT") or 8.0) if timeout is None else timeout
    deadline, resent, last_enter, t0 = time.time() + wait, 0, time.time(), time.time()
    while True:
        if tr is None:
            tr = _transcript_raw(_fresh_rec(rec))
        if tr is not None:
            try:
                with tr.open("rb") as fh:
                    fh.seek(offset)
                    if marker.encode() in fh.read():
                        return True
            except OSError:
                pass
        screen = _screen(name)
        holds = input_holds_text(screen)
        if not holds and queued_count(screen) > queued_before:
            return True
        if tr is None and not holds and (screen_idle(screen) or screen_busy(screen)) and time.time() - t0 >= 1.0:
            return True
        if holds and resent < 3 and time.time() - last_enter >= 1.5:
            ms._tmux("send-keys", "-t", name, "Enter")
            resent, last_enter = resent + 1, time.time()
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def unanswered_mid(rec: "dict[str, Any]", transcript: Path) -> str:
    """코덱스와 같은 판정(replied.json 대조) — 받은 지시 id 만 transcript 에서 읽는다."""
    import marina_codex
    return marina_codex.unanswered_from(rec, inbound_ids(transcript, ms.room_chans(rec)))


# ── 상태 묶음(marina_engine.REQUIRED) — 호출부가 쓰던 꼴 그대로 ──
CAPTURE_ARGS = ()


PUT_IN_LOCK = True          # 말 넣기(put_text)는 방 잠금 안에서 — 채널 플러그인이 없어 입력창에 직접 넣는다


def put_text(rec: "Dict[str, Any]", name: str, text: str) -> str:
    import marina_engine
    return marina_engine.tui_put_text(sys.modules[__name__], rec, name, text)


def deliver_missed(rec: "Dict[str, Any]", cfg: "Dict[str, Any]", message: str = "", thread: str = "") -> str:
    import marina_codex          # 제미나이도 같은 길(방 잠금·woke.json·seen_ids)을 쓴다 — 본문은 코덱스 쪽 한 벌
    return marina_codex.deliver_missed(rec, cfg, message, thread)


def busy(rec: "Dict[str, Any]") -> "Tuple[bool, bool]":
    import marina_engine
    return marina_engine.tui_busy(sys.modules[__name__], rec)


def shells(tmux: str) -> int:
    return 0          # 제미나이는 셸 수를 세지 않는다(옮기기 전과 같다)


def born_after(tmux: str) -> float:
    import marina_discord_bot as mb          # 시험이 mb._session_born 을 갈아 끼우므로 부를 때 찾는다
    return mb._session_born(tmux)


# ── 기록 묶음(marina_engine.REQUIRED) — unanswered_mid 는 위에 이미 있다 ──
def transcript_of(rec: "Dict[str, Any]") -> "Optional[Path]":
    """어댑터 길(bot `_session_transcript`) — 기록이 옮겨지거나 못 읽히면(OSError) 없음으로. 모듈 안 호출(type_and_confirm 등)은 `_transcript_raw` 그대로."""
    try:
        return _transcript_raw(rec)
    except OSError:
        return None


def ctx_percent(rec: "Dict[str, Any]") -> "Optional[float]":
    ro = transcript_of(rec)
    return context_percent(ro) if ro else None


# ── 하위 에이전트 묶음(marina_engine.REQUIRED) — 제미나이는 서브에이전트 기록이 없다 ──
HAS_SUBAGENTS = False


def orphan_waits(transcript: Path, now: float) -> "list[Dict[str, Any]]":
    return []


# ── 계정·사용량·도구 묶음(marina_engine.REQUIRED) ──
HAS_ACCOUNTS = False        # 방의 account-running("gemini")은 클로드 계정이 아니다
import marina_discord_tools as _dt          # 제미나이 방도 코덱스와 같은 mcp-chat 도구(답·반응·고치기·이력·첨부) — 공통 한 벌
DISCORD_TOOLS = _dt.DISCORD_TOOLS


def account_label(rec: "Dict[str, Any]", account: str) -> "Tuple[str, bool]":
    return "", False


def usage_windows(account: str = "") -> "List[Dict[str, Any]]":
    return rate_windows()


def discord_tool(rec: "Dict[str, Any]", name: str, args: "Dict[str, Any]") -> str:
    return _dt.discord_tool(rec, name, args)


def owns_hook(payload: "Dict[str, Any]") -> bool:
    return False                # 제미나이 훅은 별도 입구(marina_gemini_hook)라 marina_session 훅 길로 오지 않는다


def hook_target(payload: "Dict[str, Any]", items: "List[Dict[str, Any]]") -> "Optional[Dict[str, Any]]":
    return None


# ── 방 종류 게이트·판정 묶음(E3a, marina_engine.REQUIRED) ──
HAS_CHANNEL_PLUGIN = False
HAS_ACCOUNT_FAILOVER = False
WATCHES_PANE = False
MENTION_BOT_CHANNEL_GUARD = False   # 제미나이 방 채널 글은 멘션 봇이 가로채지 않는다(스레드 글만 거른다)
HAS_OWN_HUB = False


def is_dev_room(rec: "Dict[str, Any]") -> bool:
    return True


def config_holder(cfg: "Dict[str, Any]", rec: "Dict[str, Any]") -> "Dict[str, Any]":
    return ms.project_config(cfg, str(rec.get("project") or ""))


def tmux_account(rec: "Dict[str, Any]") -> str:
    return KIND


def after_start(rec: "Dict[str, Any]", t_launch: float) -> None:
    return None             # sid 는 SessionStart 훅이 적는다


def adopt_live_session(rec: "Dict[str, Any]") -> None:
    return None


def has_unanswered(rec: "Dict[str, Any]", transcript: "Optional[Path]") -> bool:
    """제미나이 transcript 는 클로드 형식이 아니다 — 자기 판정."""
    return bool(transcript and unanswered_mid(rec, transcript))


def unanswered_on_resume(rec: "Dict[str, Any]") -> bool:
    tr = rollout_of(rec)
    return bool(tr and unanswered_mid(rec, tr))


def promote_headless(s: "Dict[str, Any]") -> None:
    """tmux·상태 폴더 없이 만들어진 옛 제미나이 방 기록(헤드리스, 2026-12-04 이전)을 tmux 방으로 — 처음 띄울 때 상태 폴더를 만들어 채운다.
    채널이 없으면 못 한다(SessionError). 이미 tmux·상태 폴더가 있으면 아무것도 안 한다."""
    if s.get("tmux") and s.get("stateDir"):
        return
    project, task = str(s.get("project") or ""), str(s.get("task") or "")
    if not s.get("channelId"):
        raise ms.SessionError("채널 기록이 없어 상태 폴더를 못 만들어")
    cfg = ms.load_config()
    sdir = ms.state_dir(project, task)
    ms.write_state_dir(sdir, str(s["channelId"]), ms.project_config(cfg, project).get("allow") or [], room_token_file(cfg, project))
    items = ms.load_sessions()
    hit = next((x for x in items if x.get("project") == project and x.get("task") == task), None)
    for rec in (s, hit):
        if rec is not None:
            rec.setdefault("tmux", ms.tmux_name(project, task))
            rec.setdefault("stateDir", str(sdir))
    if hit is not None:
        ms.save_sessions(items)
