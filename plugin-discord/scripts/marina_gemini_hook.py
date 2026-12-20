"""전역 agy 플러그인 `marina`(plugin-gemini/)의 MCP·훅 본체 — 입력은 agy 1.5.22 내장 문서(Lifecycle Hooks)의 camelCase JSON.

플러그인은 전역이라 방 밖 agy 실행(gemini-run·그림·멘션 봇 `agy -p`)에서도 불린다. 방은 DISCORD_STATE_DIR(tmux 가 넘긴다)로만 알아보고,
없거나 gemini 방이 아니면 훅은 기본값만 내고 MCP 는 도구 목록이 빈다. 진입점은 marina_session 의 hook-gemini · mcp-chat-gemini.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import marina_codex as mc
import marina_engine
import marina_gemini as mg
import marina_session as ms

_CONV = re.compile(r"[0-9A-Fa-f-]{8,64}")
_RULES_MARK = "gemini-rules-injected"          # 방 상태 폴더 — 규칙을 이미 넣은 대화 ID 들(한 줄에 하나)
PLUGIN_ROOT = Path(__file__).resolve().parents[2] / "plugin-gemini"
PRESENCE = Path.home() / ".gemini" / "antigravity-cli" / "presence"   # agy 가 연 대화마다 flock 하는 파일


def _room() -> "dict[str, Any] | None":
    """DISCORD_STATE_DIR 의 방 기록이 kind=gemini 일 때만 — cwd 로 짐작하지 않는다."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((r for r in ms.load_sessions() if sdir and r.get("stateDir") == sdir), None)
    return rec if rec and rec.get("kind") == mg.KIND else None


def _default(event: str) -> "dict[str, Any]":
    """PreToolUse 는 {"decision": …} 가 필수({} 는 거부로 처리된다). Stop 은 continue 가 아니면 멈춘다."""
    return {"decision": "allow"} if event in ("PreToolUse", "Stop") else {}


