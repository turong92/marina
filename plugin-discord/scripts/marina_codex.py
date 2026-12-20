"""코덱스 방(kind "codex") 전용 코드 — 스펙 docs/superpowers/specs/2026-10-21-codex-rooms-design.md.

클로드 방과 다른 지점(띄우기 인자·env·막는 화면 검사 …)만 여기에 둔다. 방 기록·상태 폴더·tmux·Discord 인프라는
marina_session 이 그대로 쓴다. marina_session 은 이 모듈을 함수 안에서 늦게 import 한다(순환 방지).
값(트러스트·훅 인자·막는 화면 문구)은 스파이크 실측(스펙 "실측 결과", codex-cli 0.146)."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import marina_discord_usage as du
import marina_session as ms
import marina_share

KIND = "codex"
DEFAULT_CATEGORY = "chat-bot"
DEFAULT_ACCOUNT = "b"

# 이 화면이 남아 있으면 입력이 조용히 삼켜진다(S1)
PANE_BLOCKING = ("Update available", "Do you trust the contents of this directory", "Hooks need review")

CODEX_RULES = (
    "이 세션은 Discord 채널에 연결돼 있다. 상대는 Discord 만 보고 이 터미널은 보지 않는다.\n"
    "- 받은 메시지는 <channel … chat_id=\"…\" message_id=\"…\"> 태그로 온다. 답은 반드시 marina MCP 의 "
    "mcp__marina__reply 로 보낸다(chat_id 는 받은 태그의 것, 지시에 대한 끝 보고·답은 reply_to = 그 지시의 message_id).\n"
    "- 결과·질문·실패/막힘·완료는 reply 로 보낸다. 아직 안 끝난 중간 보고는 mcp__marina__progress "
    "(message_id = 지시 메시지 ID)로 한 줄 남긴다(알림 없음). 짧은 답은 progress 없이 reply 만.\n"
    "- 이미지는 첨부한다. 10MB 를 넘는 파일은 링크로 보낸다.\n"
    "- 상대가 볼 결과물(스펙·보고서 md, HTML·목업, 스크린샷)을 만들면 mcp__marina__share_file 에 넘기고, "
    "돌려받은 파일을 reply 로 첨부하며 열어보기 주소를 reply 본문에 넣는다.\n"
    "- 터미널에서 직접 받은 지시의 답은 터미널에 둬도 된다.\n"
    + ms.REPORT_RULE
    + ms.ROOM_SEND_RULE
)


def codex_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    """discord.json 최상위 "codex" 에 기본값(category·account)을 채운 사본. categoryId 는 있을 때만."""
    raw = cfg.get("codex") if isinstance(cfg.get("codex"), dict) else {}
    out = dict(raw)
    out["category"] = str(raw.get("category") or DEFAULT_CATEGORY)
    out["account"] = str(raw.get("account") or DEFAULT_ACCOUNT)
    return out


def codex_home(account: str) -> Path:
    return ms.marina_home() / "accounts" / f"codex-{account}"


def _q(value: str) -> str:
    """TOML 기본 문자열(JSON 문자열 인용이 그대로 TOML 이다)."""
    return json.dumps(value, ensure_ascii=False)


def trust_args(root: str) -> list[str]:
    """폴더 신뢰 -c — 점 경로(projects."x".trust_level)는 안 먹고 표 형태만 먹는다(S1)."""
    return ["-c", f'projects={{{_q(os.path.realpath(root))}={{trust_level="trusted"}}}}']


def _mcp_env(sdir: Path) -> dict[str, str]:
    """MCP 서버는 코덱스 env 를 물려받지 않는다(S4) — 서버가 쓸 변수는 env 칸에 따로 적는다."""
    env = {"DISCORD_STATE_DIR": str(sdir), "MARINA_HOME": str(ms.marina_home()), "MARINA_ROOM_KIND": KIND}
    for k in ("MARINA_DISCORD_API", "MARINA_CHANNELS_DIR", "MARINA_CODEX_SESSIONS"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def mcp_args(sdir: Path) -> list[str]:
    entry = ms._hook_entry(fast=True)
    args = ", ".join(_q(a) for a in entry[1:] + ["mcp-chat"])
    env = ", ".join(f"{k}={_q(v)}" for k, v in _mcp_env(sdir).items())
    return ["-c", f"mcp_servers.marina={{command={_q(entry[0])},args=[{args}],env={{{env}}}}}"]


def shell_env_args(sdir: Path) -> list[str]:
    """셸 명령(room-send 등)이 방을 알게 — shell_environment_policy(inherit="core")가 DISCORD_STATE_DIR 를 걸러
    보낸 방이 '터미널'로 적혔다(2026-10-28). 점 경로로 넣어 형 config 의 set 표는 그대로 둔다."""
    return [x for k, v in _mcp_env(sdir).items() for x in ("-c", f"shell_environment_policy.set.{k}={_q(v)}")]


def rules_args() -> list[str]:
    return ["-c", f"developer_instructions={_q(CODEX_RULES)}"]


def _hook_cmd(*names: str) -> list[str]:
    """훅 명령 하나씩 — 실패해도 코덱스를 막지 않는다(|| true)."""
    return [" ".join(shlex.quote(a) for a in ms._hook_entry(fast=True) + [n]) + " || true" for n in names]


def hook_args(sdir: Path) -> list[str]:
    """인라인 훅(`CODEX_HOOK_MODE="inline"`, S6): 이 실행에서만 돌고 전역 hooks.json 은 그대로다. 훅 신뢰 우회 플래그는 codex_argv 가 준다.
    SessionStart(sid·rollout 확보) · UserPromptSubmit(turn-at·👀) · PreToolUse(도구 이모지, Bash 는 rm 가드) · Stop(표시 떼기).
    방 밖에선 훅 진입점들이 아무것도 안 한다(DISCORD_STATE_DIR 로만 방을 찾는다)."""
    def group(cmds: list[str], timeout: int, matcher: str = "") -> str:
        hooks = ",".join(f'{{type="command",command={_q(c)},timeout={timeout}}}' for c in cmds)
        return "{" + (f"matcher={_q(matcher)}," if matcher else "") + f"hooks=[{hooks}]" + "}"
    events = {
        "SessionStart": [group(_hook_cmd("hook-codex-start"), 10)],
        "UserPromptSubmit": [group(_hook_cmd("hook-typing", "hook-prompt"), 10)],
        "PreToolUse": [group(_hook_cmd("hook-typing"), 10, "*"), group(_hook_cmd("hook-rm-guard"), 10, "Bash")],
        "Stop": [group(_hook_cmd("hook-stop"), 15)],
    }
    return ["-c", "hooks={" + ",".join(f"{k}=[{','.join(v)}]" for k, v in events.items()) + "}"]


def room_from_env() -> "dict[str, Any] | None":
    """DISCORD_STATE_DIR 의 방 기록이 kind=codex 일 때만. cwd 로 짐작하지 않는다 — 데스크톱 코덱스가 클로드 방 워크트리에서 돌 수 있다."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((r for r in ms.load_sessions() if sdir and r.get("stateDir") == sdir), None)
    return rec if is_room(rec) else None


