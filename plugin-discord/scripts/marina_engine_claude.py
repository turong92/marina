"""클로드 엔진 어댑터 — 클로드의 입출력 번역: 띄우는 명령(argv)·기록 위치·sid·settings·신뢰 등록·기록 읽기.
marina_session 이 이 모듈에서 옮긴 이름을 다시 내보내므로(재내보내기) 이 모듈은 marina_session 을 함수 안에서만 import 한다(`ms.X` — 시험이 갈아 끼운 값이 부를 때 먹는다)."""
from __future__ import annotations

from pathlib import Path
import os
from typing import Any, Dict, List, Optional, Tuple
import json
import re
import shlex
import sys
import time

NAME = "claude"
PROGRAM = "claude"
PROC_NAMES = ("claude",)        # liveness 가 ps comm 으로 찾을 이름


def launch(rec: Dict[str, Any], *, resume: Any = False, first: str = "") -> Tuple[Path, List[str]]:
    """(띄울 폴더, 인자) — 옮겨 온 대화는 기록이 있는 폴더에서 띄워야 해서 폴더가 방 root 와 다를 수 있다."""
    return _claude_launch(rec, bool(resume), first)


def argv(rec: Dict[str, Any], *, first: str = "", resume: Any = False, new_sid: str = "") -> List[str]:
    """new_sid 는 아직 안 쓴다 — 클로드는 rec["sessionId"] 로 새 대화·이어하기를 가른다."""
    return launch(rec, resume=resume, first=first)[1]


def env(rec: Dict[str, Any]) -> Dict[str, str]:
    import marina_session as ms
    sdir = Path(str(rec.get("stateDir") or ""))
    return ms.chat_env(sdir) if rec.get("kind") in ms.CHAT_KINDS else ms.session_env(sdir)


def install(rec: Dict[str, Any], sdir: Path) -> None:
    """방별 설정 파일(settings.json) — cmd_start 가 다시 띄울 때 쓰는 호출과 같다."""
    import marina_session as ms
    kind = rec.get("kind")
    guard = sdir / "inbox" if kind == "dev-lobby" else Path(str(rec.get("root") or ""))
    write_settings(sdir, chat_root=guard if kind in ms.CHAT_KINDS else None, lobby=kind in ms.LOBBY_KINDS,
                   room=str(rec.get("channelId") or ""))


CAPTURE_ARGS = ("-e",)          # 화면 캡처에 색 코드(-e) — 입력창 판정이 흐린 안내문을 색으로 가른다


def busy(rec: Dict[str, Any]) -> Tuple[bool, bool]:
    return _pane_busy(str(rec.get("tmux") or ""))


def input_empty(tmux: str) -> bool:
    import marina_discord_bot as mb
    return mb._input_empty(tmux)


def selecting(tmux: str) -> bool:
    import marina_discord_idle as mi
    return mi._selecting(tmux)


def input_holds_text(screen: str, text: str = "") -> Any:
    import marina_discord_bot as mb
    return mb.input_holds(screen, text)


def shells(tmux: str) -> int:
    return _pane_shells(tmux)


def born_after(tmux: str) -> float:
    return 0.0                  # 클로드는 기록이 세션별이라 뜬 시각으로 거르지 않는다


def boot_check(tmux: str, timeout: Any = None) -> str:
    """막는 화면 검사는 클로드엔 없다(지금 흐름과 같음) — 코덱스·제미나이처럼 \"\"=통과, 문구=막힘."""
    return ""


PUT_IN_LOCK = False         # 쉬는 순간을 기다려야 해서 방 잠금은 놓고 넣는다(치자마자 돌아온다)


def put_text(rec: Dict[str, Any], name: str, text: str) -> str:
    """떠 있는 클로드 방에 글 한 줄 — 쉬는 순간 입력창에 친다. 바로 쳤으면 delivered|typed, 계속 바쁘면 떼어 둔 프로세스가 쳐서 queued.
    wake 의 상수·함수는 부를 때 찾는다(시험이 mw.X·mb.X 를 갈아 끼운다)."""
    import time
    import marina_discord_bot as mb
    import marina_discord_wake as mw
    import marina_session as ms
    tmux = str(rec.get("tmux") or "")
    if mb.run_slash(tmux, text, str(rec["channelId"]), "", settle=0.5, timeout=mw.ROOM_SEND_WAIT_S, return_after_type=True):
        for i in range(mw.SAY_CHECK_TRIES):
            if not mw._left_in_input(tmux, text):
                return "delivered"
            if i + 1 < mw.SAY_CHECK_TRIES:
                time.sleep(mw.SAY_CHECK_GAP)
        return "typed"
    if not ms.tmux_alive(tmux):          # 기다리는 사이 방이 꺼졌다 — 떼어 낼 곳이 없다
        raise ms.SessionError(f"{name}: 기다리는 동안 방이 꺼졌어 — 글을 못 넣었어")
    mb._spawn_type(tmux, text, str(rec["channelId"]), "")      # 계속 바쁘다 — 떼어 둔 프로세스가 쉬는 순간에 친다(끝내 못 치면 거기서 채널에 ⚠️)
    return "queued"


def deliver_missed(rec: Dict[str, Any], cfg: Dict[str, Any], message: str = "", thread: str = "") -> str:
    return "alive"              # 그 세션의 채널 플러그인이 직접 받는다


def transcript_of(rec: Dict[str, Any]) -> Any:
    """기록 위치 — sessionId 로, 없으면 방 폴더의 가장 최근 기록으로(본문은 아직 bot 에 있다, 시험이 mb._session_transcript 를 갈아 끼운다)."""
    import marina_discord_bot as mb
    return mb._claude_transcript(rec)


def ctx_percent(rec: Dict[str, Any]) -> Any:
    return _claude_ctx_percent(rec)


