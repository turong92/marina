#!/usr/bin/env python3
"""형에게 나가는 글(Discord 답장·선택지 질문)을 내보내기 직전에 거르는 검사 — PreToolUse 훅이 부른다.

① 영어 글: 압축 직후 등에 방이 영어로 답하는 일이 있었다(2026-11-23~12-03 13건, 압축 훅의 한국어 규칙이 있어도).
② 오타 의심 음절: 선택지 질문에만 모델 오타가 몰렸다(7일 질문 261개 중 8개 — 쵤싸리는·뢸대·뛀·쓏림 …, 형 2026-12-07).
   자주 쓰는 음절 목록(hangul-common.txt) 밖의 음절이 든 낱말을 의심한다. 멀쩡한 음절로 틀린 오타(딕고·섬어서)는 못 잡는다.

돌려보내기는 같은 글에 한 번만 — 모델이 같은 글을 다시 내면 일부러 쓴 것으로 보고 통과시킨다(영어 초안·드문 낱말).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, List, Optional

COMMON_FILE = Path(__file__).resolve().with_name("hangul-common.txt")
EN_MIN_LETTERS = 40          # 이보다 짧은 글은 안 본다(명령어·이름 한 줄)
EN_MAX_KO_SHARE = 0.15       # 글자 중 한글이 이 비율 밖이면 영어 글
SEEN_KEEP_S = 6 * 3600
_STRIP = re.compile(r"```.*?```|`[^`]*`|https?://\S+|[\x21-\x7e]*/[\x21-\x7e]*", re.S)
_WORD = re.compile(r"[가-힣]+")
_common_cache: "Optional[set]" = None


def _common() -> "set":
    global _common_cache
    if _common_cache is None:
        try:
            lines = COMMON_FILE.read_text(encoding="utf-8").splitlines()
            _common_cache = set("".join(l for l in lines if not l.startswith("#")))
        except (OSError, ValueError):
            _common_cache = set()
    return _common_cache


def is_english(text: str) -> bool:
    letters = re.findall(r"[A-Za-z가-힣]", _STRIP.sub(" ", text))
    if len(letters) < EN_MIN_LETTERS:
        return False
    ko = sum(1 for c in letters if c >= "가")
    return ko / len(letters) < EN_MAX_KO_SHARE


def odd_words(text: str) -> List[str]:
    """자주 쓰는 음절 목록 밖의 음절이 든 낱말(순서대로, 중복 없이). 목록을 못 읽으면 빈 목록(검사 안 함)."""
    common = _common()
    if not common:
        return []
    out: List[str] = []
    for w in _WORD.findall(text):
        if any(c not in common for c in w) and w not in out:
            out.append(w)
    return out


def _question_text(tool_input: Any) -> str:
    qs = tool_input.get("questions") if isinstance(tool_input, dict) else None
    parts: List[str] = []
    for q in qs if isinstance(qs, list) else []:
        if not isinstance(q, dict):
            continue
        parts += [str(q.get("header") or ""), str(q.get("question") or "")]
        for o in q.get("options") or []:
            if isinstance(o, dict):
                parts += [str(o.get("label") or ""), str(o.get("description") or "")]
    return "\n".join(parts)


def checked_text(tool_name: str, tool_input: Any) -> str:
    if tool_name == "AskUserQuestion":
        return _question_text(tool_input)
    return str((tool_input or {}).get("text") or "") if isinstance(tool_input, dict) else ""


def problems(tool_name: str, tool_input: Any) -> List[str]:
    """돌려보낼 이유 목록(없으면 통과)."""
    text = checked_text(tool_name, tool_input)
    if not text.strip():
        return []
    out = []
    if is_english(text):
        out.append("형에게 가는 글이 영어야 — 한국어로 다시 써(코드·경로·명령은 그대로). "
                   "로그·에러 원문은 ``` 로 감싸면 검사에서 빠진다. 형이 영어 글(영문 메일 초안 등)을 달라고 한 경우에만 같은 글을 그대로 다시 내라.")
    if tool_name == "AskUserQuestion":
        odd = odd_words(text)
        if odd:
            out.append("질문에 오타로 보이는 낱말이 있어: " + ", ".join(odd[:10])
                       + " — 맞춤법을 고쳐서 다시 물어(말투 섞인 표현은 빼고 짧게). 맞게 쓴 거면 같은 질문을 그대로 다시 내면 통과돼.")
    return out


def _seen_path(state_dir: Path) -> Path:
    return state_dir / "outgoing-guard.json"


def check(tool_name: str, tool_input: Any, state_dir: "Path | None") -> "dict[str, Any] | None":
    """PreToolUse 훅 출력(deny) 또는 None. 같은 글은 한 번만 돌려보낸다 — 기록은 방 상태 폴더(없으면 매번 돌려보내지 않는다)."""
    why = problems(tool_name, tool_input)
    if not why or state_dir is None:
        return None
    key = hashlib.sha1((tool_name + "\0" + checked_text(tool_name, tool_input)).encode()).hexdigest()   # 본문만 — reply_to·files 가 바뀌어도 같은 글
    path, now = _seen_path(state_dir), time.time()
    try:
        seen = json.loads(path.read_text(encoding="utf-8"))
        seen = {k: float(v) for k, v in seen.items() if now - float(v) < SEEN_KEEP_S}
    except (OSError, ValueError, TypeError, AttributeError):
        seen = {}
    if key in seen:
        return None
    seen[key] = now
    try:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(seen), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return None          # 기록을 못 남기면 다시 내도 또 막힌다 — 그럴 바엔 통과
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": "[마리나 글 검사] " + " / ".join(why)}}