def is_codex_payload(payload: dict[str, Any]) -> bool:
    """훅 payload 가 코덱스 것인가 — transcript_path 가 rollout-*.jsonl (클로드는 <uuid>.jsonl)."""
    return Path(str(payload.get("transcript_path") or "")).name.startswith("rollout-")


def hook_start(payload: dict[str, Any]) -> None:
    """SessionStart: 대화 ID·rollout 경로를 방 기록에 적는다(`/new` 로 갈아타면 새 값으로)."""
    rec = room_from_env()
    sid = str(payload.get("session_id") or "")
    if rec is None or not _SID.fullmatch(sid):
        return
    tp = str(payload.get("transcript_path") or "")
    items = ms.load_sessions()
    hit = next((x for x in items if x.get("stateDir") == rec.get("stateDir")), None)
    if hit is None:
        return
    hit["sessionId"] = sid
    if tp.endswith(".jsonl"):
        hit["rollout"] = tp
    ms.save_sessions(items)


def turn_from_terminal(rollout: Path, channel: Any) -> bool:
    """이번 턴을 연 입력이 터미널에서 직접 친 말인가 — rollout 의 마지막 user 메시지에 이 채널 태그가 없음."""
    for o in reversed(_objs(_tail_lines(rollout, BUSY_TAIL))):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "event_msg" and p.get("type") == "user_message":
            chans = ms._chans(channel)
            return not any(m.group(1) in chans for m in ms._CHANNEL_TAG.finditer(json.dumps(str(p.get("message") or ""))))
    return False


def codex_argv(rec: dict[str, Any], resume: bool = False, first: str = "") -> list[str]:
    """codex 는 sid 를 미리 못 정한다 — sid 가 있고 resume 일 때만 `resume <sid>`, 아니면 새 대화(S7)."""
    sid = str(rec.get("sessionId") or "")
    sdir = Path(str(rec.get("stateDir") or ""))
    root = str(rec.get("root") or "")
    argv = ["codex"]
    if resume and sid:
        argv += ["resume", sid]
    argv += ["-C", root, "-a", "never", "-c", "check_for_update_on_startup=false",
             *trust_args(root), "--dangerously-bypass-hook-trust",
             *mcp_args(sdir), *shell_env_args(sdir), *rules_args(), *hook_args(sdir)]
    if first:
        argv.append(first)
    return argv


def codex_env(sdir: Path, account: str) -> dict[str, str]:
    """clean_env_prefix 에 더할 변수 — 클로드 토큰 변수는 넣지 않는다."""
    env = _mcp_env(sdir)
    env["CODEX_HOME"] = str(codex_home(account))
    return env


# ── 엔진 어댑터 계약(marina_engine.REQUIRED) — 기존 함수에 맡기는 이름들. boot_check 는 아래 것이 그대로 계약을 채운다 ──
NAME = KIND
PROGRAM = "codex"
PROC_NAMES = ("codex",)      # liveness 가 ps comm 으로 찾을 이름


def argv(rec: dict[str, Any], *, first: str = "", resume: Any = False, new_sid: str = "") -> list[str]:
    """new_sid 는 안 쓴다 — codex 는 sid 를 미리 못 정한다."""
    return codex_argv(rec, bool(resume), first)


def launch(rec: dict[str, Any], *, resume: Any = False, first: str = "") -> "tuple[Path, list[str]]":
    return Path(str(rec.get("root") or "")), argv(rec, first=first, resume=resume)


def env(rec: dict[str, Any]) -> dict[str, str]:
    return codex_env(Path(str(rec.get("stateDir") or "")), str(rec.get("codexAccount") or DEFAULT_ACCOUNT))


def install(rec: dict[str, Any], sdir: Path) -> None:
    """코덱스는 훅·MCP·규칙이 argv 에 인라인이라 방 폴더에 깔 파일이 없다."""
    return None


_SELECTION = re.compile(r"^› \d+\. ")        # 막는 화면은 번호 선택지(› 1. Yes, continue …)다


def boot_check(tmux: str, timeout: "float | None" = None) -> str:
    """막는 화면 문구가 보이면 그 문구, 입력창(›)이 먼저 보이거나 시간이 다 되면 ""."""
    wait = float(os.environ.get("MARINA_CODEX_BOOT_WAIT") or 8.0) if timeout is None else timeout
    deadline = time.time() + wait
    while True:
        screen = ms._tmux("capture-pane", "-p", "-t", tmux).stdout or ""
        prompts = [ln for ln in screen.splitlines() if ln.startswith("› ")]
        live_input = bool(prompts) and not _SELECTION.match(prompts[-1])      # 마지막 › 가 번호 선택지가 아니면 평소 입력창
        if not live_input:       # 입력창이 떠 있으면 문구는 resume 으로 다시 그려진 지난 대화일 뿐이다
            for phrase in PANE_BLOCKING:
                if phrase in screen:
                    return phrase
        if live_input or time.time() >= deadline:
            return ""
        time.sleep(0.3)


# ── rollout 읽기(Task 2) — 줄 모양은 스펙 "실측 결과". 파일은 끝에서부터 잘라 읽는다(전체 읽기 금지) ──

def sessions_root() -> Path:
    """rollout 뿌리 — 테스트가 MARINA_CODEX_SESSIONS 로 바꾼다. 계정 폴더의 sessions 는 ~/.codex/sessions 로의 링크다."""
    return Path(os.environ.get("MARINA_CODEX_SESSIONS") or Path.home() / ".codex" / "sessions")


_SID = re.compile(r"[0-9A-Fa-f-]{8,64}")


def find_rollout(sid: str) -> "Path | None":
    if not _SID.fullmatch(sid or ""):
        return None
    hits = list(sessions_root().glob(f"*/*/*/rollout-*-{sid}.jsonl"))
    return max(hits, key=lambda f: f.stat().st_mtime) if hits else None


def rollout_of(rec: dict[str, Any]) -> "Path | None":
    """방 기록의 rollout 캐시 경로, 없거나 사라졌으면 sid 로 다시 찾는다."""
    cached = str(rec.get("rollout") or "")
    if cached and Path(cached).is_file():
        return Path(cached)
    return find_rollout(str(rec.get("sessionId") or ""))