_TURN_STALE = 1800.0         # 마지막 줄이 이보다 오래됐으면(Esc·오류로 끝난 턴) 진행 중으로 안 본다
_TURN_END = ("stop_hook_summary", "turn_duration")


def turn_busy(transcript: Optional[Path], now: Optional[float] = None, after: float = 0.0) -> bool:
    """작업 기록으로 본 턴 진행 중 — 마지막 의미 있는 줄이 턴 끝 표시(system stop_hook_summary·turn_duration)나
    Esc 표시가 아니고 user(tool_result 포함)·assistant 면 진행 중. 그 줄이 30분 넘게 오래됐으면 아님.
    attachment·queue-operation·bridge_status 등은 건너뛴다. 읽기 실패는 예외로 올린다(코덱스·제미나이와 같은 이름·인자)."""
    import marina_board_agents
    if not transcript:
        return False
    for raw in reversed(marina_board_agents._tail_text(transcript, 300_000).splitlines()):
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
        at = marina_board_agents._row_time(row) or transcript.stat().st_mtime
        return time.time() - at < _TURN_STALE
    return False


def unanswered_mid(rec: Dict[str, Any], transcript: Path) -> str:
    import marina_session as ms
    return transcript_unanswered_mid(transcript, ms.room_chans(rec))


HAS_SUBAGENTS = True        # Agent 도구로 띄운 하위 에이전트 기록(<기록>/subagents/)이 있다


def orphan_waits(transcript: Path, now: float) -> List[Dict[str, Any]]:
    """끝난 자식 뒤로 멈춘 부모 짝 — 스캔 본문은 아직 marina_discord_failover 에 있다(시험이 marina_discord_failover.orphan_waits 를 갈아 끼운다)."""
    import marina_discord_failover
    import marina_discord_bot as mb
    return marina_discord_failover.orphan_waits(transcript, now)


# ── 계정·사용량·도구 묶음 ──
HAS_ACCOUNTS = True         # 클로드 계정 풀(a·b·c…)에서 골라 띄운다
DISCORD_TOOLS: List[Dict[str, Any]] = []      # 공식 Discord 플러그인이 있어 이 서버가 더할 도구가 없다


def account_label(rec: Dict[str, Any], account: str) -> Tuple[str, bool]:
    """(방 제목에 붙일 계정 글자, 보여 줄까) — 기본 계정은 조용히."""
    import marina_session as ms
    return ms.account_label(account), account != ms.ACCOUNT_DEFAULT


def usage_windows(account: str = "") -> List[Dict[str, Any]]:
    """기본 계정(a)은 bot 의 claude_usage, 토큰 계정은 bot account_usage 와 같은 길(토큰이 없으면 빈 목록).
    시험이 marina_board.claude_usage 를 갈아 끼우므로 부를 때 찾는다."""
    import marina_board
    import marina_session as ms
    if not account or account == ms.ACCOUNT_DEFAULT:
        return marina_board.claude_usage()
    f = ms.account_token_file(account)
    if f is None:
        return []
    try:
        import marina_discord_usage
        return marina_discord_usage.token_windows(account, f, ms.accounts_dir())
    except Exception:
        return []


def owns_hook(payload: Dict[str, Any]) -> bool:
    return True                 # 코덱스·제미나이가 자기 것이라 하지 않은 훅 입력은 클로드 것


