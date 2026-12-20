"""엔진 어댑터 고르기 — 방이 어느 엔진(클로드·코덱스·제미나이)으로 도는지 정하고 그 엔진 모듈을 돌려준다.
엔진 하나 = 모듈 하나(설계: docs/handoff/2026-12-18-engine-split-spec.md 6절). 새 엔진 = 모듈 하나 + ENGINES 한 줄.
REQUIRED 는 묶음마다(띄우기·상태·말 넣기·기록·하위 에이전트·계정·훅) 아래에 적는다. 파이썬 3.9 문법."""
from __future__ import annotations

import importlib
from typing import Any, Optional

ENGINES = {"claude": "marina_engine_claude", "codex": "marina_codex", "gemini": "marina_gemini"}

# 엔진 모듈이 반드시 가져야 하는 이름 — 계약 시험(plugin/tests/test-engine-contract.sh)이 세 모듈을 이걸로 검사한다
# 하위 에이전트 묶음(E2e): HAS_SUBAGENTS = subagents/ 기록이 있는 엔진인가(없으면 그 훑기를 건너뛴다) · orphan_waits(기록, 지금) = 끝난 자식 뒤로 멈춘 부모 짝 목록.
# 계정·사용량·도구 묶음(E2f): HAS_ACCOUNTS = 방 제목에 계정을 보일 대상인가(제미나이만 아님) · account_label(rec, 계정)->(글자, 보일까) · usage_windows(계정="")->창 목록 ·
# owns_hook(payload) = 이 엔진 훅 입력인가 · hook_target(payload, 방 목록) = 훅이 가리키는 방. DISCORD_TOOLS = 이 서버가 방 MCP 에 더할 도구 정의 · discord_tool(rec, 이름, 인자) = 그 도구 실행(없으면 SessionError).
# 방 종류 게이트 묶음(E3a, 옛 ms.is_codex·is_gemini·agent_mod): HAS_CHANNEL_PLUGIN = 채널 플러그인·훅으로 글을 받는 엔진(지시 하나=세션 하나·슬래시 훅·캐시 유지 글) ·
# HAS_ACCOUNT_FAILOVER = 한도로 계정을 바꿔 띄운다 · WATCHES_PANE = 화면을 보고 대신 처리(메뉴·압축 문구·남은 글 Enter) · MENTION_BOT_CHANNEL_GUARD = 멘션 봇 글이면 깨우지 않는다 ·
# HAS_OWN_HUB = 프로젝트 말고 자기 카테고리·포럼·자료실 · is_dev_room(rec) · config_holder(cfg, rec) = 그 설정 자리 · room_token_file(cfg, project) = 방 전용 봇 토큰(없으면 None) ·
# tmux_account(rec) = tmux_start 에 넘길 계정 글자 · after_start(rec, 띄운 시각) · adopt_live_session(rec) · has_unanswered(rec, 기록) = 끊긴 답 판정 ·
# unanswered_on_resume(rec) = 다시 띄운 뒤 이어서 답할 글이 있나 · promote_headless(rec) = 옛 헤드리스 기록을 tmux 방으로.
# 상태 묶음(E2b): 지금 호출부가 쓰는 꼴을 그대로 둔다 — busy(rec)->(켜짐, 작업 중) · input_empty·selecting(tmux 이름) ·
# input_holds_text(화면, 친 글) · shells(tmux 이름)->백그라운드 셸 수 · born_after(tmux 이름)->이 시각 뒤 시작한 턴만 친다 ·
# CAPTURE_ARGS = 화면 캡처에 덧붙일 tmux 옵션(색 코드 -e). 설계의 state(rec)->dict 한 장은 E4(board)에서.
REQUIRED = ("NAME", "PROGRAM", "PROC_NAMES", "argv", "launch", "env", "install", "boot_check",
            "CAPTURE_ARGS", "busy", "input_empty", "selecting", "input_holds_text", "shells", "born_after",
            "PUT_IN_LOCK", "put_text", "deliver_missed", "transcript_of", "ctx_percent", "unanswered_mid",
            "HAS_SUBAGENTS", "orphan_waits",
            "HAS_ACCOUNTS", "account_label", "usage_windows", "DISCORD_TOOLS", "discord_tool", "owns_hook", "hook_target",
            "HAS_CHANNEL_PLUGIN", "HAS_ACCOUNT_FAILOVER", "WATCHES_PANE", "MENTION_BOT_CHANNEL_GUARD", "HAS_OWN_HUB", "is_dev_room", "config_holder",
            "room_token_file", "tmux_account", "after_start", "adopt_live_session", "has_unanswered", "unanswered_on_resume", "promote_headless")