def discover_sid(root: "Path | str", since: float, taken: "set[str]") -> str:
    """띄운 뒤 만들어진 rollout 중 첫 줄(session_meta)의 cwd 가 root 이고 다른 방이 안 가진 것이 **정확히 하나**면 그 sid.
    둘 이상이면 ""(짐작 금지). session_meta 는 18KB 넘는 한 줄이라 첫 줄을 통째로 읽는다."""
    want = os.path.realpath(str(root))
    found: list[str] = []
    for f in sessions_root().glob("*/*/*/rollout-*.jsonl"):
        try:
            if f.stat().st_mtime < since:
                continue
            with f.open("rb") as fh:
                meta = json.loads(fh.readline())
        except (OSError, ValueError):
            continue
        p = meta.get("payload") if isinstance(meta, dict) and isinstance(meta.get("payload"), dict) else {}
        sid = str(p.get("id") or "")
        if sid and sid not in taken and os.path.realpath(str(p.get("cwd") or "")) == want:
            found.append(sid)
    return found[0] if len(found) == 1 else ""


def _tail_lines(path: Path, nbytes: int) -> list[str]:
    """파일 끝 nbytes 에서 온전한 줄들(잘린 첫 줄은 버린다)."""
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - nbytes)
            fh.seek(start)
            raw = fh.read()
    except OSError:
        return []
    lines = raw.decode("utf-8", "ignore").split("\n")
    return lines[1:] if start > 0 else lines


def _epoch(stamp: Any) -> float:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _objs(lines: list[str]) -> "list[dict[str, Any]]":
    out = []
    for ln in lines:
        if ln.startswith("{"):
            try:
                o = json.loads(ln)
            except ValueError:
                continue
            if isinstance(o, dict):
                out.append(o)
    return out


BUSY_TAIL = 300 * 1024
BUSY_STALE_S = 1800.0


def turn_busy(rollout: Path, now: "float | None" = None, after: float = 0.0) -> bool:
    """마지막 턴 경계가 task_started(뒤에 task_complete·turn_aborted 없음)이고 마지막 줄이 30분 안이면 바쁨.
    after > 0 이면 그 시각(이 tmux 가 뜬 때) 뒤에 시작한 턴만 친다 — 재시작으로 끊겨 rollout 에 열린 채 남은 옛 턴은 바쁨이 아니다.
    끝 300KB 안에 경계가 하나도 없으면(도구 출력이 아주 큰 긴 턴) 모른다 → False — 화면 판정(`esc to interrupt`)이 보조한다."""
    objs = _objs(_tail_lines(rollout, BUSY_TAIL))
    if not objs:
        return False
    last, began = "", 0.0
    for o in objs:
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "event_msg" and p.get("type") in ("task_started", "task_complete", "turn_aborted"):
            last, began = str(p["type"]), _epoch(o.get("timestamp"))
    if last != "task_started" or began < after:
        return False
    return (time.time() if now is None else now) - _epoch(objs[-1].get("timestamp")) <= BUSY_STALE_S


INBOUND_TAIL = 2 * 1024 * 1024


def inbound_pairs(rollout: Path, channel: Any) -> list[tuple[str, str]]:
    """이 방(채널 하나, 또는 방+스레드 집합)으로 받은 지시의 (message_id, 그 글의 chat_id) — 순서대로, 중복 없이
    (한 글이 두 줄로 기록돼도 한 번). 스레드 글은 chat_id 가 방 채널이 아니라 그 스레드다."""
    try:
        with rollout.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - INBOUND_TAIL))
            text = fh.read().decode("utf-8", "ignore")
    except OSError:
        return []
    chans = ms._chans(channel)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in ms._CHANNEL_TAG.finditer(text):
        if m.group(1) in chans and m.group(2) not in seen:
            seen.add(m.group(2))
            out.append((m.group(2), m.group(1)))
    return out


def inbound_ids(rollout: Path, channel: Any) -> list[str]:
    return [mid for mid, _ in inbound_pairs(rollout, channel)]


def window_label(minutes: int) -> "tuple[str, str]":
    """rate_limits 창 이름: 300분 = 5시간, 10080분 = 주간, 그 밖 = N일/N시간(키는 w<분>)."""
    if minutes == 300:
        return "fiveHour", "5시간"
    if minutes == 10080:
        return "weekly", "주간"
    if minutes % 1440 == 0:
        return f"w{minutes}", f"{minutes // 1440}일"
    return f"w{minutes}", f"{max(1, round(minutes / 60))}시간"


RATE_TAIL = 2 * 1024 * 1024
RATE_TTL_S = 60.0
_RATE_CACHE: "dict[tuple[str, ...], tuple[float, list[dict[str, Any]]]]" = {}


def _latest_rate_limits(rollout: Path) -> "tuple[float, dict[str, Any]] | None":
    for o in reversed(_objs(_tail_lines(rollout, RATE_TAIL))):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "event_msg" and p.get("type") == "token_count" and isinstance(p.get("rate_limits"), dict):
            return _epoch(o.get("timestamp")), p["rate_limits"]
    return None


TURN_ERR_TAIL = 256 * 1024
_LIMIT_STATUS = re.compile(r"\bstatus:? 429\b")


def last_turn_error(rollout: Path) -> "dict[str, Any] | None":
    """마지막 턴이 오류로 끝났으면 {turn, error, at, chat, mid} — 그 턴을 연 Discord 메시지까지. 다음 턴이 돌고 있거나 정상 끝이면 None."""
    objs = _objs(_tail_lines(rollout, TURN_ERR_TAIL))
    for i in range(len(objs) - 1, -1, -1):
        o = objs[i]
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") != "event_msg" or p.get("type") not in ("task_started", "task_complete"):
            continue
        err = p.get("error") if isinstance(p.get("error"), dict) else None
        if p.get("type") == "task_started" or not err:
            return None
        done = p.get("completed_at")                    # fork 사본은 바깥 timestamp 가 복사 시각이라 이걸 먼저(리뷰 I1)
        msg = str(err.get("message") or "알 수 없는 오류")
        out = {"turn": str(p.get("turn_id") or ""), "error": msg,
               "at": float(done) if isinstance(done, (int, float)) and not isinstance(done, bool) else _epoch(o.get("timestamp")),
               "limit": "429" in json.dumps(err.get("codex_error_info") or {}) or bool(_LIMIT_STATUS.search(msg)),
               "chat": "", "mid": "", "rooms": [], "texts": {}}
        import marina_discord_wake as mw
        for u in reversed(objs[:i]):                    # 이 턴에 들어온 메시지들 — 앞 턴 시작을 넘어가지 않는다
            q = u.get("payload") if isinstance(u.get("payload"), dict) else {}
            if u.get("type") == "event_msg" and q.get("type") in ("task_complete", "task_started", "turn_aborted"):
                break
            if u.get("type") != "event_msg" or q.get("type") != "user_message":
                continue
            text = str(q.get("message") or "")
            m = ms._CHANNEL_TAG.search(text)
            if m and not out["mid"]:
                out["chat"], out["mid"] = m.group(1), m.group(2)
            r = mw.ROOM_FROM.match(text)                # 방이 room-send 로 보낸 글 — 튕기면 보낸 방에 알린다
            if r and r.group(1) != mw.NOTICE_SENDER and r.group(1) not in out["rooms"]:
                out["rooms"].insert(0, r.group(1))
                out["texts"][r.group(1)] = text[r.end():].strip()
        return out
    return None