def hook_target(payload: Dict[str, Any], items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """상태 폴더로 찾고, 없으면 cwd 로 짐작 — 채팅 세션은 모두 같은 폴더라 짐작하지 않는다."""
    import marina_engine
    import marina_session as ms
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    root = Path(str(payload.get("cwd") or "/nonexistent")).resolve()
    return next((x for x in items if sdir and x.get("stateDir") == sdir), None) \
        or next((x for x in items if x.get("kind") not in ms.CHAT_KINDS and marina_engine.engine_name(x) != "gemini" and ms._same_root(x, root)), None)     # 제미나이 방은 별도 훅 입구 — 그 방만 제외(코덱스 방은 옛 동작 그대로 cwd 로 잡힌다)


def discord_tool(rec: Dict[str, Any], name: str, args: Dict[str, Any]) -> str:
    import marina_session as ms
    raise ms.SessionError(f"없는 도구: {name}")


# ── 방 종류 게이트·판정 묶음(E3a, marina_engine.REQUIRED) — ms.is_codex·is_gemini·agent_mod 로 갈리던 자리 ──
HAS_CHANNEL_PLUGIN = True       # 글을 채널 플러그인으로 받고 훅·settings.json 으로 다룬다(코덱스·제미나이는 입력창에 타자) — 지시 하나=세션 하나·슬래시 훅·캐시 유지 글이 이 방만
HAS_ACCOUNT_FAILOVER = True     # 한도에 걸리면 다른 클로드 계정으로 바꿔 띄우고 돌아온다
WATCHES_PANE = True             # 마리나가 화면을 보고 대신 처리한다(메뉴 감시·압축 문구·입력창에 남은 글 Enter)
MENTION_BOT_CHANNEL_GUARD = True    # 채널 글이 멘션 봇을 부르는 글이면 방을 깨우지 않는다
HAS_OWN_HUB = False             # 프로젝트 카테고리·포럼·자료실을 쓴다(코덱스만 자기 허브)


def is_dev_room(rec: Dict[str, Any]) -> bool:
    return not rec.get("kind")      # 채팅·로비는 개발 방이 아니다


def config_holder(cfg: Dict[str, Any], rec: Dict[str, Any]) -> Dict[str, Any]:
    """방의 카테고리·포럼·자료실 설정이 든 자리 — 프로젝트 설정(없으면 SessionError)."""
    import marina_session as ms
    return ms.project_config(cfg, str(rec.get("project") or ""))


def room_token_file(cfg: Dict[str, Any], project: str) -> Optional[Path]:
    return None                 # 방 전용 봇 토큰이 없다 — 프로젝트 기본


def tmux_account(rec: Dict[str, Any]) -> str:
    return ""                   # tmux_start 가 토큰 파일에서 정한다


def after_start(rec: Dict[str, Any], t_launch: float) -> None:
    return None


def adopt_live_session(rec: Dict[str, Any]) -> None:
    """/clear 로 갈아탄 대화면 지금 것으로 — 지운 대화를 되살리지 않게."""
    adopt_live_session_id(rec)


def has_unanswered(rec: Dict[str, Any], transcript: Optional[Path]) -> bool:
    """끊긴 답 판정(wake interrupted) — 클로드 기록 형식."""
    return bool(transcript and unanswered(transcript))


def unanswered_on_resume(rec: Dict[str, Any]) -> bool:
    """다시 띄운 뒤 이어서 답할 글이 있나 — sid 로 찾은 대화 기록(폴더 최근 기록으로 대신하지 않는다)."""
    sid = str(rec.get("sessionId") or "")
    tr = find_transcript(sid) if sid else None
    return bool(tr and unanswered(tr))


def promote_headless(rec: Dict[str, Any]) -> None:
    return None


def claude_argv(project: str, task: str, resume: bool = False, session_id: str = "", from_id: str = "",
                first: str = "") -> list[str]:
    """first = 첫 지시(argv 초기 프롬프트 — 부팅 중 TUI 는 타이핑을 삼킨다, 2026-09-10). 마지막 원소 하나로만 넘긴다.
    session_id 가 있으면(옮겨 온 대화) 자기 ID 로 잇는다 — 같은 워크트리의 다른 대화(--continue)를 집지 않게.
    from_id = 그 대화의 복사본으로 시작(--fork-session)."""
    import marina_session as ms
    argv = ["claude"]
    if session_id:
        if resume:
            argv += ["--resume", session_id]
        elif from_id:
            argv += ["--resume", from_id, "--fork-session", "--session-id", session_id]
        else:
            argv += ["--session-id", session_id]
    elif resume:
        argv.append("--continue")
    argv += ["--channels", ms.PLUGIN,
             "--remote-control", ms.rc_name(project, task),
             "--append-system-prompt", ms.CHANNEL_RULES,
             "--mcp-config", str(ms.state_dir(project, task) / "mcp.json"),   # share_file(결과물 → #자료실)
             # AskUserQuestion 은 켠다 — 질문이 채널에 버튼으로 뜬다(봇 3단계, marina_discord_ask)
             "--settings", str(ms.state_dir(project, task) / "settings.json")]
    if first:
        argv.append(first)
    return argv


def chat_argv(project: str, task: str, session_id: str, resume: bool = False, from_id: str = "",
              first: str = "", room_dir: "Path | None" = None) -> list[str]:
    """채팅 세션(실측 2026-10-01): 형 로그인 그대로 쓰되 --restricted 로 사용자 설정·메모리를 무시하고
    파일 도구를 폴더 안에 가둔다. 묻지 않고 거절 + 허용 목록(settings) + 허용 도구만(Bash 없음).
    받은 첨부는 상태 폴더 inbox 에 떨어지므로 그 폴더만 더한다.
    채팅 세션은 한 폴더를 함께 쓰므로 --continue(폴더의 최근 대화) 대신 자기 대화 ID 로 잇는다.
    from_id = 기존 대화의 복사본으로 시작(--fork-session — 원본을 다른 곳이 열고 있어도 안전, 실측).
    first = 첫 지시. 가변 인자 옵션(--disallowedTools)이 뒤따르는 글을 도구 이름으로 삼키므로 `--` 뒤에 둔다(실측 2026-10-07)."""
    import marina_session as ms
    sdir = ms.state_dir(project, task)
    # --add-dir 한 폴더도 신뢰해 둔다 — 안 하면 클로드가 뜰 때마다 'Adding a new directory' 확인창에서 멈춘다
    # (2026-11-17 비서 방: 알림에 깨다 7시간 멈춤). 띄우는 길(새로·start·깨우기·로비)이 모두 이 함수를 지난다
    try:
        (sdir / "inbox").mkdir(parents=True, exist_ok=True)
        ensure_trusted(sdir / "inbox")
    except (OSError, ms.SessionError) as exc:
        print(f"[marina] inbox 신뢰 등록 실패(뜰 때 확인창에서 멈출 수 있어): {exc}", file=sys.stderr)
    argv = ["claude"]
    if resume:
        argv += ["--resume", session_id]
    elif from_id:
        argv += ["--resume", from_id, "--fork-session", "--session-id", session_id]
    else:
        argv += ["--session-id", session_id]
    argv += ["--channels", ms.PLUGIN, "--restricted",
             # 앱(claude.ai/code·모바일)에서 **돌고 있는 이 세션에 붙는** 길 — 대화를 두 번 열지 않으니
             # 디스코드와 같이 써도 안 싸운다(형 2026-10-17: "위치나 디바이스에 따라 편하게").
             # 개발 세션은 처음부터 이걸 쓰고 있었다. 방은 형 계정에만 보인다(방 사람은 못 들어온다)
             "--remote-control", ms.rc_name(project, task),
             "--permission-mode", "dontAsk",
             "--tools", ms.CHAT_TOOLS,
             "--add-dir", str(sdir / "inbox"),
             "--append-system-prompt", ms.CHAT_RULES + room_rules(room_dir),
             "--mcp-config", str(sdir / "mcp.json"),     # 마리나 도구(채팅: share_file, 로비: open_chat)
             "--settings", str(sdir / "settings.json"),
             "--disallowedTools", "AskUserQuestion"]
    # 방에 둔 도구(메일·캘린더 등): --restricted 는 폴더의 .mcp.json 을 스스로 읽지 않는다(실측 2026-10-15 —
    # 넘기지 않으면 조용히 빈 채로 뜬다). 가드가 이미 방 안에서 이 파일을 못 고치게 막으므로 형이 두는 설정이다
    if "marina" in _room_mcp_names(room_dir):
        raise ms.SessionError(f"방 .mcp.json 이 'marina' 서버를 선언해서 띄우지 않아 — 세션의 marina 도구(share_file·progress)를 "
                           f"덮어쓸 수 있어. 다른 이름으로 바꿔: {room_dir / '.mcp.json'}")
    if room_dir is not None and (room_dir / ".mcp.json").is_file():
        argv += ["--mcp-config", str(room_dir / ".mcp.json")]
    if first:
        argv += ["--", first]
    return argv


def lobby_argv(project: str, task: str, session_id: str, resume: bool = False, dev: bool = False,
               first: str = "") -> list[str]:
    """로비: 내장 도구 없이 마리나 MCP(open_chat·list_chats)와 Discord 도구만."""
    import marina_session as ms
    argv = chat_argv(project, task, session_id, resume=resume, first=first)   # 로비는 방 도구를 안 받는다
    argv[argv.index("--tools") + 1] = ""
    argv[argv.index("--append-system-prompt") + 1] = ms.DEV_LOBBY_RULES if dev else ms.LOBBY_RULES
    return argv


def session_argv(s: dict[str, Any], resume: bool = False) -> list[str]:
    import marina_session as ms
    if s.get("kind") in ms.CHAT_KINDS or not s.get("sessionId"):
        return session_argv_simple(s, resume)
    return ms.session_launch(s, resume)[1]


def session_argv_simple(s: dict[str, Any], resume: bool = False, first: str = "") -> list[str]:
    import marina_session as ms
    if s.get("kind") in ms.CHAT_KINDS:
        sid = str(s.get("sessionId") or "")
        if not sid:
            raise ms.SessionError("sessionId 가 없는 옛 기록이야 — rm 후 다시 만들어")
        # 아무도 말을 안 건 채 껐다 켜면 기록이 없어 --resume 이 실패한다(복사본도 첫 메시지 때 생긴다, 실측)
        # → 같은 ID 로 새로 시작하되, 옮긴 대화면 다시 복사본으로
        has = transcript_path(Path(str(s["root"])), sid).is_file()
        if s.get("kind") in ms.LOBBY_KINDS:
            return lobby_argv(str(s["project"]), str(s["task"]), sid, resume=resume and has,
                              dev=s.get("kind") == "dev-lobby", first=first)
        return chat_argv(str(s["project"]), str(s["task"]), sid, resume=resume and has,
                         from_id="" if has else str(s.get("forkedFrom") or ""), first=first,
                         room_dir=Path(str(s["root"])))
    # 보통 개발 세션: --continue. 단 그 폴더에 대화가 한 번도 없으면 새로 — claude 2.1.331 은 이을 대화가 없으면
    # 'No deferred tool marker…' 로 바로 꺼진다(2026-11-24 pixel-game 새 방이 첫 기동 실패 뒤 다시 안 떴다)
    if resume:
        resume = any(transcript_path(Path(str(s["root"])), "x").parent.glob("*.jsonl"))
    return claude_argv(str(s["project"]), str(s["task"]), resume=resume, first=first)


def _claude_launch(s: dict[str, Any], resume: bool = False, first: str = "") -> tuple[Path, list[str]]:
    """클로드 방의 (띄울 폴더, 인자) — 어댑터(marina_engine_claude.launch)가 부른다. 옮겨 온 개발 대화는 기록을 전역에서 찾는다 — 세션 안에서 다른 워크트리로 옮겨 가면
    기록도 그 폴더 키로 옮겨 가고 --resume 은 거기서만 찾는다(리뷰 2). 기록이 아직 없을 때만 다시 fork."""
    import marina_session as ms
    root = Path(str(s.get("root") or ""))
    sid = str(s.get("sessionId") or "")
    if s.get("kind") in ms.CHAT_KINDS or not sid:
        return root, session_argv_simple(s, resume, first)
    tr = find_transcript(sid)
    home = conversation_home(tr) if tr else ""
    if tr and not home and tr.parent.name == re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(root))):
        home = str(root)                        # 기록에 cwd 줄이 아직 없어도 저장 폴더가 곧 세션 폴더
    if tr and home and Path(home).is_dir():
        return Path(home), claude_argv(str(s["project"]), str(s["task"]), resume=resume, session_id=sid, first=first)
    return root, claude_argv(str(s["project"]), str(s["task"]), resume=False, session_id=sid,
                             from_id=str(s.get("forkedFrom") or ""), first=first)


