"""클로드 엔진 어댑터 — 지금은 marina_session 의 기존 함수를 부르기만 하는 포장이다(본문 이동은 뒤 단계).
marina_session 이 이 모듈을 import 할 수도 있어 순환을 피하려고 marina_session 은 함수 안에서만 import 한다."""
from __future__ import annotations

from pathlib import Path
import os
from typing import Any, Dict, List, Optional, Tuple

NAME = "claude"
PROGRAM = "claude"
PROC_NAMES = ("claude",)        # liveness 가 ps comm 으로 찾을 이름


def launch(rec: Dict[str, Any], *, resume: Any = False, first: str = "") -> Tuple[Path, List[str]]:
    """(띄울 폴더, 인자) — 옮겨 온 대화는 기록이 있는 폴더에서 띄워야 해서 폴더가 방 root 와 다를 수 있다."""
    import marina_session as ms
    return ms._claude_launch(rec, bool(resume), first)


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
    ms.write_settings(sdir, chat_root=guard if kind in ms.CHAT_KINDS else None, lobby=kind in ms.LOBBY_KINDS,
                      room=str(rec.get("channelId") or ""))


CAPTURE_ARGS = ("-e",)          # 화면 캡처에 색 코드(-e) — 입력창 판정이 흐린 안내문을 색으로 가른다


def busy(rec: Dict[str, Any]) -> Tuple[bool, bool]:
    import marina_discord_bot as mb          # 시험이 mb._pane_busy 를 갈아 끼우므로 부를 때 찾는다
    return mb._pane_busy(str(rec.get("tmux") or ""))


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
    import marina_discord_bot as mb
    return mb._pane_shells(tmux)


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
    import marina_discord_bot as mb
    return mb._claude_ctx_percent(rec)


def unanswered_mid(rec: Dict[str, Any], transcript: Path) -> str:
    import marina_session as ms
    return ms.unanswered_mid(transcript, ms.room_chans(rec))


HAS_SUBAGENTS = True        # Agent 도구로 띄운 하위 에이전트 기록(<기록>/subagents/)이 있다


def orphan_waits(transcript: Path, now: float) -> List[Dict[str, Any]]:
    """끝난 자식 뒤로 멈춘 부모 짝 — 스캔 본문은 아직 bot 에 있다(시험이 mb.orphan_waits 를 갈아 끼운다)."""
    import marina_discord_bot as mb
    return mb.orphan_waits(transcript, now)


# ── 계정·사용량·도구 묶음 ──
HAS_ACCOUNTS = True         # 클로드 계정 풀(a·b·c…)에서 골라 띄운다
DISCORD_TOOLS: List[Dict[str, Any]] = []      # 공식 Discord 플러그인이 있어 이 서버가 더할 도구가 없다


def account_label(rec: Dict[str, Any], account: str) -> Tuple[str, bool]:
    """(방 제목에 붙일 계정 글자, 보여 줄까) — 기본 계정은 조용히."""
    import marina_session as ms
    return ms.account_label(account), account != ms.ACCOUNT_DEFAULT


def usage_windows(account: str = "") -> List[Dict[str, Any]]:
    """기본 계정(a)은 bot 의 claude_usage, 토큰 계정은 bot account_usage 와 같은 길(토큰이 없으면 빈 목록).
    시험이 mb.claude_usage 를 갈아 끼우므로 부를 때 찾는다."""
    import marina_discord_bot as mb
    import marina_session as ms
    if not account or account == ms.ACCOUNT_DEFAULT:
        return mb.claude_usage()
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
    import marina_session as ms
    ms.adopt_live_session_id(rec)


def has_unanswered(rec: Dict[str, Any], transcript: Optional[Path]) -> bool:
    """끊긴 답 판정(wake interrupted) — 클로드 기록 형식."""
    import marina_session as ms
    return bool(transcript and ms.unanswered(transcript))


def unanswered_on_resume(rec: Dict[str, Any]) -> bool:
    """다시 띄운 뒤 이어서 답할 글이 있나 — sid 로 찾은 대화 기록(폴더 최근 기록으로 대신하지 않는다)."""
    import marina_session as ms
    sid = str(rec.get("sessionId") or "")
    tr = ms.find_transcript(sid) if sid else None
    return bool(tr and ms.unanswered(tr))


def promote_headless(rec: Dict[str, Any]) -> None:
    return None
