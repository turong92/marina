"""클로드 대화 기록(transcript) 읽기 — 기록 위치·폴더 키, sid 맞춤(/clear), 끊긴 답·받은 지시 읽기. marina_engine_claude(어댑터 입구)가 부르고 다시 내보낸다.
marina_session 은 함수 안에서만 import 한다(`ms.X` — 시험이 갈아 끼운 값이 부를 때 먹는다)."""
from __future__ import annotations

from pathlib import Path
from typing import Any
import json
import os
import re
import marina_room_rules as mru
import marina_room_store as mst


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
    if rec.get("kind") not in mru.CHAT_KINDS:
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
    if rec.get("kind") in mru.CHAT_KINDS or not rec.get("sessionId"):
        return ""
    root = Path(str(rec.get("root") or ""))
    try:
        if os.path.realpath(str(root)) == str(mst.project_root(str(rec.get("project") or ""))):
            return ""
    except mst.SessionError:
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


def _failed_uses(lines: list[str], chans: "set[str]") -> "set[str]":
    """실패한 도구 호출 id — 켜진 방에서만(실패한 reply 는 답이 아니다). 꺼진 방은 빈 집합(그대로)."""
    import marina_journal as mj
    if not any(mj.enabled(c) for c in chans):
        return set()
    out: "set[str]" = set()
    for raw in lines:
        if '"is_error"' not in raw:
            continue
        try:
            c = (json.loads(raw).get("message") or {}).get("content")
        except (ValueError, AttributeError):
            continue
        out |= {str(b.get("tool_use_id")) for b in c or [] if isinstance(b, dict) and b.get("is_error")} if isinstance(c, list) else set()
    return out


def unanswered(transcript: Path) -> bool:
    """기록이 'Discord 로 받은 지시 → (답장 도구 없이) 끝' 으로 끝났나 — 재시작으로 턴이 끊긴 흔적."""
    import marina_room_threads as mth
    import marina_session as ms
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    failed = _failed_uses(lines, {m for raw in lines for m in re.findall(r'chat_id=\\?"(\d+)', raw)})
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
                pending = bool(mth._CHANNEL_TAG.search("\n".join(texts)))
        elif row.get("type") == "assistant" and isinstance(c, list):
            if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in mru._REPLY_TOOLS
                   and b.get("id") not in failed for b in c):
                pending = False
    return pending


def transcript_unanswered_mid(transcript: Path, channel: Any) -> str:
    """답장 없이 남은 마지막 Discord 지시의 message_id — 없으면 "".
    `unanswered()` 와 달리 **태그 없는 글로 초기화되지 않는다** — 마리나가 넣은 깨우기·브리핑이
    user 기록으로 끼어들어도 그 지시는 여전히 답을 못 받은 상태다(리뷰 I2: 그래서 재시도가 1회로 죽었다)."""
    import marina_room_threads as mth
    import marina_session as ms
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    pend: dict[str, str] = {}       # chat_id → 아직 답 없는 그 채널의 마지막 지시
    chans = mth._chans(channel)
    failed = _failed_uses(lines, chans)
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
            for m in mth._CHANNEL_TAG.finditer("\n".join(texts)):
                if m.group(1) in chans:
                    pend[m.group(1)] = m.group(2)
        elif row.get("type") == "assistant" and isinstance(c, list):
            for b in c:
                if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in mru._REPLY_TOOLS
                        and b.get("id") not in failed):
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
    import marina_room_threads as mth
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
    chans = mth._chans(channel_id)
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
            for m in mth._CHANNEL_TAG.finditer(text):
                if m.group(1) in chans and m.group(2) not in seen:
                    seen.add(m.group(2))
                    out.append((m.group(2), m.group(1)))
    return out


def inbound_messages(transcript: Path, channel_id: Any) -> list[str]:
    """Claude 가 실제로 읽은 이 방 메시지 ID 들(순서대로, 중복 제거). 채널 하나도, 방+스레드 집합도 받는다."""
    return [mid for mid, _ in inbound_pairs(transcript, channel_id)]