def transcript_path(cwd: Path, session_id: str) -> Path:
    """claude 가 대화 기록을 두는 곳 — 폴더 키는 실제 경로의 영숫자 외 문자를 '-' 로(실측)."""
    root = Path(os.environ.get("MARINA_CLAUDE_PROJECTS") or "~/.claude/projects").expanduser()
    return root / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(cwd))) / f"{session_id}.jsonl"


def find_transcript(session_id: str) -> Path | None:
    root = Path(os.environ.get("MARINA_CLAUDE_PROJECTS") or "~/.claude/projects").expanduser()
    hits = list(root.glob(f"*/{session_id}.jsonl"))
    # 사본이 여럿이면(이동 잔재·백업) 가장 최근 것(리뷰 3)
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def conversation_home(path: Path) -> str:
    """대화를 이어받을 폴더 = 기록이 저장된 폴더 키와 같은 cwd. 대화 중 하위 폴더로 cd 하거나
    워크트리를 옮겨 다닐 수 있다 — claude 는 띄운(옮겨 간) 폴더 키 아래에 기록을 두고, --resume 은 거기서만 찾는다."""
    want = path.parent.name
    found = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"cwd"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                cwd = str(row.get("cwd") or "") if isinstance(row, dict) else ""
                if cwd and re.sub(r"[^A-Za-z0-9]", "-", cwd) == want:
                    found = cwd
    except OSError:
        pass
    return found


