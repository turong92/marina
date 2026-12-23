"""방 스레드·사람 명단·슬래시·채팅 폴더"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_discord_rest as mdr
import marina_room_rules as mru
import marina_room_store as mst
import json
import os
import re
import time


_CHANNEL_TAG = re.compile(r'<channel source=\\?"plugin:discord:discord\\?" chat_id=\\?"(\d+)\\?" message_id=\\?"([^"\\]+)')


ROOM_THREADS = "room-threads.json"      # 이 방 채널 밑에 열린 스레드 id 들


ROOM_THREADS_KEEP = 50                  # 이름 있는 것·없는 것 각각 이만큼(이름 있는 = open_thread 가 만든 주제 스레드)


ROOM_THREAD_TOUCH_S = 300.0             # 글이 올 때 '마지막 활동' 갱신은 이 간격으로만(글마다 파일을 다시 쓰지 않게)


def room_threads(sd: Any) -> dict[str, dict[str, Any]]:
    """스레드 id → {name, at} — **마지막 활동이 늦은 것이 뒤**. Discord 스레드는 그 자체가 채널이라
    거기서 온 글의 chat_id 는 방 채널과 다르다 — 이 장부가 없으면 훅·깨우기가 그 글을 '이 방 지시'로 못 본다."""
    try:
        d = json.loads((Path(str(sd)) / ROOM_THREADS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    rows = [(str(k), v) for k, v in d.items() if str(k).isdigit() and isinstance(v, dict)]
    rows.sort(key=lambda kv: float(kv[1].get("at") or 0))      # 훑는 순서가 '발견순' 이면 매일 쓰는 방이 밀려난다(리뷰 I-A)
    return dict(rows)


def room_thread_ids(sd: Any) -> list[str]:
    return list(room_threads(sd))


def _trim_room_threads(d: dict[str, Any]) -> dict[str, Any]:
    """이름 있는 것(주제 스레드 = 중복 생성을 막는 열쇠)과 없는 것(단순 라우팅)을 따로 센다 —
    한 통에 넣으면 답글 50개에 'cellabo' 가 밀려나 지울 수 없는 중복 스레드가 생긴다(리뷰 I-A)."""
    named = [kv for kv in d.items() if str((kv[1] or {}).get("name") or "")]
    plain = [kv for kv in d.items() if not str((kv[1] or {}).get("name") or "")]
    return dict(named[-ROOM_THREADS_KEEP:] + plain[-ROOM_THREADS_KEEP:])


def remember_room_thread(sd: Any, tid: str, name: str = "") -> None:
    """스레드를 방 장부에 적는다 — 만들 때(open_thread)와 글이 들어올 때(봇→wake·훅 입양) 둘 다.
    쓰기 실패는 삼킨다 — 부르는 쪽(깨우기·도구)이 이것 때문에 죽으면 안 된다(리뷰 I-D·I-E)."""
    if not str(tid).isdigit():
        return
    f = Path(str(sd)) / ROOM_THREADS
    d: dict[str, Any] = dict(room_threads(sd))      # 걸러·정렬된 것 위에서 — raw 를 쓰면 dict 아닌 값에 터진다(리뷰 I-4)
    cur = d.get(str(tid))
    if cur is not None and not name and time.time() - float(cur.get("at") or 0) < ROOM_THREAD_TOUCH_S:
        return                      # 방금 적은 스레드 — 글마다 파일을 다시 쓰지 않는다
    d.pop(str(tid), None)
    d[str(tid)] = {"name": name or str((cur or {}).get("name") or ""), "at": time.time()}
    try:
        mst._write_json(f, _trim_room_threads(d))
    except OSError:
        pass


def forget_room_threads(sd: Any, tids: Any, keep_named: bool = True) -> list[str]:
    """지워진 스레드를 장부에서 뺀다(한 번에 모아서) — 안 빼면 훑을 자리를 영구히 먹는다(리뷰 I-B·S-3).
    `keep_named` 면 **이름 있는 주제 스레드는 남긴다**: 404 한 번으로 멱등성 열쇠를 버리면 다음 open_thread 가
    지울 수 없는 중복 스레드를 만든다(리뷰 I-3). 주제 스레드의 생존 확인은 _open_thread 가 만들기 직전에 한다."""
    d = room_threads(sd)
    gone = [t for t in {str(x) for x in tids}
            if t in d and not (keep_named and str((d[t] or {}).get("name") or ""))]
    if not gone:
        return []
    for t in gone:
        d.pop(t, None)
    try:
        mst._write_json(Path(str(sd)) / ROOM_THREADS, d)
    except OSError:
        return []
    return gone


ROOM_PEOPLE_MAX = 5                 # 명단에서 넣어 줄 사람 수 — 한 명마다 호출 하나라 묶는다.


def room_people(sd: Any, channel: str) -> list[str]:
    """이 채널 글을 받도록 허용된 사람들 — 채널 플러그인의 access.json `groups[이 채널].allowFrom`.
    `marina_discord_wake.allow_list()` 와 같은 자리를 같은 규칙으로 읽는다(리뷰 I-2: 모든 group 을 긁으면
    같은 프로젝트의 다른 방 사람까지 들어간다). 이 값은 discord.json 의 프로젝트 `allow` 사본이고
    채널을 **볼 수 있는지**는 역할이 정하므로, 역할이 없는 사람은 넣어도 실패한다.
    빈 목록이면 '채널을 보는 모두' 라서 이 파일엔 명단이 없다 — 부르는 쪽이 recent_room_people 로 넘어간다."""
    try:
        g = json.loads((Path(str(sd)) / "access.json").read_text(encoding="utf-8"))["groups"][str(channel)]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if not isinstance(g, dict):
        return []
    return list(dict.fromkeys(str(a) for a in (g.get("allowFrom") or []) if str(a).isdigit()))[:ROOM_PEOPLE_MAX]


def asker_id(dc: "Discord", sd: Any, channel: str) -> str:
    """지금 지시한 사람. **열어 달라고 한 사람은 반드시 넣어야 한다**(형 2026-10-21: "열면서 열어달라는
    사람 스레드에 자동 추가 안 해줘?"). 전사 태그의 user_id 는 방 사람이 본문에 적어 넣을 수 있으니
    믿지 않고, 지금 지시 메시지(activity.json 의 mid)를 Discord 에 물어 작성자를 받는다."""
    import marina_hooks_activity as mha
    st = mha._activity_state(Path(str(sd)))
    mid = str(st.get("mid") or "")
    if not mid.isdigit():
        return ""
    ch = str((st.get("chans") or {}).get(mid) or channel)
    try:
        a = (dc._req("GET", f"/channels/{ch}/messages/{mid}") or {}).get("author") or {}
    except mst.SessionError:
        return ""
    uid = str(a.get("id") or "")
    return uid if uid.isdigit() and not a.get("bot") else ""


def recent_room_people(dc: "Discord", channel: str, limit: int = 50) -> list[str]:
    """그 방에서 최근에 말한 사람(봇 제외, 최근 순). 허용 목록이 비어 '채널을 보는 모두' 일 때
    넣어 줄 사람을 **관측으로** 얻는다 — 역할로 가리면 역할 없는 서버 소유자(형)가 빠지고,
    길드 멤버를 다 넣으면 큰 서버에서 과하다. 채널을 못 보는 사람은 Discord 가 PUT 을 막는다."""
    try:
        rows = dc._req("GET", f"/channels/{channel}/messages?limit={int(limit)}")
    except mst.SessionError:
        return []
    out: list[str] = []
    for m in rows if isinstance(rows, list) else []:
        if not isinstance(m, dict) or m.get("type") not in (0, 19) or m.get("webhook_id"):
            continue                    # 사람이 쓴 글만 — marina_discord_wake._ok 와 같은 판정.
                                        # 시스템 메시지(스레드 시작·서버 참여)의 author 도 사람이다
        a = m.get("author") or {}
        uid = str(a.get("id") or "")
        if not a.get("bot") and uid.isdigit() and uid not in out:
            out.append(uid)
    return out[:ROOM_PEOPLE_MAX]


def _live_sid(rec: dict[str, Any]) -> str:
    """이 방의 지금 대화 ID(로컬 모델 대화 말고 원래 sessionId — 포럼 글에 적혀 나중에 갈아탈 대상이 된다) — 기록에 있으면 그것, 없으면(--continue 로 이어 온 개발 방) 폴더의 가장 최근 기록. 없으면 ""."""
    import marina_engine_claude_transcript as mect
    sid = str(rec.get("sessionId") or "")
    if sid:
        return sid
    try:
        hits = list(mect.transcript_path(Path(str(rec.get("root") or "/nonexistent")), "x").parent.glob("*.jsonl"))
        return max(hits, key=lambda f: f.stat().st_mtime).stem if hits else ""
    except OSError:
        return ""


def room_chans(rec: dict[str, Any]) -> set[str]:
    """이 방으로 보는 채널들 = 방 채널 + 그 밑 스레드들."""
    return {str(rec.get("channelId") or "")} | set(room_thread_ids(str(rec.get("stateDir") or "/nonexistent")))


def _chans(channel: Any) -> set[str]:
    """채널 하나(문자열)도, 여러 개(집합·목록)도 받는다."""
    return {str(channel)} if isinstance(channel, str) else {str(c) for c in channel}


SLASH_ALLOWED = ("/compact",)


_SLASH_ARG = re.compile(r"/(model|effort) [A-Za-z0-9._\[\]-]{1,40}")   # 인자 한 단어 필수(없으면 선택 창이 떠 막힌다)


def slash_emoji(cmd: str) -> str:
    return "🗜️" if cmd == "/compact" else "⚙️"


def slash_allowed(cmd: str) -> bool:
    """입력창에 직접 칠 수 있는 명령. /clear 류는 막는다. 스킬(/이름)은 Claude 가 Skill 도구로 — 여기 없다."""
    import marina_local_model as mlm
    words = cmd.split()
    if words[:1] == ["/model"] and words[-1] in mlm.MODELS:
        return False          # 로컬 모델은 앱에서만 — 입력창의 /model 은 클로드 모델만 바꾼다
    return cmd in SLASH_ALLOWED or bool(_SLASH_ARG.fullmatch(cmd))


_CHANNEL_MSG = re.compile(r'<channel source=\\?"plugin:discord:discord\\?" chat_id=\\?"(\d+)\\?" message_id=\\?"([^"\\]+)[^>]*>(.*?)</channel>', re.S)


def slash_command(prompt: str, channel: Any = None) -> "tuple[str, str] | None":
    """Discord 로 온 메시지가 정확히 허용된 명령(/compact)이면 (메시지 ID, 명령). 글자로 와서 Claude 는 실행할 수 없다.
    channel 은 하나(문자열)도, 방+스레드(집합)도 받는다."""
    chans = None if channel is None else _chans(channel)
    hits = [m for m in _CHANNEL_MSG.finditer(prompt or "") if chans is None or m.group(1) in chans]
    if not hits:
        return None
    body = hits[-1].group(3).strip()
    return (hits[-1].group(2), body) if slash_allowed(body) else None


def _session_from_env() -> "dict[str, Any] | None":
    import marina_session as ms
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    s = next((x for x in ms.load_sessions() if sdir and x.get("stateDir") == sdir), None)
    return s if s and s.get("channelId") else None


def chat_home() -> Path:
    return mst.marina_home() / "chat"


def chat_project_items() -> "list[dict[str, Any]] | None":
    """projects.json 에서 "profile": "chat" 을 단 항목들. 읽지 못하면 None — 호출자가 방향을 정한다."""
    try:
        data = json.loads((mst.marina_home() / "projects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = data.get("projects") if isinstance(data, dict) else None
    return [i for i in items or [] if isinstance(i, dict) and i.get("profile") == "chat"]


def is_chat_project(project: str) -> bool:
    """채팅 프로젝트 = 기본 'chat', 또는 projects.json 항목에 "profile": "chat" 을 단 것(비서 방 등)."""
    if project == mdr.CHAT_PROJECT:
        return True
    return any(str(i.get("id")) == project for i in chat_project_items() or [])


def chat_folder(project: str) -> Path:
    """이 채팅 프로젝트의 방 폴더. 기본 'chat' 은 ~/.marina/chat, 그 밖은 projects.json 의 root 다 —
    방마다 쌓인 결과물과 방에 둔 도구(.mcp.json)를 섞지 않으려고 프로젝트로 가른다.
    .git 이 있는 root(코드 레포)는 거절한다 — profile 한 줄로 레포 전체가 dontAsk 세션의 쓰기 범위가 되지 않게."""
    if project == mdr.CHAT_PROJECT:
        return chat_home()
    root = mst.project_root(project)
    if (root / ".git").exists():
        raise mst.SessionError(f"{project} 의 root 는 git 레포라 채팅 방 폴더로 쓸 수 없어 — 대화 전용 폴더를 따로 지정해: {root}")
    return root


def chat_roots() -> "list[str] | None":
    """모든 채팅 프로젝트의 방 폴더(realpath). /view 가 방 간 자료 유출을 막는 기준이다.
    projects.json 을 못 읽으면 **None** — 호출자는 막는 쪽으로 가야 한다. 이 가드는 싣는 것을
    제한하기만 하므로 과하게 막혀도 안전하고, 덜 막히면 남의 방 사진이 공개 링크로 샌다."""
    import marina_session as ms
    items = chat_project_items()
    if items is None:
        return None
    out = [os.path.realpath(str(chat_home()))]
    for i in items:
        if i.get("root"):
            out.append(os.path.realpath(os.path.expanduser(str(i["root"]))))
    # 만들어진 방의 기록도 합친다 — 기준이 '지금의 projects.json' 뿐이면, 나중에 root 를 옮기거나
    # "profile": "chat" 한 줄을 지우는 것만으로 이미 있는 방의 공개 링크 가드가 조용히 풀린다
    for sess in ms.load_sessions():
        if sess.get("kind") in mru.CHAT_KINDS and sess.get("root"):
            out.append(os.path.realpath(str(sess["root"])))
    return out


def room_mcp_servers(room_dir: "Path | None") -> list[str]:
    """방 .mcp.json 이 선언한 서버 이름들. 깨진 파일은 조용히 무시한다 — 방 기동을 막지 않으려고."""
    import marina_engine_claude as mec
    # marina 는 세션 것이 진짜다 — 방이 같은 이름을 쓰면 승인까지 물려받으므로 뺀다(선언 자체는 chat_argv 가 거절)
    return [n for n in mec._room_mcp_names(room_dir) if n != "marina"]