def _conv_live(sid: str) -> bool:
    """그 대화를 지금 어떤 agy 가 열고 있나 — agy 는 연 대화의 presence 잠금(flock)을 쥔다(실측 1.5.22). 모르면 False."""
    if not _CONV.fullmatch(sid):
        return False
    try:
        fd = os.open(str(PRESENCE / f"{sid}.lock"), os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _other_conv(rec: "dict[str, Any]", conv: str) -> bool:
    """방 대화가 아닌 대화(하위 에이전트 등)의 훅인가. 방 대화가 아직 없으면 아니다."""
    sid = str(rec.get("sessionId") or "")
    return bool(sid and conv and conv != sid)


def _session_start(rec: "dict[str, Any]", payload: "dict[str, Any]") -> None:
    sid = str(payload.get("conversationId") or "")
    if not _CONV.fullmatch(sid):
        return
    old = str(rec.get("sessionId") or "")
    if old and old != sid and _conv_live(old):
        # 방 대화가 살아 있는데 새 대화가 시작됐다 = 하위 에이전트(invoke_subagent). 하위 에이전트도 같은 환경으로 훅을 부른다.
        # 2026-12-06 pixel-game/gemini: 리뷰어 하위 대화 id 로 덮어써, 재시작 뒤 방이 그 리뷰어 대화로 이어 붙었다("읽기 전용 리뷰어").
        return
    items = ms.load_sessions()
    hit = next((x for x in items if x.get("stateDir") == rec.get("stateDir")), None)
    if hit is None:
        return
    hit["sessionId"] = sid
    ms.save_sessions(items)


def _pre_invocation(rec: "dict[str, Any]", payload: "dict[str, Any]") -> "dict[str, Any]":
    """이어가기(--conversation)는 첫 지시(-i)가 없어 방 규칙이 안 들어간다 — 첫 호출에 systemMessage 로 한 번 넣는다.
    첫 지시에 규칙이 이미 붙어 있으면(새 대화) 넣지 않는다. 대화마다 한 번(systemMessage 는 대화 기록에 남는다)."""
    if payload.get("invocationNum") != 0 or _other_conv(rec, str(payload.get("conversationId") or "")):
        return {}            # 하위 에이전트엔 방 규칙(Discord 로 답하라)을 넣지 않는다
    try:                                  # 턴 시작 — 재부팅·충돌로 끊긴 턴을 이어받는 기준(interrupted·resume_unanswered), 안전 재시작도 이걸 본다(리뷰 I5)
        (Path(str(rec.get("stateDir"))) / "turn-at").write_text(f"{time.time()}\n")
    except OSError:
        pass
    conv = str(payload.get("conversationId") or "")
    if not _CONV.fullmatch(conv):
        return {}
    mark = Path(str(rec.get("stateDir"))) / _RULES_MARK
    try:
        done = mark.read_text(encoding="utf-8").split() if mark.is_file() else []
        if conv in done:
            return {}
        with mark.open("a", encoding="utf-8") as fh:
            fh.write(conv + "\n")
    except OSError:
        return {}
    if mg.GEMINI_RULES in str(payload.get("lastUserInput") or ""):
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": mg.GEMINI_RULES}}]}


def _pre_tool(payload: "dict[str, Any]") -> "dict[str, Any]":
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    if call.get("name") == "run_command":
        denied = ms.hook_rm_guard({"tool_name": "Bash", "tool_input": {"command": str(args.get("CommandLine") or "")}})
        if denied:
            return {"decision": "deny", "reason": denied["hookSpecificOutput"]["permissionDecisionReason"]}
    return {"decision": "allow"}


def _stop(payload: "dict[str, Any]") -> None:
    """턴 끝 처리는 Claude 훅 것을 그대로 — 필드 이름만 맞춰 넘긴다(방은 DISCORD_STATE_DIR 로 찾는다)."""
    ms.hook_stop({"session_id": payload.get("conversationId"), "transcript_path": payload.get("transcriptPath"),
                  "cwd": payload.get("cwd")})


def handle(event: str, payload: "dict[str, Any]") -> "dict[str, Any]":
    """항상 JSON 객체 하나를 돌려준다 — 방 밖이거나 처리가 터져도 기본값."""
    out = _default(event)
    rec = _room()
    if rec is None:
        return out
    try:
        if event == "SessionStart":
            _session_start(rec, payload)
        elif event == "PreInvocation":
            return _pre_invocation(rec, payload)
        elif event == "PreToolUse":
            return _pre_tool(payload)
        elif event == "Stop" and not _other_conv(rec, str(payload.get("conversationId") or "")):
            _stop(payload)           # 하위 에이전트 턴 끝은 방 턴 끝이 아니다
    except Exception:
        pass
    return out


def main(event: str) -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        payload = {}
    out = handle(event, payload if isinstance(payload, dict) else {})
    print(json.dumps(out, ensure_ascii=False))


# ── MCP — 코덱스와 같은 mcp-chat 도구(답·반응·고치기·이력·첨부) ──

def _mcp_rec() -> "dict[str, Any] | None":
    rec = _room()
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    if rec is None and sdir and os.environ.get("MARINA_ROOM_KIND") == mg.KIND:
        rec = {"kind": mg.KIND, "stateDir": sdir}      # 새로 만든 방은 서버가 뜰 때 기록이 아직 없다 — 띄운 쪽의 표식을 믿는다
    return rec


def _mcp_tool(name: str, args: "dict[str, Any]") -> str:
    rec = _mcp_rec()
    if rec is None:
        raise ms.SessionError(f"없는 도구: {name}")
    if name in {t["name"] for t in marina_engine.engine_of(rec).DISCORD_TOOLS}:
        return marina_engine.engine_of(rec).discord_tool(rec, name, args)
    return ms.chat_tool(name, args)


def mcp(stdin: Any = None, stdout: Any = None) -> None:
    rec = _mcp_rec()
    tools = ms.chat_tools_for(rec) if rec else []
    ms.mcp_serve(tools, _mcp_tool, stdin, stdout)


# ── 설치(코드만 — 부르는 곳이 없다. 배포 때 형 허락을 받고 쓴다) ──

def install_plugin() -> str:
    """`agy plugin install plugin-gemini` — 이미 있으면 건너뜀. MARINA_AGY_PLUGIN_INSTALL=1 이 아니면 아무것도 안 한다(테스트·실수 방지)."""
    if os.environ.get("MARINA_AGY_PLUGIN_INSTALL") != "1":
        return "disabled"
    agy = shutil.which("agy")
    if not agy:
        return "no-agy"
    listed = subprocess.run([agy, "plugin", "list", "--json"], capture_output=True, text=True, timeout=30)
    if '"marina"' in listed.stdout:
        return "present"
    done = subprocess.run([agy, "plugin", "install", str(PLUGIN_ROOT)], capture_output=True, text=True, timeout=120)
    return "installed" if done.returncode == 0 else "failed"