_SID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def sync_session_id(rec: dict[str, Any], payload: dict[str, Any]) -> str:
    """/clear 를 치면 claude 는 새 대화 ID 로 갈아탄다 — 기록을 안 고치면 다음 start·wake 가
    `--resume <옛 ID>` 로 /clear 전 대화를 되살린다. 2026-10-16 #daeun 이 그래서 아홉 시간 전
    대화로 돌아가 그 시절 말투(존댓말)로 답하고, 그 사이 자기가 한 말을 '다른 대화'라고 불렀다.
    훅 payload 의 transcript_path 가 지금 살아 있는 대화 ID 라 그걸로 맞춘다.
    이 기록의 root 폴더에 놓인 전사만 받는다(다른 곳의 ID 로 덮지 않게).
    **채팅방만** 맞춘다 — 개발 세션은 기록에 ID 가 없으면 `--continue`(폴더의 최근 대화)로 이어서
    기록의 ID 와 지금 도는 전사가 정상적으로 다를 수 있고, 거기까지 매 턴 끝에 고치면 이 맥의 세션 열몇 개가
    sessions.json 을 끊임없이 다시 쓴다. (2026-10-17 에 진행 표시가 안 떼진 사고가 있었고 그 동시 쓰기를
    의심하지만 확정하지 못했다 — 그래서 load_sessions 가 깨진 파일을 만나면 사본을 남긴다.)
    개발 세션의 `/clear` 는 그대로 남은 문제다 — 매 턴 끝이 아니라 start·wake 때 한 번 맞추는 쪽이 맞다."""
    import marina_session as ms
    if rec.get("kind") not in ms.CHAT_KINDS:
        return ""
    live = Path(str(payload.get("transcript_path") or ""))
    if not _SID_RE.match(live.stem) or live.stem == str(rec.get("sessionId") or ""):
        return ""
    if live.parent != transcript_path(Path(str(rec.get("root") or "/nonexistent")), "x").parent:
        return ""
    return _record_session_id(rec, live.stem)


def _record_session_id(rec: dict[str, Any], sid: str) -> str:
    """기록의 대화 ID 를 바꿔 적는다. 방은 상태 폴더로 유일하게 가려진다 —
    두 방이 한 폴더(root)를 쓰므로 project/task 는 폴백일 뿐(리뷰 I4)."""
    import marina_session as ms
    items = ms.load_sessions()
    sd = str(rec.get("stateDir") or "")
    hit = next((x for x in items if sd and x.get("stateDir") == sd), None) \
        or next((x for x in items if x.get("project") == rec.get("project")
                 and x.get("task") == rec.get("task")), None)
    if hit is None:
        return ""
    hit["sessionId"] = sid
    ms.save_sessions(items)
    rec["sessionId"] = sid
    return sid


def adopt_live_session_id(rec: dict[str, Any]) -> str:
    """**띄우기 전에 한 번**: 기록의 대화 ID 가 `/clear` 로 버려진 것이면 그 폴더의 지금 대화로 맞춘다.
    안 그러면 `/clear` 뒤에 끈 세션을 다시 켤 때 `--resume <옛 ID>` 로 지운 대화가 되살아난다
    (2026-10-16 #daeun 에서 같은 일이 있었다 — 아홉 시간 전 대화로 돌아가 그 시절 말투로 답했다).
    채팅방은 한 폴더(root)를 여러 방이 써서 '폴더의 최신 기록'으로 짐작할 수 없고 턴 끝 훅(`sync_session_id`)이 맡는다.

    **기록에 대화 ID 가 적힌 개발 세션만** 발화한다 — 즉 실제 모집단은 `adopt`(옮겨 온 대화)로 만든 세션이다
    (보통 개발 세션은 `--continue` 라 이 사고가 없다). 그래서 짐작의 문턱을 높게 둔다(리뷰 C1·I1):
    - 기록된 전사가 **있을** 때만 — `/clear` 상황엔 옛 전사가 반드시 있다. 없는데 집으면 포크 원본을 가로챈다
    - 원본 대화(`forkedFrom`)는 집지 않는다 — 사본이 아직 없으면 그게 폴더의 최신이고, 형이 열고 있을 수 있다
    - 프로젝트 메인 체크아웃이 root 인 세션은 건너뛴다 — 그 폴더엔 사람이 손으로 띄운 대화가 쌓인다
    - 대화 ID 꼴이고, 기록된 것보다 새롭고, 그 기록의 `cwd` 가 이 세션의 폴더일 때만
    (최신이 남의 것이면 다음 후보로 내려가지 않는다 — 짐작하지 않는 쪽이라 `/clear` 전 대화가 남을 수 있다)"""
    import marina_session as ms
    if rec.get("kind") in ms.CHAT_KINDS or not rec.get("sessionId"):
        return ""
    root = Path(str(rec.get("root") or ""))
    try:
        if os.path.realpath(str(root)) == str(ms.project_root(str(rec.get("project") or ""))):
            return ""
    except ms.SessionError:
        pass
    mine = transcript_path(root, str(rec["sessionId"]))
    try:
        if not mine.is_file():
            return ""
        cands = [f for f in mine.parent.glob("*.jsonl") if f.is_file()]
        newest = max(cands, key=lambda f: f.stat().st_mtime) if cands else mine
        if newest == mine or mine.stat().st_mtime >= newest.stat().st_mtime:
            return ""
    except OSError:
        return ""
    if not _SID_RE.match(newest.stem) or newest.stem == str(rec.get("forkedFrom") or ""):
        return ""
    if conversation_home(newest) != os.path.realpath(str(root)):
        return ""
    return _record_session_id(rec, newest.stem)


def unanswered(transcript: Path) -> bool:
    """기록이 'Discord 로 받은 지시 → (답장 도구 없이) 끝' 으로 끝났나 — 재시작으로 턴이 끊긴 흔적."""
    import marina_session as ms
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    pending = False
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        c = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
        if row.get("type") == "user":
            texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c or []
                                                    if isinstance(b, dict) and b.get("type") == "text"]
            if texts:
                pending = bool(ms._CHANNEL_TAG.search("\n".join(texts)))
        elif row.get("type") == "assistant" and isinstance(c, list):
            if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == ms._REPLY_TOOL for b in c):
                pending = False
    return pending