LIVE_TTL_S = 300.0                    # 지금 숫자는 코덱스를 하나 띄워 묻는다(2~5초) — 5분에 한 번
LIVE_TIMEOUT_S = 10.0                 # 데몬 판을 오래 잡지 않게
_LIVE_CACHE: "dict[str, tuple[float, dict[str, Any] | None]]" = {}


def _live_raw(account: str) -> "dict[str, Any] | None":
    """`codex app-server` 에 account/rateLimits/read 를 물어 {primary, secondary}(카멜 표기) — 실패하면 None.
    (2026-10-28) 리셋 뒤 성공한 턴이 없으면 rollout 은 옛 숫자에 머문다."""
    import select
    exe = shutil.which("codex") or "/opt/homebrew/bin/codex"
    if not os.path.exists(exe):
        return None
    env = dict(os.environ, CODEX_HOME=str(codex_home(account)))
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "marina", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}]
    try:
        p = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=env, cwd=str(Path.home()), text=True, start_new_session=True)
    except OSError:
        return None
    try:
        assert p.stdin and p.stdout
        p.stdin.write("".join(json.dumps(r) + "\n" for r in reqs))
        p.stdin.flush()
        end = time.time() + LIVE_TIMEOUT_S
        while time.time() < end:
            ready, _, _ = select.select([p.stdout], [], [], max(0.0, end - time.time()))
            if not ready:
                break
            line = p.stdout.readline()
            if not line:
                break
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("id") == 2:
                rl = (o.get("result") or {}).get("rateLimits")
                return rl if isinstance(rl, dict) else None
        return None
    except (OSError, AssertionError):
        return None
    finally:
        try:
            p.kill()
            p.wait(timeout=5)
        except Exception:
            pass


def live_rate_limits(account: str) -> "dict[str, Any] | None":
    """지금 숫자(rollout 꼴 snake 표기로) — 5분 캐시. 테스트(MARINA_E2E)는 MARINA_CODEX_LIVE_RATE=1 일 때만 묻는다."""
    if os.environ.get("MARINA_CODEX_LIVE_RATE") == "0" or (os.environ.get("MARINA_E2E") and os.environ.get("MARINA_CODEX_LIVE_RATE") != "1"):
        return None
    hit = _LIVE_CACHE.get(account)
    if hit and time.time() - hit[0] < LIVE_TTL_S:
        return hit[1]
    raw = _live_raw(account)
    out = None
    if raw:
        out = {}
        for k in ("primary", "secondary"):
            w = raw.get(k)
            if isinstance(w, dict):
                out[k] = {"used_percent": w.get("usedPercent"), "window_minutes": w.get("windowDurationMins"), "resets_at": w.get("resetsAt")}
    _LIVE_CACHE[account] = (time.time(), out)
    return out


