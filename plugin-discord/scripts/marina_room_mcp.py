"""방 MCP 서버 — 로비·채팅 도구를 stdio MCP 로 내보낸다(재시작 때 대화 되풀이·갈아타기 포함)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_daemon as mdm
import marina_room_tools as mrt
import marina_journal as mj
import io
import itertools
import json
import marina_engine
import os
import sys
import tempfile
import marina_room_store as mst


def mcp_lobby(stdin: Any = None, stdout: Any = None) -> None:
    mcp_serve(mrt._LOBBY_TOOLS, mrt.lobby_tool, stdin, stdout)


def chat_tools_for(rec: "dict[str, Any] | None") -> list[dict[str, Any]]:
    """mcp-chat 의 도구 목록 — 대화방 전용인 것들은 개발 세션에 보이지 않는다(개발 세션은 Bash 가 있다).
    보여 주면 개발 세션이 부르다 권한 창에서 멈추고, 승인해도 chat_tool 이 거부한다(리뷰 I5)."""
    chat = bool(rec) and (rec or {}).get("kind") == "chat"
    room_only = ("take_attachment", "make_image", "make_pdf", "remind_at", "remind_list", "remind_cancel")
    tools = [t for t in mrt._CHAT_TOOLS_MCP if chat or t["name"] not in room_only]
    import marina_engine
    mine = marina_engine.engine_of(rec).DISCORD_TOOLS        # 코덱스 방엔 공식 Discord 플러그인이 없다 — 답·반응·고치기·이력·첨부 받기를 이 서버가 맡는다
    if not mine and rec and mj.enabled(str(rec.get("channelId") or "")):
        import marina_discord_tools as dt      # 클로드 방도 켜져 있으면 reply — 플러그인이 없거나 디코가 죽어도 답이 기록된다
        mine = dt.DISCORD_TOOLS[:1]
    import marina_local_model as mlm
    if rec and mlm.involved(rec):         # 로컬 모델 방은 reply 만 — share_file 은 파일이 자료실로 나가고, progress 는 실패를 끝없이 다시 부른다
        import marina_media_pipeline as mmp
        tools = [mmp.TOOL] if mmp.enabled(rec) else []
    return tools + mine


def mcp_chat(stdin: Any = None, stdout: Any = None) -> None:
    import marina_session as ms
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((x for x in ms.load_sessions() if sdir and x.get("stateDir") == sdir), None)
    if rec is None and os.environ.get("MARINA_ROOM_KIND") == marina_engine.engine_by_name("codex").KIND:
        rec = {"kind": "codex"}      # 새로 만든 방은 서버가 뜰 때 기록이 아직 없다 — 띄운 쪽이 준 표식으로 도구 목록을 정한다(호출 땐 chat_tool 이 기록을 다시 본다)
    mcp_serve(chat_tools_for(rec), mrt.chat_tool, stdin, stdout)


def _mcp_lines() -> Any:
    """stdin 을 미리 읽지 않고 한 줄씩(갈아탈 때 버퍼에 남은 요청을 잃지 않게)."""
    raw = io.FileIO(sys.stdin.fileno(), "rb", closefd=False)
    while True:
        b = raw.readline()
        if not b:
            return
        yield b.decode("utf-8", "replace")


def _mcp_replay() -> list[str]:
    """갈아타기 전 프로세스가 넘긴 요청 줄 — 새 코드가 먼저 처리한다."""
    p = os.environ.pop("MARINA_MCP_REPLAY", "")
    if not p:
        return []
    try:
        text = Path(p).read_text(encoding="utf-8")
        Path(p).unlink()
    except OSError:
        return []
    return [text]


def _mcp_hop(line: str) -> None:
    """방(MCP 서버)은 뜰 때 읽은 코드로 계속 돌아 배포가 방을 새로 띄워야 먹혔다(2026-11-10 형 "새로 굳이 떠야되냐고").
    서버는 상태가 없으니 도구 호출이 올 때 설치본이 바뀌었으면 같은 stdin/stdout 그대로 새 코드로 exec 한다.
    단 도구 목록(tools/list)은 처음 받은 것 그대로라 도구 추가·이름 변경은 여전히 방을 새로 띄워야 보인다.
    새 코드가 import 되지 않거나(깨진 배포) 넘긴 줄을 받을 줄 모르면(이 기능 전 버전으로 되돌림) 넘어가지 않는다 — 리뷰 I1·I2."""
    import marina_session as ms
    new = mdm._newest_scripts()
    if new is None:
        return
    ok = _HOP_OK.get(str(new))
    if ok is None:
        try:
            def _marked(name: str) -> bool:
                try:
                    return "MARINA_MCP_REPLAY" in (new / name).read_text(encoding="utf-8")
                except OSError:
                    return False
            ok = (_marked("marina_session.py") or _marked("marina_room_mcp.py")) and mdm._preflight(new)[0]
        except OSError:
            ok = False
        _HOP_OK[str(new)] = ok
    if not ok:
        return
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix="mcp-replay-", dir=str(mst.marina_home()))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(line)
        os.environ["MARINA_MCP_REPLAY"] = tmp
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, str(new / "marina_session.py")] + sys.argv[1:])
    except OSError:
        os.environ.pop("MARINA_MCP_REPLAY", None)        # 못 넘어가면 옛 코드로라도 처리한다
        if tmp:
            Path(tmp).unlink(missing_ok=True)


_HOP_OK: "dict[str, bool]" = {}


def mcp_serve(tools: list[dict[str, Any]], handler: Any, stdin: Any = None, stdout: Any = None) -> None:
    """최소 MCP 서버(stdio, 한 줄 JSON-RPC)."""
    import marina_session as ms
    real = stdin is None                                  # 진짜 stdio 일 때만 새 코드로 갈아탄다(테스트가 넘긴 스트림은 그대로)
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    def send(obj: dict[str, Any]) -> None:
        stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        stdout.flush()
    for line in itertools.chain(_mcp_replay(), _mcp_lines() if real else stdin):
        if real and '"tools/call"' in line:
            _mcp_hop(line)                                # 배포된 새 코드가 있으면 이 줄을 들고 그쪽으로 넘어간다(돌아오지 않음)
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            continue                                      # 알림엔 답하지 않는다
        if method == "initialize":
            result: Any = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                           "capabilities": {"tools": {}}, "serverInfo": {"name": "marina", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            try:
                text, err = handler(str(params.get("name")), params.get("arguments") or {}), False
            except mst.SessionError as exc:
                text, err = str(exc), True
            except Exception as exc:                       # 서버는 죽지 않는다
                text, err = f"실패: {exc}", True
            result = {"content": [{"type": "text", "text": text}], "isError": err}
        elif method == "ping":
            result = {}
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": result})