def transcript_unanswered_mid(transcript: Path, channel: Any) -> str:
    """답장 없이 남은 마지막 Discord 지시의 message_id — 없으면 "".
    `unanswered()` 와 달리 **태그 없는 글로 초기화되지 않는다** — 마리나가 넣은 깨우기·브리핑이
    user 기록으로 끼어들어도 그 지시는 여전히 답을 못 받은 상태다(리뷰 I2: 그래서 재시도가 1회로 죽었다)."""
    import marina_session as ms
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    pend: dict[str, str] = {}       # chat_id → 아직 답 없는 그 채널의 마지막 지시
    chans = ms._chans(channel)
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        c = (row.get("message") or {}).get("content")
        if row.get("type") == "user":
            texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c or []
                                                    if isinstance(b, dict) and b.get("type") == "text"]
            for m in ms._CHANNEL_TAG.finditer("\n".join(texts)):
                if m.group(1) in chans:
                    pend[m.group(1)] = m.group(2)
        elif row.get("type") == "assistant" and isinstance(c, list):
            for b in c:
                if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == ms._REPLY_TOOL):
                    continue
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                cid = str((inp or {}).get("chat_id") or "")
                if cid:
                    pend.pop(cid, None)      # 답한 채널만 — 스레드에 답했다고 방의 미답이 지워지면 안 된다
                else:
                    pend.clear()
    return list(pend.values())[-1] if pend else ""


def inbound_pairs(transcript: Path, channel_id: Any) -> list[tuple[str, str]]:
    """(메시지 ID, 그 글이 온 chat_id) 쌍 — 스레드 글은 chat_id 가 방 채널이 아니라 그 스레드다.
    반응을 그 글이 있는 채널에 달아야 하므로 짝으로 돌려준다. 그 밖은 inbound_messages 와 같다.
    읽은 것 = user 기록(턴을 연 메시지) · attachment queued_command(처리 중 끼어든 메시지).
    queue-operation(도착만 함, 아직 안 읽음)은 세지 않는다 — 안 읽은 메시지를 읽은 것으로 표시하지 않게(실측 2026-10-01).
    코덱스 rollout(rollout-*.jsonl)이면 marina_codex, 제미나이 transcript_full.jsonl 이면 marina_gemini 로."""
    import marina_session as ms
    if transcript.name.startswith("rollout-"):
        import marina_codex
        return marina_codex.inbound_pairs(transcript, channel_id)
    if transcript.name == "transcript_full.jsonl":       # 제미나이(agy) 방 — 받은 지시 목록이 늘 비면 반응 정리·끼어들기 대상이 깨진다(리뷰 I1)
        import marina_gemini
        return marina_gemini.inbound_pairs(transcript, channel_id)
    try:
        data = transcript.read_bytes()[-2_000_000:].decode("utf-8", "replace")
    except OSError:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    chans = ms._chans(channel_id)
    for raw in data.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue                                     # 2MB 경계에서 잘린 첫 줄 등
        if not isinstance(row, dict):
            continue
        texts: list[str] = []
        if row.get("type") == "user":
            content = (row.get("message") or {}).get("content")
            if isinstance(content, str):
                texts.append(content)
            elif isinstance(content, list):
                texts += [str(b.get("text") or "") for b in content if isinstance(b, dict)]
        elif row.get("type") == "attachment":
            att = row.get("attachment") or {}
            if isinstance(att, dict) and att.get("type") == "queued_command":
                texts.append(str(att.get("prompt") or ""))
        for text in texts:
            for m in ms._CHANNEL_TAG.finditer(text):
                if m.group(1) in chans and m.group(2) not in seen:
                    seen.add(m.group(2))
                    out.append((m.group(2), m.group(1)))
    return out


def inbound_messages(transcript: Path, channel_id: Any) -> list[str]:
    """Claude 가 실제로 읽은 이 방 메시지 ID 들(순서대로, 중복 제거). 채널 하나도, 방+스레드 집합도 받는다."""
    return [mid for mid, _ in inbound_pairs(transcript, channel_id)]


def claude_json_path() -> Path:
    return Path(os.environ.get("MARINA_CLAUDE_JSON") or "~/.claude.json").expanduser()