def rate_windows(recs: "list[dict[str, Any]]", account: str, now: "float | None" = None) -> list[dict[str, Any]]:
    """이 계정으로 뜬 코덱스 방들의 rollout 에서 가장 최근 rate_limits → 창 목록(primary·secondary 중 있는 것).
    방 기록에 없는 rollout(데스크톱 다른 계정)은 더 최근이어도 읽지 않는다. 60초 캐시, resets_at 이 지났으면 0%."""
    paths = sorted({str(f) for f in (rollout_of(r) for r in recs
                                    if r.get("kind") == KIND and r.get("codexAccount") == account) if f})
    key = (account, *paths)
    hit = _RATE_CACHE.get(key)
    if hit and time.time() - hit[0] < RATE_TTL_S:
        raw = hit[1]
    else:
        best: "tuple[float, dict[str, Any]] | None" = None
        for path in paths:
            got = _latest_rate_limits(Path(path))
            if got and (best is None or got[0] > best[0]):
                best = got
        live = live_rate_limits(account)               # 지금 숫자가 있으면 그게 기록보다 맞다(리셋 뒤 턴이 없어도)
        if live:
            best = (time.time(), live)
        raw = [w for w in ((best[1].get("primary"), best[1].get("secondary")) if best else ()) if isinstance(w, dict)]
        _RATE_CACHE[key] = (time.time(), raw)
    clock = time.time() if now is None else now
    out = []
    for w in raw:
        minutes = w.get("window_minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
            continue
        k, label = window_label(int(minutes))
        reset = w.get("resets_at")
        expired = isinstance(reset, (int, float)) and reset <= clock
        win = du._usage_window(k, label, 0.0 if expired else w.get("used_percent"), None if expired else reset)
        if win:
            out.append(win)
    return out


# ── 아웃바운드(Task 3) — marina MCP 에 더하는 Discord 도구 5개. 공식 플러그인(server.ts)의 안전장치를 옮겼다 ──

MAX_CHUNK = 2000
MAX_ATTACH = 25 * 1024 * 1024
MAX_FILES = 10

_CHAT = {"chat_id": {"type": "string"}}
DISCORD_TOOLS: "list[dict[str, Any]]" = [
    {"name": "reply",
     "description": "Discord 에 답한다. chat_id 는 받은 메시지 태그의 것. reply_to(message_id)로 지시에 답으로 달고, "
                    "files(절대 경로)로 이미지·파일을 첨부한다(10개·파일당 25MB). 2000자를 넘으면 나눠 보낸다.",
     "inputSchema": {"type": "object", "properties": {
         **_CHAT, "text": {"type": "string"},
         "reply_to": {"type": "string", "description": "답으로 달 메시지 ID — 받은 <channel> 태그의 message_id. 비우면 마지막 지시로 채운다."},
         "files": {"type": "array", "items": {"type": "string"}, "description": "첨부할 절대 경로(최대 10개, 25MB씩)."}},
         "required": ["chat_id", "text"]}},
    {"name": "react",
     "description": "Discord 메시지에 이모지 반응을 단다. 유니코드 이모지는 그대로, 커스텀 이모지는 <:name:id> 형태로.",
     "inputSchema": {"type": "object", "properties": {**_CHAT, "message_id": {"type": "string"}, "emoji": {"type": "string"}},
                     "required": ["chat_id", "message_id", "emoji"]}},
    {"name": "edit_message",
     "description": "봇이 보낸 메시지를 고친다. 중간 진행 갱신에 쓴다. 고침은 알림이 가지 않으니 긴 작업이 끝나면 새 reply 를 보낸다.",
     "inputSchema": {"type": "object", "properties": {**_CHAT, "message_id": {"type": "string"}, "text": {"type": "string"}},
                     "required": ["chat_id", "message_id", "text"]}},
    {"name": "fetch_messages",
     "description": "채널의 최근 메시지를 오래된 것부터 메시지 ID 와 함께 가져온다. 봇은 검색을 못 하니 거슬러 볼 때 쓴다.",
     "inputSchema": {"type": "object", "properties": {"channel": {"type": "string"},
                                                      "limit": {"type": "number", "description": "최대 개수(기본 20, 상한 100)."}},
                     "required": ["channel"]}},
    {"name": "download_attachment",
     "description": "메시지의 첨부를 방 상태 폴더 inbox 로 받는다(fetch_messages 에서 +Natt 로 보인 것). 읽을 수 있는 파일 경로를 돌려준다.",
     "inputSchema": {"type": "object", "properties": {**_CHAT, "message_id": {"type": "string"}},
                     "required": ["chat_id", "message_id"]}},
]
DISCORD_TOOL_NAMES = frozenset(t["name"] for t in DISCORD_TOOLS)


def _chunks(text: str, limit: int = MAX_CHUNK) -> list[str]:
    return [text[i:i + limit] for i in range(0, len(text), limit)] or [""]


def _gate(dc: "ms.Discord", sd: Path, chat_id: str) -> None:
    """채널 문지기 — 이 방(access.json.groups)이거나 그 스레드(부모가 groups)일 때만."""
    if not re.fullmatch(r"\d{1,25}", chat_id or ""):
        raise ms.SessionError(f"허용 목록에 없는 채널이야: {chat_id!r}")
    try:
        groups = json.loads((sd / "access.json").read_text(encoding="utf-8")).get("groups") or {}
    except (OSError, ValueError):
        groups = {}
    if chat_id in groups:
        return
    try:
        info = dc._req("GET", f"/channels/{chat_id}") or {}
    except ms.SessionError:
        info = {}
    if info.get("type") in (10, 11, 12) and str(info.get("parent_id") or "") in groups:
        return
    raise ms.SessionError(f"허용 목록에 없는 채널이야: {chat_id}")


def _assert_sendable(f: str, sd: Path) -> None:
    """방 상태 폴더 안 파일(토큰 링크 .env 포함)은 보내지 않는다 — inbox 만 예외. 글자 그대로의 경로와 realpath 둘 다 본다
    (.env 는 토큰 파일로의 심볼릭 링크라 realpath 만 보면 상태 폴더 밖으로 나가 통과한다)."""
    state = os.path.realpath(str(sd))
    inbox = state + os.sep + "inbox" + os.sep
    real = os.path.realpath(f)
    for cand in (real, os.path.abspath(f)):
        if (cand == state or cand.startswith(state + os.sep)) and not cand.startswith(inbox):
            raise ms.SessionError(f"채널 상태 폴더 안 파일은 못 보내: {f}")
    if real == os.path.realpath(str(sd / ".env")):
        raise ms.SessionError(f"채널 상태(토큰) 파일은 못 보내: {f}")


def _check_files(files: Any, sd: Path) -> list[Path]:
    if not isinstance(files, list):
        files = []
    if len(files) > MAX_FILES:
        raise ms.SessionError(f"첨부는 메시지당 최대 {MAX_FILES}개야")
    out = []
    for f in files:
        _assert_sendable(str(f), sd)
        p = Path(str(f))
        try:
            size = p.stat().st_size
        except OSError:
            raise ms.SessionError(f"첨부 파일이 없어: {f}")
        if not p.is_file():
            raise ms.SessionError(f"첨부는 파일만 돼: {f}")
        if size > MAX_ATTACH:
            raise ms.SessionError(f"파일이 너무 커: {f} ({size / 1024 / 1024:.1f}MB, 최대 25MB)")
        out.append(p)
    return out


def _default_reply_to(rec: dict[str, Any], chat_id: str) -> str:
    """reply_to 가 비면 이 방의 마지막 받은 지시로 — 답 = 끝 표시(클로드 방의 hook_reply_to 와 같은 효과)."""
    import marina_engine
    mod = marina_engine.engine_of(rec)        # 제미나이 방은 transcript_full.jsonl — 방 엔진 모듈로(리뷰 I1)
    ro = mod.rollout_of(rec)
    ids = mod.inbound_ids(ro, chat_id) if ro else []
    return ids[-1] if ids else ""


def _reply(rec: dict[str, Any], dc: "ms.Discord", token: str, args: dict[str, Any]) -> str:
    sd = Path(str(rec["stateDir"]))
    chat_id, text = str(args.get("chat_id") or ""), str(args.get("text") or "")
    _gate(dc, sd, chat_id)
    files = _check_files(args.get("files"), sd)
    reply_to = str(args.get("reply_to") or "") or _default_reply_to(rec, chat_id)
    chunks = _chunks(text)
    ids: list[str] = []
    try:
        for i, part in enumerate(chunks):
            ref = reply_to if i == 0 else ""
            if i == 0 and files:
                sent = marina_share.upload_message(dc.base, token, chat_id, part, files, reply_to=ref)
            else:
                body: dict[str, Any] = {"content": part, "allowed_mentions": {"parse": []}}
                if ref:
                    body["message_reference"] = {"message_id": ref, "fail_if_not_exists": False}
                sent = dc._req("POST", f"/channels/{chat_id}/messages", body)
            ids.append(str((sent or {}).get("id") or ""))
    except (ms.SessionError, urllib.error.URLError, OSError) as exc:
        raise ms.SessionError(f"reply 가 {len(chunks)}조각 중 {len(ids)}조각을 보낸 뒤 실패: {exc}")
    if reply_to:
        ms._write_json(sd / "replied.json", {"mid": reply_to, "at": time.time()})
        try:                                   # 답한 지시는 그 자리에서 닫는다 — 코덱스 턴은 끝나지 않을 수 있다
            ms.complete_post(dc, sd, reply_to, text)        # 포럼 글이면 답을 복사하고 완료·닫기(옛 스레드면 아무것도 안 함)
            ms.close_instruction(rec, sd, dc, reply_to)
        except Exception:
            pass
    return f"sent (id: {ids[0]})" if len(ids) == 1 else f"sent {len(ids)} parts (ids: {', '.join(ids)})"


def _iso(stamp: Any) -> str:
    try:
        d = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return str(stamp)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _fetch(dc: "ms.Discord", sd: Path, args: dict[str, Any]) -> str:
    channel = str(args.get("channel") or "")
    _gate(dc, sd, channel)
    try:
        limit = max(1, min(int(args.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    rows = dc._req("GET", f"/channels/{channel}/messages?limit={limit}") or []
    if not rows:
        return "(no messages)"
    me = dc.me()
    out = []
    for m in reversed(rows):              # Discord 는 최신이 먼저 — 오래된 것부터
        who = "me" if (m.get("author") or {}).get("id") == me else (m.get("author") or {}).get("username", "?")
        atts = f" +{len(m['attachments'])}att" if m.get("attachments") else ""
        body = re.sub(r"[\r\n]+", " ⏎ ", str(m.get("content") or ""))      # 여러 줄이 이웃 줄을 위조하지 못하게
        out.append(f"[{_iso(m.get('timestamp'))}] {who}: {body}  (id: {m.get('id')}{atts})")
    return "\n".join(out)


def _safe_att_name(att: dict[str, Any]) -> str:
    return re.sub(r"[\[\]\r\n;]", "_", str(att.get("filename") or att.get("id") or ""))


def _download(dc: "ms.Discord", sd: Path, args: dict[str, Any]) -> str:
    chat_id, mid = str(args.get("chat_id") or ""), str(args.get("message_id") or "")
    _gate(dc, sd, chat_id)
    if not re.fullmatch(r"\d{1,25}", mid):
        raise ms.SessionError("message_id 는 숫자 ID 여야 해")
    atts = (dc._req("GET", f"/channels/{chat_id}/messages/{mid}") or {}).get("attachments") or []
    if not atts:
        return "message has no attachments"
    inbox = sd / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    lines = []
    for att in atts:
        size = int(att.get("size") or 0)
        if size > MAX_ATTACH:
            raise ms.SessionError(f"첨부가 너무 커: {size / 1024 / 1024:.1f}MB, 최대 25MB")
        ext = re.sub(r"[^a-zA-Z0-9]", "", str(att.get("filename") or "").rpartition(".")[2]) or "bin"
        path = inbox / f"{int(time.time() * 1000)}-{att.get('id')}.{ext}"
        with urllib.request.urlopen(urllib.request.Request(str(att.get("url")), headers={"User-Agent": "marina"}), timeout=60) as r:
            path.write_bytes(r.read(MAX_ATTACH + 1))          # 토큰은 CDN 에 보내지 않는다
        lines.append(f"  {path}  ({_safe_att_name(att)}, {att.get('content_type') or 'unknown'}, {size / 1024:.0f}KB)")
    return f"downloaded {len(lines)} attachment(s):\n" + "\n".join(lines)


def discord_tool(rec: dict[str, Any], name: str, args: dict[str, Any]) -> str:
    """반환 문구는 server.ts 와 같은 모양. 거절·실패는 SessionError. 봇 토큰은 방 .env 링크의 것(방마다 다른 봇 규칙)."""
    sd = Path(str(rec["stateDir"]))
    token = ms.read_token_file(sd / ".env")
    dc = ms.Discord(token)
    if name == "reply":
        return _reply(rec, dc, token, args)
    if name == "fetch_messages":
        return _fetch(dc, sd, args)
    if name == "download_attachment":
        return _download(dc, sd, args)
    chat_id, mid = str(args.get("chat_id") or ""), str(args.get("message_id") or "")
    _gate(dc, sd, chat_id)
    if not re.fullmatch(r"\d{1,25}", mid):
        raise ms.SessionError("message_id 는 숫자 ID 여야 해")
    if name == "react":
        dc.add_reaction(chat_id, mid, str(args.get("emoji") or ""))
        return "reacted"
    if name == "edit_message":
        edited = dc._req("PATCH", f"/channels/{chat_id}/messages/{mid}", {"content": str(args.get("text") or "")})
        return f"edited (id: {(edited or {}).get('id') or mid})"
    raise ms.SessionError(f"없는 도구: {name}")


# ── 인바운드(Task 4) — 떠 있는 코덱스 방의 입력창에 글을 넣고 rollout 으로 전달을 확인한다 ──

PANE_INPUT_RE = re.compile(r"^\x1b\[1m(?:\x1b\[[0-9;]*m)*\u203a\x1b\[0m ?(.*)$")  # 입력창 = 마지막 ›(S2). 비었으면 흐린 안내문(ESC[2m…). 0.177 부터 › 앞에 색 코드(ESC[39m)가 더 붙는다(2026-12-15)
PANE_QUEUED = "Messages to be submitted"                              # 바쁠 때 Enter 로 넣은 글의 대기 목록 머리(S3)
DELIVERED_KEEP = 200


def type_text(tmux: str, text: str) -> None:
    """붙여넣기(브래킷 페이스트) → 대기 → Enter 따로. 한 번에 보내면 코덱스가 Enter 를 붙여넣기 묶음으로 보고 삼킨다(S3)."""
    ms.tmux_leave_mode(tmux)
    buf = f"marina-codex-{os.getpid()}"
    subprocess.run(ms._tmux_base() + ["load-buffer", "-b", buf, "-"], input=text, text=True, capture_output=True)
    ms._tmux("paste-buffer", "-p", "-d", "-b", buf, "-t", tmux)
    time.sleep(float(os.environ.get("MARINA_ENTER_DELAY") or 0.6))
    ms._tmux("send-keys", "-t", tmux, "Enter")


def input_holds_text(screen: str, text: str = "") -> bool:
    """(text 는 클로드와 호출 꼴을 맞추려는 자리 — 안 쓴다) 입력창(마지막 › 줄, -e 캡처)에 글이 남아 있나 — 흐린 안내문이거나 비었으면 False."""
    for line in reversed(screen.splitlines()):
        m = PANE_INPUT_RE.match(line)
        if m:
            rest = m.group(1)
            return bool(rest.strip()) and not rest.startswith("\x1b[2m")
    return False


def _screen(tmux: str) -> str:
    return ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or ""


def queued_count(screen: str) -> int:
    """대기 목록(`Messages to be submitted…`)의 글 수 = `↳` 줄 수. 긴 글은 `[Pasted Content N chars]` 로 접히고
    여러 줄 글은 첫 줄만 보일 수 있어, 접수 판정을 message_id 글자 매칭에 기대면 거짓 실패가 난다."""
    if PANE_QUEUED not in screen:
        return 0
    return sum(1 for ln in screen.splitlines() if ln.lstrip().startswith("\u21b3"))


def confirm(rollout: "Path | None", offset: int, marker: str, tmux: str = "", timeout: "float | None" = None,
            queued_before: int = 0) -> bool:
    """rollout 의 offset 뒤에 marker 가 나오면 True. 바쁠 때 넣은 글은 기록이 다음 도구 호출 뒤에야 생기므로(S3) 화면의
    대기 목록 글 수가 넣기 전보다 늘고 입력창이 비었으면 접수된 것으로 본다(id 가 접혀 안 보여도). 입력창에 글이 남아 있으면 Enter 를 다시(최대 3번)."""
    wait = float(os.environ.get("MARINA_CODEX_CONFIRM_TIMEOUT") or 8.0) if timeout is None else timeout
    deadline, resent, last_enter = time.time() + wait, 0, time.time()
    while True:
        if rollout is not None:
            try:
                with rollout.open("rb") as fh:
                    fh.seek(offset)
                    if marker.encode() in fh.read():
                        return True
            except OSError:
                pass
        if tmux:
            screen = _screen(tmux)
            if PANE_QUEUED in screen and (marker in screen or (queued_count(screen) > queued_before and not input_holds_text(screen))):
                return True
            if resent < 3 and time.time() - last_enter >= 1.5 and input_holds_text(screen):
                ms._tmux("send-keys", "-t", tmux, "Enter")
                resent, last_enter = resent + 1, time.time()
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def _taken_sids(rec: dict[str, Any]) -> "set[str]":
    return {str(r.get("sessionId")) for r in ms.load_sessions() if r.get("sessionId") and r.get("stateDir") != rec.get("stateDir")}


def type_and_confirm(rec: dict[str, Any], name: str, text: str, marker: str) -> bool:
    """입력창에 text 를 넣고 marker 가 rollout(또는 바쁠 때 화면 대기 목록)에 나타나는지 본다. 호출자가 방 잠금을 쥐고 있어야 한다."""
    ro = rollout_of(rec)
    offset = ro.stat().st_size if ro else 0
    t0 = time.time()
    queued_before = queued_count(_screen(name))
    type_text(name, text)
    if ro is None:                        # 첫 입력 전엔 rollout 을 모른다 — 새로 생긴 것 하나를 찾아 방 기록에 적는다
        deadline = t0 + 8.0
        while ro is None and time.time() < deadline:
            sid = discover_sid(rec.get("root") or "", t0 - 60, _taken_sids(rec))
            ro = find_rollout(sid) if sid else None
            if ro is None:
                time.sleep(0.3)
        if ro is not None:
            ms._record_session_id(rec, sid)
    return confirm(ro, offset, marker, tmux=name, queued_before=queued_before)


def deliver_missed(rec: dict[str, Any], cfg: dict[str, Any], message: str = "", thread: str = "") -> str:
    """살아 있는 코덱스 방에 아직 안 넣은 글을 넣는다. nothing | delivered | failed:* | busy.
    같은 글 두 번 넣기 금지 = 방 잠금 + woke.json.delivered + rollout 의 seen_ids."""
    import marina_discord_bot as mb
    import marina_discord_wake as mw
    sd, name = Path(str(rec["stateDir"])), str(rec.get("tmux") or "")
    with ms.room_lock(sd, wait=30.0) as got:
        if not got:
            return "busy"
        if not ms.tmux_alive(name):
            return mw._wake_locked(rec, cfg, sd, str(message or ""), str(thread or ""), None)
        now = time.time()
        since = (mw.snowflake_ts(message) if str(message).isdigit() else now) - mw.WAKE_RECENT_S
        dc = mb._dc(cfg)
        try:
            msgs, _older = mw.missed(rec, dc, since, trigger=message, thread=thread)
        except ms.SessionError as exc:
            mb._log(f"codex deliver {rec.get('task')}: Discord 읽기 실패 {exc}")
            return "failed:discord"
        done = set(mw._woke(rec).get("delivered") or [])
        msgs = [m for m in msgs if str(m["id"]) not in done]
        if not msgs:
            return "nothing"
        last = msgs[-1]
        lch, lid = str(last.get("channel_id") or rec["channelId"]), str(last["id"])
        text = "\n".join(mw._tag(m, str(rec["channelId"])) for m in msgs)
        import marina_engine
        tc = marina_engine.engine_of(rec).type_and_confirm      # 코덱스는 이 모듈 것, 제미나이는 자기 것
        if not tc(rec, name, text, lid):
            mb._log(f"codex deliver {rec.get('task')}: 전달 확인 실패 {lid}")
            try:
                dc.add_reaction(lch, lid, "\u26a0\ufe0f")
            except ms.SessionError:
                pass
            return "failed:unconfirmed"
        keep = (list(done) + [str(m["id"]) for m in msgs])[-DELIVERED_KEEP:]
        mw._save_woke(sd, at=now, ok=True, delivered=keep)
        return "delivered"


# ── 상태 판정(Task 6) — 화면(S2)과 rollout 을 함께 본다 ──

PANE_BUSY_RE = re.compile(r"esc to interrupt")                       # 일할 때만 나오는 줄(S2)
PANE_CONFIRM = "Press enter to confirm or esc to go back"            # 선택 창 하단 안내(S2)
_PANE_SELECT = re.compile(r"^\s*› \d+\. ")
PANE_TAIL = 15


def _tail_screen(tmux: str, color: bool = False) -> str:
    args = ("capture-pane", "-p", "-e", "-t", tmux) if color else ("capture-pane", "-p", "-t", tmux)
    return "\n".join((ms._tmux(*args).stdout or "").rstrip().splitlines()[-PANE_TAIL:])


def pane_busy(tmux: str) -> bool:
    """화면 아래쪽에 'esc to interrupt'(일하는 줄)가 있나. 지난 대화 내용에 같은 글이 있어도 틀리지 않게 끝 15줄만 본다."""
    return bool(PANE_BUSY_RE.search(_tail_screen(tmux)))


_BG_TERMS = re.compile(r"(\d+) background terminals? running")


def background_terminals(tmux: str) -> int:
    """화면 끝에 `N background terminal(s) running`(S2) — 쉬는 중에도 남는다(Esc 로 끊긴 셸 포함, S9). 없으면 0."""
    return max([int(m.group(1)) for m in _BG_TERMS.finditer(_tail_screen(tmux))] + [0])


def input_empty(tmux: str) -> bool:
    """입력창(마지막 › 줄, -e 캡처)이 비었나 — 흐린 안내문은 빈 것. 입력창을 못 찾으면 False(모르면 비었다고 하지 않는다)."""
    for line in reversed(_tail_screen(tmux, color=True).splitlines()):
        m = PANE_INPUT_RE.match(line)
        if m:
            rest = m.group(1)
            return not rest.strip() or rest.startswith("\x1b[2m")
    return False


def selecting(tmux: str) -> bool:
    """막는 화면(업데이트·신뢰·훅 확인)이나 번호 선택 창이 떠 있나 — 누군가 답을 기다린다."""
    tail = _tail_screen(tmux)
    return any(p in tail for p in (*PANE_BLOCKING, PANE_CONFIRM)) or any(_PANE_SELECT.match(ln) for ln in tail.splitlines())


def unanswered_mid(rec: dict[str, Any], rollout: Path) -> str:
    """받은 지시 중 아직 reply 로 답하지 않은 마지막 것의 message_id, 없으면 "".
    답했다 = replied.json.mid 가 마지막 지시이거나 그 뒤. 목록에 없는 mid 는 숫자(스노우플레이크)면 크기로 비교한다."""
    return unanswered_from(rec, inbound_ids(rollout, ms.room_chans(rec)))


def unanswered_from(rec: dict[str, Any], ids: "list[str]") -> str:
    """unanswered_mid 의 판정부 — 받은 지시 id 목록으로(제미나이도 같이 쓴다)."""
    if not ids:
        return ""
    last = ids[-1]
    try:
        replied = str(json.loads((Path(str(rec.get("stateDir") or "/nonexistent")) / "replied.json").read_text(encoding="utf-8")).get("mid") or "")
    except (OSError, ValueError, AttributeError):
        replied = ""
    if not replied:
        return last
    if replied in ids:
        return last if ids.index(replied) < len(ids) - 1 else ""
    if replied.isdigit() and last.isdigit():
        return last if int(last) > int(replied) else ""
    return last


def adopt_loop(state_dir: str, started: float) -> None:
    """띄운 뒤 sid 를 아직 모르는 방의 rollout 을 찾는다(훅이 놓쳤을 때의 보조). 후보가 정확히 하나일 때만 기록한다."""
    wait = float(os.environ.get("MARINA_CODEX_ADOPT_WAIT") or 30.0)
    poll = float(os.environ.get("MARINA_CODEX_ADOPT_POLL") or 2.0)
    end = time.time() + wait
    while True:
        rec = next((r for r in ms.load_sessions() if r.get("stateDir") == state_dir), None)
        if rec is None or rec.get("sessionId"):
            return
        sid = discover_sid(rec.get("root") or "", started, _taken_sids(rec))
        if sid:
            ms._record_session_id(rec, sid)
            return
        if time.time() >= end:
            return
        time.sleep(poll)


def adopt_after_start(rec: dict[str, Any], started: float) -> None:
    """adopt_loop 를 떼어 낸 프로세스로(start 를 붙들지 않게)."""
    code = "import sys; import marina_codex as m; m.adopt_loop(sys.argv[1], float(sys.argv[2]))"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    subprocess.Popen([sys.executable, "-c", code, str(rec.get("stateDir") or ""), str(started)], env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# ── 상태 묶음(marina_engine.REQUIRED) — 호출부가 쓰던 꼴 그대로 ──
CAPTURE_ARGS = ("-e",)


PUT_IN_LOCK = True          # 말 넣기(put_text)는 방 잠금 안에서 — 채널 플러그인이 없어 입력창에 직접 넣는다


def put_text(rec: dict[str, Any], name: str, text: str) -> str:
    import marina_engine
    return marina_engine.tui_put_text(sys.modules[__name__], rec, name, text)


def busy(rec: dict[str, Any]) -> "tuple[bool, bool]":
    import marina_engine
    return marina_engine.tui_busy(sys.modules[__name__], rec)


def shells(tmux: str) -> int:
    return background_terminals(tmux)


def born_after(tmux: str) -> float:
    import marina_discord_bot as mb          # 시험이 mb._session_born 을 갈아 끼우므로 부를 때 찾는다
    return mb._session_born(tmux)


# ── 기록 묶음(marina_engine.REQUIRED) — transcript_of(rec)·ctx_percent(rec)·unanswered_mid(rec, 기록) ──
def transcript_of(rec: dict[str, Any]) -> "Path | None":
    try:
        return rollout_of(rec)
    except OSError:                # rollout 이 옮겨지거나 지워졌으면 기록 없음으로(#상태 전체를 깨뜨리지 않게)
        return None


def ctx_percent(rec: dict[str, Any]) -> "float | None":
    ro = rollout_of(rec)
    if not ro:
        return None
    import marina_discord_usage
    return marina_discord_usage.context_percent(ro, "codex")


# ── 하위 에이전트 묶음(marina_engine.REQUIRED) — 코덱스는 서브에이전트 기록이 없다 ──
HAS_SUBAGENTS = False


def orphan_waits(transcript: Path, now: float) -> "list[dict[str, Any]]":
    return []


# ── 계정·사용량 묶음(marina_engine.REQUIRED) — DISCORD_TOOLS·discord_tool 은 위에 이미 있다 ──
HAS_ACCOUNTS = True


def account_label(rec: dict[str, Any], account: str) -> "tuple[str, bool]":
    return "코덱스", True       # 코덱스 계정 이름(b)을 클로드 b 계정과 헷갈리지 않게 늘 "코덱스"


def owns_hook(payload: dict[str, Any]) -> bool:
    return is_codex_payload(payload)


def hook_target(payload: dict[str, Any], items: "list[dict[str, Any]]") -> "dict[str, Any] | None":
    """코덱스 훅은 상태 폴더로만 — 데스크톱 코덱스가 클로드 방 워크트리에서 돌아도 그 방을 건드리지 않는다."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    return next((x for x in items if sdir and x.get("stateDir") == sdir and is_room(x)), None)


def usage_windows(account: str = "") -> "list[dict[str, Any]]":
    return rate_windows(ms.load_sessions(), account or codex_cfg(ms.load_config())["account"])


# ── 방 종류 게이트·판정 묶음(E3a, marina_engine.REQUIRED) ──
HAS_CHANNEL_PLUGIN = False      # 글을 입력창에 타자로 넣는다 — 훅·settings.json 이 없다
HAS_ACCOUNT_FAILOVER = False    # 코덱스 계정은 방마다 정해 두고 한도로 바꿔 띄우지 않는다
WATCHES_PANE = False
MENTION_BOT_CHANNEL_GUARD = True
HAS_OWN_HUB = True              # 프로젝트가 아니라 설정 최상위 "codex" 의 카테고리·포럼·자료실을 쓴다


def is_room(rec: "dict[str, Any] | None") -> bool:
    """이 모듈이 맡는 방인가 — 코덱스 전용 기능(오류 답·#새-작업 패널·훅 대상)이 자기 방만 고를 때."""
    import marina_engine
    return bool(rec) and marina_engine.engine_name(rec) == NAME


def is_dev_room(rec: dict[str, Any]) -> bool:
    return True


def config_holder(cfg: dict[str, Any], rec: dict[str, Any]) -> dict[str, Any]:
    """코덱스 허브 설정 — 기본값을 채워 cfg["codex"] 에 건다(save_config 가 그 안의 변경을 적는다)."""
    holder = codex_cfg(cfg)
    cfg["codex"] = holder
    return holder


def room_token_file(cfg: dict[str, Any], project: str) -> "Path | None":
    return None


def tmux_account(rec: dict[str, Any]) -> str:
    return str(rec.get("codexAccount") or DEFAULT_ACCOUNT)


def after_start(rec: dict[str, Any], t_launch: float) -> None:
    """훅(SessionStart)이 놓쳤을 때를 위해 띄운 뒤 rollout 에서 sid 를 찾는다."""
    if not rec.get("sessionId"):
        adopt_after_start(rec, t_launch)


def adopt_live_session(rec: dict[str, Any]) -> None:
    return None


def has_unanswered(rec: dict[str, Any], transcript: "Path | None") -> bool:
    """끊긴 답 판정 — 지금까지 클로드용 판정을 그대로 쓴다. 코덱스 전용 판정 필요 여부는 미정(진행 문서 '정해야 할 것')."""
    import marina_engine_claude
    return marina_engine_claude.has_unanswered(rec, transcript)


def unanswered_on_resume(rec: dict[str, Any]) -> bool:
    tr = rollout_of(rec)
    return bool(tr and unanswered_mid(rec, tr))


def promote_headless(rec: dict[str, Any]) -> None:
    return None
