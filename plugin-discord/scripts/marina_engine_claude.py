"""클로드 엔진 어댑터 — 지금은 marina_session 의 기존 함수를 부르기만 하는 포장이다(본문 이동은 뒤 단계).
marina_session 이 이 모듈을 import 할 수도 있어 순환을 피하려고 marina_session 은 함수 안에서만 import 한다."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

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