def ensure_trusted(folder: Path) -> None:
    """새 폴더는 신뢰 확인창에서 멈추고 그동안 플러그인이 안 뜬다(실측). 하위 폴더는 상위 신뢰를 물려받는다."""
    import marina_session as ms
    p = Path(os.path.realpath(str(claude_json_path())))     # dotfiles 심링크를 일반 파일로 바꾸지 않게
    key = os.path.realpath(str(folder))                     # claude 는 실제 경로로 찾는다
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ms.SessionError(f"{p} 를 읽지 못했어 — claude 를 한 번 실행해 로그인했는지 확인해")
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        raise ms.SessionError(f"{p} 형식이 예상과 달라(projects 없음) — claude 를 한 번 실행한 뒤 다시 해")
    entry = projects.setdefault(key, {})
    if not isinstance(entry, dict):
        raise ms.SessionError(f"{p} 의 {key} 항목 형식이 예상과 달라")
    if entry.get("hasTrustDialogAccepted") is True:
        return
    entry["hasTrustDialogAccepted"] = True
    # 읽기→쓰기 사이를 최소로. 다른 claude 가 그 사이 쓴 변경은 잃을 수 있다(한 번, 키 하나 추가할 때만).
    tmp = p.with_name(f".{p.name}.marina-{os.getpid()}-{time.time_ns()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_settings(sdir: Path, chat_root: Path | None = None, lobby: bool = False, room: str = "") -> Path:
    """채널 세션 전용 설정(--settings). 사용자 설정과 합쳐진다.
    Stop 훅 = 턴이 끝나면 진행 표시를 뗀다. enabledPlugins = 사용자 범위에서 플러그인을 꺼도 이 세션에서만 켜지게."""
    import marina_session as ms
    # 버전 캐시 경로가 지워지면 exit 2 가 claude 종료를 막는다 → 실패해도 0(최종 리뷰 I2). start 가 다시 쓴다.
    cmd = shlex.join(ms._hook_entry(fast=True) + ["hook-stop"]) + " || true"
    settings = {"enabledPlugins": {"discord@claude-plugins-official": True},
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": cmd, "timeout": 15}]}]}}
    if chat_root is not None:
        # 플러그인은 첨부 경로에서 자기 상태 폴더만 막는다 — 폴더 밖 파일은 훅으로 막는다(실측).
        guard = shlex.join(ms._hook_entry(fast=True) + ["hook-chat-guard",
                            str(chat_root), str(sdir / "inbox")] + (["--room", str(room)] if room else []))
        # 판정기가 어떤 이유로든 죽으면(파이썬 경로 바뀜 등) exit 2 = 도구 호출을 막는다(리뷰 I1)
        guard += " || exit 2"
        real = os.path.realpath(str(chat_root))
        settings["permissions"] = {
            "allow": ["Read", "Glob", "Grep", "Write", "Edit", "WebSearch", "WebFetch"]
                     + [f"mcp__plugin_discord_discord__{t}" for t in
                        ("reply", "react", "edit_message", "fetch_messages", "download_attachment")]
                     + (["mcp__marina__open_chat", "mcp__marina__list_chats"] if lobby
                        else ["mcp__marina__share_file", "mcp__marina__progress", "mcp__marina__take_attachment",
                              "mcp__marina__make_image", "mcp__marina__make_pdf", "mcp__marina__open_thread",
                              "mcp__marina__remind_at", "mcp__marina__remind_list", "mcp__marina__remind_cancel"]),
            # 다음 기동 때 실행될 수 있는 폴더 안 설정 파일은 못 쓰게(리뷰 I2). '//' = 절대 경로
            "deny": [f"Edit(/{real}/{f})" for f in (".mcp.json", ".claude/**", "CLAUDE.md", "CLAUDE.local.md")]}
        if not lobby:      # 로비는 방 도구를 안 받는다 — dev-lobby 의 chat_root(inbox)는 Discord 첨부라 외부 입력이 권한 목록에 닿으면 안 된다
            # 와일드카드가 dontAsk 에서 통한다는 건 실측(2026-10-15, 더미 서버: allow 비면 거절, mcp__x__* · mcp__x 둘 다 통과)
            settings["permissions"]["allow"] += [f"mcp__{n}__*" for n in ms.room_mcp_servers(chat_root)]
        settings["hooks"]["PreToolUse"] = [{"matcher": f"{ms._REPLY_TOOL}|WebFetch|Write|Edit|Read|Glob|Grep",
                                            "hooks": [{"type": "command", "command": guard, "timeout": 15}]}]
    # 작업 중 표시: 도구를 쓸 때마다 채널에 '입력 중…'(8초에 한 번) — 👀 만으론 진행 여부를 알 수 없다(형 요청)
    typing = shlex.join(ms._hook_entry(fast=True) + ["hook-typing"]) + " || true"
    settings["hooks"].setdefault("PreToolUse", []).append(       # 첨부 가드(있으면) 뒤에 붙인다 — 가드를 덮지 않게
        {"matcher": "*", "hooks": [{"type": "command", "command": typing, "timeout": 10}]})
    # 받은 순간 👀 — 플러그인은 도착만 해도 👀 를 달아 안 읽은 걸 읽은 것처럼 보였다(형 결정: 실제로 받은 것만)
    prompt_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-prompt"]) + " || true"
    settings["hooks"]["UserPromptSubmit"] = [{"hooks": [{"type": "command", "command": typing, "timeout": 10},
                                                        {"type": "command", "command": prompt_hook, "timeout": 10}]}]
    if chat_root is None:
        # 질문 버튼(봇 3단계): 질문이 뜨면 채널에 올리고 Discord 답을 기다려 훅이 직접 넣는다. 어디서든 답하면 정리한다
        q_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-question", "--wait", str(int(ms.QUESTION_WAIT))]) + " || true"
        qd_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-question-done"]) + " || true"
        settings["hooks"]["PreToolUse"].append({"matcher": "AskUserQuestion",
                                                "hooks": [{"type": "command", "command": q_hook, "timeout": int(ms.QUESTION_WAIT) + 60}]})   # 훅이 Discord 답을 기다린다 — 제한은 기다림보다 넉넉히
        settings["hooks"].setdefault("PostToolUse", []).append(
            {"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": qd_hook, "timeout": 15}]})
        # 권한 승인 버튼(봇 4): 채널에서 누를 때까지 기다린다 — 훅 제한은 기다림보다 넉넉히
        p_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-permission"]) + " || true"
        settings["hooks"]["PermissionRequest"] = [{"hooks": [{"type": "command", "command": p_hook,
                                                              "timeout": int(ms.PERM_WAIT) + 30}]}]
    # 변수 경로 rm 은 실행 전에 돌려보낸다 — 우회 모드에서도 뜨는 확인 창을 미리 없앤다(서브에이전트 포함)
    rm_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-rm-guard"]) + " || true"
    settings["hooks"]["PreToolUse"].append({"matcher": "Bash",
                                            "hooks": [{"type": "command", "command": rm_hook, "timeout": 10}]})
    # 답장 = 끝 표시: reply_to 가 빠지면 훅이 채운다(규칙만으론 잊는다, 실사용)
    reply_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-reply-to"]) + " || true"
    settings["hooks"]["PreToolUse"].append({"matcher": ms._REPLY_TOOL,
                                            "hooks": [{"type": "command", "command": reply_hook, "timeout": 10}]})
    # 답이 나가면 그 지시의 포럼 글을 완료로 — 답 본문을 글에 복사하고 닫는다(Discord 왕복이라 넉넉한 제한)
    done_hook = shlex.join(ms._hook_entry(fast=True) + ["hook-reply-done"]) + " || true"
    settings["hooks"].setdefault("PostToolUse", []).append(
        {"matcher": ms._REPLY_TOOL, "hooks": [{"type": "command", "command": done_hook, "timeout": 20}]})
    if chat_root is None:
        settings["hooks"]["Stop"].append({"hooks": [{"type": "prompt", "prompt": ms.STOP_CHECK_PROMPT, "timeout": 30}]})
        settings["hooks"]["SubagentStop"] = [{"hooks": [{"type": "prompt", "prompt": ms.SUBAGENT_STOP_CHECK_PROMPT, "timeout": 30}]}]
        # 개발 세션: share_file 만 더한다(권한 모드는 형 설정 그대로 — 이 도구만 허용 목록에)
        settings["permissions"] = {"allow": ["mcp__marina__share_file", "mcp__marina__progress", "mcp__marina__ask_terminal"]}
        entry = ms._hook_entry(fast=True)
        mcp = {"mcpServers": {"marina": {"command": entry[0], "args": entry[1:] + ["mcp-chat"]}}}
        (sdir / "mcp.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if chat_root is not None:
        entry = ms._hook_entry(fast=True)
        mcp = {"mcpServers": {"marina": {"command": entry[0], "args": entry[1:] + ["mcp-lobby" if lobby else "mcp-chat"]}}}
        (sdir / "mcp.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    f = sdir / "settings.json"
    f.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return f


def room_rules(room_dir: "Path | None") -> str:
    """방 폴더의 CLAUDE.md — 그 방만의 성격·금지선. --restricted 는 폴더의 CLAUDE.md 를 스스로 읽지
    않으므로(실측 2026-10-15) 시스템 프롬프트에 직접 붙인다. 가드가 방 안에서 이 파일을 못 고치게 막고
    있으니 형이 두는 설정이다. 너무 길면 자른다 — 방 규칙이 대화 자리를 다 먹지 않게."""
    if room_dir is None:
        return ""
    try:
        text = (room_dir / "CLAUDE.md").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):       # ValueError = UnicodeDecodeError — 한 방의 파일이 start --all 을 멈추지 않게
        return ""
    return ("\n\n--- 이 방의 규칙 ---\n" + text[:8000]) if text else ""


def _room_mcp_names(room_dir: "Path | None") -> list[str]:
    if room_dir is None:
        return []
    try:
        data = json.loads((room_dir / ".mcp.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = data.get("mcpServers") if isinstance(data, dict) else None
    return [n for n in (names or {}) if isinstance(n, str)]


_SPINNER = re.compile(r"^\S\s+\S.*…\s*\((?:\d|esc to interrupt)")


def _status_line(name: str) -> str:
    """입력창(❯) 바로 위의 표시 줄('✢ Schlepping… (5m 41s · …)'). 화면 전체를 찾으면 대화 내용에 같은 글자가 있을 때 틀린다 —
    입력창 바로 위 블록만 본다(실측). 도는 표시 줄이 아니면 ''."""
    import marina_session as ms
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
    import marina_session as ms
    if not ms.tmux_alive(name):
        return False, False
    return True, bool(_status_line(name))


def _claude_ctx_percent(rec: dict[str, Any]) -> float | None:
    import marina_discord_bot as mb
    path = mb._session_transcript(rec)      # sessionId 없는 새 방은 방 폴더의 가장 최근 기록으로
    if path and not rec.get("sessionId"):
        # 같은 폴더에서 사람이 연 다른 세션일 수 있다 — 이 세션이 뜨기 전에 끝난 기록은 이 방 것이 아니다
        try:
            if path.stat().st_mtime < mb._session_born(str(rec.get("tmux") or "")):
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


_SHELLS = re.compile(r"(?:· |\b)(\d+) shells?\b")


def _pane_shells(name: str) -> int:
    """화면 아래쪽(입력창 근처)에 하네스가 띄우는 'N shell(s)' — 지금 실제로 도는 백그라운드 셸 수."""
    import marina_session as ms
    if not ms.tmux_alive(name):
        return 0
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()
    box = max((i for i, l in enumerate(lines) if l.startswith("❯")), default=-1)
    if box < 0:
        return 0
    # 입력창 바로 위(턴 끝 줄 '… · 1 shell still running')부터 아래 상태 줄까지만 — 대화 본문의 같은 글자는 무시
    near = lines[max(0, box - 4):]
    return max([int(m.group(1)) for ln in near for m in _SHELLS.finditer(ln)] + [0])


_PERM = re.compile(r"^\s*❯\s*1\.\s")


def _pane_permission(name: str) -> bool:
    """터미널 권한 창(Do you want to proceed? / ❯ 1. Yes)에서 멈춤 — 서브에이전트 것은 PermissionRequest 버튼이 안 와서
    형이 모른 채 '대기'로 보였다(실사용 2026-10-04)."""
    import marina_session as ms
    if not name or not ms.tmux_alive(name):
        return False
    lines = (ms._tmux("capture-pane", "-p", "-t", name).stdout or "").rstrip().splitlines()[-12:]
    return any("Do you want to " in l for l in lines) and any(_PERM.match(l) for l in lines)


_TEAM = re.compile(r"^\s*[◯◐◑◒◓●○]\s+(\S+)\s+(.*)$")


def _pane_team(name: str) -> list[dict[str, Any]]:
    """화면 아래 에이전트 목록(⏺ main 아래) = SendMessage 로 맡긴 팀 에이전트(기록엔 백그라운드로 안 남는다, 실사용)."""
    import marina_session as ms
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