def engine_name(rec: Optional[dict[str, Any]]) -> str:
    """방 기록의 `engine`, 없거나 모르는 값이면 `kind`(codex·gemini), 그 밖은 "claude"."""
    rec = rec or {}
    for key in ("engine", "kind"):
        if rec.get(key) in ENGINES:
            return str(rec[key])
    return "claude"


def engine_by_name(name: str) -> Any:
    """엔진 이름("claude"·"codex"·"gemini")으로 모듈 — 방 기록 없이 계정·사용량 단위로 부를 때."""
    return importlib.import_module(ENGINES[name])


def engine_of_payload(payload: dict[str, Any]) -> Any:
    """훅 입력(payload)이 어느 엔진 것인가 — 코덱스·제미나이가 자기 것이라 하지 않으면 클로드."""
    for name in ("codex", "gemini"):
        mod = engine_by_name(name)
        if mod.owns_hook(payload):
            return mod
    return engine_by_name("claude")


def engine_of(rec: Optional[dict[str, Any]]) -> Any:
    """방의 엔진 모듈 — None 을 돌려주지 않는다(클로드도 모듈이다)."""
    return engine_by_name(engine_name(rec))


def tui_busy(mod: Any, rec: dict[str, Any]) -> "tuple[bool, bool]":
    """(켜짐, 작업 중) — 코덱스·제미나이처럼 tmux 안 TUI 방은 화면 또는 기록의 열린 턴 중 하나라도 바쁨이면 바쁨.
    mod 는 그 엔진 모듈(rollout_of·pane_busy·turn_busy 를 같은 이름으로 둔다)."""
    import marina_discord_bot as mb
    import marina_session as ms
    name = str(rec.get("tmux") or "")
    if not ms.tmux_alive(name):
        return False, False
    try:      # 엔진 쪽 예외(rollout 이 archive 로 옮겨지는 경합 등)가 snapshot 으로 올라가 클로드 #상태까지 깨뜨리지 않게
        ro = mod.rollout_of(rec)
        # 이 tmux 가 뜬 뒤 시작한 턴만 친다 — 재시작으로 끊겨 열린 채 남은 옛 턴이 30분 바쁨으로 보이면 이어받기가 막힌다
        return True, mod.pane_busy(name) or bool(ro and mod.turn_busy(ro, after=mb._session_born(name)))
    except Exception as exc:
        mb._log(f"codex busy {rec.get('task')}: {type(exc).__name__}: {exc}")
        return True, False


def tui_put_text(mod: Any, rec: dict[str, Any], name: str, text: str) -> str:
    """코덱스·제미나이처럼 tmux 안 TUI 방에 글 한 줄을 입력창으로 넣는다 — 채널 플러그인이 없어서다. 바빠도 넣는다(steer).
    방 잠금 안에서 불린다. mod 는 그 엔진 모듈(selecting·input_empty·type_and_confirm·queued_count·_screen 을 같은 이름으로 둔다)."""
    import re
    import marina_discord_bot as mb
    import marina_session as ms
    tmux = str(rec.get("tmux") or "")
    if mod.selecting(tmux):
        raise ms.SessionError(f"{name}: 선택·확인 창이 떠 있어 글을 못 넣었어")
    if not mod.input_empty(tmux):
        raise ms.SessionError(f"{name}: 입력창에 쓰던 글이 있어 덮어쓰지 않았어")
    busy = mb._room_busy(rec)[1]
    mark = re.split(r'["\\]', text, 1)[0][:90]      # 확인 표식 = 머리말+글 앞부분(따옴표·역슬래시 앞까지 — rollout JSON 에선 이스케이프된다). 보낸 방만으론 이전 대기 글과 구분이 안 된다
    if not mod.type_and_confirm(rec, tmux, text, mark):
        raise ms.SessionError(f"{name}: 입력창에 넣었지만 전달을 확인하지 못했어 — 방 화면을 직접 확인해")
    return "queued" if busy or mod.queued_count(mod._screen(tmux)) else "delivered"     # 넣기 전엔 한가해 보여도 화면 대기 목록에 있으면 대기열
