"""훅 가드 — rm 맨 변수 막기·reply_to 채우기·채팅 방 파일 가드"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_engine_claude_transcript as mect
import marina_journal as mj
import marina_room_tools as mrt
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
import marina_room_rules as mru
import marina_room_threads as mth


_RM_WORD = re.compile(r"(?<![\w.\-])rm(?=\s)")       # rm · \rm · /bin/rm — --rm · rm-cache 는 아님


_SAFE_VAR = re.compile(r"\$\{\w+(?:\[[@*\w]+\])?:\?[^}]*\}")   # ${VAR:?} · ${ARR[@]:?} 만 안전 — 빈 값이면 셸이 멈춘다


_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|\)|$)", re.S)


_RM_LEAD = {"sudo", "command", "exec", "time", "nohup", "env", "xargs"}          # 이걸로 시작하면 뒤의 rm 은 실행


_RM_PREV = {"then", "do", "else", "!", "{", "-exec", "-execdir", "-ok"} | _RM_LEAD   # 바로 앞 단어가 이거면 실행


_RM_FIX = ('rm 인자에 맨 변수·명령 치환이 있어 막았다 — 빈 값이면 엉뚱한 곳을 지우고, 사람에게 확인 창이 떠서 작업이 선다. '
           '사람에게 묻지 말고 고쳐서 다시 실행해: ① 변수는 전부 `${VAR:?}` 로(`rm -rf "${VAR:?}/하위"`), 아니면 경로를 글자 그대로 '
           '② `$@`·배열은 `for f in …; do rm "${f:?}"; done` ③ `$(…)` 는 먼저 변수에 담고 `${VAR:?}` 로 '
           '④ rm 을 실행하는 게 아니라 메시지·스크립트 본문에 글자로 담긴 거면 Write 로 파일에 써서 넘겨(`git commit -F 파일`, `bash 파일`).')


def _quote_map(s: str) -> "list[tuple[str, int]]":
    """글자마다 (그 자리를 감싼 따옴표, 그 따옴표가 열린 위치). 밖이면 ('', -1)."""
    out, quote, at, i = [], "", -1, 0
    while i < len(s):
        c = s[i]
        if c == "\\" and quote != "'" and i + 1 < len(s):
            out += [(quote, at), (quote, at)]
            i += 2
            continue
        if quote:
            out.append((quote, at))
            if c == quote:
                quote, at = "", -1
        else:
            if c in "'\"":
                quote, at = c, i
            out.append(("", -1) if not quote else (quote, at))
        i += 1
    return out


def _rm_args(s: str, i: int, end: int) -> str:
    """rm 뒤부터 그 명령이 끝나는 곳까지 — 따옴표·괄호 밖의 ; | & 줄바꿈 ) # 에서 끊는다(2>&1 의 & 는 아님)."""
    start, quote, depth = i, "", 0
    while i < end:
        c = s[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and (c in ";|\n" or (c == "#" and s[i - 1] in " \t")
                             or (c == "&" and s[i - 1] != ">" and s[i + 1:i + 2] != ">")):
            break
        i += 1
    return s[start:min(i, end)]


def _rm_unsafe(command: str) -> bool:
    """실행되는 rm 의 인자에 ${VAR:?} 아닌 확장이 있나. 글자로 담긴 rm(커밋 메시지·검색어·heredoc 본문)과
    다른 도구의 하위명령(git rm · docker rm)은 안 본다 — 놓치면 Claude Code 확인 창이 전처럼 뜰 뿐이라 정밀도 쪽으로."""
    s = _HEREDOC.sub("\n", command.replace("\\\n", " "))
    qm = _quote_map(s)
    for m in _RM_WORD.finditer(s):
        quote, at = qm[m.start()]
        if quote:                                     # 따옴표 안(bash -c '…' · trap '…') — 그 문자열 안에서만 본다
            lo = at + 1
            j = next((k for k in range(m.end(), len(s)) if qm[k] != (quote, at)), len(s))
            hi = j - 1 if s[j - 1] == quote else j
            before = re.split(r"[;|&()\n]", s[lo:m.start()])[-1]
        else:
            lo, hi = 0, len(s)
            cut = max((j for j in range(m.start()) if qm[j][0] == "" and s[j] in ";|&()\n"), default=-1)
            before = s[cut + 1:m.start()]
        words = before.split()
        path = re.search(r"(\S*/|\\)$", before)        # /bin/rm · \rm — 붙은 앞부분은 단어가 아니다
        if path:
            words = before[:path.start()].split()
        runs = (not words or words[-1] in _RM_PREV or words[0] in _RM_LEAD
                or all(re.match(r"^\w+=", w) for w in words))
        if not runs:
            continue
        rest = _SAFE_VAR.sub("", _rm_args(s, m.end(), hi)).replace("\\$", "")
        if "$" in rest or "`" in rest:
            return True
    return False


def hook_rm_guard(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """변수 경로 rm 은 우회 모드에서도 Claude Code 가 사람에게 확인 창을 띄운다 — 서브에이전트 것은 아무도 못 봐 작업이 선다
    (2026-10-04 ovation, 형 2026-10-06 "자꾸 권한 묻는데"). 실행 전에 거부하고 고치는 법을 돌려줘 스스로 다시 쓰게 한다.
    창을 미리 없애는 장치지 삭제 안전망이 아니다 — 아무것도 자동 허용하지 않고, 못 잡은 건 전처럼 확인 창이 뜬다."""
    inp = payload.get("tool_input")
    if payload.get("tool_name") != "Bash" or not isinstance(inp, dict) or not _rm_unsafe(str(inp.get("command") or "")):
        return None
    return _deny(_RM_FIX)


def _inferred_reply_to(s: dict[str, Any], payload: dict[str, Any]) -> str:
    """reply_to 가 빠진 답장이 달릴 지시 — 방(스레드 포함) 채널로 가는 답이면 그 채널에서 Claude 가 읽은 마지막 지시.
    방 밖으로 가는 답·읽은 지시가 없으면 "". PreToolUse 가 채우는 규칙과 PostToolUse 보완이 같은 길을 쓴다."""
    import marina_session as ms
    inp = payload.get("tool_input") or {}
    chat = str(inp.get("chat_id") or "")
    if chat not in mth.room_chans(s):
        return ""
    # 그 채널(스레드면 그 스레드)에서 온 마지막 지시로 — 방 채널 글을 스레드 답장에 달면 Discord 가 거절한다
    ids = mect.inbound_messages(Path(str(payload.get("transcript_path") or "/nonexistent")), chat)
    return ids[-1] if ids else ""


def _outgoing_guard(tool: str, tool_input: Any, s: dict[str, Any]) -> "dict[str, Any] | None":
    """형에게 나가는 글 검사(marina_outgoing_guard) — 검사가 깨져도 답장·질문 카드는 그대로 나가게 따로 감싼다."""
    try:
        import marina_outgoing_guard as og
        return og.check(tool, tool_input, Path(str(s["stateDir"])) if s.get("stateDir") else None)
    except Exception:
        return None


def hook_reply_to(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """답장 도구에 reply_to 가 빠졌으면 그 턴에 받은 마지막 지시 메시지로 채운다 — 답장이 곧 끝 표시(✅ 없음).
    규칙 문구만으론 Claude 가 잊는다(실사용) — 훅이 기계적으로."""
    import marina_session as ms
    s = ms._session_from_env()
    inp = payload.get("tool_input") or {}
    if not s or s.get("kind") in mru.CHAT_KINDS or payload.get("tool_name") not in mru._REPLY_TOOLS or not isinstance(inp, dict):
        return None
    deny = _outgoing_guard(mru._REPLY_TOOL, inp, s)      # 영어 답장은 한 번 돌려보낸다(2026-12-07)
    if deny:
        return deny
    new = dict(inp)
    if not inp.get("reply_to"):
        mid = _inferred_reply_to(s, payload)
        if mid:
            new["reply_to"] = mid
    mine = payload.get("tool_name") == mru._MARINA_REPLY      # marina reply 는 도구·통이 디코 id 로 바꾼다
    real = mj.real_id(new["reply_to"]) if new.get("reply_to") and not mine else None      # 모도리 지시의 id → 디코 글(아직 없으면 답장 표시 없이)
    if real:
        new["reply_to"] = real
    elif real == "":
        new.pop("reply_to")
    # share_file 이 내준 첨부가 빠졌으면 붙인다(최대 10개) — 모델이 잊어도 방에 그림이 간다(2026-11-09)
    have = [str(x) for x in inp.get("files") or []] if isinstance(inp.get("files"), list) else []
    # 합계 한도까지만 — 10MB×5 를 다 붙이면 업로드가 60초에 끊기고 discord.js 재시도로 같은 글이 4번 올라갔다
    # (media-gen 2026-12-15). 못 붙인 건 본문의 열어보기 주소로 본다.
    used = sum(mrt._fsize(f) for f in have)
    import marina_local_model as mlm     # 로컬 모델 방은 share_file 이 없다 — 남은 자동 첨부도 안 붙인다
    for f in [] if mlm.involved(s) else mrt._take_share_pending(Path(str(s.get("stateDir") or "/nonexistent"))):
        if f in have or len(have) >= mrt._REPLY_MAX_FILES or used + mrt._fsize(f) > mrt._REPLY_AUTO_BYTES:
            continue
        have = have + [f]
        used += mrt._fsize(f)
    if have != list(inp.get("files") or []):
        new["files"] = have
    if new == inp:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": new}}


_VIEW_SUFFIXES = (".html", ".htm", ".md", ".markdown", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf")   # 폰 브라우저가 여는 결과물


def _deny(reason: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _inside(path: str, bases: list[str]) -> bool:
    real = os.path.realpath(path)
    return any(real == b or real.startswith(b + os.sep) for b in bases)


def _public_host(host: str) -> bool:
    """모든 해석 주소가 공인(global)일 때만 True — 루프백·사설·링크로컬·tailnet(100.64/10) 거절."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    addrs = {i[4][0].split("%")[0] for i in infos}
    return bool(addrs) and all(ipaddress.ip_address(a).is_global for a in addrs)


_GLOB_CHARS = set("*?[{")


def _rooms_segments(root: Path, raw: str, base: str = "") -> "list[str] | None":
    """raw(경로·패턴)를 작업 폴더(root) 기준 구성요소로. 심볼릭 링크는 풀고(남의 방으로 새는 링크), 대소문자는 그대로 둔다(비교는 casefold).
    root 밖이면 None(그건 claude 자신의 폴더 제한 몫)."""
    rr = os.path.realpath(str(root))
    p = raw if os.path.isabs(raw) else os.path.join(base or rr, raw)
    head = []
    parts = [x for x in p.split(os.sep) if x not in ("", ".")]
    # 와일드카드 앞까지만 realpath(패턴 자체는 파일이 아니다)
    for i, x in enumerate(parts):
        if _GLOB_CHARS & set(x):
            head, tail = parts[:i], parts[i:]
            break
    else:
        head, tail = parts, []
    real_head = os.path.realpath(os.sep + os.sep.join(head)) if head else os.sep
    full = [x for x in real_head.split(os.sep) if x] + tail
    rp = [x for x in rr.split(os.sep) if x]
    if [x.casefold() for x in full[:len(rp)]] != [x.casefold() for x in rp]:
        return None
    return full[len(rp):]


def _room_violation(segs: "list[str] | None", room: str, recursive: bool) -> str:
    """작업 폴더 기준 구성요소가 남의 방(또는 방 전체)을 가리키면 이유, 아니면 ''.
    recursive = 그 아래를 훑는 도구(Glob 패턴·Grep 폴더)."""
    if segs is None or not segs:
        return "rooms/ 를 훑는 검색은 이 방 폴더(rooms/<이 방 id>/)를 path 로 정해서 해줘" if (segs is not None and recursive) else ""
    first = segs[0]
    if first.casefold() == "rooms":
        if len(segs) < 2 or _GLOB_CHARS & set(segs[1]) or not room or segs[1].casefold() != str(room).casefold():
            return f"다른 방 폴더는 쓸 수 없어 — 이 방 폴더(rooms/{room or '<이 방 id>'}/)만 써"
        return ""
    if _GLOB_CHARS & set(first) and (len(segs) > 1 or "**" in first):
        return "이 폴더 전체를 훑는 검색은 다른 방 자료가 섞여 — 이 방 폴더(rooms/<이 방 id>/)를 path 로 정해서 해줘"
    return ""


def _outward_link(folder: str, bases: list[str]) -> str:
    """folder 아래에 bases 밖을 가리키는 심볼릭 링크가 있으면 그 경로 — 와일드카드·재귀 검색은 realpath 로 미리 풀 수 없다."""
    for cur, dirs, files in os.walk(folder):
        for name in dirs + files:
            p = os.path.join(cur, name)
            if os.path.islink(p) and not _inside(p, bases):
                return p
    return ""


def _outside_only(root: Path, inbox: Path, tool: str, ti: dict[str, Any]) -> str:
    """파일 도구의 path·pattern 이 작업 폴더·inbox 밖으로 가면 이유, 아니면 ''. (로컬 모델 방의 두 번째 자물쇠)"""
    bases = [os.path.realpath(str(root)), os.path.realpath(str(inbox))]

    def full(raw: str, base: str) -> str:
        return os.path.join(base, os.path.expanduser(raw))

    if tool in ("Read", "Write", "Edit"):
        fp = str(ti.get("file_path") or "")
        return "" if fp and _inside(full(fp, bases[0]), bases) else f"이 폴더 밖 파일은 못 써: {fp}"
    base = full(str(ti.get("path") or "."), bases[0])
    pat = str(ti.get("pattern") or "") if tool == "Glob" else ""
    if pat.startswith(("/", "~")):
        return f"패턴은 상대 경로로 써 — 폴더는 path 로 정해: {pat}"
    # '..' 와 중괄호 안 '/' 는 와일드카드 뒤에서 밖으로 나갈 수 있어 통째로 거절
    if ".." in pat or re.search(r"\{[^}]*/", pat):
        return f"이 패턴은 쓸 수 없어: {pat}"
    head = []
    for part in os.path.expanduser(pat).split("/"):
        if _GLOB_CHARS & set(part):
            break
        head.append(part)
    target = os.path.join(base, "/".join(head))
    if not _inside(base, bases) or not _inside(target, bases):
        return f"이 폴더 밖은 검색할 수 없어: {ti.get('path') or pat}"
    link = _outward_link(os.path.realpath(base), bases)
    return f"밖을 가리키는 링크가 있어 검색할 수 없어: {link}" if link else ""


def chat_guard(root: Path, inbox: Path, payload: dict[str, Any], room: str = "",
               only: bool = False) -> dict[str, Any] | None:
    """채팅 세션 PreToolUse. 답장 첨부는 채팅 폴더·받은 첨부(inbox) 안 절대 경로만,
    웹 읽기는 공인 주소만, 남의 방 폴더(rooms/<다른 id>/)는 읽기·검색·쓰기·첨부 모두 거절. 거절이면 결정을 돌려준다.
    한계: Glob/Grep 은 작업 폴더 맨 위를 통째로 훑는 호출(패턴이 첫 칸부터 와일드카드이거나 Grep path 가 맨 위)을 거절하는 방식이라,
    이 방 폴더를 path 로 정하면 되지만 맨 위 파일만 검색하는 것도 막힌다."""
    ti = payload.get("tool_input") or {}
    tool = payload.get("tool_name")
    if only and tool in ("Read", "Write", "Edit", "Glob", "Grep"):
        why = _outside_only(root, inbox, str(tool), ti)
        if why:
            return _deny(why)
        if tool in ("Glob", "Grep"):
            return None             # 방 폴더 규칙(rooms/)은 채팅방 것 — 여기선 inbox 전체가 내 것
    if tool in ("Write", "Edit", "Read"):
        fp = str(ti.get("file_path") or "")
        if tool != "Read":
            # deny 규칙은 대소문자(APFS 는 구분 안 함)·하위 폴더를 놓친다 — 경로 구성요소로 본다(리뷰 I-b)
            parts = [x.casefold() for x in Path(fp).parts]
            if ".claude" in parts or (parts and parts[-1] in mrt._CHAT_CONFIG_NAMES):
                return _deny(f"설정 파일은 만들거나 고칠 수 없어: {ti.get('file_path')}")
        if tool != "Read" and fp and not only:
            # 두 번째 자물쇠 — 쓰기는 작업 폴더·받은 첨부(inbox) 안만. 실제 차단은 --restricted 몫이지만 가드도 폴더 밖 경로를 본다
            # (예: ~/.marina/brief.json 에 지시를 심어 예약 브리핑으로 재생시키는 길). 상대 경로는 작업 폴더 기준.
            abs_fp = fp if os.path.isabs(fp) else os.path.join(str(root), fp)
            if not _inside(abs_fp, [os.path.realpath(str(root)), os.path.realpath(str(inbox))]):
                return _deny(f"채팅 폴더 밖에는 쓸 수 없어: {ti.get('file_path')}")
        why = _room_violation(_rooms_segments(root, fp) if fp and not only else None, room, False)
        return _deny(why) if why else None
    if tool in ("Glob", "Grep"):
        base = str(ti.get("path") or "")
        if tool == "Glob":
            pat = str(ti.get("pattern") or "")
            if ".." in pat.split("/"):
                return _deny("패턴에 '..' 은 쓸 수 없어")
            segs = _rooms_segments(root, pat, os.path.realpath(base) if base and os.path.isabs(base) else
                                   os.path.join(os.path.realpath(str(root)), base) if base else "")
        else:
            segs = _rooms_segments(root, base or str(root))
        why = _room_violation(segs, room, True)
        return _deny(why) if why else None
    if tool == "WebFetch":
        url = urllib.parse.urlsplit(str(ti.get("url") or ""))
        if url.scheme not in ("http", "https") or not url.hostname or not _public_host(url.hostname):
            return _deny(f"이 컴퓨터·내부망 주소는 열 수 없어: {ti.get('url')}")
        return None
    files = ti.get("files") or []
    if not isinstance(files, list):
        return _deny("첨부 목록 형식이 이상해")
    bases = [os.path.realpath(str(root)), os.path.realpath(str(inbox))]
    for f in files:
        if only and isinstance(f, str) and f:
            f = os.path.join(bases[0], f)        # 로컬 모델 방은 상대 경로를 작업 폴더 기준으로 본다
        if not isinstance(f, str) or not os.path.isabs(f) or not _inside(f, bases):
            return _deny(f"채팅 폴더 밖 파일은 보낼 수 없어: {f}")
        why = "" if only else _room_violation(_rooms_segments(root, f), room, False)
        if why:
            return _deny(why)
    return None


def cli_hook_chat_guard(a: Any) -> int:       # marina session hook-chat-guard — marina_session.main 이 부른다
    # 판정 실패는 거절로(첨부를 막는 쪽이 안전) — 잘못된 입력이면 exit 2 로 도구 호출을 막는다
    try:
        decision = chat_guard(Path(a.root), Path(a.inbox), json.loads(sys.stdin.read() or "{}"), room=a.room,
                              only=a.only)
    except Exception as exc:
        print(f"첨부 확인 실패: {exc}", file=sys.stderr)
        return 2
    if decision:
        print(json.dumps(decision, ensure_ascii=False))
    return 0
