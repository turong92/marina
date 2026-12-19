#!/usr/bin/env python3
"""Discord 세션 — 워크트리 하나 = Discord 채널 하나 = tmux 안의 `claude --channels` 하나.

설계: docs/superpowers/specs/2026-10-01-discord-sessions-design.md
마리나는 실행 계층(worktree create · start)만 부른다. 대화 배달은 Claude Code Channels(공식 플러그인)가 한다.
데몬(python3.9)이 remove_worktree · idle_verdict 경로로 import 하므로 3.9 호환을 지킨다."""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import ipaddress
import itertools
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
import unicodedata
import sys
import threading
import time
import urllib.error
import uuid
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PLUGIN = "plugin:discord@claude-plugins-official"
API_DEFAULT = "https://discord.com/api/v10"
_TASK_RE = re.compile(r"[A-Za-z0-9._/-]+")
_KEEP_ENV = ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "JAVA_HOME", "SDKMAN_DIR", "TMPDIR", "SSH_AUTH_SOCK")

# 개발 방(클로드·코덱스) 공통 — 방끼리 소통(room-send). 코덱스 규칙(marina_codex.CODEX_RULES)도 이 문구를 쓴다
ROOM_SEND_RULE = (
    "- 다른 개발 방에 묻거나 알릴 게 있으면 Bash 로 `marina session room-send <방> \"…\"`(방 목록 `marina session ls`). "
    "다른 방 일은 그 방에 **직접** 보낸다(제3의 방 중계 금지). 마리나 인프라(게이트웨이·heavy·원격/윈도우 박스·#상태) 문제만 `터미널`(지휘 방)로(형 2026-11-08). "
    "알림은 한 줄로, 길고 오래 남을 내용(계약·결정·조사 결과)은 레포 공통 파일(docs/handoff/….md)에 쓰고 경로만 알린다. "
    "'[마리나 · <방> 방에서] …' 는 그 방이 보낸 글이다(사람 말 아님) — 답은 글 끝의 room-send 로 그 방에. "
    "잠든 방엔 깨우지 않고 보관했다 다음에 깰 때 전달된다 — 정말 일을 시킬 때만 `--wake`(토큰이 든다). 질문·요청에만 답하고 알림·확인·감사엔 답하지 않는다(루프 방지 — 같은 방 쌍은 10분에 6번까지). "
    "단 '[마리나 · 메인 <방> 방의 지시] …' 는 형이 그 메인 방에 지휘를 맡긴 것 — 짧은 '좋아·진행해'도 일 지시로 받아 바로 하고 끝나면 그 방에 보고한다. "
    "다른 채널 글·링크는 Discord 도구로 안 읽힌다(이 방 채널만 허용) — `marina session read <링크|채널ID> [-n 개수]` 로 읽는다(읽기만)."
)

# (형 2026-10-28) 줄글 기술 보고가 대화를 덮어 읽히지 않았다 — 클로드·코덱스 개발 방 공통 보고 형식
REPORT_RULE = (
    "- 형에게 보내는 reply 는 짧게: 첫 줄에 결론 한 줄, 형이 정하거나 할 게 있으면 바로 다음 줄에, 본문은 3~5줄 불릿. "
    "커밋 해시·파일 경로·테스트 수·내부 이름·개발 용어는 쓰지 않는다 — 형이 눌러 보거나 볼 수 있는 상태로 쓰고, 세부가 필요하면 share_file 문서로. 방끼리 room-send 보고도 2~3줄.\n"
    # (형 2026-12-04) ovation 진단: 압축 요약이 형 지시를 떨어뜨리거나(예시 문구) 처음부터 안 적어(우표) 형이 같은 말을 되풀이했다
    "- 형의 지시·결정은 받자마자 작업 레포 `docs/handoff/owner-decisions.md` 에 한 줄(날짜·원문·상태)로 적는다 — 압축 요약은 지시를 빠뜨린다. "
    "압축·재시작 직후엔 그 파일부터 읽고, 끝 보고·형에게 넘기기 전에 그 목록과 대조한다. 끝난 지시는 지우지 말고 상태만 바꾼다. "
    "형이 '다·전부·~했잖아' 로 말한 지시는 고친 한 곳에서 닫지 말고 grep 으로 남은 곳을 전부 확인한 뒤 닫는다.\n"
    # (형 2026-12-10 방 리뷰) "그래서?"·"니가 해"·"언제 끝나"·같은 질문 반복·확인 없이 '됐다' 가 방마다 되풀이됐다
    "- 묻는 기준: 되돌릴 수 있고 돈·외부 영향이 없는 일(로그인은 금고부터, 문구·법정 고지 조사, 시작할지 말지)은 묻지 말고 하고 알린다. "
    "정본·외부 공개·비용이 걸린 것은 시안·비용·대안을 먼저 보여 주고 묻는다(해석이 갈리는 설계 선택, 커밋·push·배포, 개인 계정은 기존 규칙대로). 한 주제 질문은 한 번 — 형이 정하는 데 필요한 걸 질문보다 먼저 준다. "
    "형의 되물음('어케 알 건데?', '~아니야?')은 지시가 아니다 — 사실·근거로 먼저 답하고, 방향은 형이 정한 뒤 바꾼다.\n"
    "- 일을 받으면 첫 progress 에 끝날 예상 시각을 적고, 늦어지면 형이 묻기 전에 progress 로 이유와 새 예상을 남긴다.\n"
    "- 그림·화면을 '됐다'고 말하기 전에 확대해서 개수·모양을 보고 실제로 눌러 본다. 못 본 것은 '못 봄'으로 적는다. "
    "남에게 나눠 준 산출물(설치본·문서·이미지)은 덮어쓰지 않는다 — 이름에 버전을 넣어 새로 올린다.\n"
)

MAIN_ROOM_FILE = "main-room"    # 이 방이 프로젝트의 메인(형과 얘기하며 다른 방을 지휘) — 상태 폴더의 표식 파일


def main_room(project: str) -> "str | None":
    """프로젝트의 메인 방 ref(표식이 있는 방 중 하나), 없으면 None."""
    for r in load_sessions():
        if str(r.get("project") or "") == project and r.get("stateDir") and (Path(str(r["stateDir"])) / MAIN_ROOM_FILE).exists():
            return f"{r.get('project')}/{r.get('task')}"
    return None


def set_main_room(ref: str, on: bool = True) -> None:
    """메인 방 지정 — 같은 프로젝트의 다른 방 표식은 지운다(메인은 하나). on=False 면 이 방 표식만 끈다."""
    rec = find_session(ref)
    for r in load_sessions():
        if r.get("project") != rec.get("project") or not r.get("stateDir"):
            continue
        f = Path(str(r["stateDir"])) / MAIN_ROOM_FILE
        mine = r.get("tmux") == rec.get("tmux")
        if on and mine:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + "\n", encoding="utf-8")
        elif on or mine:
            f.unlink(missing_ok=True)


# 엔진마다 다른 말 — 나머지 규칙은 한 벌(형 2026-12-05: 제미나이 축소판 복사본 폐지, 클로드 규칙이 정본)
_ENGINE_BITS = {
    "claude": {
        "reply": "- 결과·질문·실패/막힘·완료는 반드시 discord reply 도구로 보낸다.\n",
        "skill": "그 이름의 스킬을 Skill 도구로 실행한다",
        "skill_and": "그 스킬을 Skill 도구로 실행하고",
        "builtin": "마리나가 입력창에 직접 친다 — '[마리나] … 직접 실행한다' 안내가 같이 오면 그대로 두고, 안내 없이 왔으면(작업 중에 끼어든 경우) 쉬는 중에 다시 보내 달라고 답한다.",
        "ask": "- 선택지가 있는 질문은 AskUserQuestion 도구로 묻는다 — Discord 에 버튼으로 뜨고 상대가 누르면 답이 들어온다. "
               "질문 칸은 짧고 평범한 말로만 쓴다 — 'ㅋㅋ 인정' 같은 말투·감탄은 질문 밖 reply 로 뺀다(질문 칸에서 오타가 몰렸다, 2026-12-07).\n",
    },
    "gemini": {
        "reply": "- 받은 메시지는 <channel … chat_id=\"…\" message_id=\"…\"> 태그로 온다. 결과·질문·실패/막힘·완료는 반드시 marina MCP 의 "
                 "reply 도구로 보낸다(chat_id 는 받은 태그의 것).\n",
        "skill": "그 이름의 스킬을 읽고 그대로 따른다",
        "skill_and": "그 스킬을 읽고 그대로 따른 뒤",
        "builtin": "마리나가 처리한다 — 네가 실행하거나 다시 보내 달라고 하지 않는다(제미나이 방엔 안내가 따로 오지 않는다).",
        "ask": "- 선택지가 있는 질문은 reply 에 번호 목록(1. 2. 3.)으로 묻고 추천을 첫째에 '(추천)' 으로 단다 — 상대는 번호로 답한다.\n",
    },
}


def channel_rules(engine: str = "claude") -> str:
    """개발 방 Discord 규칙 — 엔진별로 도구 이름만 바꾼 한 벌."""
    if engine not in _ENGINE_BITS:
        raise ValueError(f"모르는 엔진: {engine}")
    b = _ENGINE_BITS[engine]
    return (
    "이 세션은 Discord 채널에 연결돼 있다. 상대는 Discord 만 보고 이 터미널은 보지 않는다.\n"
    + b["reply"] +
    "- 아직 안 끝난 중간 보고(어디까지 했다·지금 무엇을 한다)는 무조건 progress 도구(message_id = 지시 메시지 ID)로 "
    "스레드에 한 줄 남긴다(알림 없음). 백그라운드 작업 알림 등 상대 메시지 없이 이어서 일할 때는 상대의 마지막 메시지 ID 를 쓴다.\n"
    "- 채널 reply 는 일이 끝났을 때(최종 결과·완료·실패) 또는 상대의 답이 필요할 때만 새로 보낸다(알림이 울리도록). 짧은 답은 progress 없이 reply 만.\n"
    "- Discord 로 '/<이름> …' 이 오면 " + b["skill"] + ". 단 정확히 '/compact'·'/model <이름>'·'/effort <단계>' 는 "
    + b["builtin"] + "\n"
    "- '[Discord 추천 버튼]' · '[Discord 슬래시]' 로 시작하는 입력은 Discord 사용자가 버튼·슬래시 명령을 쓴 것이다 — "
    "'/이름 …' 이면 " + b["skill_and"] + ", 답은 Discord reply 로 한다.\n"
    "- 지시에 대한 끝 보고·답은 reply_to = 그 지시 메시지 ID 로 단다(✅ 대신 '이 지시가 끝났다'는 표시). 여러 메시지를 한 번에 처리했으면 마지막 것에.\n"
    + b["ask"] +
    "- 이미지는 첨부한다. HTML·md 는 열어볼 주소를 보낸다(미리보기 사진은 찍지 않는다). 10MB 를 넘는 파일은 링크로 보낸다.\n"
    "- 상대가 볼 결과물(스펙·계획·보고서 md, HTML·목업·차트, 스크린샷·이미지)을 만들거나 크게 고치면 시키지 않아도 share_file 도구에 넘긴다 — "
    "돌려받은 파일을 reply 로 첨부하고 열어보기 주소를 reply 본문에 넣는다(폰에서 바로 열리고, 프로젝트 #자료실 에도 모인다).\n"
    "- 명령은 먼저 직접 돌린다(`cloud prod db --admin` 포함). 실제로 돌려 사람 입력(금고 잠금 해제, 로그인의 비번·2FA, 래퍼의 확인 입력)에 막혔을 때만 `!` 부탁 대신 ask_terminal 도구에 넘긴다 "
    "(Discord 에 [터미널에서 열기] 버튼이 뜨고, 상대가 열어 Enter 를 친다). 래퍼의 안전장치를 우회해 직접 붙지 않는다. 비밀번호 같은 값이 출력되는 명령은 터미널로 넘기지 말고 출력을 권한 600 파일로 보낸다.\n"
    "- 터미널에서 직접 받은 지시의 답은 터미널에 둬도 된다.\n"
    "- 막 뜬 직후 'MCP 서버가 끊겼다·연결 중'이라는 안내가 보여도 몇 초 뒤 다시 붙는다 — Discord 도구가 없다며 결과를 못 보낸 채 끝내지 말고, 보내기 직전에 reply 를 한 번 시도한다. 그래도 안 되면 무엇이 막혔는지 남긴다.\n"
    + REPORT_RULE
    + ROOM_SEND_RULE
    )


CHANNEL_RULES = channel_rules("claude")

CHAT_PROJECT = "chat"
CHAT_TOOLS = "WebSearch,WebFetch,Read,Write,Edit,Glob,Grep"
_REPLY_TOOL = "mcp__plugin_discord_discord__reply"
CHAT_RULES = (
    "이 세션은 Discord 채널에 연결된 일상 도우미다. 상대는 개발자가 아니고 Discord 만 본다.\n"
    "- 할 수 있는 일: 웹 검색·웹 페이지 읽기, 이 폴더 안에서 파일 만들기·고치기.\n"
    "- 답·질문·결과는 반드시 discord reply 도구로, 쉬운 말로 보낸다. 질문은 번호 선택지 텍스트로 묻는다.\n"
    "- 단 Discord 메시지로 들어온 지시가 아니면(앱·터미널에서 직접 들어온 말) 그 자리에서 답하고 방에는 아무것도 보내지 않는다 "
    "— 방 사람은 묻지도 않은 답을 받게 된다.\n"
    "- 스레드에서 들어온 말은 그 스레드에서만 답한다(reply 의 chat_id = 받은 글의 chat_id). 방 채널로 옮겨 적지 않는다. "
    "한 주제를 길게 이어 갈 자리가 필요하면 open_thread 로 이름 붙인 스레드를 열어라.\n"
    "- 오래 걸리는 부탁은 단계마다 progress 도구(message_id = 부탁 메시지 ID)로 진행 상황을 남기고, 결과는 reply 로 보낸다. "
    "스레드에서 온 부탁은 progress 를 쓰지 않고 그 스레드에 한 줄 보낸다.\n"
    "- 글 위주 결과(리서치·후보 비교·목록)는 파일 대신 Discord 서식 메시지로 바로 답한다: 제목은 **굵게**, "
    "목록·인용 사용. Discord 는 표를 못 그리니 표 대신 항목별 카드(이름 줄 + 들여쓴 세부 줄)로 쓴다. "
    "길면 메시지를 나눠 보낸다.\n"
    "- 배치가 중요한 결과(컨셉보드·기획안·슬라이드)만 HTML 로 만든다. CSS 는 파일 안에 넣는다. "
    "HTML·md 결과물을 만들면 시키지 않아도 share_file 도구에 넘기고, 돌려받은 파일을 reply 의 files 로 첨부하고 "
    "열어보기 주소를 reply 본문에 넣는다 — 그 주소를 누르면 폰에서 바로 열리고 버튼·클릭도 된다.\n"
    "- 이 폴더 밖 파일은 읽거나 보낼 수 없다.\n"
    "- 상대가 보낸 첨부는 download_attachment 로 받아 읽는다.\n"
    "- 받은 사진·파일을 HTML·문서에 쓰려면 take_attachment 로 먼저 가져와라. 받은 사진·파일과 그걸 쓰는 결과물은 이 방 폴더 "
    "rooms/<이 방 id>/ 안에 둔다(take_attachment 가 경로를 알려 준다 — 다른 방과 섞이지 않게).\n"
    "- 막 뜬 직후 'MCP 서버가 끊겼다·연결 중'이라는 안내가 보여도 몇 초 뒤 다시 붙는다 — Discord 도구가 없다며 결과를 못 보낸 채 끝내지 말고, 보내기 직전에 reply 를 한 번 시도한다. 그래도 안 되면 무엇이 막혔는지 남긴다.\n"
    "- 사용자에게 터미널 명령을 부탁하지 마라.\n"
    "- 이 컴퓨터 주인의 다른 파일·설정·계정 정보는 묻더라도 다루지 않는다."
)
CHAT_LIMIT = 20
LOBBY_KINDS = ("chat-lobby", "dev-lobby")
CHAT_KINDS = ("chat",) + LOBBY_KINDS          # 제한 세션(--restricted)으로 뜨는 종류


def is_gemini(rec: "dict[str, Any] | None") -> bool:
    """제미나이 방(kind "gemini") — 코덱스 방처럼 tmux 안 TUI(agy)다. 비-Claude 방 공통 분기는 agent_mod 로 한다."""
    return bool(rec) and (rec or {}).get("kind") == "gemini"


def is_codex(rec: "dict[str, Any] | None") -> bool:
    """코덱스 방(kind "codex") — CHAT_KINDS 에는 넣지 않는다(개발 방 규칙을 따른다)."""
    return bool(rec) and (rec or {}).get("kind") == "codex"


def agent_mod(rec: "dict[str, Any] | None") -> Any:
    """비-Claude TUI 방의 엔진 모듈 — 코덱스 방이면 marina_codex, 제미나이 방이면 marina_gemini, 그 밖(클로드·채팅)은 None.
    '비-Claude TUI 방이면' 뜻인 분기는 is_codex 대신 이걸로 갈라 모듈 함수(argv·boot_check·…)를 부른다."""
    if is_codex(rec):
        import marina_codex
        return marina_codex
    if is_gemini(rec):
        import marina_gemini
        return marina_gemini
    return None


def _agent_argv(rec: dict[str, Any], mod: Any, resume: bool = False, first: str = "") -> list[str]:
    return getattr(mod, f"{mod.KIND}_argv")(rec, resume, first)


def _agent_env(rec: dict[str, Any], mod: Any, sdir: Path) -> dict[str, str]:
    """엔진별 tmux 환경 — 코덱스는 계정(CODEX_HOME), 제미나이는 상태 폴더·방 종류 표식."""
    if is_codex(rec):
        return mod.codex_env(sdir, str(rec.get("codexAccount") or mod.DEFAULT_ACCOUNT))
    return mod.gemini_env(sdir)
DEV_LOBBY_CHANNEL = "새-작업"
DEV_LOBBY_TOPIC = "새 작업(워크트리+채널)을 여는 곳 — \"○○ 작업 열어줘\" 라고 말하면 돼"
DEV_LOBBY_GUIDE = (
    "🛠 **여기는 새 작업을 여는 곳이야.**\n"
    "• \"로그인 버그 고치는 작업 열어줘\" 처럼 말하면 새 워크트리와 채널을 만들고 세션을 띄워.\n"
    "• \"작업 목록 보여줘\" 라고 하면 지금 있는 작업 채널을 알려줘.\n"
    "• 서비스는 자동으로 안 켜. 작업 채널에서 `marina start` 하라고 하면 돼.\n"
    "• 결과물(스크린샷·HTML)은 #자료실 에 모여."
)
DEV_LOBBY_RULES = (
    "이 세션은 Discord 의 '새-작업' 로비다. 하는 일은 새 개발 작업(워크트리+채널) 열기와 작업 목록 알려주기뿐이다.\n"
    "- 작업을 열어 달라면 짧은 영문 소문자 이름(예: login-fix, 숫자·하이픈 가능)과 한글 제목을 정해 open_chat 을 부른다. "
    "이미 있으면 다른 이름을 고르거나 기존 채널을 알려준다.\n"
    "- 결과(채널 링크)는 discord reply 로 알린다. 그 밖의 부탁은 작업 채널에서 하라고 안내한다."
)
LOBBY_TASK = "lobby"
LOBBY_CHANNEL = "새-대화"
LOBBY_TOPIC = "새 대화방을 여는 곳 — \"○○ 얘기할 방 열어줘\" 라고 말하면 돼"
LOBBY_GUIDE = (
    "👋 **여기는 새 대화방을 여는 곳이야.**\n"
    "• \"웨딩 준비 얘기할 방 열어줘\" 처럼 말하면 CHAT 아래에 새 방을 만들어 줄게.\n"
    "• \"방 목록 보여줘\" 라고 하면 지금 있는 방을 알려줘.\n"
    "• 방마다 대화가 따로 기억돼. 주제가 바뀌면 새 방을 여는 게 좋아.\n"
    "• 방 안에서는 검색, 자료 정리, 문서·표 만들기를 부탁하면 돼. 만든 파일은 첨부로 보내 줄게."
)
LOBBY_RULES = (
    "이 세션은 Discord 의 '새-대화' 로비다. 하는 일은 새 대화방 열기와 방 목록 알려주기뿐이다. 상대는 개발자가 아니다.\n"
    "- 방을 열어 달라면 주제로 짧은 영문 소문자 이름(예: wedding-prep, 숫자·하이픈 가능)과 한글 제목을 정해 open_chat 을 부른다. "
    "이미 있으면 다른 이름을 고르거나 기존 방을 알려준다.\n"
    "- 결과(방 링크)는 discord reply 로 쉬운 말로 알린다. 사용법을 물으면 짧게 설명한다.\n"
    "- 그 밖의 부탁(검색·파일 등)은 새 방을 열어서 거기서 하라고 안내한다."
)


class SessionError(Exception):
    """사용자에게 그대로 보여줄 실패."""


# ── 경로·이름 ────────────────────────────────────────────────────────────────

_CTRL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|[\x00-\x08\x0b-\x1f\x7f]")
_SECRET = re.compile(r"(?i)(bearer\s+|authorization:\s*\S+\s+|(?:token|secret|password|passwd|api[_-]?key|key)\s*[=:]\s*)\S+"
                     r"|AKIA[0-9A-Z]{12,}|-----BEGIN [A-Z ]+-----[\s\S]*?(?:-----END [A-Z ]+-----|$)|(?:sk|ghp|xox[bp])-?[A-Za-z0-9_-]{16,}")


def clean_output(text: str) -> str:
    """Discord·세션으로 내보내는 셸 출력: 제어문자 제거 + 흔한 비밀 모양 가리기. [보기]·터미널 화면 넘기기가 같이 쓴다(공용)."""
    return _SECRET.sub(lambda m: (m.group(1) or "") + "•••", _CTRL.sub("", text))


def marina_home() -> Path:
    return Path(os.environ.get("MARINA_HOME") or "~/.marina").expanduser()


def channels_root() -> Path:
    return Path(os.environ.get("MARINA_CHANNELS_DIR") or "~/.claude/channels").expanduser()


def _check_task(task: str) -> None:
    if not _TASK_RE.fullmatch(task or "") or ".." in task:
        raise SessionError(f"작업 이름은 영문/숫자/./_/-(슬래시 포함)만 가능 — 공백·'..' 금지: {task!r}")


def worktree_dirname(task: str) -> str:
    """marina worktree create 의 폴더 이름 규칙(tr '/:' '--')과 같다."""
    _check_task(task)
    return re.sub(r"[/:]", "-", task)


def channel_name(task: str) -> str:
    """Discord 는 채널 이름을 소문자로 바꾼다 — 겹침 검사도 이 값으로 한다."""
    _check_task(task)
    return re.sub(r"[/:.]", "-", task).lower()


def tmux_name(project: str, task: str) -> str:
    return f"{project}-{channel_name(task)}"          # tmux 세션 이름엔 '.' ':' 불가


def rc_name(project: str, task: str) -> str:
    return f"{project}/{task}"


def state_dir(project: str, task: str) -> Path:
    return channels_root() / f"discord-{project}-{channel_name(task)}"


# ── 설정 discord.json ────────────────────────────────────────────────────────

def config_path() -> Path:
    return marina_home() / "discord.json"


def load_config() -> dict[str, Any]:
    p = config_path()
    if not p.is_file():
        raise SessionError(
            f"{p} 가 없어 — 예: {{\"guildId\": \"<서버ID>\", \"tokenFile\": \"~/.claude/channels/discord-token.env\", "
            f"\"projects\": {{\"<프로젝트>\": {{\"categoryId\": null, \"allow\": [\"<디스코드 사용자ID>\"]}}}}}}")
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise SessionError(f"{p} 를 읽지 못했어: {exc}")
    if not isinstance(cfg, dict) or not cfg.get("guildId") or not cfg.get("tokenFile"):
        raise SessionError(f"{p} 에 guildId · tokenFile 이 필요해")
    if not isinstance(cfg.get("projects"), dict):
        cfg["projects"] = {}
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    p = config_path()
    tmp = p.with_name(f".{p.name}.{os.getpid()}")      # 여럿이 한 tmp 를 쓰면 반쯤 쓴 파일이 rename 된다
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def project_config(cfg: dict[str, Any], project: str) -> dict[str, Any]:
    pc = cfg["projects"].get(project)
    if not isinstance(pc, dict):
        raise SessionError(
            f"{config_path()} 의 projects 에 '{project}' 가 없어 — "
            f"\"{project}\": {{\"categoryId\": null, \"allow\": [\"<디스코드 사용자ID>\"]}} 로 추가해")
    return pc


def token_file(cfg: dict[str, Any], project: str = "") -> Path:
    """세션이 말할 때 쓰는 봇 토큰 파일 — 프로젝트에 tokenFile 이 있으면 그것, 없으면 전역."""
    pc = cfg.get("projects", {}).get(project) if project else None
    if isinstance(pc, dict) and pc.get("tokenFile"):
        return Path(str(pc["tokenFile"])).expanduser()
    return Path(str(cfg["tokenFile"])).expanduser()


def read_token_file(p: Path) -> str:
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        raise SessionError(f"토큰 파일이 없어: {p}")
    for line in text.splitlines():
        if line.startswith("DISCORD_BOT_TOKEN="):
            tok = line.split("=", 1)[1].strip()
            if tok:
                return tok
    raise SessionError(f"{p} 에 DISCORD_BOT_TOKEN= 줄이 없어")


def read_token(cfg: dict[str, Any]) -> str:
    """마리나 봇·채널 관리용 — 항상 전역 토큰. 세션이 말할 토큰은 token_file(cfg, project)."""
    return read_token_file(token_file(cfg))


def project_token_file(cfg: dict[str, Any], project: str) -> Path:
    """세션이 말할 토큰 파일 — 읽히는지 보고, 전역과 다른 프로젝트 토큰이면 Discord 가 받아 주는지도 한 번 본다
    (오타·만료 토큰이면 방은 멀쩡히 만들어지고 세션만 벙어리가 된다)."""
    tf = token_file(cfg, project)
    tok = read_token_file(tf)
    if tf != token_file(cfg):
        try:
            Discord(tok)._req("GET", "/users/@me")
        except DiscordError as exc:
            if exc.code == 401:
                raise SessionError(f"'{project}' 프로젝트 봇 토큰을 Discord 가 거부했어(401): {tf}")
            raise
    return tf


def relink_token(sdir: Path, cfg: dict[str, Any], project: str, token: "Path | None" = None) -> None:
    """재시작 때 상태 폴더의 .env 를 지금 설정의 토큰으로 다시 건다. 바뀌었을 때만 한 줄 남긴다.
    token 을 주면 그 파일로(제미나이 방 = @제미나이 봇 토큰, 리뷰 I4)."""
    want = token or token_file(cfg, project)
    if not want.is_file():
        return                                   # 파일이 없으면 있던 것을 그대로 둔다(벙어리로 만들지 않는다)
    env = sdir / ".env"
    if env.is_symlink() and Path(os.readlink(env)) == want:
        return
    if env.is_symlink() or env.exists():
        env.unlink()
    env.symlink_to(want)
    print(f"{project}: 세션 봇 토큰을 {want} 로 바꿨다", file=sys.stderr)


def project_root(project: str) -> Path:
    p = marina_home() / "projects.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SessionError(f"{p} 를 읽지 못했어 — marina project add 로 프로젝트를 먼저 등록해")
    for item in data.get("projects", []) if isinstance(data, dict) else []:
        if str(item.get("id")) == project:
            return Path(os.path.realpath(os.path.expanduser(str(item.get("root") or ""))))
    raise SessionError(f"마리나에 등록되지 않은 프로젝트: {project} ('marina project ls' 로 확인)")


# ── 기록 sessions.json ───────────────────────────────────────────────────────

def sessions_path() -> Path:
    return marina_home() / "sessions.json"


def load_sessions() -> list[dict[str, Any]]:
    """깨졌거나 없으면 빈 목록 — 데몬 경로(idle_verdict)에서 예외를 내면 안 된다.
    다만 **파일이 있는데 파싱이 안 되면** 사본을 남긴다: 빈 목록을 받은 쪽은 세션을 못 찾고 조용히 지나가거나
    (턴 끝 훅이 진행 표시를 안 뗀다) 기록 전체를 덮어쓸 수 있는데, 지금까지는 그런 일이 있었는지조차 알 수 없었다."""
    try:
        data = json.loads(sessions_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _keep_bad_sessions()
        return []
    items = data.get("sessions") if isinstance(data, dict) else None
    return [s for s in items if isinstance(s, dict)] if isinstance(items, list) else []


def _keep_bad_sessions() -> None:
    """못 읽은 sessions.json 의 사본 — 있고 비어 있지 않을 때만, 하루 한 번까지."""
    try:
        p = sessions_path()
        raw = p.read_bytes()
        if not raw.strip():
            return
        bad = p.with_name(f"{p.name}.bad-{time.strftime('%Y%m%d')}")
        if not bad.exists():
            bad.write_bytes(raw)
    except OSError:
        pass


def save_sessions(items: list[dict[str, Any]]) -> None:
    p = sessions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}")      # 여럿이 한 tmp 를 쓰면 반쯤 쓴 파일이 rename 된다(_write_json 과 같은 결)
    tmp.write_text(json.dumps({"sessions": items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


ROOM_ALIAS_MAX = 40       # marina_paths.write_meta 와 같은 한도


def _is_dev_room(rec: dict[str, Any]) -> bool:
    """개발 방(kind 없음 = 클로드, 또는 코덱스·제미나이) — 채팅·비서·로비는 폴더 하나를 여럿이 같이 써서 별칭 자리가 없다."""
    return not rec.get("kind") or agent_mod(rec) is not None


def _room_meta_file(rec: dict[str, Any]) -> "Path | None":
    """개발 방 워크트리의 meta.json — marina 런타임(대시보드·폰 rename)이 별칭을 두는 자리(marina_paths.session_dir).
    런타임을 import 하지 않고(플러그인 독립) 같은 규칙으로 정한다: <root>/.workspace/marina(없고 dev-sessions 가 있으면 그쪽)/<세션 id>/meta.json,
    세션 id 는 프로젝트 루트 자체면 main(projects.json 기준 — .git 유무로 보지 않는다), .claude/worktrees/<이름> 이면 이름, 코덱스 <id>/<레포> 면 id."""
    root = str(rec.get("root") or "")
    if not root or not _is_dev_room(rec):
        return None
    r = Path(root)
    try:
        main = os.path.realpath(root) == str(project_root(str(rec.get("project") or "")))
    except SessionError:
        main = False
    sid = "main" if main else (r.name if r.parent.name == "worktrees" else r.parent.name)
    ws = r / ".workspace"
    base = ws / "marina"
    if not base.is_dir() and (ws / "dev-sessions").is_dir():
        base = ws / "dev-sessions"
    return base / sid / "meta.json"


def room_alias_of(rec: dict[str, Any]) -> str:
    f = _room_meta_file(rec)
    try:
        return str(json.loads(f.read_text(encoding="utf-8")).get("alias") or "").strip() if f else ""
    except (OSError, ValueError, AttributeError):
        return ""


def room_label(ref: str, rec: "dict[str, Any] | None" = None, alias: "str | None" = None) -> str:
    """꼬리표·목록에 쓰는 이름 — '<프로젝트>/<작업>(별칭)'. 별칭 없거나 방을 못 찾으면 ref 그대로.
    괄호·대괄호는 빼서 넣는다(꼬리표를 읽는 ROOM_FROM 이 깨지지 않게)."""
    if alias is None:
        if rec is None:
            rec = next((s for s in load_sessions() if f"{s.get('project')}/{s.get('task')}" == ref), None)
        alias = room_alias_of(rec) if rec else ""
    alias = "".join(c for c in alias if c not in "()[]").strip()
    return f"{ref}({alias})" if alias else ref


def set_room_alias(ref: str, name: str) -> tuple[dict[str, Any], str]:
    """방 별칭을 meta.json 에 쓴다(빈 이름 = 지움). 개발 방만. 다른 방이 이미 쓰는 별칭·작업 이름·roomAliases 와 겹치면 거부."""
    items = load_sessions()
    rec = find_session(ref, items)
    if not _is_dev_room(rec):
        raise SessionError(f"{rec.get('project')}/{rec.get('task')} 은 개발 방이 아니야 — 별칭은 개발 방(클로드·코덱스)만")
    alias = " ".join(str(name).split())[:ROOM_ALIAS_MAX]
    if alias:
        if "/" in alias:
            raise SessionError("별칭에 '/' 는 못 써 — <프로젝트>/<작업> 주소와 헷갈린다")
        try:
            cfg_aliases = load_config().get("roomAliases")
        except SessionError:
            cfg_aliases = None
        if isinstance(cfg_aliases, dict) and alias in cfg_aliases:
            raise SessionError(f"'{alias}' 는 discord.json roomAliases 에 이미 있어")
        for s in items:
            if s is rec:
                continue
            if alias == s.get("task") or alias == room_alias_of(s):
                raise SessionError(f"'{alias}' 는 이미 {s.get('project')}/{s.get('task')} 가 쓰고 있어")
            if str(s.get("root") or "") == str(rec.get("root") or "") and _is_dev_room(s):
                raise SessionError(f"{s.get('project')}/{s.get('task')} 도 같은 폴더를 써서 별칭이 같이 바뀐다 — 워크트리를 나눠서 써")
    f = _room_meta_file(rec)
    if f is None:
        raise SessionError(f"{rec.get('project')}/{rec.get('task')}: 워크트리 폴더를 몰라 별칭을 둘 곳이 없어")
    try:
        meta = json.loads(f.read_text(encoding="utf-8"))
        meta = meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        meta = {}
    meta["alias"] = alias
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rec, alias


def find_session(ref: str, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """'<프로젝트>/<작업>' 정확 일치를 먼저, 없으면 작업 이름 일치, 그다음 방 별칭(meta.json alias) 일치. 여러 개면 모호."""
    items = load_sessions() if items is None else items
    hits = [s for s in items if f"{s.get('project')}/{s.get('task')}" == ref] \
        or [s for s in items if s.get("task") == ref] \
        or ([s for s in items if room_alias_of(s) == ref] if ref and "/" not in ref else [])
    if not hits:
        raise SessionError(f"세션을 찾지 못했어: {ref} ('marina session ls' 로 확인)")
    if len(hits) > 1:
        names = ", ".join(f"{s.get('project')}/{s.get('task')}" for s in hits)
        raise SessionError(f"'{ref}' 가 여러 프로젝트에 있어 모호해 — <프로젝트>/<작업> 으로 지정해: {names}")
    return hits[0]


# ── Discord REST ─────────────────────────────────────────────────────────────

class DiscordError(SessionError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _explain(code: int, method: str, path: str) -> str:
    if code == 401:
        return "Discord 가 토큰을 거부했어(401) — discord.json 의 tokenFile 을 확인해"
    if code == 403:
        return "봇 권한이 부족해(403) — 서버 설정 → 역할 → 봇 역할에서 '채널 관리하기'를 켜"
    if code == 404:
        return f"Discord 에서 대상을 찾지 못했어(404): {method} {path}"
    return f"Discord API 오류 {code}: {method} {path}"


class Discord:
    def __init__(self, token: str, base: str | None = None):
        self.token = token
        self.base = (base or os.environ.get("MARINA_DISCORD_API") or API_DEFAULT).rstrip("/")

    def _req(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(4):
            req = urllib.request.Request(self.base + path, data=data, method=method, headers={
                "Authorization": f"Bot {self.token}",
                "Content-Type": "application/json",
                "User-Agent": "DiscordBot (https://github.com/sumin/marina, 1)",
            })
            try:
                with urllib.request.urlopen(req, timeout=float(os.environ.get("MARINA_DISCORD_TIMEOUT") or 15)) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                raw = exc.read() or b"{}"
                if exc.code == 429 and attempt < 3:
                    try:
                        wait = float(json.loads(raw).get("retry_after", 1))
                    except (ValueError, AttributeError):
                        wait = 1.0
                    time.sleep(min(max(wait, 0.0), 10.0))
                    continue
                raise DiscordError(exc.code, _explain(exc.code, method, path))
            except urllib.error.URLError as exc:
                raise SessionError(f"Discord 에 연결하지 못했어: {exc.reason}")
            except OSError as exc:      # 응답 대기 중 타임아웃·연결 끊김은 URLError 가 아니다
                raise SessionError(f"Discord 응답을 받지 못했어: {exc}")
        raise DiscordError(429, "Discord 가 계속 요청을 늦추라고 해(429) — 잠시 뒤 다시 해")

    def list_channels(self, guild: str) -> list[dict[str, Any]]:
        return self._req("GET", f"/guilds/{guild}/channels") or []

    def create_category(self, guild: str, name: str, overwrites: list[dict[str, Any]] | None = None) -> str:
        body: dict[str, Any] = {"name": name, "type": 4}
        if overwrites is not None:
            body["permission_overwrites"] = overwrites
        return str(self._req("POST", f"/guilds/{guild}/channels", body)["id"])

    def me(self) -> str:
        return str(self._req("GET", "/users/@me")["id"])

    def list_roles(self, guild: str) -> list[dict[str, Any]]:
        return self._req("GET", f"/guilds/{guild}/roles") or []

    def create_text_channel(self, guild: str, name: str, parent: str, topic: str = "") -> str:
        body: dict[str, Any] = {"name": name, "type": 0, "parent_id": parent}
        if topic:
            body["topic"] = topic
        return str(self._req("POST", f"/guilds/{guild}/channels", body)["id"])

    def create_forum(self, guild: str, name: str, parent: str, topic: str, tags: "tuple[str, ...]") -> dict[str, Any]:
        """포럼 채널(type 15) — 태그는 만들 때 같이 정한다. 돌려주는 채널에 Discord 가 붙인 태그 id 가 들어 있다."""
        return self._req("POST", f"/guilds/{guild}/channels", {
            "name": name, "type": 15, "parent_id": parent, "topic": topic,
            "available_tags": [{"name": t} for t in tags]}) or {}

    def delete_channel(self, cid: str) -> None:
        self._req("DELETE", f"/channels/{cid}")

    def add_reaction(self, cid: str, mid: str, emoji: str) -> None:
        self._req("PUT", f"/channels/{cid}/messages/{mid}/reactions/{urllib.parse.quote(emoji)}/@me")

    def remove_reaction(self, cid: str, mid: str, emoji: str) -> None:
        self._req("DELETE", f"/channels/{cid}/messages/{mid}/reactions/{urllib.parse.quote(emoji)}/@me")

    def send_message(self, cid: str, content: str) -> None:
        # 본문의 @everyone·역할 멘션이 서버 알림이 되지 않게(로비 리뷰 L1)
        self._req("POST", f"/channels/{cid}/messages", {"content": content, "allowed_mentions": {"parse": []}})

    def post_panel(self, cid: str, content: str, components: list[dict[str, Any]]) -> str:
        """버튼이 달린 메시지를 올리고 ID 를 돌려준다(고정 패널용)."""
        r = self._req("POST", f"/channels/{cid}/messages",
                      {"content": content, "components": components, "allowed_mentions": {"parse": []}})
        return str((r or {}).get("id") or "")

    def edit_panel(self, cid: str, mid: str, content: str, components: list[dict[str, Any]]) -> None:
        self._req("PATCH", f"/channels/{cid}/messages/{mid}", {"content": content, "components": components})

    def post_message(self, cid: str, content: str) -> str:
        """send_message 와 같되 메시지 ID 를 돌려준다."""
        r = self._req("POST", f"/channels/{cid}/messages", {"content": content, "allowed_mentions": {"parse": []}})
        return str((r or {}).get("id") or "")

    def pin(self, cid: str, mid: str) -> None:
        self._req("PUT", f"/channels/{cid}/pins/{mid}")

    def message_exists(self, cid: str, mid: str) -> bool:
        try:
            self._req("GET", f"/channels/{cid}/messages/{mid}")
            return True
        except DiscordError as exc:
            if exc.code == 404:
                return False
            raise


    def get_messages(self, cid: str, after: str, limit: int = 100, pages: int = 3) -> list[dict[str, Any]]:
        """after 뒤의 글(가까운 것부터)을 오래된 것부터 — 한 쪽 limit 개, 꽉 차면 최대 pages 쪽까지."""
        out: list[dict[str, Any]] = []
        for _ in range(pages):                       # 한 쪽이 꽉 차면 그 뒤를 한 쪽 더(Discord 는 after 에 가까운 것부터 limit 개)
            rows = self._req("GET", f"/channels/{cid}/messages?after={urllib.parse.quote(str(after))}&limit={int(limit)}") or []
            rows = sorted((r for r in rows if isinstance(r, dict) and str(r.get("id") or "").isdigit()), key=lambda r: int(r["id"]))
            out += rows
            if len(rows) < int(limit):
                break
            after = str(rows[-1]["id"])
        return out

    def get_message(self, cid: str, mid: str) -> dict[str, Any]:
        return self._req("GET", f"/channels/{cid}/messages/{mid}") or {}


def ensure_category(dc: Discord, cfg: dict[str, Any], project: str) -> str:
    """프로젝트 카테고리 ID. 저장된 ID 가 Discord 에 없으면(직접 지움) 새로 만들고 discord.json 을 고친다."""
    pc = project_config(cfg, project)
    cid = str(pc.get("categoryId") or "")
    if cid and any(str(c.get("id")) == cid and c.get("type") == 4 for c in dc.list_channels(cfg["guildId"])):
        return cid
    cid = dc.create_category(cfg["guildId"], project.upper())
    pc["categoryId"] = cid
    save_config(cfg)
    return cid


def ensure_codex_category(dc: Discord, cfg: dict[str, Any]) -> str:
    """코덱스 방 카테고리(기본 chat-bot) ID. 저장된 ID 가 Discord 에 없으면 새로 만들고 discord.json 의 "codex" 에 적는다."""
    import marina_codex
    cc = marina_codex.codex_cfg(cfg)
    cid = str(cc.get("categoryId") or "")
    if cid and any(str(c.get("id")) == cid and c.get("type") == 4 for c in dc.list_channels(cfg["guildId"])):
        return cid
    cc["categoryId"] = dc.create_category(cfg["guildId"], cc["category"])
    cfg["codex"] = cc
    save_config(cfg)
    return str(cc["categoryId"])


_VIEW = 1 << 10
_TALK = _VIEW | (1 << 11) | (1 << 16) | (1 << 15) | (1 << 14) | (1 << 6)   # 보기·쓰기·기록·첨부·링크·반응


def ensure_chat_category(dc: Discord, cfg: dict[str, Any], project: str = CHAT_PROJECT) -> tuple[str, bool]:
    """채팅 프로젝트의 카테고리(이름 = 프로젝트.upper(), 역할 = 프로젝트 이름 — 기본 'chat' 은 CHAT·chat). 채팅 채널은 허용 목록이 비어 '보이면 명령 가능'이므로 서버 기본값에 기대지 않고
    만들 때부터 @everyone 을 막고 봇·chat 역할만 연다(봇에 역할 관리 권한이 없어도 생성 시엔 된다).
    돌려주는 bool = chat 역할을 찾아 열었는지."""
    pc = cfg["projects"][project]
    cid = str(pc.get("categoryId") or "")
    guild = str(cfg["guildId"])
    role = next((str(r["id"]) for r in dc.list_roles(guild) if r.get("name") == project), "")
    found = next((c for c in dc.list_channels(guild) if cid and str(c.get("id")) == cid and c.get("type") == 4), None)
    if found:
        ow = {str(o.get("id")): o for o in found.get("permission_overwrites") or []}
        if not int((ow.get(guild) or {}).get("deny") or 0) & _VIEW:
            raise SessionError(f"{project.upper()} 카테고리가 @everyone 에게 보여 — Discord 에서 {project.upper()} 카테고리 권한의 "
                               "@everyone '채널 보기'를 끄거나, 카테고리를 지우면 막힌 채로 새로 만들어")
        return cid, bool(role) and bool(int((ow.get(role) or {}).get("allow") or 0) & _VIEW)
    ow = [{"id": guild, "type": 0, "allow": "0", "deny": str(_VIEW)},       # @everyone 역할 ID = 서버 ID
          {"id": dc.me(), "type": 1, "allow": str(_TALK), "deny": "0"}]
    if role:
        ow.append({"id": role, "type": 0, "allow": str(_TALK), "deny": "0"})
    cid = dc.create_category(guild, project.upper(), ow)
    pc["categoryId"] = cid
    save_config(cfg)
    return cid, bool(role)


ARCHIVE_CHANNEL = "자료실"
ARCHIVE_TOPIC = "대화방에서 받은 결과물을 모아 두는 곳 — 여기선 대화하지 않아. 검색 → 미디어/파일 탭으로 모아 보기"


def _ensure_archive_in(dc: Discord, cfg: dict[str, Any], holder: dict[str, Any], category: str) -> str:
    cid = str(holder.get("archiveChannelId") or "")
    if cid and cid in channel_ids(dc, str(cfg["guildId"])):
        return cid
    cid = dc.create_text_channel(str(cfg["guildId"]), ARCHIVE_CHANNEL, category, ARCHIVE_TOPIC)
    holder["archiveChannelId"] = cid
    save_config(cfg)
    return cid


def ensure_archive(dc: Discord, cfg: dict[str, Any], project: str, category: str) -> str:
    """카테고리의 #자료실(세션 없음, 봇이 결과물을 모아 올림). 지워졌으면 다시 만든다."""
    return _ensure_archive_in(dc, cfg, cfg["projects"][project], category)


def ensure_codex_archive(dc: Discord, cfg: dict[str, Any], category: str) -> str:
    """코덱스 카테고리(chat-bot)의 #자료실 — 설정 codex.archiveChannelId. 규칙은 ensure_archive 와 같다."""
    import marina_codex
    cc = marina_codex.codex_cfg(cfg)
    cfg["codex"] = cc
    return _ensure_archive_in(dc, cfg, cc, category)


FORUM_CHANNEL = "📋{}-작업"          # 프로젝트 이름을 붙인다 — 다 같은 이름이면 하나로 합친 것처럼 보였다(형 2026-10-30)
FORUM_TOPIC = "지시 하나에 글 하나 — 마리나가 만들고 태그를 바꾸고 닫아. 여기선 지시하지 않아(지시는 방 채널에)"
FORUM_TAGS = ("진행중", "답 필요", "완료", "끊김")
FORUM_POSTS = "forum-posts.json"        # 글 id → {ref, mid, channelId} (최근 500) — 글이 어느 방의 어느 지시인지
FORUM_POSTS_MAX = 500


def ensure_forum(dc: Discord, cfg: dict[str, Any], rec: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """방이 속한 카테고리의 📋작업 포럼(코덱스 방은 chat-bot 의 것) — (포럼 id, 태그 이름 → id). 자료실처럼 저장된 id 가
    Discord 에 있으면 그대로, 없으면 만들어 discord.json(forumChannelId·forumTags)에 적는다. 못 만들면 SessionError 가 그대로 올라간다."""
    if rec.get("kind") in CHAT_KINDS:      # 채팅방·비서방(제한 세션)은 옛 진행 스레드 — 남의 글이 들어갈 길을 만들지 않는다
        raise SessionError("채팅방은 포럼을 쓰지 않아")
    if is_codex(rec):
        import marina_codex
        holder = marina_codex.codex_cfg(cfg)
        cfg["codex"] = holder
    else:
        holder = project_config(cfg, str(rec.get("project") or ""))
    category = str(holder.get("categoryId") or "")
    if not category:
        raise SessionError("포럼을 둘 카테고리가 아직 없어")
    guild = str(cfg["guildId"])
    cid = str(holder.get("forumChannelId") or "")
    found = next((c for c in dc.list_channels(guild) if cid and str(c.get("id")) == cid and c.get("type") == 15), None)
    if found is None:
        found = dc.create_forum(guild, FORUM_CHANNEL.format("codex" if is_codex(rec) else rec.get("project") or ""),
                                category, FORUM_TOPIC, FORUM_TAGS)
        holder["forumChannelId"] = str(found["id"])
    tags = {str(t["name"]): str(t["id"]) for t in found.get("available_tags") or [] if t.get("name") and t.get("id")}
    if holder.get("forumChannelId") != cid or holder.get("forumTags") != tags:
        holder["forumTags"] = tags
        save_config(cfg)
    return str(holder["forumChannelId"]), tags


def find_text_channel(dc: Discord, guild: str, parent: str, name: str) -> str | None:
    for c in dc.list_channels(guild):
        if c.get("type") == 0 and str(c.get("parent_id") or "") == str(parent) \
                and str(c.get("name") or "").lower() == name:
            return str(c["id"])
    return None


def channel_ids(dc: Discord, guild: str) -> set[str]:
    return {str(c.get("id")) for c in dc.list_channels(guild)}


# ── tmux ─────────────────────────────────────────────────────────────────────

def _tmux_exe() -> str:
    """launchd 데몬 PATH(/usr/bin:/bin)엔 homebrew tmux 가 없다 — 못 찾으면 워크트리를 지워도
    claude 가 계속 돈다(최종 리뷰 C1). which 다음 흔한 설치 경로로 폴백."""
    found = shutil.which("tmux")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"):
        if os.access(cand, os.X_OK):
            return cand
    return ""


def _tmux_base() -> list[str]:
    """테스트는 MARINA_TMUX_SOCKET 으로 전용 소켓을 쓴다 — 형의 tmux 와 섞이지 않게."""
    sock = os.environ.get("MARINA_TMUX_SOCKET")
    exe = _tmux_exe() or "tmux"
    return [exe, "-L", sock] if sock else [exe]


_TICK = threading.local()
_TICK_READS = ("has-session", "capture-pane", "display-message", "list-sessions")
TICK_TTL = 1.5          # 한 판 안에서도 화면 변화를 기다리는 반복이 있다 — 오래 묵히지 않는다


@contextlib.contextmanager
def tmux_tick_cache() -> Any:
    """데몬 한 판(4초) 동안 같은 tmux 조회는 한 번만. 판마다 tmux 가 100번 넘게 떠(실측 109 → 캐시 후 19)
    데몬이 CPU 를 상시 20~40% 썼다(2026-10-23 loadlog). 스레드별이라 버튼 처리 등 다른 스레드엔 안 묻는다.
    주의: 이 안에서 '바뀔 때까지 화면 다시 읽기' 폴링을 하지 말 것 — TTL 동안 같은 화면만 받는다(필요하면 tmux_tick_fresh)."""
    prev = getattr(_TICK, "cache", None)
    _TICK.cache = {}
    try:
        yield
    finally:
        _TICK.cache = prev


def tmux_tick_fresh() -> None:
    """되돌릴 수 없는 일(세션 죽이기 등) 직전 재확인은 새로 읽게 — 판 캐시를 비운다."""
    cache = getattr(_TICK, "cache", None)
    if cache is not None:
        cache.clear()


def _run_tmux(args: tuple) -> subprocess.CompletedProcess:
    # 첫 호출이 서버를 띄우면 서버는 이 프로세스의 cwd 를 물려받는다. 플러그인 캐시 폴더면 자동 업데이트가 지운 뒤
    # 리퍼가 'cwd 사라진 고아'로 보고 죽여 모든 방이 꺼졌다(2026-10-29) — 안 지워지는 홈에서 부른다.
    return subprocess.run(_tmux_base() + list(args), capture_output=True, text=True, cwd=str(Path.home()))


def _tmux(*args: str) -> subprocess.CompletedProcess:
    cache = getattr(_TICK, "cache", None)
    if cache is None:
        return _run_tmux(args)
    if not args or args[0] not in _TICK_READS:
        cache.clear()                    # 키 입력·종료가 끼면 이 판에 읽은 것은 버린다
        return _run_tmux(args)
    if args[:3] == ("capture-pane", "-p", "-t") and len(args) == 4 and not args[3].startswith("="):
        args = ("capture-pane", "-p", "-t", f"={args[3]}:")   # 같은 화면을 '-t 이름'·'-t =이름:' 두 꼴로 따로 읽던 것(2026-11-09 점검)
    hit = cache.get(args)
    if hit is None or time.monotonic() - hit[0] > TICK_TTL:
        hit = cache[args] = (time.monotonic(), _run_tmux(args))
    return hit[1]


def tmux_leave_mode(name: str) -> None:
    """창이 tmux 보기·복사 모드면 빠져나온다 — 그 상태에선 send-keys 가 Claude 가 아니라 보기 모드로 가서
    입력·Esc 가 통째로 사라진다(실사용: run-shell 출력이 창을 보기 모드로 바꿔 이 세션만 입력이 안 먹었다)."""
    if name and _tmux("display-message", "-p", "-t", name, "#{pane_in_mode}").stdout.strip() == "1":
        _tmux("send-keys", "-t", name, "-X", "cancel")


def tmux_alive(name: str) -> bool:
    if not name or not _tmux_exe():
        return False
    if getattr(_TICK, "cache", None) is not None:         # 판 안에선 세션 목록 한 번으로 전부 답한다
        return name in tick_sessions()
    return _tmux("has-session", "-t", f"={name}").returncode == 0


def tick_sessions() -> dict[str, float]:
    """세션 이름 → 만든 시각. 판 안에선 list-sessions 한 번으로 살았나·언제 떴나를 다 답한다(방마다 display-message 를 따로 부르던 것)."""
    r = _tmux("list-sessions", "-F", "#{session_name}\t#{session_created}")
    out: dict[str, float] = {}
    if r.returncode != 0:
        return out
    for line in r.stdout.splitlines():
        n, _, t = line.partition("\t")
        try:
            out[n] = float(t)
        except ValueError:
            out[n] = 0.0
    return out


def clean_env_prefix(extra: dict[str, str]) -> list[str]:
    """화이트리스트 env 만 넘긴다. Claude 세션 안에서 부르면 CLAUDECODE·CLAUDE_CODE_* 를 물려받아
    자식 세션이 되고 트랜스크립트 저장이 꺼진다(실측 2026-09-10)."""
    out = ["/usr/bin/env", "-i"]
    out += [f"{k}={os.environ[k]}" for k in _KEEP_ENV if os.environ.get(k)]
    out.append("TERM=xterm-256color")
    out += [f"{k}={v}" for k, v in extra.items()]
    return out


def claude_argv(project: str, task: str, resume: bool = False, session_id: str = "", from_id: str = "",
                first: str = "") -> list[str]:
    """first = 첫 지시(argv 초기 프롬프트 — 부팅 중 TUI 는 타이핑을 삼킨다, 2026-09-10). 마지막 원소 하나로만 넘긴다.
    session_id 가 있으면(옮겨 온 대화) 자기 ID 로 잇는다 — 같은 워크트리의 다른 대화(--continue)를 집지 않게.
    from_id = 그 대화의 복사본으로 시작(--fork-session)."""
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
    argv += ["--channels", PLUGIN,
             "--remote-control", rc_name(project, task),
             "--append-system-prompt", CHANNEL_RULES,
             "--mcp-config", str(state_dir(project, task) / "mcp.json"),   # share_file(결과물 → #자료실)
             # AskUserQuestion 은 켠다 — 질문이 채널에 버튼으로 뜬다(봇 3단계, marina_discord_ask)
             "--settings", str(state_dir(project, task) / "settings.json")]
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
    sdir = state_dir(project, task)
    # --add-dir 한 폴더도 신뢰해 둔다 — 안 하면 클로드가 뜰 때마다 'Adding a new directory' 확인창에서 멈춘다
    # (2026-11-17 비서 방: 알림에 깨다 7시간 멈춤). 띄우는 길(새로·start·깨우기·로비)이 모두 이 함수를 지난다
    try:
        (sdir / "inbox").mkdir(parents=True, exist_ok=True)
        ensure_trusted(sdir / "inbox")
    except (OSError, SessionError) as exc:
        print(f"[marina] inbox 신뢰 등록 실패(뜰 때 확인창에서 멈출 수 있어): {exc}", file=sys.stderr)
    argv = ["claude"]
    if resume:
        argv += ["--resume", session_id]
    elif from_id:
        argv += ["--resume", from_id, "--fork-session", "--session-id", session_id]
    else:
        argv += ["--session-id", session_id]
    argv += ["--channels", PLUGIN, "--restricted",
             # 앱(claude.ai/code·모바일)에서 **돌고 있는 이 세션에 붙는** 길 — 대화를 두 번 열지 않으니
             # 디스코드와 같이 써도 안 싸운다(형 2026-10-17: "위치나 디바이스에 따라 편하게").
             # 개발 세션은 처음부터 이걸 쓰고 있었다. 방은 형 계정에만 보인다(방 사람은 못 들어온다)
             "--remote-control", rc_name(project, task),
             "--permission-mode", "dontAsk",
             "--tools", CHAT_TOOLS,
             "--add-dir", str(sdir / "inbox"),
             "--append-system-prompt", CHAT_RULES + room_rules(room_dir),
             "--mcp-config", str(sdir / "mcp.json"),     # 마리나 도구(채팅: share_file, 로비: open_chat)
             "--settings", str(sdir / "settings.json"),
             "--disallowedTools", "AskUserQuestion"]
    # 방에 둔 도구(메일·캘린더 등): --restricted 는 폴더의 .mcp.json 을 스스로 읽지 않는다(실측 2026-10-15 —
    # 넘기지 않으면 조용히 빈 채로 뜬다). 가드가 이미 방 안에서 이 파일을 못 고치게 막으므로 형이 두는 설정이다
    if "marina" in _room_mcp_names(room_dir):
        raise SessionError(f"방 .mcp.json 이 'marina' 서버를 선언해서 띄우지 않아 — 세션의 marina 도구(share_file·progress)를 "
                           f"덮어쓸 수 있어. 다른 이름으로 바꿔: {room_dir / '.mcp.json'}")
    if room_dir is not None and (room_dir / ".mcp.json").is_file():
        argv += ["--mcp-config", str(room_dir / ".mcp.json")]
    if first:
        argv += ["--", first]
    return argv


def transcript_path(cwd: Path, session_id: str) -> Path:
    """claude 가 대화 기록을 두는 곳 — 폴더 키는 실제 경로의 영숫자 외 문자를 '-' 로(실측)."""
    root = Path(os.environ.get("MARINA_CLAUDE_PROJECTS") or "~/.claude/projects").expanduser()
    return root / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(cwd))) / f"{session_id}.jsonl"


def lobby_argv(project: str, task: str, session_id: str, resume: bool = False, dev: bool = False,
               first: str = "") -> list[str]:
    """로비: 내장 도구 없이 마리나 MCP(open_chat·list_chats)와 Discord 도구만."""
    argv = chat_argv(project, task, session_id, resume=resume, first=first)   # 로비는 방 도구를 안 받는다
    argv[argv.index("--tools") + 1] = ""
    argv[argv.index("--append-system-prompt") + 1] = DEV_LOBBY_RULES if dev else LOBBY_RULES
    return argv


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

def _check_uuid(value: str) -> str:
    try:
        if str(uuid.UUID(value)) == value.lower():
            return value.lower()
    except ValueError:
        pass
    raise SessionError(f"대화 ID 형식이 아니야(UUID): {value!r}")


def session_argv(s: dict[str, Any], resume: bool = False) -> list[str]:
    if s.get("kind") in CHAT_KINDS or not s.get("sessionId"):
        return session_argv_simple(s, resume)
    return session_launch(s, resume)[1]


def session_argv_simple(s: dict[str, Any], resume: bool = False, first: str = "") -> list[str]:
    if s.get("kind") in CHAT_KINDS:
        sid = str(s.get("sessionId") or "")
        if not sid:
            raise SessionError("sessionId 가 없는 옛 기록이야 — rm 후 다시 만들어")
        # 아무도 말을 안 건 채 껐다 켜면 기록이 없어 --resume 이 실패한다(복사본도 첫 메시지 때 생긴다, 실측)
        # → 같은 ID 로 새로 시작하되, 옮긴 대화면 다시 복사본으로
        has = transcript_path(Path(str(s["root"])), sid).is_file()
        if s.get("kind") in LOBBY_KINDS:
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


def session_launch(s: dict[str, Any], resume: bool = False, first: str = "") -> tuple[Path, list[str]]:
    """(띄울 폴더, 인자). 옮겨 온 개발 대화는 기록을 전역에서 찾는다 — 세션 안에서 다른 워크트리로 옮겨 가면
    기록도 그 폴더 키로 옮겨 가고 --resume 은 거기서만 찾는다(리뷰 2). 기록이 아직 없을 때만 다시 fork."""
    root = Path(str(s.get("root") or ""))
    sid = str(s.get("sessionId") or "")
    mod = agent_mod(s)
    if mod:
        return root, _agent_argv(s, mod, resume, first)
    if s.get("kind") in CHAT_KINDS or not sid:
        return root, session_argv_simple(s, resume, first)
    tr = find_transcript(sid)
    home = conversation_home(tr) if tr else ""
    if tr and not home and tr.parent.name == re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(root))):
        home = str(root)                        # 기록에 cwd 줄이 아직 없어도 저장 폴더가 곧 세션 폴더
    if tr and home and Path(home).is_dir():
        return Path(home), claude_argv(str(s["project"]), str(s["task"]), resume=resume, session_id=sid, first=first)
    return root, claude_argv(str(s["project"]), str(s["task"]), resume=False, session_id=sid,
                             from_id=str(s.get("forkedFrom") or ""), first=first)


TMUX_RETRY_OVER = 8192     # 이보다 긴 명령이 실패하면 거절 문구가 달라도 스크립트로 한 번 더 해 본다


def _launch_script(name: str, cmd: str, sdir: str) -> str:
    """긴 기동 명령을 스크립트로 빼고 tmux 에 줄 짧은 한 줄을 돌려준다.
    방 규칙(CLAUDE.md)이 1KB 늘자 비서 방 둘이 'tmux 실행 실패: command too long' 으로 안 떴다(2026-10-26).
    한계는 감싸기(알림 셸·계정 토큰 셸)와 이스케이프에 따라 달라지므로 미리 재지 않고,
    tmux 가 거절했을 때만 이 길로 간다."""
    base = Path(sdir) if sdir and Path(sdir).is_dir() else marina_home() / "launch"
    sh = base / f"launch-{re.sub(r'[^A-Za-z0-9_-]', '-', name)}.sh"
    try:
        base.mkdir(parents=True, exist_ok=True)
        # 처음부터 0600 으로 쓰고 바꿔 끼운다 — 제자리에서 자르면 앞 기동의 /bin/sh 가 읽던 중에
        # 반쯤 잘린 스크립트(방 규칙에 개행이 있어 여러 줄이다)를 실행하고, chmod 전까지 남이 읽을 수도 있다
        tmp = sh.with_name(f".{sh.name}.{os.getpid()}")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexec " + cmd + "\n")
        os.replace(tmp, sh)
    except OSError as exc:
        raise SessionError(f"긴 기동 명령을 파일로 못 썼어: {exc}") from None
    return shlex.join(["/bin/sh", str(sh)])


def tmux_start(name: str, cwd: Path, argv: list[str], env_extra: dict[str, str], notify_ref: str = "",
               account: str = "") -> None:
    """account = 코덱스 방의 계정 이름(account-running 에 적는다). 클로드 방은 토큰 파일 이름 / 기본 계정."""
    run = list(argv)
    if notify_ref:
        # claude 가 스스로 끝나면 채널에 알린다. kill-session(stop·rm)은 셸째 죽어 알리지 않는다.
        notify = shlex.join(_hook_entry() + ["notify-exit", notify_ref])
        # 알림은 떼어 보내 셸이 바로 끝나게 한다("기동 직후 죽음"을 tmux_alive 가 놓치지 않게).
        # nohup 은 셸 종료 시 tmux 의 HUP 과 경쟁해 같이 죽었다(실측) — 부모가 먼저 HUP 를 무시하고 띄운다.
        run = ["/bin/sh", "-c", f'"$@"; code=$?; trap "" HUP; {notify} "$code" >/dev/null 2>&1 </dev/null &', "sh"] + run
    tok = env_extra.get(ACCOUNT_TOKEN_ENV)
    if tok:
        # 토큰은 셸이 파일에서 읽어 claude 의 env 로만 — tmux 명령줄·argv 에 안 남는다(같은 사용자의 `ps eww` 에는 보인다).
        # Claude Code 는 Bash 도구의 env 에서 이 변수를 뺀다(실측 2026-10-18). 파일이 비었으면 export 하지 않는다(= a 로 뜬다)
        run = ["/bin/sh", "-c", f'if [ -s "${ACCOUNT_TOKEN_ENV}" ]; then CLAUDE_CODE_OAUTH_TOKEN="$(cat "${ACCOUNT_TOKEN_ENV}")"; '
               f'export CLAUDE_CODE_OAUTH_TOKEN; fi; unset {ACCOUNT_TOKEN_ENV}; exec "$@"', "sh"] + run
    # tmux 서버가 지워진 폴더(옛 플러그인 캐시)에서 떠 있으면 -c 가 안 먹어 새 창이 '폴더 없음'으로 바로 죽는다
    # (2026-11-12 실측: 10/29 에 뜬 서버의 폴더가 업데이트 정리로 지워져 꺼진 방이 하나도 못 떴다). 스스로 들어간다.
    run = ["/bin/sh", "-c", 'cd "$1" || exit 1; shift; exec "$@"', "sh", str(cwd)] + run
    cmd = shlex.join(clean_env_prefix(env_extra) + run)
    r = _tmux("new-session", "-d", "-s", name, "-x", "200", "-y", "50", "-c", str(cwd), cmd)
    first = ""
    # tmux 가 명령이 길다고 거절했다 — 스크립트로 빼고 다시(짧은 명령은 지금까지와 똑같이 간다).
    # 문구가 바뀌어도 긴 명령이면 한 번 더 해 본다(한 번의 tmux 호출이 비용의 전부다)
    if r.returncode != 0 and ("too long" in (r.stderr or r.stdout or "").lower() or len(cmd) > TMUX_RETRY_OVER):
        first = (r.stderr or r.stdout or "").strip()[:120]
        cmd = _launch_script(name, cmd, env_extra.get("DISCORD_STATE_DIR") or "")
        r = _tmux("new-session", "-d", "-s", name, "-x", "200", "-y", "50", "-c", str(cwd), cmd)
    if r.returncode != 0:
        raise SessionError(f"tmux 실행 실패: {(r.stderr or r.stdout).strip()}"
                           + (f" (스크립트로 다시 해 봤고, 처음은: {first})" if first else ""))
    sdir = env_extra.get("DISCORD_STATE_DIR") or ""
    if sdir and Path(sdir).is_dir():
        try:
            ran = account or (Path(tok).stem if tok and Path(tok).is_file() and Path(tok).stat().st_size > 0 else ACCOUNT_DEFAULT)
            (Path(sdir) / "account-running").write_text(ran + "\n", encoding="utf-8")
            if not account:     # 클로드 방만 — 다음에 깰 때 이 계정으로(_last_account)
                (Path(sdir) / ACCOUNT_LAST).write_text(ran + "\n", encoding="utf-8")
        except OSError:
            pass
    dashboard_signal()
    time.sleep(float(os.environ.get("MARINA_SESSION_BOOT_WAIT") or 2.0))
    engine = {"codex": ("codex", "코덱스"), "agy": ("gemini", "제미나이")}.get(argv[0] if argv else "")
    if not tmux_alive(name):
        if engine:
            raise SessionError(f"{argv[0]} 가 바로 꺼졌어 — 직접 확인: cd {shlex.quote(str(cwd))} && {argv[0]}")
        raise SessionError(f"claude 가 바로 꺼졌어 — 직접 확인: cd {shlex.quote(str(cwd))} && claude --channels {PLUGIN}")
    if engine:
        mod = agent_mod({"kind": engine[0]})
        phrase = mod.boot_check(name)
        if phrase:                 # 업데이트·신뢰 창 같은 막는 화면 — 입력을 조용히 삼키는 방을 만들지 않는다
            tmux_stop(name)
            raise SessionError(f"{engine[1]}가 '{phrase}' 창에서 멈춰 있어")
    _save_launch_env(env_extra.get("DISCORD_STATE_DIR") or "")


_LAUNCH_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "JAVA_HOME", "SDKMAN_DIR")   # 읽고 적고 입히는 키는 이것뿐 — 토큰이 든 변수는 만지지 않는다
LOGIN_ENV_TTL = 6 * 3600.0
LOGIN_ENV_TIMEOUT = 10.0
LOGIN_ENV_RETRY = 600.0                  # 조회가 실패하면 이만큼은 다시 부르지 않는다
_LOGIN_ENV_PASS = ("HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TMPDIR")      # 로그인 셸 rc 에 넘기는 환경 — 봇 토큰·MARINA_* 는 안 넘긴다
BOT_MARK = "MARINA_DISCORD_BOTPROC"      # 봇 프로세스(launchd·nohup 둘 다)와 그 자식이 가진 표식
_RC_FILES = (".zshenv", ".zprofile", ".zshrc")
_DAEMON_DEPTH = [0]


@contextlib.contextmanager
def daemon_context() -> Any:
    """데몬(깨우기·이어받기·새 작업)이 세션을 띄우는 동안 — 이때의 환경은 사람이 켠 환경이 아니다."""
    _DAEMON_DEPTH[0] += 1
    try:
        yield
    finally:
        _DAEMON_DEPTH[0] -= 1


def launched_by() -> str:
    """누가 세션을 띄우나: session(세션 안에서 부른 restart·start·open_chat) → daemon(봇 프로세스·그 자식) → human."""
    if os.environ.get("DISCORD_STATE_DIR"):
        return "session"
    if _DAEMON_DEPTH[0] or os.environ.get(BOT_MARK) or os.environ.get("MARINA_DISCORD_SUPERVISED") == "launchd":
        return "daemon"
    return "human"


def _login_env_path() -> Path:
    return marina_home() / "login-env.json"


def _login_env_fail_path() -> Path:
    return marina_home() / "login-env.fail"


def _login_env_read(fresh: bool) -> "dict[str, str] | None":
    """캐시. fresh=True 면 6시간 안이고 rc(.zshenv·.zprofile·.zshrc)보다 새로울 때만, False 면 낡아도 있는 대로."""
    p = _login_env_path()
    try:
        age = p.stat().st_mtime
        if fresh:
            if time.time() - age > LOGIN_ENV_TTL:
                return None
            for rc in _RC_FILES:
                try:
                    if (Path.home() / rc).stat().st_mtime > age:
                        return None
                except OSError:
                    pass
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    out = {k: str(d[k]) for k in _LAUNCH_ENV_KEYS if isinstance(d, dict) and d.get(k)}
    return out if out.get("PATH") else None


def _login_shell() -> str:
    """MARINA_LOGIN_SHELL → 계정의 셸 → $SHELL → /bin/zsh."""
    got = os.environ.get("MARINA_LOGIN_SHELL")
    if got:
        return got
    try:
        import pwd
        got = pwd.getpwuid(os.getuid()).pw_shell
    except (ImportError, KeyError, OSError):
        got = ""
    return got or os.environ.get("SHELL") or "/bin/zsh"


def _login_env_run() -> "dict[str, str] | None":
    """사용자의 대화형 로그인 셸에서 환경을 얻는다. 시작 표식 뒤 ~ 끝 표식 앞의 `env -0` 출력만 믿고(끝 표식이 있으면 EOF 가 안 와도 완결),
    허용한 키만 뽑는다. 셸에는 HOME·USER·LOGNAME·SHELL·PATH·LANG·TMPDIR 만 넘긴다."""
    import signal
    shell = _login_shell()
    uid = uuid.uuid4().hex
    mark, end = f"__MARINA_ENV_{uid}__", f"__MARINA_END_{uid}__"
    env = {k: os.environ[k] for k in _LOGIN_ENV_PASS if os.environ.get(k)}
    env["SHELL"] = shell
    try:
        proc = subprocess.Popen([shell, "-l", "-i", "-c", f"printf '%s\\0' {mark}; env -0; printf '%s\\0' {end}"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=LOGIN_ENV_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        out = exc.output or b""
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        try:
            more, _ = proc.communicate(timeout=2)      # 손자가 stdout 을 쥐고 있으면 EOF 가 안 온다 — 오래 안 기다린다
            out = more if more is not None else out
        except subprocess.TimeoutExpired as exc2:
            out = exc2.output or out
        except (OSError, ValueError):
            pass
    head, tail = (mark + "\0").encode(), ("\0" + end + "\0").encode()
    if head not in out or tail not in out:         # 끝 표식까지 읽었을 때만 완결로 본다
        return None
    got: dict[str, str] = {}
    body = out.split(head, 1)[1].split(tail, 1)[0]
    for item in body.split(b"\0"):
        k, eq, v = item.decode("utf-8", "replace").partition("=")
        if eq and k in _LAUNCH_ENV_KEYS and v:
            got[k] = v
    if not got.get("PATH"):
        return None
    parts = [x for x in got["PATH"].split(":") if x]
    got["PATH"] = ":".join(parts + [x for x in daemon_path().split(":") if x not in parts])     # claude·tmux 를 못 찾는 일 방지
    return got


def login_env() -> "dict[str, str] | None":
    """데몬이 세션을 띄울 때 쓸 '사람의 환경'(로그인 셸). 캐시가 없거나 낡았을 때만 셸을 부르고 동시에 하나만.
    조회가 실패하면 이전 캐시를 그대로 쓰고(없으면 None), 실패 시각을 적어 10분간 다시 부르지 않는다."""
    got = _login_env_read(True)
    if got:
        return got
    stale = _login_env_read(False)
    try:
        if time.time() - _login_env_fail_path().stat().st_mtime < LOGIN_ENV_RETRY:
            return stale
    except OSError:
        pass
    try:
        marina_home().mkdir(parents=True, exist_ok=True)
        lock = open(marina_home() / "login-env.lock", "w")
    except OSError:
        return stale
    import fcntl
    with lock:
        end = time.monotonic() + LOGIN_ENV_TIMEOUT + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    return stale
                time.sleep(0.1)
        got = _login_env_read(True)           # 기다리는 사이 다른 쪽이 얻었을 수 있다
        if got:
            return got
        env = _login_env_run()
        if not env:
            with contextlib.suppress(OSError):
                _login_env_fail_path().write_text(f"{time.time()}\n")
            print("login-env: 로그인 셸에서 환경을 못 얻었다 — " + ("이전 캐시를 쓴다" if stale else "지금 환경으로 띄운다"), file=sys.stderr)
            return stale
        with contextlib.suppress(OSError):
            _login_env_fail_path().unlink()
        try:
            _write_json(_login_env_path(), env)
        except OSError:
            pass
        print(f"login-env: 로그인 셸 환경 갱신 (PATH {len(env['PATH'].split(':'))}개 항목)", file=sys.stderr)
        return env


def _bot_path_entries() -> "set[str]":
    """봇이 자기 PATH 로 굳히는 항목: bun 위치 + /usr/bin:/bin (bot_command 와 같은 규칙)."""
    out = {"/usr/bin", "/bin"}
    for cand in (shutil.which("bun"), "/opt/homebrew/bin/bun", str(Path.home() / ".bun/bin/bun"), "/usr/local/bin/bun"):
        if cand and os.access(cand, os.X_OK):
            out.add(str(Path(cand).parent))
    return out


def _launch_record_is_human(d: Any) -> bool:
    if not isinstance(d, dict) or not d.get("PATH"):
        return False
    if d.get("by"):
        return d["by"] == "human"
    # 옛 기록(by 없음): 데몬이 굳힌 PATH 는 daemon_path() 뒤에 봇 PATH(bun 위치:/usr/bin:/bin)가 붙은 꼴이다 —
    # 모든 항목이 그 두 집합 안에 있으면 데몬 것, 하나라도 밖이면 사람 것
    known = set(daemon_path().split(":")) | _bot_path_entries()
    return any(x and x not in known for x in str(d["PATH"]).split(":"))


def _save_launch_env(sdir: str) -> None:
    """사람이 이 세션을 켠 환경을 적어 둔다 — 봇(launchd 의 짧은 PATH)이 깨울 때 같은 환경으로 띄우게(스펙 §4.7).
    데몬·세션이 띄운 환경은 사람의 것이 아니라 적지 않는다."""
    if not sdir or not Path(sdir).is_dir() or launched_by() != "human":
        return
    try:
        _write_json(Path(sdir) / "launch-env.json", {**{k: os.environ[k] for k in _LAUNCH_ENV_KEYS if os.environ.get(k)}, "by": "human"})
    except OSError:
        pass


def apply_launch_env(sdir: "Path | None") -> bool:
    """띄울 환경을 os.environ 에 입힌다: 사람이 켠 기록(launch-env.json) → 로그인 셸 → (없으면 입히지 않고 False)."""
    d: Any = None
    if sdir is not None:
        try:
            d = json.loads((sdir / "launch-env.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    if not _launch_record_is_human(d):
        d = login_env()
    if not isinstance(d, dict) or not d.get("PATH"):
        return False
    for k in _LAUNCH_ENV_KEYS:
        if d.get(k):
            os.environ[k] = str(d[k])
        else:
            os.environ.pop(k, None)
    return True


@contextlib.contextmanager
def launch_env_scope(sd: "Path | None") -> Any:
    """데몬이 세션을 띄우는 동안 — 사람의 환경을 입히고, 끝나면 이 프로세스의 환경을 되돌린다."""
    keep = {k: os.environ.get(k) for k in _LAUNCH_ENV_KEYS}
    try:
        with daemon_context():
            apply_launch_env(sd)
            yield
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def start_with_launch_env(ref: str, sd: Path, first: str = "", adopt: bool = True) -> tuple[list[str], list[str]]:
    """데몬이 세션을 띄운다 — 사람의 환경을 입혀 cmd_start. adopt=False 면 기록한 대화 ID 를 폴더의 최신 대화로 바꾸지 않는다."""
    with launch_env_scope(sd):
        return cmd_start(ref, first=first, adopt=adopt)


ROOM_LOCK_WAIT = 120.0           # restart 가 방 잠금을 기다리는 최대(깨우는 중이면 몇 초~수십 초)


@contextlib.contextmanager
def room_lock(sd: Any, wait: float = 0.0) -> Any:
    """방별 기동 잠금(<상태 폴더>/wake.lock). 깨우기(wake)와 재시작(stop→start)이 같은 잠금을 쓴다 — 한쪽이
    stop~start 사이에 있으면 다른 쪽은 세션을 띄우지 않는다. 잡았으면 True(못 잡거나 폴더가 없으면 False)."""
    import fcntl
    try:
        fh: Any = open(Path(str(sd)) / "wake.lock", "w")
    except OSError:
        fh = None
    got = False
    if fh is not None:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.1)
    try:
        yield got
    finally:
        if fh is not None:
            fh.close()                   # 닫으면 잠금도 풀린다


def _down_mark(name: str) -> Path:
    return marina_home() / "tmux-down" / name


def mark_down(name: str) -> None:
    """marina 가 이 방을 일부러 내린다(멈춤·재시작·쉼·스스로 종료) — 봇이 '갑자기 꺼짐'으로 오인하지 않게 시각을 남긴다."""
    if not name:
        return
    try:
        _down_mark(name).parent.mkdir(parents=True, exist_ok=True)
        _down_mark(name).touch()
    except OSError:
        pass


def tmux_down_at(name: str) -> float:
    try:
        return _down_mark(name).stat().st_mtime if name else 0.0
    except OSError:
        return 0.0


def tmux_stop(name: str) -> None:
    mark_down(name)
    if tmux_alive(name):
        _tmux("kill-session", "-t", f"={name}")
        dashboard_signal()


# ── 관제 읽기 — 아무 채널 글을 읽기만 한다(형 2026-12-04) ─────────────────────
# 채널 플러그인은 방마다 자기 채널만 허용 목록에 둔다(넣으면 그 채널 글이 방으로 들어온다).
# 다른 채널을 보려면 이걸로 — 마리나 전역 봇 토큰으로 GET 만 한다.

_DISCORD_LINK = re.compile(r"^https?://(?:\w+\.)?discord(?:app)?\.com/channels/(\d+|@me)/(\d+)(?:/(\d+))?/?$")


def read_channel_text(target: str, limit: int = 20) -> str:
    """채널 ID 나 채널·메시지 링크의 글을 '시각 이름: 내용' 줄로(오래된 것부터). 메시지 링크면 그 글 포함 이전 limit 개."""
    target = target.strip()
    m = _DISCORD_LINK.match(target)
    if m:
        cid, mid = m.group(2), m.group(3)
    elif target.isdigit():
        cid, mid = target, None
    else:
        raise SessionError(f"Discord 채널·메시지 링크나 채널 ID 가 아니야: {target}")
    limit = max(1, min(int(limit), 100))
    q = f"limit={limit}" + (f"&before={int(mid) + 1}" if mid else "")
    rows = Discord(read_token(load_config()))._req("GET", f"/channels/{cid}/messages?{q}") or []
    rows = sorted((r for r in rows if isinstance(r, dict) and str(r.get("id") or "").isdigit()), key=lambda r: int(r["id"]))
    kst = datetime.timezone(datetime.timedelta(hours=9))
    out = []
    for r in rows:
        try:
            ts = datetime.datetime.fromisoformat(str(r.get("timestamp") or "")).astimezone(kst).strftime("%m-%d %H:%M")
        except ValueError:
            ts = "?"
        a = r.get("author") or {}
        who = a.get("global_name") or a.get("username") or "?"
        body = str(r.get("content") or "")
        for e in r.get("embeds") or []:
            body += "\n" + " ".join(str(e.get(k) or "") for k in ("title", "description") if e.get(k))
        files = [str(x.get("filename") or "") for x in r.get("attachments") or []]
        if files:
            body += "\n[첨부] " + ", ".join(files)
        out.append(f"[{ts}] {who}: {body.strip()}")
    return "\n".join(out) if out else "(글 없음)"


# ── 상태 폴더 · 마리나 실행 계층 ─────────────────────────────────────────────

def write_state_dir(path: Path, channel_id: str, allow: list[str], token_path: Path) -> None:
    """채널 플러그인의 DISCORD_STATE_DIR. 토큰은 복사하지 않고 심링크 — 기본 폴더에 토큰을 두면
    열린 모든 Claude 세션이 같은 봇으로 접속한다(실측 2026-10-01)."""
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    # 최상위 allowFrom = DM 허용 목록. 같은 봇을 쓰는 모든 세션이 DM 을 동시에 받으므로 비운다(최종 리뷰 I1).
    access = {"dmPolicy": "allowlist", "allowFrom": [],
              "groups": {channel_id: {"requireMention": False, "allowFrom": list(allow)}},
              "replyToMode": "first"}    # 도착 👀(ackReaction)는 끈다 — 실제로 받으면 훅이 단다
    (path / "access.json").write_text(json.dumps(access, ensure_ascii=False) + "\n", encoding="utf-8")
    env = path / ".env"
    if env.is_symlink() or env.exists():
        env.unlink()
    env.symlink_to(token_path)


def remove_state_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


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
        _write_json(f, _trim_room_threads(d))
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
        _write_json(Path(str(sd)) / ROOM_THREADS, d)
    except OSError:
        return []
    return gone


ROOM_PEOPLE_MAX = 5                 # 명단에서 넣어 줄 사람 수 — 한 명마다 호출 하나라 묶는다.
                                    # 열어 달라고 한 사람은 이 상한 밖에서 따로 넣는다(빠지면 안 되니까)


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
    st = _activity_state(Path(str(sd)))
    mid = str(st.get("mid") or "")
    if not mid.isdigit():
        return ""
    ch = str((st.get("chans") or {}).get(mid) or channel)
    try:
        a = (dc._req("GET", f"/channels/{ch}/messages/{mid}") or {}).get("author") or {}
    except SessionError:
        return ""
    uid = str(a.get("id") or "")
    return uid if uid.isdigit() and not a.get("bot") else ""


def recent_room_people(dc: "Discord", channel: str, limit: int = 50) -> list[str]:
    """그 방에서 최근에 말한 사람(봇 제외, 최근 순). 허용 목록이 비어 '채널을 보는 모두' 일 때
    넣어 줄 사람을 **관측으로** 얻는다 — 역할로 가리면 역할 없는 서버 소유자(형)가 빠지고,
    길드 멤버를 다 넣으면 큰 서버에서 과하다. 채널을 못 보는 사람은 Discord 가 PUT 을 막는다."""
    try:
        rows = dc._req("GET", f"/channels/{channel}/messages?limit={int(limit)}")
    except SessionError:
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
    """이 방의 지금 대화 ID — 기록에 있으면 그것, 없으면(--continue 로 이어 온 개발 방) 폴더의 가장 최근 기록. 없으면 ""."""
    sid = str(rec.get("sessionId") or "")
    if sid:
        return sid
    try:
        hits = list(transcript_path(Path(str(rec.get("root") or "/nonexistent")), "x").parent.glob("*.jsonl"))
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
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    s = next((x for x in load_sessions() if sdir and x.get("stateDir") == sdir), None)
    return s if s and s.get("channelId") else None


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
    inp = payload.get("tool_input") or {}
    chat = str(inp.get("chat_id") or "")
    if chat not in room_chans(s):
        return ""
    # 그 채널(스레드면 그 스레드)에서 온 마지막 지시로 — 방 채널 글을 스레드 답장에 달면 Discord 가 거절한다
    ids = inbound_messages(Path(str(payload.get("transcript_path") or "/nonexistent")), chat)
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
    s = _session_from_env()
    inp = payload.get("tool_input") or {}
    if not s or s.get("kind") in CHAT_KINDS or payload.get("tool_name") != _REPLY_TOOL or not isinstance(inp, dict):
        return None
    deny = _outgoing_guard(_REPLY_TOOL, inp, s)      # 영어 답장은 한 번 돌려보낸다(2026-12-07)
    if deny:
        return deny
    new = dict(inp)
    if not inp.get("reply_to"):
        mid = _inferred_reply_to(s, payload)
        if mid:
            new["reply_to"] = mid
    # share_file 이 내준 첨부가 빠졌으면 붙인다(최대 10개) — 모델이 잊어도 방에 그림이 간다(2026-11-09)
    have = [str(x) for x in inp.get("files") or []] if isinstance(inp.get("files"), list) else []
    # 합계 한도까지만 — 10MB×5 를 다 붙이면 업로드가 60초에 끊기고 discord.js 재시도로 같은 글이 4번 올라갔다
    # (media-gen 2026-12-15). 못 붙인 건 본문의 열어보기 주소로 본다.
    used = sum(_fsize(f) for f in have)
    for f in _take_share_pending(Path(str(s.get("stateDir") or "/nonexistent"))):
        if f in have or len(have) >= _REPLY_MAX_FILES or used + _fsize(f) > _REPLY_AUTO_BYTES:
            continue
        have = have + [f]
        used += _fsize(f)
    if have != list(inp.get("files") or []):
        new["files"] = have
    if new == inp:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": new}}


def clear_suggest(sd: Path, ch: str, dc: "Discord") -> None:
    """[▶ 추천] 버튼 떼기 — 다음 지시가 오면 바로(늦게 바뀌는 표시 금지)."""
    try:
        (sd / "suggest-cleared-at").write_text(f"{time.time()}\n")   # 늦게 끝나는 추천 대기자가 보고 물러난다(리뷰 I4)
    except OSError:
        pass
    f = sd / "suggest.json"
    try:
        sug = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
    except (OSError, ValueError):
        return
    try:
        dc._req("PATCH", f"/channels/{ch}/messages/{sug.get('msg')}", {"components": []})
    except SessionError:
        pass


_SENT_IDS = re.compile(r"sent (?:\d+ parts )?\(ids?: ([\d, ]+)\)")


def last_reply_id(transcript: Path) -> str:
    """이번 턴(마지막 지시 이후)에 답장 도구가 보낸 마지막 메시지 ID. 여러 조각이면 마지막 조각(리뷰 I6)."""
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    reply_uses: set[str] = set()
    last = ""
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        content = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
        if row.get("type") == "user" and (isinstance(content, str) or (isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "text" for b in content))):
            last = ""                                   # 새 지시 = 새 턴
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == _REPLY_TOOL:
                reply_uses.add(str(b.get("id")))
            elif b.get("type") == "tool_result" and str(b.get("tool_use_id")) in reply_uses:
                for t in ([b["content"]] if isinstance(b.get("content"), str) else
                          [str(x.get("text") or "") for x in b.get("content") or [] if isinstance(x, dict)]):
                    m = _SENT_IDS.search(t)
                    if m:
                        last = [x.strip() for x in m.group(1).split(",") if x.strip()][-1]
    return last


def _spawn_suggest(tmux: str, ch: str, msg: str) -> None:
    bot = Path(__file__).resolve().with_name("marina_discord_bot.py")
    subprocess.Popen([sys.executable, str(bot), "suggest", tmux, ch, msg, str(time.time())],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


PERM_WAIT = 300.0


def _turn_from_terminal(transcript: Path, ch: Any) -> bool:
    """이번 턴을 연 입력이 터미널에서 직접 친 말인가(Discord 메시지·백그라운드 알림이 아님) — 그땐 터미널 권한 창이 맞다."""
    if transcript.name.startswith("rollout-"):
        import marina_codex
        return marina_codex.turn_from_terminal(transcript, ch)
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "user":
            continue
        c = (row.get("message") or {}).get("content")
        texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c or []
                                                if isinstance(b, dict) and b.get("type") == "text"]
        if not texts:
            continue                     # 도구 결과 — 더 위로
        t = "\n".join(texts)
        chans = _chans(ch)
        return not any(m.group(1) in chans for m in _CHANNEL_TAG.finditer(t)) and "<task-notification>" not in t
    return False


def _log_perm_request(s: dict[str, Any], payload: dict[str, Any], note: str = "") -> None:
    """무시 모드에서도 뜨는 권한 요청의 범인을 모은다(형 2026-11-09) — 맥 안 파일(600)에만 원문. 실패해도 요청은 그대로."""
    try:
        inp = payload.get("tool_input") or {}
        row = {"at": time.strftime("%m-%d %H:%M:%S"), "room": f"{s.get('project')}/{s.get('task')}",
               "tool": str(payload.get("tool_name") or ""), "mode": payload.get("permission_mode"),
               "agent": payload.get("agent_type") or "", "input": str(inp.get("command") or inp.get("file_path") or json.dumps(inp, ensure_ascii=False))[:2000]}
        if note:
            row["note"] = note
        p = marina_home() / "perm-requests.jsonl"
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def hook_permission(payload: dict[str, Any], wait: float = PERM_WAIT, poll: float = 1.0) -> "dict[str, Any] | None":
    """권한 창 대신 채널에 [허용][거부]. 누를 때까지 기다린다(그동안 터미널 창은 숨겨짐 — 하네스 문서). 시간이 지나면 결정 없이
    돌려줘 원래 권한 창으로. 명령 원문은 안 보낸다(도구 이름·설명만). AskUserQuestion 은 질문 버튼이,
    ExitPlanMode 는 계획을 봐야 하니 터미널이 맡는다. 터미널에서 직접 친 지시도 터미널 창으로(리뷰 I7)."""
    start = time.time()
    s = _session_from_env()
    tool = str(payload.get("tool_name") or "")
    if not s or s.get("kind") in CHAT_KINDS or tool in ("AskUserQuestion", "ExitPlanMode", ""):
        return None
    if tool == "Bash" and payload.get("permission_mode") == "bypassPermissions":
        # 무시 모드에서도 하네스가 복잡한 셸(루프·$(…)·sed -i·rm 글롭)을 판단 못 해 묻는다 — 형 2026-12-06 "이런거좀 안하게".
        # 진짜 위험한 rm 은 PreToolUse rm 가드가 이보다 먼저 막는다. 범인 기록은 계속 남긴다.
        _log_perm_request(s, payload, note="auto-allow")
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
    sd, ch = Path(str(s["stateDir"])), str(s["channelId"])
    if _turn_from_terminal(Path(str(payload.get("transcript_path") or "/nonexistent")), room_chans(s)):
        return None
    _log_perm_request(s, payload)
    _, label, what = tool_activity(tool, payload.get("tool_input") or {})
    token = uuid.uuid4().hex[:12]
    f, ans = sd / f"perm-{token}.json", sd / f"perm-{token}.answer"
    text = (f"🔐 **권한 요청** — `{tool}` {label}" + (f": {what}" if what else "")
            + f"\n-# {int(wait // 60) or 1}분 안에 안 누르면 터미널 권한 창으로 넘어가")
    dc = Discord(read_token(load_config()))
    _write_json(f, {"token": token, "msg": ""})      # 버튼보다 먼저 — 빨리 눌러도 '없는 요청'이 안 되게(리뷰 I3)
    msg, answer = "", ""
    import signal
    def _bye(*_: Any) -> None:
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _bye)          # 하네스가 훅을 끊어도 버튼·기록은 정리(리뷰 I2)
    except ValueError:
        pass                                          # 메인 스레드가 아니면(테스트) 생략
    try:
        try:
            msg = str(dc._req("POST", f"/channels/{ch}/messages", {
                "content": text, "allowed_mentions": {"parse": []},
                "components": [{"type": 1, "components": [
                    {"type": 2, "style": 3, "label": "허용", "custom_id": f"mperm:a:{ch}:{token}"},
                    {"type": 2, "style": 4, "label": "거부", "custom_id": f"mperm:d:{ch}:{token}"}]}]}).get("id") or "")
        except SessionError:
            return None
        _write_json(f, {"token": token, "msg": msg})
        end = start + wait                            # 훅 시작부터 — 느린 Discord 때문에 훅 제한을 넘지 않게(리뷰 I4)
        while time.time() < end:
            try:
                answer = ans.read_text().strip()
            except OSError:
                answer = ""
            if answer:
                break
            time.sleep(poll)
    finally:
        for x in (f, ans):
            try:
                x.unlink()
            except OSError:
                pass
        if msg:
            note = {"allow": "✅ 허용함", "deny": "⛔ 거부함"}.get(answer, "⌛ 넘어감 — 터미널에서 결정")
            try:
                dc._req("PATCH", f"/channels/{ch}/messages/{msg}", {"content": text.split("\n")[0] + f"\n-# {note}", "components": []})
            except SessionError:
                pass
    if answer == "allow":
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
    if answer == "deny":
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                       "decision": {"behavior": "deny", "message": "Discord 에서 거부함"}}}
    return None


QUESTION_WAIT = 21600.0              # 새 설정의 질문 훅 기다림(6시간) — 넘기면 선택창으로 물러난다
QUESTION_HOOK_DEFAULT_WAIT = 30.0    # --wait 없는 옛 설정(훅 제한 60초)에서 불렸을 때 — 파이썬 기동이 느려도 잘리기 전에 물러난다


def hook_question(payload: dict[str, Any], wait: float = QUESTION_HOOK_DEFAULT_WAIT,
                  poll: float = 1.0) -> "dict[str, Any] | None":
    """AskUserQuestion 이 뜨는 순간: 채널에 질문 카드를 올리고 Discord 답을 기다렸다가 allow + updatedInput.answers 로
    돌려준다 — 터미널 선택창이 아예 안 떠서 키 흉내가 필요 없다(형 2026-12-10 "매일 하나씩 생기면 버그냐", 2.1.340 실측).
    시간이 다 되면 None(선택창이 뜨고, 늦은 답은 예전처럼 키로 구동). 올리기 전에 글 검사(영어·오타 의심) — 걸리면
    올리지 않고 deny 를 돌려준다(형 2026-12-07 "오타 왜 자꾸 나냐")."""
    start = time.time()
    s = _session_from_env()
    if not s or s.get("kind") in CHAT_KINDS or payload.get("tool_name") != "AskUserQuestion":
        return None
    ti = payload.get("tool_input") or {}
    deny = _outgoing_guard("AskUserQuestion", ti, s)
    if deny:
        return deny
    import marina_discord_ask as ask
    sd, ch = Path(str(s["stateDir"])), str(s["channelId"])
    # 터미널에서 직접 친 턴이면 터미널 선택창이 맞다 — 카드만 올리고 기다리지 않는다(권한 버튼과 같은 규칙, 리뷰 I2)
    here = _turn_from_terminal(Path(str(payload.get("transcript_path") or "/nonexistent")), room_chans(s))
    if not ask.post_question(str(sd), ch, ti, started=start, hook_pid=None if here else os.getpid()) or here:
        return None
    st = ask._load(sd) or {}
    import signal
    def _bye(*_: Any) -> None:
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _bye)          # 하네스가 훅을 끊으면(Esc) 카드를 정리하고 나간다
    except ValueError:
        pass                                          # 메인 스레드가 아니면(테스트) 생략
    try:
        got = ask.wait_answers(sd, ch, str(st.get("msg") or ""), until=start + wait, poll=poll)
    except SystemExit:
        ask.done(sd, ch, "취소")
        raise
    if got is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": dict(ti, answers=got)}}


def hook_question_done(payload: dict[str, Any]) -> None:
    s = _session_from_env()
    if not s or payload.get("tool_name") != "AskUserQuestion":
        return
    _spawn_question_done(str(s["stateDir"]), str(s["channelId"]))     # 떼어 낸다 — Discord 왕복에 Claude 를 붙잡지 않게(리뷰 I7)


def _spawn_question_done(sdir: str, ch: str) -> None:
    ask = Path(__file__).resolve().with_name("marina_discord_ask.py")
    subprocess.Popen([sys.executable, str(ask), "done", sdir, ch],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _spawn_slash(tmux: str, cmd: str, mid: str) -> None:
    s = _session_from_env() or {}
    bot = Path(__file__).resolve().with_name("marina_discord_bot.py")
    subprocess.Popen([sys.executable, str(bot), "slash", tmux, cmd, str(s.get("channelId") or ""), mid],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


RESUME_TEXT = ("[마리나] 재시작 전에 받은 Discord 메시지에 답하지 못하고 끊겼어. "
               "바로 위 그 메시지에 이어서 답하고, 답은 Discord reply 로 보내 줘.")


def unanswered(transcript: Path) -> bool:
    """기록이 'Discord 로 받은 지시 → (답장 도구 없이) 끝' 으로 끝났나 — 재시작으로 턴이 끊긴 흔적."""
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
                pending = bool(_CHANNEL_TAG.search("\n".join(texts)))
        elif row.get("type") == "assistant" and isinstance(c, list):
            if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == _REPLY_TOOL for b in c):
                pending = False
    return pending


NUDGE_TEXT = ("[마리나] 방금 받은 Discord 메시지에 답장을 못 보내고 턴이 끝났어. "
              "도구가 그때 아직 안 붙어 있었을 수 있어 — 다시 해 보고, 답은 Discord reply 로 보내 줘. "
              "답할 글이 방 채널인지 스레드인지 헷갈리면 받은 글의 chat_id 를 확인하고 그 chat_id 로 보내.")
NUDGE_TRIES = 3

# 방 캐시(1시간) 손쓰기 — marina_discord_idle.Idler.keep_tick 이 치는 고정 문구. 훅은 이 머리말로 '사람이 한 말이 아님'을 안다.
KEEPALIVE_MARK = "[마리나 캐시 유지]"
KEEPALIVE_TEXT = KEEPALIVE_MARK + " 답하지 말고 '.' 만 출력해. 도구·Discord 도 쓰지 마."
COMPACT_KEEP_TEXT = ("/compact 지금 하던 일·형이 정한 것(원문)·건드린 파일 경로·확인한 숫자와 검증 상태·다음 할 일·막힌 것은 빠짐없이 남기고, "
                     "끝난 탐색 과정과 도구 출력은 줄여라.")
# 자동 /compact 직전에 한 턴 — 압축이 사실을 요약에 묻어 잃지 않게 메모리에 먼저 저장시킨다(memory flush). 캐시 유지 글과 같은 머리말 = 사람 말이 아니다.
FLUSH_TEXT = (KEEPALIVE_MARK + " 곧 대화를 압축한다. 그 전에 이번 대화에서 오래 갈 것(형의 지시·선호, 결정, 진행 상황, 알아낸 절차)을 "
              "메모리 규칙대로 메모리 폴더에 저장하고(이미 있으면 그 파일을 고침), 형 지시는 docs/handoff/owner-decisions.md 와 대조해라. "
              "저장만 하고 Discord 엔 보내지 마라.")
# 컨텍스트가 차서 마리나가 압축을 친 방(HARD)에 압축이 끝난 뒤 한 번 치는 글 — 사람 글처럼 다룬다(일을 다시 시작하는 턴).
CONTINUE_TEXT = "[마리나] 압축 끝났어 — 압축 전에 하던 일을 진행 문서·요약 기준으로 이어서 진행해. 끝나면 Discord 로 보고."


def _keepalive_flag(sd: Path) -> Path:
    return sd / "keepalive-turn"


FLUSH_MAX_WAIT = 900.0            # 메모리 저장(flush) 턴을 친 뒤 이 안에 압축을 못 쳤으면 flush 표시를 버리고 평소 로직으로(idle.py 가 쓴다)
KEEPALIVE_FLAG_FRESH = FLUSH_MAX_WAIT + 300.0   # flush 턴은 길 수 있어 FLUSH_MAX_WAIT 보다 길어야 그 Stop 이 사람 활동(stopped-at)으로 새지 않는다. 표식이 이만큼 지나면 그 턴의 Stop 은 안 온 것 — 다음 Stop 은 정상 처리


def is_keep_prompt(text: str) -> bool:
    """마리나가 캐시 때문에 친 글(캐시 유지 글·컴팩트) — 사람이 한 말이 아니다."""
    return text.startswith(KEEPALIVE_MARK) or text == COMPACT_KEEP_TEXT


def unanswered_mid(transcript: Path, channel: Any) -> str:
    """답장 없이 남은 마지막 Discord 지시의 message_id — 없으면 "".
    `unanswered()` 와 달리 **태그 없는 글로 초기화되지 않는다** — 마리나가 넣은 깨우기·브리핑이
    user 기록으로 끼어들어도 그 지시는 여전히 답을 못 받은 상태다(리뷰 I2: 그래서 재시도가 1회로 죽었다)."""
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    pend: dict[str, str] = {}       # chat_id → 아직 답 없는 그 채널의 마지막 지시
    chans = _chans(channel)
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
            for m in _CHANNEL_TAG.finditer("\n".join(texts)):
                if m.group(1) in chans:
                    pend[m.group(1)] = m.group(2)
        elif row.get("type") == "assistant" and isinstance(c, list):
            for b in c:
                if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == _REPLY_TOOL):
                    continue
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                cid = str((inp or {}).get("chat_id") or "")
                if cid:
                    pend.pop(cid, None)      # 답한 채널만 — 스레드에 답했다고 방의 미답이 지워지면 안 된다
                else:
                    pend.clear()
    return list(pend.values())[-1] if pend else ""


def nudge_unanswered(rec: dict[str, Any], transcript: "Path | None") -> bool:
    """턴이 'Discord 지시 → 답장 없이 끝' 으로 끝났으면 그 지시를 한 번 더 깨운다.
    2026-10-16 #daeun: MCP(캘린더·Discord)가 아직 붙는 중이라 reply 도구가 없어 "붙는 대로 할게요" 하고
    턴이 끝났고, 아무도 다시 깨우지 않아 23분 뒤 다은이 재촉할 때까지 멈춰 있었다.
    **한 지시에 세 번까지** — 시계로 세지 않는다(깨운 글 자체가 기록에 끼어들어 시계식 상한은 1회로 죽었다, 리뷰 I2).
    다음 지시가 오면 그 id 로 다시 세 번. 재시작 이어받기가 방금 글을 넣었으면 비켜 준다(두 글이 겹치지 않게)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    mod = agent_mod(rec)
    if (rec.get("kind") not in CHAT_KINDS and not mod) or not rec.get("tmux") or not transcript:
        return False
    if mod:
        if not hasattr(mod, "unanswered_mid"):      # 제미나이는 아직 답했는지 가릴 길이 없다(T3b) — 건드리지 않는다
            return False
        mid = mod.unanswered_mid(rec, transcript)      # 코덱스는 reply 도구 호출 대신 replied.json 으로 답했는지 본다
    else:
        mid = unanswered_mid(transcript, room_chans(rec))
    if not mid:
        return False
    try:
        if time.time() - float((sd / "resume-at").read_text()) < 60:
            return False                 # 재시작 이어받기(RESUME_TEXT)가 막 들어갔다
    except (OSError, ValueError):
        pass
    try:
        st = json.loads((sd / "nudge.json").read_text(encoding="utf-8"))
        was, tries = str(st.get("mid") or ""), int(st.get("tries") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        was, tries = "", 0
    tries = tries + 1 if was == mid else 1
    if tries > NUDGE_TRIES:
        return False
    _write_json(sd / "nudge.json", {"mid": mid, "tries": tries})
    import marina_discord_bot as mb
    mb._spawn_type(str(rec["tmux"]), NUDGE_TEXT, str(rec.get("channelId") or ""), "")
    return True


def resume_unanswered(rec: dict[str, Any]) -> None:
    """턴 도중(받은 순간 뒤·턴 끝 전)에 끊긴 지 1시간 안이고, 기록이 답장 없이 끝났을 때만 이어받기를 건다(리뷰 I2).
    한 번 걸면 10분 안엔 다시 안 건다 — 연달아 재시작해도 두 번 입력되지 않게(리뷰 I3)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    def num(name: str) -> float:
        try:
            return float((sd / name).read_text())
        except (OSError, ValueError):
            return 0.0
    turn = num("turn-at")
    if not (turn > num("stopped-at") and time.time() - turn < 3600) or time.time() - num("resume-at") < 600:
        return
    sid = str(rec.get("sessionId") or "")
    mod = agent_mod(rec)
    if mod:
        if not hasattr(mod, "unanswered_mid"):      # 제미나이는 아직 답했는지 가릴 길이 없다(T3b)
            return
        tr = mod.rollout_of(rec)
    else:
        tr = find_transcript(sid) if sid else None
    if not tr or not (mod.unanswered_mid(rec, tr) if mod else unanswered(tr)) or not rec.get("tmux"):
        return
    (sd / "resume-at").write_text(f"{time.time()}\n")
    import marina_discord_bot as mb
    mb._spawn_type(str(rec["tmux"]), RESUME_TEXT, str(rec.get("channelId") or ""), "")


GIT_SYNC_NOTES = {
    "rebased": "[마리나] 쉬는 동안 {base} 으로 rebase 함({n}커밋)",
    "dirty": "[마리나] {base} 이 {n}커밋 앞섬, 커밋 안 한 변경이 있어 rebase 안 함 — 필요하면 직접",
    "busy": "[마리나] {base} 이 {n}커밋 앞섬, 진행 중인 git 작업(rebase·merge 등)이 있어 rebase 안 함 — 필요하면 직접",
    "pushed": "[마리나] {base} 이 {n}커밋 앞섬, 이미 push 한 브랜치라 rebase 안 함 — 필요하면 직접",
    "derived": "[마리나] {base} 이 {n}커밋 앞섬, 이 브랜치에서 갈라진 브랜치·워크트리(서브에이전트 등)가 있어 rebase 안 함 — 필요하면 직접",
    "conflict": "[마리나] {base} 이 {n}커밋 앞섬, rebase 하면 충돌 예상이라 안 건드림 — 필요하면 직접 rebase",
    "gpg": "[마리나] {base} 이 {n}커밋 앞섬, 커밋 서명 설정이 켜져 있어 자동 rebase 안 함 — 필요하면 직접",
    "submodule": "[마리나] {base} 이 {n}커밋 앞섬, .gitmodules(서브모듈)가 있어 자동 rebase 안 함 — 필요하면 직접",
    "ignored": "[마리나] {base} 이 {n}커밋 앞섬, origin 쪽 변경이 로컬 ignored 파일과 겹쳐 rebase 안 함 — 필요하면 직접",
}


def take_git_sync_note(sd: Path) -> str:
    """쉬는 동안 방 브랜치를 origin 에 맞춘 기록(git-sync.json, marina_discord_idle.sync_to_origin)을 한 줄로 바꾸고 지운다. 없으면 빈 문자열."""
    p = sd / "git-sync.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        p.unlink()
        return GIT_SYNC_NOTES[str(d.get("why") or d["state"])].format(base=d.get("base") or "origin/main", n=d.get("n") or 0)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return ""


def hook_prompt(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """사람의 입력이면 쉬는 동안 한 일(git 맞춤)을 추가 컨텍스트 한 줄로 알린다. 나머지는 _hook_prompt."""
    blocked = _mention_gate(payload) or _renew_gate(payload)
    if blocked:
        return blocked
    out = _hook_prompt(payload)
    if is_keep_prompt(str(payload.get("prompt") or "")):
        return out
    s = _session_from_env()
    note = take_git_sync_note(Path(str(s["stateDir"]))) if s and s.get("stateDir") else ""
    if not note:
        return out
    hso = (out or {}).get("hookSpecificOutput") or {"hookEventName": "UserPromptSubmit"}
    hso["additionalContext"] = note + ("\n" + hso["additionalContext"] if hso.get("additionalContext") else "")
    return {"hookSpecificOutput": hso}


def _mention_gate(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """멘션 봇(@클로드·@코덱스·@제미나이)을 맨 앞에 부른 Discord 글은 방이 받지 않는다 — 그 봇이 답한다(형 2026-12-03).
    채팅·비서 방도 같다(그 방에선 봇이 디스크를 못 보게 돌린다)."""
    s = _session_from_env()
    if not s:
        return None
    import marina_mention
    why = marina_mention.gate(str(payload.get("prompt") or ""))
    return {"decision": "block", "reason": why} if why else None


def session_per_task_on(rec: dict[str, Any]) -> bool:
    """지시 하나 = 세션 하나 스위치 — ~/.marina/session-per-task.json 의 {"rooms": ["프로젝트/작업", …]}(또는 "*")에 든 방만 켜진다.
    파일이 없거나 못 읽으면 꺼짐(= 지금처럼 같은 세션)."""
    try:
        rooms = json.loads((marina_home() / "session-per-task.json").read_text(encoding="utf-8")).get("rooms")
        return isinstance(rooms, list) and ("*" in rooms or f"{rec.get('project')}/{rec.get('task')}" in rooms)
    except (OSError, ValueError, AttributeError):
        return False


def _renew_gate(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """채널의 새 글(지시)이면 이 세션은 글을 받지 않고(block) 마리나가 새 세션을 띄워 넘긴다(지시 하나 = 세션 하나).
    판정·갈아타기는 marina_discord_wake 가 맡는다 — 판정 정보를 못 읽거나 예외면 지금처럼 이 세션이 받는다(회귀 0)."""
    prompt = str(payload.get("prompt") or "")
    s = _session_from_env()
    if not s or not s.get("stateDir") or s.get("kind") or agent_mod(s) or "<channel " not in prompt or is_keep_prompt(prompt):
        return None
    if not session_per_task_on(s) or not any(m.group(1) == str(s.get("channelId")) for m in _CHANNEL_TAG.finditer(prompt)) or slash_command(prompt, str(s["channelId"])):
        return None                       # 방 채널 글이 없거나 슬래시 — 판정 모듈을 불러오지 않는다(훅마다 import 비용)
    try:
        import marina_discord_wake as mw
        return mw.hook_gate(s, prompt)
    except Exception:
        return None


def _hook_prompt(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """받은 순간: Discord 로 온 '/compact' 는 마리나가 세션이 쉬는 순간 입력창에 직접 친다. Claude 에겐 짧게 답만 하라고."""
    _ensure_daemon_quiet()          # 지시를 받는 순간 봇이 있어야 🛑·typing 이 된다(리뷰 I3)
    s = _session_from_env()
    if s and s.get("stateDir") and is_keep_prompt(str(payload.get("prompt") or "")):
        if str(payload.get("prompt")).startswith(KEEPALIVE_MARK):
            try:                                  # 캐시 유지 글 — 사람이 말한 것이 아니다: turn-at 을 안 쓰고, 이 턴의 끝도 stopped-at 을 안 쓰게 시각과 함께 표시
                _keepalive_flag(Path(str(s["stateDir"]))).write_text(f"{time.time()}\n")
            except OSError:
                pass
        return None
    if s and s.get("stateDir"):                   # 턴 시작 — 안전 재시작은 턴 끝(stopped-at)까지 기다린다
        try:
            _keepalive_flag(Path(str(s["stateDir"]))).unlink()
        except OSError:
            pass
        try:
            (Path(str(s["stateDir"])) / "turn-at").write_text(f"{time.time()}\n")
        except OSError:
            pass
    if not s or s.get("kind") in CHAT_KINDS or agent_mod(s):      # 채팅방(여자친구)엔 세션 명령을 열지 않는다 · 코덱스·제미나이 방은 슬래시 없음(1차 비목표)
        return None
    hit = slash_command(str(payload.get("prompt") or ""), str(s["channelId"]))
    if not hit:
        return None
    mid, cmd = hit
    _spawn_slash(str(s.get("tmux") or ""), cmd, mid)      # 먼저 — 반응은 대기자가 단다(훅 시간 초과에 안 묶이게, 리뷰 I5)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext":
            f"[마리나] 이 {cmd} 는 마리나가 이번 턴이 끝나는 대로 입력창에 직접 실행한다. "
            f"진행 표시(🗜️·⚙️ → ✅)도 마리나가 하니 답장도 도구도 쓰지 말고 바로 턴을 끝내라."}}


def _drop_ack_reaction(path: Path) -> None:
    """예전에 만든 상태 폴더: 도착 👀 를 끈다(실제로 받은 것만 표시, 형 결정)."""
    try:
        acc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(acc, dict) and acc.pop("ackReaction", None) is not None:
        path.write_text(json.dumps(acc, ensure_ascii=False) + "\n", encoding="utf-8")


_PLUGIN_KEYS = ("marina-discord@", "marina@")    # 분리 D: discord 는 자기 플러그인(marina-discord), 옛 설치(marina)도 허용


def _shim_choice(plugins: dict[str, Any]) -> str:
    """느린 입구가 고를 marina_session.py — 키 marina-discord@ → marina@, user 범위·최근 것, 파일이 있는 첫 설치본(입구 셸과 같은 규칙)."""
    for pre in _PLUGIN_KEYS:
        for k in [k for k in plugins if str(k).startswith(pre)]:
            es = [e for e in plugins[k] if isinstance(e, dict)] if isinstance(plugins[k], list) else []
            es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
            for e in es[:1]:
                f = os.path.join(str(e.get("installPath") or ""), "scripts", "marina_session.py")
                if os.path.isfile(f):
                    return str(Path(f).resolve())
    return ""


def _hook_entry(fast: bool = False) -> list[str]:
    """세션이 부를 마리나 명령의 머리. 계약: hook-* 하위명령 이름·인자는 하위 호환으로만 바꾼다 — 떠 있는 세션의 옛 설정이
    새 코드를 부른다(리뷰 I7). 설치본에서 돌면 고정 입구(~/.marina/bin/marina-session-hook) — 입구가 부를 때마다
    설치 목록에서 지금 깔린 마리나를 찾으므로 새 버전을 깔면 떠 있는 세션도 재시작 없이 새 코드를 쓴다(형 요청: 재시작 걱정 줄이기).
    설치본이 아닌 곳(작업 트리·테스트)에서 돌면 예전처럼 직접 경로."""
    me = Path(__file__).resolve()
    home = Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")
    plist = home / "plugins" / "installed_plugins.json"
    try:
        plugins = json.loads(plist.read_text(encoding="utf-8")).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        plugins = {}
    key = ""
    for k, entries in plugins.items():
        for e in entries if isinstance(entries, list) else []:
            ip = Path(str(e.get("installPath") or "/nonexistent")).resolve() if isinstance(e, dict) else None
            if str(k).startswith(_PLUGIN_KEYS) and ip and str(me).startswith(str(ip) + os.sep):
                key = str(k)
    if not key:
        return [sys.executable, str(me)]
    shim = marina_home() / "bin" / "marina-session-hook"
    body = f"""#!/bin/sh
# 마리나 세션 훅 입구 — 부를 때마다 설치 목록에서 지금 깔린 마리나를 찾아 실행한다(새 버전 = 재시작 없이 적용).
# 이 파일 본문은 배포마다 바뀌면 안 된다(LaunchAgent 가 실행하는 파일 — 바뀌면 macOS 가 "백그라운드 항목이 추가됨" 알림을 띄운다).
# 바뀌는 값(마지막 폴백 파이썬·설치 경로)은 옆 파일 marina-session-hook.path 에: 1행 = 파이썬, 2행 = marina_session.py
FB_PY=""; FB_TARGET=""
if [ -f "$0.path" ]; then {{ IFS= read -r FB_PY; IFS= read -r FB_TARGET; }} < "$0.path"; fi
# 파이썬은 쓴 프로세스 것이 아니라 흔한 고정 경로부터(세션마다 다른 venv 가 공유 입구를 바꾸지 않게, 리뷰 I5)
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3 "$FB_PY"; do
  [ -n "$c" ] && [ -x "$c" ] && PY="$c" && break
done
# 같은 이름 설치가 여럿이면 user 범위·가장 최근 것(리뷰 I6). 키는 marina-discord@ → marina@ 순으로, 파일이 있는 첫 설치본
# (분리 D: marina 를 먼저 업데이트하면 새 marina@ 엔 이 파일이 없다 — 키 하나에 묶이면 옛 코드로 되돌아간다)
target=$("$PY" -c 'import json,os,sys
try:
    d=json.load(open(sys.argv[1]))["plugins"]
    for pre in ("marina-discord@", "marina@"):
        for k in [k for k in d if k.startswith(pre)]:
            es=[e for e in d[k] if isinstance(e, dict)]
            es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
            for e in es[:1]:
                f=os.path.join(e["installPath"], "scripts", "marina_session.py")
                if os.path.isfile(f):
                    print(f); sys.exit(0)
except Exception:
    pass' {shlex.quote(str(plist))} 2>/dev/null)
[ -n "$target" ] || target="$FB_TARGET"
if [ -n "${{MARINA_SHIM_WHICH:-}}" ]; then echo "$target"; exit 0; fi
[ -n "$target" ] || exit 0     # 설치 목록도 폴백 경로도 비었다 — 빈 인자로 python 을 돌리지 않는다
exec "$PY" "$target" "$@"
"""
    side = shim.with_name(shim.name + ".path")
    try:
        shim.parent.mkdir(parents=True, exist_ok=True)
        if not shim.is_file() or shim.read_text() != body:
            tmp = shim.with_name(f"{shim.name}.{os.getpid()}.tmp")
            tmp.write_text(body)
            os.chmod(tmp, 0o755)
            os.replace(tmp, shim)
        side_body = f"{sys.executable}\n{me}\n"
        # 빠른 입구가 이 파일을 바로 쓰므로 지금 깔린 최신 설치본만 적는다 — 옛 설치본에서 도는 프로세스가 되돌리지 않게
        if _shim_choice(plugins) == str(me) and (not side.is_file() or side.read_text() != side_body):      # 같으면 쓰지 않는다(cmp)
            tmp = side.with_name(f"{side.name}.{os.getpid()}.tmp")
            tmp.write_text(side_body)
            os.replace(tmp, side)
    except OSError:
        return [sys.executable, str(me)]
    if not fast:
        return [str(shim)]
    quick = shim.with_name("marina-hook")
    try:
        if not quick.is_file() or quick.read_text() != _FAST_HOOK_BODY:
            tmp = quick.with_name(f"{quick.name}.{os.getpid()}.tmp")
            tmp.write_text(_FAST_HOOK_BODY)
            os.chmod(tmp, 0o755)
            os.replace(tmp, quick)
    except OSError:
        return [str(shim)]
    return [str(quick)]


# 훅 전용 빠른 입구(2026-11-09 점검) — 느린 입구는 부를 때마다 python 을 한 번 더 띄워 설치 목록을 읽는다(도구 호출마다 ~30ms × 여러 훅).
# 이쪽은 설치본 마리나가 돌 때마다 적어 두는 .path(파이썬·marina_session.py)를 바로 쓰고, 그 파일이 사라졌으면 느린 입구로 넘긴다.
# 배포(데몬 재시작)가 .path 를 새 설치본으로 고친다(데몬 기동 때 _hook_entry 를 부른다). LaunchAgent 가 부르는 파일이 아니라 본문이 바뀌어도 알림이 없다.
_FAST_HOOK_BODY = """#!/bin/sh
# 마리나 훅 빠른 입구 — 옆 파일 marina-session-hook.path 의 경로를 바로 쓴다. 없거나 사라졌으면 느린 입구(marina-session-hook)로.
D=$(dirname "$0")
if [ -f "$D/marina-session-hook.path" ]; then
  { IFS= read -r FB; IFS= read -r T; } < "$D/marina-session-hook.path"
  # 파이썬은 느린 입구와 같은 순서 — 흔한 고정 경로부터, 적힌 것(쓴 프로세스의 venv 일 수 있다)은 마지막(리뷰 I5)
  PY=""
  # CLT 파이썬을 /usr/bin 보다 먼저 — /usr/bin/python3 는 xcode-select 를 따라가는 껍데기라 Xcode 라이선스가 풀리면(업데이트) 모든 훅이 죽었다(2026-11-09)
  for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Developer/CommandLineTools/usr/bin/python3 /usr/bin/python3 "$FB"; do
    [ -n "$c" ] && [ -x "$c" ] && PY="$c" && break
  done
  if [ -n "$PY" ] && [ -n "$T" ] && [ -f "$T" ]; then exec "$PY" "$T" "$@"; fi
fi
exec "$D/marina-session-hook" "$@"
"""


# 개발 방이 '다음엔 …할게' 하고 턴을 끝내 그대로 서는 것(2026-11-09 story-chat 방이 1시간 멈춤)을 Claude Code 공식 prompt 훅으로 잡는다.
# 작은 모델이 마지막 답만 보고 판정 — 큰 방 문맥을 다시 읽지 않는다. stop_hook_active 면 통과(한 턴에 한 번만 되돌린다).
# Claude Code 는 이 글을 '멈춰도 되는 조건'으로 감싸 묻는다(ok=true → 멈춤 허용) — 이중 부정으로 쓰면 작은 모델이 뒤집는다(실측 2026-11-09).
STOP_CHECK_PROMPT = """The agent is allowed to stop. This condition is MET if ANY of these is true, and NOT met only if none is:
(a) stop_hook_active is true;
(b) the agent's last message does not announce further work the agent itself is about to do (phrases like "Next I'll…", "Now I will…", "다음엔 …할게", "이제 …하겠다", or a plan whose remaining steps it owns);
(c) the last message asks the user or another room a question, or says it is waiting for a person's / another room's answer or approval, or for a running background job or agent to finish;
(d) the last message reports the work as done, blocked, or failed.
Hook input JSON (last_assistant_message is the agent's last message): $ARGUMENTS
When NOT met, give this reason: "방금 말한 다음 할 일이 남아 있다 — 턴을 끝내지 말고 지금 이어서 해라. 형이나 다른 방의 답이 필요하면 그걸 묻고 끝내라." """


# 서브에이전트가 자기 빌드·테스트를 백그라운드로 걸어 두고 '끝나면 이어가겠다' 하고 끝내면 다시 안 깨어난다(2026-11-09 homeserver ads-kt 가
# 네이티브 빌드를 걸고 쉬어 4시간 멈춤 — 지침에 금지가 있어도 지키지 않았다). 자기가 부른 에이전트를 기다리는 건 완료 알림이 깨우니 통과(2026-11-10 실측).
SUBAGENT_STOP_CHECK_PROMPT = """The subagent is allowed to stop. This condition is MET if ANY of these is true, and NOT met only if none is:
(a) stop_hook_active is true;
(b) the subagent's last message does not say that a build, test, script, shell command or other job it started itself is still running and that it will check, wait or continue later;
(c) the last message already contains that job's result (pass/fail, numbers, error), or reports the task as done, blocked or failed;
(d) the only things it is waiting for are other agents it launched (their completion wakes it up), not its own commands.
Hook input JSON (last_assistant_message is the subagent's last message; background_tasks lists in-flight background work): $ARGUMENTS
When NOT met, give this reason: "네가 건 작업이 아직 돈다고 하고 끝내려 했다 — 서브에이전트는 끝내면 다시 깨어나지 않는다. 지금 그 작업이 끝날 때까지 기다려(상태를 다시 확인) 결과까지 정리한 뒤 끝내라." """


def write_settings(sdir: Path, chat_root: Path | None = None, lobby: bool = False, room: str = "") -> Path:
    """채널 세션 전용 설정(--settings). 사용자 설정과 합쳐진다.
    Stop 훅 = 턴이 끝나면 진행 표시를 뗀다. enabledPlugins = 사용자 범위에서 플러그인을 꺼도 이 세션에서만 켜지게."""
    # 버전 캐시 경로가 지워지면 exit 2 가 claude 종료를 막는다 → 실패해도 0(최종 리뷰 I2). start 가 다시 쓴다.
    cmd = shlex.join(_hook_entry(fast=True) + ["hook-stop"]) + " || true"
    settings = {"enabledPlugins": {"discord@claude-plugins-official": True},
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": cmd, "timeout": 15}]}]}}
    if chat_root is not None:
        # 플러그인은 첨부 경로에서 자기 상태 폴더만 막는다 — 폴더 밖 파일은 훅으로 막는다(실측).
        guard = shlex.join(_hook_entry(fast=True) + ["hook-chat-guard",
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
            settings["permissions"]["allow"] += [f"mcp__{n}__*" for n in room_mcp_servers(chat_root)]
        settings["hooks"]["PreToolUse"] = [{"matcher": f"{_REPLY_TOOL}|WebFetch|Write|Edit|Read|Glob|Grep",
                                            "hooks": [{"type": "command", "command": guard, "timeout": 15}]}]
    # 작업 중 표시: 도구를 쓸 때마다 채널에 '입력 중…'(8초에 한 번) — 👀 만으론 진행 여부를 알 수 없다(형 요청)
    typing = shlex.join(_hook_entry(fast=True) + ["hook-typing"]) + " || true"
    settings["hooks"].setdefault("PreToolUse", []).append(       # 첨부 가드(있으면) 뒤에 붙인다 — 가드를 덮지 않게
        {"matcher": "*", "hooks": [{"type": "command", "command": typing, "timeout": 10}]})
    # 받은 순간 👀 — 플러그인은 도착만 해도 👀 를 달아 안 읽은 걸 읽은 것처럼 보였다(형 결정: 실제로 받은 것만)
    prompt_hook = shlex.join(_hook_entry(fast=True) + ["hook-prompt"]) + " || true"
    settings["hooks"]["UserPromptSubmit"] = [{"hooks": [{"type": "command", "command": typing, "timeout": 10},
                                                        {"type": "command", "command": prompt_hook, "timeout": 10}]}]
    if chat_root is None:
        # 질문 버튼(봇 3단계): 질문이 뜨면 채널에 올리고 Discord 답을 기다려 훅이 직접 넣는다. 어디서든 답하면 정리한다
        q_hook = shlex.join(_hook_entry(fast=True) + ["hook-question", "--wait", str(int(QUESTION_WAIT))]) + " || true"
        qd_hook = shlex.join(_hook_entry(fast=True) + ["hook-question-done"]) + " || true"
        settings["hooks"]["PreToolUse"].append({"matcher": "AskUserQuestion",
                                                "hooks": [{"type": "command", "command": q_hook, "timeout": int(QUESTION_WAIT) + 60}]})   # 훅이 Discord 답을 기다린다 — 제한은 기다림보다 넉넉히
        settings["hooks"].setdefault("PostToolUse", []).append(
            {"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": qd_hook, "timeout": 15}]})
        # 권한 승인 버튼(봇 4): 채널에서 누를 때까지 기다린다 — 훅 제한은 기다림보다 넉넉히
        p_hook = shlex.join(_hook_entry(fast=True) + ["hook-permission"]) + " || true"
        settings["hooks"]["PermissionRequest"] = [{"hooks": [{"type": "command", "command": p_hook,
                                                              "timeout": int(PERM_WAIT) + 30}]}]
    # 변수 경로 rm 은 실행 전에 돌려보낸다 — 우회 모드에서도 뜨는 확인 창을 미리 없앤다(서브에이전트 포함)
    rm_hook = shlex.join(_hook_entry(fast=True) + ["hook-rm-guard"]) + " || true"
    settings["hooks"]["PreToolUse"].append({"matcher": "Bash",
                                            "hooks": [{"type": "command", "command": rm_hook, "timeout": 10}]})
    # 답장 = 끝 표시: reply_to 가 빠지면 훅이 채운다(규칙만으론 잊는다, 실사용)
    reply_hook = shlex.join(_hook_entry(fast=True) + ["hook-reply-to"]) + " || true"
    settings["hooks"]["PreToolUse"].append({"matcher": _REPLY_TOOL,
                                            "hooks": [{"type": "command", "command": reply_hook, "timeout": 10}]})
    # 답이 나가면 그 지시의 포럼 글을 완료로 — 답 본문을 글에 복사하고 닫는다(Discord 왕복이라 넉넉한 제한)
    done_hook = shlex.join(_hook_entry(fast=True) + ["hook-reply-done"]) + " || true"
    settings["hooks"].setdefault("PostToolUse", []).append(
        {"matcher": _REPLY_TOOL, "hooks": [{"type": "command", "command": done_hook, "timeout": 20}]})
    if chat_root is None:
        settings["hooks"]["Stop"].append({"hooks": [{"type": "prompt", "prompt": STOP_CHECK_PROMPT, "timeout": 30}]})
        settings["hooks"]["SubagentStop"] = [{"hooks": [{"type": "prompt", "prompt": SUBAGENT_STOP_CHECK_PROMPT, "timeout": 30}]}]
        # 개발 세션: share_file 만 더한다(권한 모드는 형 설정 그대로 — 이 도구만 허용 목록에)
        settings["permissions"] = {"allow": ["mcp__marina__share_file", "mcp__marina__progress", "mcp__marina__ask_terminal"]}
        entry = _hook_entry(fast=True)
        mcp = {"mcpServers": {"marina": {"command": entry[0], "args": entry[1:] + ["mcp-chat"]}}}
        (sdir / "mcp.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if chat_root is not None:
        entry = _hook_entry(fast=True)
        mcp = {"mcpServers": {"marina": {"command": entry[0], "args": entry[1:] + ["mcp-lobby" if lobby else "mcp-chat"]}}}
        (sdir / "mcp.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    f = sdir / "settings.json"
    f.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return f


_CHAT_CONFIG_NAMES = (".mcp.json", "claude.md", "claude.local.md")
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


def chat_guard(root: Path, inbox: Path, payload: dict[str, Any], room: str = "") -> dict[str, Any] | None:
    """채팅 세션 PreToolUse. 답장 첨부는 채팅 폴더·받은 첨부(inbox) 안 절대 경로만,
    웹 읽기는 공인 주소만, 남의 방 폴더(rooms/<다른 id>/)는 읽기·검색·쓰기·첨부 모두 거절. 거절이면 결정을 돌려준다.
    한계: Glob/Grep 은 작업 폴더 맨 위를 통째로 훑는 호출(패턴이 첫 칸부터 와일드카드이거나 Grep path 가 맨 위)을 거절하는 방식이라,
    이 방 폴더를 path 로 정하면 되지만 맨 위 파일만 검색하는 것도 막힌다."""
    ti = payload.get("tool_input") or {}
    tool = payload.get("tool_name")
    if tool in ("Write", "Edit", "Read"):
        fp = str(ti.get("file_path") or "")
        if tool != "Read":
            # deny 규칙은 대소문자(APFS 는 구분 안 함)·하위 폴더를 놓친다 — 경로 구성요소로 본다(리뷰 I-b)
            parts = [x.casefold() for x in Path(fp).parts]
            if ".claude" in parts or (parts and parts[-1] in _CHAT_CONFIG_NAMES):
                return _deny(f"설정 파일은 만들거나 고칠 수 없어: {ti.get('file_path')}")
        if tool != "Read" and fp:
            # 두 번째 자물쇠 — 쓰기는 작업 폴더·받은 첨부(inbox) 안만. 실제 차단은 --restricted 몫이지만 가드도 폴더 밖 경로를 본다
            # (예: ~/.marina/brief.json 에 지시를 심어 예약 브리핑으로 재생시키는 길). 상대 경로는 작업 폴더 기준.
            abs_fp = fp if os.path.isabs(fp) else os.path.join(str(root), fp)
            if not _inside(abs_fp, [os.path.realpath(str(root)), os.path.realpath(str(inbox))]):
                return _deny(f"채팅 폴더 밖에는 쓸 수 없어: {ti.get('file_path')}")
        why = _room_violation(_rooms_segments(root, fp) if fp else None, room, False)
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
        if not isinstance(f, str) or not os.path.isabs(f) or not _inside(f, bases):
            return _deny(f"채팅 폴더 밖 파일은 보낼 수 없어: {f}")
        why = _room_violation(_rooms_segments(root, f), room, False)
        if why:
            return _deny(why)
    return None


def claude_json_path() -> Path:
    return Path(os.environ.get("MARINA_CLAUDE_JSON") or "~/.claude.json").expanduser()


def ensure_trusted(folder: Path) -> None:
    """새 폴더는 신뢰 확인창에서 멈추고 그동안 플러그인이 안 뜬다(실측). 하위 폴더는 상위 신뢰를 물려받는다."""
    p = Path(os.path.realpath(str(claude_json_path())))     # dotfiles 심링크를 일반 파일로 바꾸지 않게
    key = os.path.realpath(str(folder))                     # claude 는 실제 경로로 찾는다
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SessionError(f"{p} 를 읽지 못했어 — claude 를 한 번 실행해 로그인했는지 확인해")
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        raise SessionError(f"{p} 형식이 예상과 달라(projects 없음) — claude 를 한 번 실행한 뒤 다시 해")
    entry = projects.setdefault(key, {})
    if not isinstance(entry, dict):
        raise SessionError(f"{p} 의 {key} 항목 형식이 예상과 달라")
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


def chat_home() -> Path:
    return marina_home() / "chat"


def chat_project_items() -> "list[dict[str, Any]] | None":
    """projects.json 에서 "profile": "chat" 을 단 항목들. 읽지 못하면 None — 호출자가 방향을 정한다."""
    try:
        data = json.loads((marina_home() / "projects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = data.get("projects") if isinstance(data, dict) else None
    return [i for i in items or [] if isinstance(i, dict) and i.get("profile") == "chat"]


def is_chat_project(project: str) -> bool:
    """채팅 프로젝트 = 기본 'chat', 또는 projects.json 항목에 "profile": "chat" 을 단 것(비서 방 등)."""
    if project == CHAT_PROJECT:
        return True
    return any(str(i.get("id")) == project for i in chat_project_items() or [])


def chat_folder(project: str) -> Path:
    """이 채팅 프로젝트의 방 폴더. 기본 'chat' 은 ~/.marina/chat, 그 밖은 projects.json 의 root 다 —
    방마다 쌓인 결과물과 방에 둔 도구(.mcp.json)를 섞지 않으려고 프로젝트로 가른다.
    .git 이 있는 root(코드 레포)는 거절한다 — profile 한 줄로 레포 전체가 dontAsk 세션의 쓰기 범위가 되지 않게."""
    if project == CHAT_PROJECT:
        return chat_home()
    root = project_root(project)
    if (root / ".git").exists():
        raise SessionError(f"{project} 의 root 는 git 레포라 채팅 방 폴더로 쓸 수 없어 — 대화 전용 폴더를 따로 지정해: {root}")
    return root


def chat_roots() -> "list[str] | None":
    """모든 채팅 프로젝트의 방 폴더(realpath). /view 가 방 간 자료 유출을 막는 기준이다.
    projects.json 을 못 읽으면 **None** — 호출자는 막는 쪽으로 가야 한다. 이 가드는 싣는 것을
    제한하기만 하므로 과하게 막혀도 안전하고, 덜 막히면 남의 방 사진이 공개 링크로 샌다."""
    items = chat_project_items()
    if items is None:
        return None
    out = [os.path.realpath(str(chat_home()))]
    for i in items:
        if i.get("root"):
            out.append(os.path.realpath(os.path.expanduser(str(i["root"]))))
    # 만들어진 방의 기록도 합친다 — 기준이 '지금의 projects.json' 뿐이면, 나중에 root 를 옮기거나
    # "profile": "chat" 한 줄을 지우는 것만으로 이미 있는 방의 공개 링크 가드가 조용히 풀린다
    for sess in load_sessions():
        if sess.get("kind") in CHAT_KINDS and sess.get("root"):
            out.append(os.path.realpath(str(sess["root"])))
    return out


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


def room_mcp_servers(room_dir: "Path | None") -> list[str]:
    """방 .mcp.json 이 선언한 서버 이름들. 깨진 파일은 조용히 무시한다 — 방 기동을 막지 않으려고."""
    # marina 는 세션 것이 진짜다 — 방이 같은 이름을 쓰면 승인까지 물려받으므로 뺀다(선언 자체는 chat_argv 가 거절)
    return [n for n in _room_mcp_names(room_dir) if n != "marina"]


ACCOUNT_STATE_MAX_AGE = 900.0      # 봇이 30초마다 적는다 — 15분 넘게 낡았으면 봇이 죽은 것, 안 믿는다


def _account_free_at() -> dict[str, float]:
    """봇이 적은 계정별 '다시 쓸 수 있는 때'(바닥 아니면 0). 없거나 낡았으면 빈 dict."""
    try:
        d = json.loads((accounts_dir() / "state.json").read_text(encoding="utf-8"))
        if time.time() - float(d.get("at") or 0) > ACCOUNT_STATE_MAX_AGE:
            return {}
        return {str(k): float(v or 0) for k, v in (d.get("freeAt") or {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def launch_account(sdir: Path, base: str) -> str:
    """띄울 계정 — base 가 사용량 바닥이고 다른 계정에 여유가 있으면 그쪽으로 바꿔 방에 적는다(형 2026-11-12 상호보완:
    한도로 멈췄다 쉬어 내려간 방이 깨면 또 같은 계정으로 떠 같은 자리에 멈췄다)."""
    free_at, now = _account_free_at(), time.time()
    def gone(n: str) -> bool:
        return free_at.get(n, 0.0) > now
    if not gone(base):
        return base
    for n in failover_order(base):
        if not gone(n):
            try:
                fallback_account(sdir, n)
            except (OSError, SessionError):
                pass
            return n
    return base


def session_env(sdir: Path, chat: bool = False) -> dict[str, str]:
    """claude 는 깨끗한 env 로 뜨므로, 훅·알림이 마리나 상태를 찾을 변수를 넣어 준다.
    방 계정이 토큰 계정이면 토큰 **파일 경로**만 넣는다 — tmux_start 의 셸이 읽어 CLAUDE_CODE_OAUTH_TOKEN 으로 넘긴다.
    chat=True(채팅방·로비): 전체 기본 계정은 안 따라가고 방·프로젝트에 콕 집은 계정만 — 형이 바꾸는 기본 계정이 비서 방까지
    옮기지 않게(2026-11-12 비서 방은 프로젝트 계정 b 를 따르게)."""
    env = {"DISCORD_STATE_DIR": str(sdir), "MARINA_HOME": str(marina_home())}
    for k in ("MARINA_DISCORD_API", "MARINA_CHANNELS_DIR"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if chat:
        base = (_read_name(Path(sdir) / "account") or _last_account(Path(sdir))
                or project_account(_project_of(Path(sdir))) or ACCOUNT_DEFAULT)
    else:
        base = account_of(sdir)
    tok = account_token_file(launch_account(Path(sdir), base))
    if tok is not None:
        env[ACCOUNT_TOKEN_ENV] = str(tok)
    return env


# ── 구독 계정(2026-10-18) — 'a' = 키체인 로그인, 그 밖 = accounts/<이름>.token(claude setup-token). 설정 폴더는 하나 ──
ACCOUNT_DEFAULT = "a"
ACCOUNT_TOKEN_ENV = "MARINA_ACCOUNT_TOKEN_FILE"
_ACCOUNT_NAME = re.compile(r"^[a-z0-9]{1,16}$")


def accounts_dir() -> Path:
    return marina_home() / "accounts"


def accounts() -> list[str]:
    """쓸 수 있는 계정: a + 토큰 파일이 있는 이름들."""
    names = sorted(f.stem for f in accounts_dir().glob("*.token") if _ACCOUNT_NAME.match(f.stem) and f.stem != ACCOUNT_DEFAULT)
    return [ACCOUNT_DEFAULT] + names


def account_label(name: str) -> str:
    """#상태에 보일 계정 글자 — accounts/labels.json({"a": "R", …}, 이메일 첫 글자), 없거나 깨졌으면 이름 대문자.
    (형 2026-12-08 "A/B/C 대신 계정 앞 글자" — 토큰 계정은 권한이 좁아 이메일을 못 읽어 손으로 적는다)"""
    try:
        got = json.loads((accounts_dir() / "labels.json").read_text(encoding="utf-8")).get(name)
    except (OSError, ValueError, AttributeError):
        got = None
    return got.strip()[:1].upper() if isinstance(got, str) and got.strip() and got.strip()[:1] != "`" else str(name or "").upper()


def failover_order(cur: str) -> list[str]:
    """cur 가 바닥일 때 넘어갈 계정 순서 — accounts/order 에 적힌 순서가 먼저, 안 적힌 계정은 이름 순으로 그 뒤
    (형 2026-11-17 "A 토큰 다 쓰면 B 쓰지말고 C로"). 쓸 수 없는 계정(토큰 없음)은 뺀다."""
    have = [n for n in accounts() if n == ACCOUNT_DEFAULT or account_token_file(n) is not None]
    try:
        want = (accounts_dir() / "order").read_text(encoding="utf-8").split()
    except OSError:
        want = []
    off = {w[1:] for w in want if w.startswith("-")}   # '-c' = c 로는 넘어가지 않는다(형 2026-11-18 "C로 띄우지마 … B 기다렸다 하게해")
    first = [n for n in dict.fromkeys(want) if n in have]
    return [n for n in first + [n for n in have if n not in first] if n != cur and n not in off]


def account_token_file(name: str) -> "Path | None":
    """토큰 계정이면 그 파일, a·토큰이 없는 이름이면 None(→ 키체인 로그인 = a 로 뜬다)."""
    if name == ACCOUNT_DEFAULT or not _ACCOUNT_NAME.match(name or ""):
        return None
    f = accounts_dir() / f"{name}.token"
    try:
        return f if f.is_file() and f.stat().st_size > 0 else None
    except OSError:
        return None


def _read_name(f: Path) -> str:
    try:
        v = f.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return v if _ACCOUNT_NAME.match(v) else ""


def default_account() -> str:
    return _read_name(accounts_dir() / "default") or ACCOUNT_DEFAULT


def _project_accounts() -> dict[str, str]:
    try:
        d = json.loads((accounts_dir() / "projects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in d.items() if _ACCOUNT_NAME.match(str(v))} if isinstance(d, dict) else {}


def project_account(project: str) -> str:
    return _project_accounts().get(project, "")


def set_project_account(project: str, name: str) -> None:
    d = _project_accounts()
    d[project] = _check_account(name)
    accounts_dir().mkdir(parents=True, exist_ok=True)
    _write_json(accounts_dir() / "projects.json", d)


def _project_of(sdir: Path) -> str:
    try:
        return next((str(r.get("project") or "") for r in load_sessions() if str(r.get("stateDir") or "") == str(sdir)), "")
    except Exception:
        return ""


def account_of(sdir: "Path | None") -> str:
    """방 지정(<상태 폴더>/account) → 쓰던 계정(_last_account) → 프로젝트 기본(accounts/projects.json) → 전체 기본(accounts/default) → a."""
    if not sdir:
        return default_account()
    return (_read_name(Path(sdir) / "account") or _last_account(Path(sdir))
            or project_account(_project_of(Path(sdir))) or default_account())


ACCOUNT_LAST = "account-last"   # 고정 없는 방이 마지막으로 뜬 클로드 계정('-' = 설정을 따른다)


def _last_account(sdir: Path) -> str:
    """고정 없는 방은 내리기 전에 쓰던 계정으로 다시 뜬다(형 2026-11-16: 밤글 방이 A 로 돌다 쉬어 내린 뒤 프로젝트 기본 B 로 깼다).
    그 뒤에 프로젝트·기본 계정을 새로 정했으면 설정을 따른다. 기록이 아직 없는 방은 account-running 으로 대신한다."""
    f = Path(sdir) / ACCOUNT_LAST
    if not f.exists():
        if (Path(sdir) / "account-failover-at").exists():
            return ""           # 배포 전에 한도로 옮겼다 되돌린 방은 account-running 에 옮긴 계정이 남아 있다(리뷰 I1)
        f = Path(sdir) / "account-running"
    name = _read_name(f)
    if not name or name not in accounts():
        return ""
    try:
        at = f.stat().st_mtime
        changed = max((p.stat().st_mtime for p in (accounts_dir() / "projects.json", accounts_dir() / "default") if p.exists()),
                      default=0.0)
    except OSError:
        return ""
    return name if at > changed else ""


def _check_account(name: str) -> str:
    if name not in accounts():
        raise SessionError(f"없는 계정이야: {name} (있는 것: {', '.join(accounts())})")
    return name


ACCOUNT_ORIGIN = "account-origin"   # 한도로 잠시 옮기기 전 방 고정('-' = 고정 없음) — 원래 계정이 풀리면 되돌린다


def set_account(sdir: Path, name: str) -> None:
    """사람이 정한 방 고정 — 한도로 잠시 옮긴 기억은 지운다(되돌리지 않는다)."""
    (Path(sdir) / "account").write_text(_check_account(name) + "\n", encoding="utf-8")
    (Path(sdir) / ACCOUNT_ORIGIN).unlink(missing_ok=True)
    (Path(sdir) / ACCOUNT_LAST).write_text("-\n", encoding="utf-8")


def clear_account(sdir: Path) -> None:
    """고정을 지운다 — 쓰던 계정도 잊고 프로젝트·기본 설정을 따른다(한도로 옮겼다 되돌릴 때 옮긴 계정에 남지 않게)."""
    (Path(sdir) / "account").unlink(missing_ok=True)
    (Path(sdir) / ACCOUNT_ORIGIN).unlink(missing_ok=True)
    (Path(sdir) / ACCOUNT_LAST).write_text("-\n", encoding="utf-8")


def fallback_account(sdir: Path, name: str) -> None:
    """한도로 잠시 옮긴다 — 옮기기 전 고정을 처음 한 번만 기억해 두고, 원래 계정이 풀리면 봇이 되돌린다
    (2026-11-15 형: 한도 때 옮긴 a 에 박혀 b 가 풀려도 a 만 닳았다)."""
    o = Path(sdir) / ACCOUNT_ORIGIN
    try:
        keep = o.read_text(encoding="utf-8").strip()
    except OSError:
        keep = ""
    keep = keep or _read_name(Path(sdir) / "account") or "-"
    set_account(sdir, name)
    o.write_text(keep + "\n", encoding="utf-8")


def account_origin(sdir: Path, chat: bool = False) -> str:
    """한도로 옮기기 전 쓰던 계정 = 되돌리면 실제로 뜰 계정. 고정이 없었으면(또는 그 계정이 사라졌으면) session_env 와
    같은 규칙 — 개발 방은 프로젝트 → 전체 기본, 채팅방·로비(chat)는 프로젝트 → a(전체 기본을 안 따른다). 잠시 옮긴 게 아니면 ''."""
    try:
        keep = (Path(sdir) / ACCOUNT_ORIGIN).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if keep in accounts():
        return keep
    return project_account(_project_of(Path(sdir))) or (ACCOUNT_DEFAULT if chat else default_account())


def restore_account(sdir: Path) -> None:
    """잠시 옮긴 계정을 옮기기 전 고정으로 되돌린다(고정이 없었으면 고정을 지운다)."""
    try:
        keep = (Path(sdir) / ACCOUNT_ORIGIN).read_text(encoding="utf-8").strip()
    except OSError:
        return
    if keep in accounts():
        set_account(sdir, keep)
    else:
        clear_account(sdir)


def set_default_account(name: str) -> None:
    accounts_dir().mkdir(parents=True, exist_ok=True)
    (accounts_dir() / "default").write_text(_check_account(name) + "\n", encoding="utf-8")


def running_account(sdir: "Path | None") -> str:
    """지금 떠 있는 세션이 실제로 쓰는 계정(띄울 때 적은 것). 기록이 없으면 a."""
    return (_read_name(Path(sdir) / "account-running") if sdir else "") or ACCOUNT_DEFAULT


def inbound_pairs(transcript: Path, channel_id: Any) -> list[tuple[str, str]]:
    """(메시지 ID, 그 글이 온 chat_id) 쌍 — 스레드 글은 chat_id 가 방 채널이 아니라 그 스레드다.
    반응을 그 글이 있는 채널에 달아야 하므로 짝으로 돌려준다. 그 밖은 inbound_messages 와 같다.
    읽은 것 = user 기록(턴을 연 메시지) · attachment queued_command(처리 중 끼어든 메시지).
    queue-operation(도착만 함, 아직 안 읽음)은 세지 않는다 — 안 읽은 메시지를 읽은 것으로 표시하지 않게(실측 2026-10-01).
    코덱스 rollout(rollout-*.jsonl)이면 marina_codex, 제미나이 transcript_full.jsonl 이면 marina_gemini 로."""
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
    chans = _chans(channel_id)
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
            for m in _CHANNEL_TAG.finditer(text):
                if m.group(1) in chans and m.group(2) not in seen:
                    seen.add(m.group(2))
                    out.append((m.group(2), m.group(1)))
    return out


def inbound_messages(transcript: Path, channel_id: Any) -> list[str]:
    """Claude 가 실제로 읽은 이 방 메시지 ID 들(순서대로, 중복 제거). 채널 하나도, 방+스레드 집합도 받는다."""
    return [mid for mid, _ in inbound_pairs(transcript, channel_id)]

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
    if rec.get("kind") not in CHAT_KINDS:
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
    items = load_sessions()
    sd = str(rec.get("stateDir") or "")
    hit = next((x for x in items if sd and x.get("stateDir") == sd), None) \
        or next((x for x in items if x.get("project") == rec.get("project")
                 and x.get("task") == rec.get("task")), None)
    if hit is None:
        return ""
    hit["sessionId"] = sid
    save_sessions(items)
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
    if rec.get("kind") in CHAT_KINDS or not rec.get("sessionId"):
        return ""
    root = Path(str(rec.get("root") or ""))
    try:
        if os.path.realpath(str(root)) == str(project_root(str(rec.get("project") or ""))):
            return ""
    except SessionError:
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


def _hook_target(payload: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """상태 폴더로 찾고, 없으면 cwd 로 짐작 — 채팅 세션은 모두 같은 폴더라 짐작하지 않는다."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    import marina_codex
    if marina_codex.is_codex_payload(payload):      # 코덱스 훅은 상태 폴더로만 — 데스크톱 코덱스가 클로드 방 워크트리에서 돌아도 그 방을 건드리지 않는다
        return next((x for x in items if sdir and x.get("stateDir") == sdir and is_codex(x)), None)
    root = Path(str(payload.get("cwd") or "/nonexistent")).resolve()
    return next((x for x in items if sdir and x.get("stateDir") == sdir), None) \
        or next((x for x in items if x.get("kind") not in CHAT_KINDS and not is_gemini(x) and _same_root(x, root)), None)


def daemon_pid_path() -> Path:
    return marina_home() / "discord-daemon.pid"


_DAEMON_ENV_KEEP = ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "SHELL", "SSH_AUTH_SOCK")


def daemon_path() -> str:
    """데몬(과 그가 띄우는 것)이 쓰는 PATH — claude(~/.local/bin)·tmux·git(homebrew)을 찾게."""
    return ":".join([str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin",
                     "/usr/bin", "/bin", "/usr/sbin", "/sbin"])


def _daemon_env() -> dict[str, str]:
    """데몬 환경 — 처음 깨운 세션의 것을 물려받지 않는다(DISCORD_STATE_DIR·CLAUDECODE·세션 PATH, 리뷰 I2)."""
    env = {k: v for k, v in os.environ.items() if k in _DAEMON_ENV_KEEP or k.startswith(("LC_", "MARINA_"))}
    env["PATH"] = daemon_path()
    env["MARINA_HOME"] = str(marina_home())
    env["PYTHONUNBUFFERED"] = "1"
    env[BOT_MARK] = "1"                              # nohup 으로 띄운 데몬도 '데몬' 이다(launchd 는 SUPERVISED 로 이미 안다)
    env.pop("MARINA_DISCORD_SUPERVISED", None)       # launchd 자식이라는 표식은 떼어 띄운 데몬에 물려주지 않는다 — 물려주면 핸드오프가 아무도 안 띄운다
    return env


def _spawn_daemon(entry: "list[str] | None" = None) -> int:
    log_path = marina_home() / "discord-daemon.log"
    try:
        if log_path.stat().st_size > 1 << 20:        # 1MB 넘으면 새로(리뷰 M7)
            log_path.unlink()
    except OSError:
        pass
    log = open(log_path, "a")
    # cwd 를 홈으로 — 세션 워크트리를 cwd 로 물면 그 워크트리가 지워진 뒤 고아 리퍼가 데몬을 죽인다(리뷰 I2)
    proc = subprocess.Popen([*(entry or _hook_entry()), "daemon"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            start_new_session=True, cwd=str(marina_home()), env=_daemon_env())
    return proc.pid


def _is_daemon_cmd(cmd: str) -> bool:
    """`… marina_session.py daemon` 또는 `… marina-session-hook daemon` 으로 끝나는 프로세스만(리뷰 M1)."""
    parts = cmd.split()
    return bool(parts) and parts[-1] == "daemon" and any(
        p.endswith("marina_session.py") or p.endswith("marina-session-hook") for p in parts[:-1])


def _off_notice() -> None:
    """daemon-uninstall 로 끈 상태면 알린다(훅이 다시 안 띄우므로 형이 모르면 봇이 없는 채로 지낸다)."""
    try:
        import marina_discord_launchd as ld
        if ld.off_mark().exists():
            print("봇이 꺼져 있어 — marina-session daemon-install", file=sys.stderr)
    except Exception:
        pass


def _stop_daemon() -> None:
    """pid 파일의 데몬에 SIGTERM — 진짜 데몬 명령일 때만(재사용된 pid 를 죽이지 않게)."""
    import signal
    try:
        pid = int(daemon_pid_path().read_text().strip())
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=2).stdout
        if _is_daemon_cmd(cmd.strip()):
            os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _daemon_alive() -> bool:
    try:
        pid = int(daemon_pid_path().read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=2).stdout
    except subprocess.SubprocessError:
        return True                               # 확인 못 하면 띄우지 않는다(중복보다 낫다)
    return _is_daemon_cmd(cmd.strip())


def _launchd_program(entry: "list[str] | None" = None) -> "list[str] | None":
    """LaunchAgent 가 돌릴 명령. 고정 입구일 때만 — 작업 트리 파일을 가리키면 그 워크트리를 지우는 순간 봇이 죽는다."""
    head = entry or _hook_entry()
    shim = str(marina_home() / "bin" / "marina-session-hook")
    return [shim, "daemon"] if head == [shim] else None


def ensure_daemon(entry: "list[str] | None" = None) -> str:
    """discord 봇(#상태·🛑·숫자판·typing·bun 봇)을 discord 가 스스로 띄운다(분리 B — 대시보드가 안 띄운다).
    떠 있으면 그대로, 없을 때만 하나. 훅마다 불리므로 싸야 한다. 동시에 여러 훅이 불러도 하나만(잠금, 리뷰 I1)."""
    if os.environ.get("MARINA_DISCORD_DAEMON") == "off":
        return "off"
    import marina_discord_launchd as ld
    if ld.off_mark().exists():
        return "off"                   # 형이 daemon-uninstall 로 끈 것 — 훅이 다시 등록하지 않는다(daemon-install 로 해제)
    if _daemon_alive():
        return "running"
    import fcntl
    try:
        marina_home().mkdir(parents=True, exist_ok=True)
        lk = open(marina_home() / "discord-daemon.spawn.lock", "w")
        fcntl.flock(lk, fcntl.LOCK_EX)
    except OSError:
        return "running"
    try:
        if _daemon_alive():
            return "running"
        program = _launchd_program(entry)
        if program and ld.supervisor() == "launchd":       # 맥 기본 홈: launchd 가 유일한 주인(스펙 §3.2)
            r = ld.ensure(program)
            if not r.startswith("failed"):
                return "launchd:" + r
            sys.stderr.write(f"LaunchAgent 등록 실패 — 떼어 띄운다: {r[-200:]}\n")
        pid = _spawn_daemon(entry) if entry else _spawn_daemon()
        daemon_pid_path().write_text(f"{pid}\n")
        return "started"
    finally:
        lk.close()


def _code_updated(me: "Path | None" = None, home: "Path | None" = None) -> bool:
    return _newest_scripts(me, home) is not None


def _newest_scripts(me: "Path | None" = None, home: "Path | None" = None) -> "Path | None":
    """설치본으로 도는데 설치 목록의 최신이 이 파일이 아니면 참(업데이트됨) — 데몬이 스스로 끝나고 다음 훅이 새 코드로.
    업데이트하면 installPath 가 새 해시로 바뀌고 옛 캐시는 남으므로 '설치본인가'는 캐시 폴더 아래인지로 본다(리뷰 C1).
    최신 고르기는 셸 입구(shim)와 같은 규칙: user 범위·lastUpdated 최신."""
    me = (me or Path(__file__)).resolve()
    home = home or Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")
    try:
        me.relative_to((home / "plugins" / "cache").resolve())
    except ValueError:
        return None                              # 작업 트리·테스트
    try:
        data = json.loads((home / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        return None
    # 이 파일이 깔린 플러그인(분리 D 이후 marina-discord@, 그 전엔 marina@)에서만 최신을 고른다
    key = next((k for k in data if str(k).startswith("marina-discord@")), None) or \
        next((k for k in data if str(k).startswith("marina@")), None)
    es = [e for e in (data.get(key) or []) if isinstance(e, dict)] if key else []
    es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
    if not es:
        return None
    latest = Path(str(es[0].get("installPath") or "")) / "scripts" / "marina_session.py"
    return latest.parent if latest.exists() and latest.resolve() != me else None


UPDATE_EVERY_S = 3600.0
_DISCORD_PLUGIN = "marina-discord@marina-dev"
_PREFLIGHT_MODULES = ("marina_session", "marina_discord_bot", "marina_discord_ask", "marina_outgoing_guard", "marina_share", "marina_discord_usage",
                       "marina_discord_launchd", "marina_discord_wake", "marina_discord_idle",
                       "marina_discord_brief", "marina_codex", "marina_engine", "marina_engine_claude")


def _claude_home() -> Path:
    return Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")


def _marketplace_scripts() -> Path:
    return _claude_home() / "plugins" / "marketplaces" / "marina-dev" / "plugin-discord" / "scripts"


def _run_claude(argv: list[str]) -> tuple[int, str]:
    exe = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    try:
        r = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=300, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


PREFLIGHT_ENV = "env: "      # 이 말머리가 붙은 실패는 환경 탓 — 그 버전을 영구 거부하지 않는다
                             # (본체의 marina_selfupdate.UNAVAILABLE 과 같은 장치. 플러그인 경계 때문에
                             #  import 하지 않고 따로 뒀다 — 셋째가 생기지 않게 둘을 같이 볼 것)


def _preflight(scripts: Path) -> tuple[bool, str]:
    """새 코드가 데몬 파이썬(sys.executable)으로 import 되는지 — 격리 홈에서. 깨진 버전을 깔지 않는다(3.9 사고 교훈).
    단 **파이썬 자체를 못 띄운 것은 코드 탓이 아니다** — homebrew 가 python 을 바꿔 깔던 순간
    sys.executable 이 없어 이 검사가 실패했고, 그 버전이 영구 거부 목록에 박혀 사흘간 아무것도 안 깔렸다
    (2026-10-19, 계정 기능 8bbfa52). 그런 실패는 PREFLIGHT_ENV 를 붙여 다음 판에 다시 해 보게 한다."""
    import tempfile
    code = "import sys; sys.path.insert(0, sys.argv[1])\n" + "".join(f"import {m}\n" for m in _PREFLIGHT_MODULES)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            r = subprocess.run([sys.executable, "-c", code, str(scripts)], capture_output=True, text=True, timeout=60,
                               env={"HOME": tmp, "MARINA_HOME": tmp, "PATH": "/usr/bin:/bin"})
        except Exception as exc:                        # 형제(marina_selfupdate._preflight_one)와 같은 범위 —
            return False, PREFLIGHT_ENV + str(exc)      # 파이썬을 못 띄웠다·시간이 지났다 = 코드 문제가 아니다
    return r.returncode == 0, (r.stderr or "")[-400:]


def _marketplace_sha() -> str:
    r = subprocess.run(["git", "-C", str(_marketplace_scripts().parent.parent), "rev-parse", "HEAD"],
                       capture_output=True, text=True, timeout=10)
    return r.stdout.strip()


def self_update_tick(now: float, installed: "bool | None" = None, run=None, preflight=None, new_sha=None) -> str:
    """discord 자동 업데이트(형 결정 2026-10-03: discord 도 자동) — marina 강제 업데이트는 marina@ 만 갱신하므로 스스로.
    한 시간마다: 마켓플레이스 갱신 → 새 코드 import 사전 검사 → plugin update. 깔고 나면 _code_updated 가 데몬을 교체한다.
    실패한 버전(sha)은 기록해 다시 시도하지 않는다. MARINA_AUTO_UPDATE=0 이면 끔(marina 와 같은 스위치)."""
    if str(os.environ.get("MARINA_AUTO_UPDATE", "1")).strip().lower() in ("0", "off", "false", "no"):
        return "off"                                 # marina enabled() 와 같은 값(리뷰 I3)
    if installed is None:
        try:
            Path(__file__).resolve().relative_to((_claude_home() / "plugins" / "cache").resolve())
            installed = True
        except ValueError:
            installed = False
    if not installed:
        return "skip:dev"
    run = run or _run_claude
    preflight = preflight or _preflight
    new_sha = new_sha or _marketplace_sha
    sf = marina_home() / "discord-update.json"
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if st.get("lastAt") and now - float(st["lastAt"]) < UPDATE_EVERY_S:
        return "skip:not-due"
    import fcntl
    try:                                             # runtime 자동 업데이트와 같은 공용 잠금(리뷰 M3) — 잡혀 있으면 다음 분에
        marina_home().mkdir(parents=True, exist_ok=True)
        lk = open(marina_home() / "plugin-update.lock", "w")
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return "skip:busy"
    try:
        return _self_update_locked(st, sf, now, run, preflight, new_sha)
    finally:
        lk.close()


def _self_update_locked(st: dict[str, Any], sf: Path, now: float, run, preflight, new_sha) -> str:
    st["lastAt"] = now
    st.pop("lastError", None)                        # 이번 판 결과만 남긴다(리뷰 M4)
    try:
        sf.write_text(json.dumps(st, ensure_ascii=False))   # 먼저 — 아래서 예외가 나도 1시간 쉰다(리뷰 M1)
    except OSError:
        pass
    out = "updated"
    rc, msg = run(["claude", "plugin", "marketplace", "update", "marina-dev"])
    sha = new_sha() if rc == 0 else ""
    if rc != 0:                                      # 리뷰 M2: 받기 실패를 '설치됨'으로 적지 않는다
        st["lastError"] = f"marketplace: {msg[-300:]}"
        out = "failed:marketplace"
    elif sha and sha in (st.get("rejected") or []):
        out = "skip:rejected"
    else:
        ok, why = preflight(_marketplace_scripts())
        if not ok:
            if why.startswith(PREFLIGHT_ENV):           # 환경 탓이면 거부 목록에 넣지 않는다 — 다음 판에 다시
                out, why = "failed:preflight-env", why[len(PREFLIGHT_ENV):]
            else:
                st["rejected"] = ((st.get("rejected") or []) + [sha])[-20:]
                out = "rejected"
            st["lastError"] = why
        else:
            rc, msg = run(["claude", "plugin", "update", _DISCORD_PLUGIN])
            if rc != 0:
                st["lastError"] = msg[-400:]
                out = "failed"
    try:
        sf.write_text(json.dumps(st, ensure_ascii=False))
        with open(sf.with_name("discord-update.log"), "a", encoding="utf-8") as fh:     # 무슨 일이 있었나(리뷰 M2)
            fh.write(f"{time.strftime('%m-%d %H:%M:%S')} {out} {sha or '-'} {str(st.get('lastError') or '')[-200:]}\n")
    except OSError:
        pass
    return out


_UPDATE_LOCK = threading.Lock()


def _update_in_background(tick) -> None:
    """업데이트(최대 수 분)는 뒤에서, 하나만 — 봇 루프(#상태·권한 버튼)를 막지 않는다(리뷰 I4)."""
    if not _UPDATE_LOCK.acquire(blocking=False):
        return
    def go() -> None:
        try:
            tick(time.time())
        except Exception:
            pass
        finally:
            _UPDATE_LOCK.release()
    threading.Thread(target=go, daemon=True).start()


def _daemon_stop_check(updated=None, preflight=None, tick=None) -> bool:
    """데몬이 1분마다 부른다: 자동 업데이트(한 시간에 한 번, 뒤에서) + 설치본이 바뀌었으면 끝낸다.
    단 새 설치본이 데몬 파이썬으로 import 안 되면 끝내지 않는다 — 옛 코드로 계속 돈다(리뷰 I2: 봇 벽돌 방지)."""
    _update_in_background(tick or self_update_tick)
    newest = (updated or _newest_scripts)()
    if not newest:
        return False
    ok, why = (preflight or _preflight)(Path(newest))
    if not ok:
        sys.stderr.write(f"새 설치본 import 실패 — 옛 코드로 계속: {why[-200:]}\n")
    return ok


def _daemon_adopt_launchd() -> bool:
    """떼어 띄워진 데몬(옛 방식·첫 배포)이 맥 기본 홈에서 입구로 떴으면 LaunchAgent 를 올리고 물러난다(스펙 §3.3)."""
    if os.environ.get("MARINA_DISCORD_DAEMON") == "off":
        return False
    try:
        import marina_discord_launchd as ld
        program = _launchd_program()
        if not program or ld.supervised() or ld.supervisor() != "launchd" or ld.off_mark().exists():
            return False
        import fcntl
        marina_home().mkdir(parents=True, exist_ok=True)
        with open(marina_home() / "discord-daemon.spawn.lock", "w") as lk:    # ensure_daemon 과 같은 잠금 — 훅이 동시에 등록하지 않게
            fcntl.flock(lk, fcntl.LOCK_EX)
            return not ld.ensure(program).startswith("failed")
    except Exception:
        return False


def _trim_daemon_log() -> None:
    p = marina_home() / "discord-daemon.log"
    try:
        if p.stat().st_size > 1 << 20:
            os.truncate(p, 0)
    except OSError:
        pass


def _daemon_handoff() -> None:
    """업데이트로 끝난 데몬이 새 코드로 스스로 다시 띄운다 — 다음 훅(사람)을 기다리면 그사이 🛑·권한 버튼이 멈춘다(리뷰 I1)."""
    try:
        if daemon_pid_path().read_text().strip() == str(os.getpid()):
            daemon_pid_path().unlink()
    except OSError:
        pass
    import marina_discord_launchd as ld
    if ld.supervised():
        return          # launchd(KeepAlive)가 새 코드로 다시 띄운다 — 직접 띄우면 둘이 된다(스펙 §3.4)
    # 고정 입구로 — 이 프로세스는 옛 설치본이라 _hook_entry() 가 자기 경로(옛 코드)를 돌려준다. 그러면 옛 데몬이
    # 1분마다 다시 뜬다(실배포 2026-10-04). 입구는 부를 때마다 설치 목록의 최신을 찾는다
    shim = marina_home() / "bin" / "marina-session-hook"
    ensure_daemon([str(shim)] if shim.is_file() and os.access(shim, os.X_OK) else None)


def _ensure_daemon_quiet() -> None:
    try:
        if config_path().exists():
            ensure_daemon()
    except Exception:
        pass


def hook_stop(payload: dict[str, Any]) -> None:
    """턴 끝: 이번 턴에 읽은 지시들의 진행 표시(👀·도구 이모지·🛑)를 전부 뗀다. 끝났다는 표시는 답장이 한다(✅ 없음, 형 결정 B).
    백그라운드 알림으로 이어서 일한 턴(새 메시지 없음)이 단 이모지도 여기서 뗀다."""
    _ensure_daemon_quiet()
    items = load_sessions()
    s = _hook_target(payload, items)
    if not s:
        return
    sync_session_id(s, payload)      # /clear 뒤 갈아탄 대화 ID 를 기록에 맞춘다(다음 wake 가 옛 대화를 되살리지 않게)
    if not s.get("channelId"):
        return
    flag = _keepalive_flag(Path(str(s.get("stateDir") or "/nonexistent")))
    try:                             # 캐시 유지 글의 턴 끝 — 지시도 진행 표시도 없다: stopped-at(사람 활동 시각)·정리·nudge 를 건너뛴다
        at = float(flag.read_text())
        flag.unlink()
        if time.time() - at < KEEPALIVE_FLAG_FRESH:
            return
    except (OSError, ValueError):
        pass                         # 표식이 없거나 낡았다(그 턴의 Stop 이 안 왔다) — 정상 턴 끝으로
    tr = Path(str(payload.get("transcript_path") or "/nonexistent"))
    dashboard_signal()
    ids = inbound_messages(tr, room_chans(s))
    sd = Path(str(s.get("stateDir") or "/nonexistent"))
    cfg = load_config()
    dc = Discord(read_token(cfg))
    # 진행 훅(분리 실행)이 반응을 다는 중이면 끝나길 기다린 뒤 읽는다 — 안 그러면 🔧 가 남는다(실사용).
    # 최대 3초: Stop 훅 제한 15초 안에 반응 정리·스레드 접기까지 끝내야 한다(리뷰 I5)
    lockf = _wait_lock(sd / "activity.lock")
    try:
        _clear_locked(s, sd, dc, ids)
    finally:
        if lockf:
            lockf.close()
    # 도구가 늦게 붙어 답장을 못 보낸 채 끝난 턴은 한 번 더 깨운다(2026-10-16 #daeun 23분 침묵)
    nudge_unanswered(s, tr)
    # 뒤에서 서브에이전트가 도는 동안엔 진행 줄이 올라가는 스레드(가장 최근 지시)만 열어 둔다 — 턴마다 닫히면 쌓이는 줄이 끊기고(형 2026-10-06),
    # 전부 열어 두면 에이전트를 계속 붙든 세션은 지난 지시 스레드가 끝없이 쌓인다(형 2026-10-07).
    # 최근 지시를 모르면(activity.json 에 mid 없음) 아무것도 접지 않는다. 다 끝난 뒤의 턴 끝엔 밀린 것까지 접는다
    _turn_end_archive(s, sd, dc)


def _wait_lock(path: Path, timeout: float = 3.0) -> Any:
    import fcntl
    try:
        f = open(path, "w")
    except OSError:
        return None
    end = time.time() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() > end:
                return f          # 못 잡아도 표시는 진행한다
            time.sleep(0.1)


def _clear_locked(s: dict[str, Any], sd: Path, dc: "Discord", ids: list[str]) -> None:
    """턴 끝·정지 공통: 달아 둔 진행 표시를 기록대로 전부 뗀다. 끝 표시를 먼저 전진 — 중간에 잘려도 같은 일을 반복하지 않게(리뷰 6·B-I4)."""
    ch = str(s["channelId"])
    if sd.is_dir():
        (sd / "stopped-at").write_text(f"{time.time()}\n")   # 이 시각 전에 떠난 진행 훅은 늦게 도착해도 아무것도 안 단다
        if ids:
            (sd / "acked").write_text(ids[-1] + "\n")
    st = _activity_state(sd)
    clear_marks(dc, ch, st)
    # 스레드의 '지금 하는 일' 줄을 끝으로 바꾼다 — 안 그러면 '💬 답장 쓰는 중 · 2분째'가 영원히 남아 진행 중으로 보인다(2026-11-11 형)
    tid, smsg = str(st.pop("status_tid", "") or ""), str(st.pop("status_msg", "") or "")
    if tid and smsg:
        mins = int((time.time() - float(st.get("since") or time.time())) // 60)
        try:
            dc._req("PATCH", f"/channels/{tid}/messages/{smsg}",
                    {"content": "✔ 끝" + (f" · {mins}분" if mins else ""), "allowed_mentions": {"parse": []}})
        except SessionError:
            pass
    if sd.is_dir():
        _write_json(sd / "activity.json", st)


def _running_agent_ids(s: dict[str, Any]) -> set[str]:
    """지금 뒤에서 도는 서브에이전트 id들(봇의 판정을 그대로 쓴다). 판정을 못 하면 빈 집합 — 스레드를 접는 쪽으로."""
    try:
        import marina_discord_bot as mb
        return {str(a["id"]) for a in mb._agents_running(s)}
    except Exception:
        return set()


def _turn_end_archive(s: dict[str, Any], sd: Path, dc: "Discord") -> None:
    """턴 끝 접기. 뒤에서 도는 에이전트가 없으면 밀린 것까지 모두, 있으면 최근 지시 + 도는 에이전트가 줄을 쓰는(고정된) 스레드만 남긴다."""
    running = _running_agent_ids(s)                  # 한 번만 — 도는 판정과 id 를 같이 쓴다
    if not running:
        _archive_threads(s, dc)
        return
    cur = str(_activity_state(sd).get("mid") or "")
    if cur:
        pins = _agent_pins(sd)
        # 도는 중인 에이전트는 자기 이벤트가 30분 넘게 없어도 keep(실행의 ~10%) — 이벤트 시각 대신 지금 도는 id 로 본다
        keep = {cur} | _live_pinned_mids(sd, time.time()) | {str(pins[i]["mid"]) for i in running if i in pins}
        _archive_threads(s, dc, keep=keep)


AGENT_PIN_LIVE = 1800.0      # 마지막 이벤트가 이 안이면 '살아 있는' 에이전트(리드는 중간 stop 이 나서 이벤트로 정확히 못 가린다)


def _agent_pins(sd: Path) -> dict[str, Any]:
    """에이전트 id → {mid: 처음 시작된 때의 지시 메시지, ts: 마지막 이벤트 시각}. 깨졌으면 빈 것."""
    try:
        d = json.loads((sd / "agent-threads.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict) and v.get("mid") and isinstance(v.get("ts", 0), (int, float))}


def _live_pinned_mids(sd: Path, now: float) -> set[str]:
    return {str(v["mid"]) for v in _agent_pins(sd).values() if now - float(v.get("ts") or 0) < AGENT_PIN_LIVE}


def _archive_threads(s: dict[str, Any], dc: "Discord", keep: Any = "") -> None:
    # 끝난 지시의 진행 스레드는 접는다 — 채널 목록에 계속 쌓이지 않게(열면 기록은 그대로)
    # 턴이 끝났고 뒤에서 도는 일도 없으니 아직 안 접은 스레드는 모두 끝난 것. 접은 스레드는 목록에서 뺀다(다음 턴에 다시 안 부르게).
    tfile = Path(str(s.get("stateDir") or "")) / "threads.json"
    try:
        threads = json.loads(tfile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        threads = {}
    afile = tfile.with_name("threads-archived.json")
    try:
        archived = set(json.loads(afile.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        archived = set()
    kept = {keep} if isinstance(keep, str) else set(keep)
    done = [m for m in threads if threads.get(m) and m not in archived and m not in kept]
    for mid in done:
        finish_progress(Path(str(s.get("stateDir") or "")), mid)
        try:
            dc._req("PATCH", f"/channels/{threads[mid]}", {"archived": True})
        except SessionError:
            pass
    if done:
        # 스레드 기록은 남긴다 — 같은 지시로 다시 progress 하면 그 스레드에 이어 쓰고 Discord 가 다시 연다(리뷰 4)
        _write_json(afile, sorted(archived | set(done))[-200:])


def close_instruction(s: dict[str, Any], sd: Path, dc: "Discord", mid: str) -> None:
    """한 지시를 끝낸다 — 그 지시에 단 진행 표시만 떼고 그 진행 스레드를 접는다. 턴 끝을 기다리지 않는다:
    코덱스는 일하는 중 온 지시를 같은 턴에 받아(steer) 턴이 한 시간 넘게 이어져 스레드가 안 닫혔다(형 2026-10-28)."""
    if not mid or not sd.is_dir():
        return
    ch = str(s.get("channelId") or "")
    lockf = _wait_lock(sd / "activity.lock")
    try:
        st = _activity_state(sd)
        chans = st.get("chans") or {}
        for e in list(dict.fromkeys(list((st.get("marked") or {}).get(mid) or []) + list((st.get("ever") or {}).get(mid) or []))):
            _unmark(dc, str(chans.get(mid) or ch), st, mid, e, ever=True)
        for k in ("marked", "ever", "chans"):
            (st.get(k) or {}).pop(mid, None)
        _write_json(sd / "activity.json", st)
    finally:
        if lockf:
            lockf.close()
    finish_progress(sd, mid)
    try:
        threads = json.loads((sd / "threads.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    afile = sd / "threads-archived.json"
    try:
        archived = set(json.loads(afile.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        archived = set()
    if not (isinstance(threads, dict) and threads.get(mid)) or mid in archived:
        return
    try:
        dc._req("PATCH", f"/channels/{threads[mid]}", {"archived": True})
    except SessionError:
        return
    _write_json(afile, sorted(archived | {mid})[-200:])


def set_post_state(dc: "Discord", tid: str, tag: str = "", archived: "bool | None" = None) -> bool:
    """포럼 글(forum-posts.json 에 있는 것)의 태그·보관 상태를 한 번에 바꾼다. 옛 스레드(폴백)거나 태그를 모르거나
    Discord 가 거절하면 False — 태그는 표시일 뿐이라 부르는 쪽 일을 막지 않는다."""
    posts = _forum_posts()
    entry = posts.get(tid)
    if not isinstance(entry, dict):
        return False
    body: dict[str, Any] = {}
    if tag:
        try:
            cfg = load_config()
            rec = next((x for x in load_sessions() if str(x.get("channelId")) == str(entry.get("channelId"))), None)
            import marina_codex
            holder = marina_codex.codex_cfg(cfg) if is_codex(rec) else (cfg["projects"].get(str((rec or {}).get("project"))) or {})
            tag_id = (holder.get("forumTags") or {}).get(tag)
        except (SessionError, KeyError, AttributeError):
            tag_id = None
        if tag_id:
            body["applied_tags"] = [tag_id]
    if archived is not None:
        body["archived"] = archived
    if not body:
        return False
    try:
        dc._req("PATCH", f"/channels/{tid}", body)
    except DiscordError as exc:
        if exc.code != 400 or archived is not None or "applied_tags" not in body:
            return False
        # 이미 닫힌 글은 태그만 고칠 수 없다(50083) — 열면서 달고 도로 닫는다
        try:
            dc._req("PATCH", f"/channels/{tid}", dict(body, archived=False))
            dc._req("PATCH", f"/channels/{tid}", {"archived": True})
        except SessionError:
            return False
    except SessionError:
        return False
    if tag and "applied_tags" in body:
        def mark(posts: dict[str, Any]) -> "bool | None":
            cur = posts.get(tid)
            if not isinstance(cur, dict):
                return False
            if tag == "완료" and cur.get("tag") != "완료":
                cur["doneAt"] = time.time()     # 하루 뒤 '완료' 보관 포럼으로 옮기는 기준(move_done_posts)
            elif tag != "완료":
                cur.pop("doneAt", None)
            cur["tag"] = tag                # 지금 태그 — 끊김에서 일이 이어지면 진행중으로 되돌리는 데 쓴다
        _update_forum_posts(mark)
    return True


def current_post(sd: Path) -> str:
    """지금 하는 지시(activity.json 의 mid)의 포럼 글 id. 글이 없으면(진행 없이 reply 만 한 지시·옛 스레드) ""."""
    mid = str(_activity_state(sd).get("mid") or "")
    try:
        tid = str(json.loads((sd / "threads.json").read_text(encoding="utf-8")).get(mid) or "")
    except (OSError, ValueError, AttributeError):
        return ""
    return tid if mid and tid in _forum_posts() else ""


def complete_post(dc: "Discord", sd: Path, mid: str, text: str) -> bool:
    """그 지시에 답이 나갔다 — 답 본문을 포럼 글에 복사하고 태그 완료·글 닫기. 포럼 글이 아니면 아무것도 안 한다(False).
    닫은 글은 접은 목록에 적어 턴 끝이 다시 접지 않게 하고, 같은 지시로 progress 가 오면 _progress 가 다시 연다."""
    try:
        tid = str(json.loads((sd / "threads.json").read_text(encoding="utf-8")).get(mid) or "")
    except (OSError, ValueError, AttributeError):
        return False
    if not tid or tid not in _forum_posts():
        return False
    for i in range(0, min(len(text), 3 * 1900), 1900):          # 길면 앞 세 덩이까지 — 원문은 방 채널에 있다
        try:
            dc._req("POST", f"/channels/{tid}/messages",
                    {"content": ("✅ " if i == 0 else "") + text[i:i + 1900], "flags": 4096, "allowed_mentions": {"parse": []}})
        except SessionError:
            break
    finish_progress(sd, mid)                # 닫기 전에 — 닫힌 스레드의 진행 메시지는 못 고친다(50083)
    ok = set_post_state(dc, tid, "완료", archived=True)
    if ok:
        afile = sd / "threads-archived.json"
        _write_json(afile, sorted(set(_json_list(afile)) | {mid})[-200:])
    return ok


def hook_reply_done(payload: dict[str, Any]) -> None:
    """PostToolUse(reply): 지시에 reply_to 로 답이 나갔으면 그 지시의 포럼 글을 완료로(코덱스 방은 marina_codex._reply 가 한다)."""
    s = _session_from_env()
    inp = payload.get("tool_input") or {}
    if not s or payload.get("tool_name") != _REPLY_TOOL or not isinstance(inp, dict):
        return
    # PostToolUse 의 tool_input 에 PreToolUse 가 채운 reply_to 가 안 올 수 있다 — 같은 규칙으로 다시 정한다
    mid = str(inp.get("reply_to") or "") or (_inferred_reply_to(s, payload) if s.get("kind") not in CHAT_KINDS else "")
    if not mid:
        return
    complete_post(Discord(read_token_file(token_file(load_config(), str(s.get("project") or "")))),
                  Path(str(s["stateDir"])), mid, str(inp.get("text") or ""))


_TEST_CMD = re.compile(r"\b(pytest|run-affected|test-[\w-]+\.sh|npm (run )?test|gradlew\b.*\btest|jest|vitest|go test|cargo test)")


def tool_activity(tool: str, inp: dict[str, Any]) -> tuple[str, str, str]:
    """도구 → (이모지, 하는 일, 짧은 대상)."""
    inp = inp if isinstance(inp, dict) else {}
    base = lambda p: Path(str(p or "")).name
    if tool == "Read":
        return "📖", "파일 읽는 중", base(inp.get("file_path"))
    if tool in ("Glob", "Grep"):
        return "🔍", "찾는 중", str(inp.get("pattern") or "")[:40]
    if tool in ("Edit", "Write", "NotebookEdit"):
        return "✏️", "코드 고치는 중", base(inp.get("file_path") or inp.get("notebook_path"))
    if tool == "Bash":
        cmd = str(inp.get("command") or "")
        what = str(inp.get("description") or "")[:60]     # 명령 원문엔 비밀값이 섞일 수 있다 — 설명만(리뷰 5)
        return ("🧪", "테스트 중", what) if _TEST_CMD.search(cmd) else ("🔧", "명령 실행 중", what)
    if tool in ("WebFetch", "WebSearch"):
        url = str(inp.get("url") or "")
        return "🌐", "웹 보는 중", urllib.parse.urlsplit(url).hostname or str(inp.get("query") or "")[:40]
    if tool in ("Agent", "Task"):
        return "🤖", "하위 작업 맡김", str(inp.get("description") or "")[:40]
    if tool.startswith("mcp__plugin_discord_discord__"):
        return "💬", "답장 쓰는 중", ""
    return "⚙️", "작업 중", tool.replace("mcp__", "")[:40]


def dashboard_signal_path() -> Path:
    return marina_home() / "discord-dirty"


def dashboard_signal() -> None:
    """#상태 대시보드에 '바로 다시 그려' 신호(턴 시작·끝, 세션 켜짐·꺼짐). 봇이 없으면 아무도 안 읽는다."""
    try:
        dashboard_signal_path().touch()
    except OSError:
        pass


def _write_json(path: Path, data: Any) -> None:
    """동시에 도는 훅이 반쯤 쓴 파일을 읽지 않게 tmp 에 쓰고 바꾼다."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _activity_state(sdir: Path) -> dict[str, Any]:
    try:
        d = json.loads((sdir / "activity.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def hook_activity(payload: dict[str, Any], min_gap: float = 5.0) -> None:
    """PreToolUse(모든 도구, 5초 간격): '입력 중…' + 지시 메시지 반응을 도구 종류로 교체 +
    진행 스레드가 있으면 상태 줄 하나를 고쳐 쓴다. Claude 가 아니라 훅이 하므로 토큰 0."""
    if is_keep_prompt(str(payload.get("prompt") or "")):
        return                                      # 캐시 유지 글·컴팩트 — 방에 '입력 중…'·반응·추천 지우기를 하지 않는다
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    s = next((x for x in load_sessions() if sdir and x.get("stateDir") == sdir), None)
    if not s or not s.get("channelId"):
        return
    sd, ch = Path(sdir), str(s["channelId"])
    import fcntl
    if payload.get("hook_event_name") == "UserPromptSubmit":
        lockf = _wait_lock(sd / "activity.lock")        # 받은 순간 👀 는 버리지 않는다(리뷰 B-M2)
        if lockf is None:
            return
    else:
        lockf = open(sd / "activity.lock", "w")
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)   # 병렬 도구 호출 — 하나만 지나간다(리뷰 2)
        except OSError:
            lockf.close()
            return
    try:
        _hook_activity_locked(payload, s, sd, ch, min_gap)
    finally:
        lockf.close()


def _mark(dc: "Discord", ch: str, st: dict[str, Any], mid: str, emoji: str) -> None:
    """반응을 달고 activity.json 에 적어 둔다 — 떼는 쪽(턴 끝·정지)은 추론하지 않고 적힌 것을 그대로 뗀다(리뷰 B-I1~I4)."""
    marked = st.setdefault("marked", {})
    if emoji in marked.get(mid, []):
        return
    try:
        dc.add_reaction(ch, mid, emoji)
    except SessionError:
        return
    marked.setdefault(mid, []).append(emoji)
    st.setdefault("chans", {})[mid] = str(ch)                 # 스레드 글이면 그 스레드 — 뗄 때 짐작하지 않게
    ever = st.setdefault("ever", {}).setdefault(mid, [])      # 턴 끝이 못 떼고 지나간 것도 다음 턴 끝이 치우게
    if emoji not in ever:
        ever.append(emoji)


def _unmark(dc: "Discord", ch: str, st: dict[str, Any], mid: str, emoji: str, ever: bool = False) -> None:
    """ever=True 면 장부에 '지금 달려 있다'고 안 적혀 있어도 뗀다(밀린 것 치우기 — 없으면 Discord 가 조용히 넘긴다)."""
    marked = st.setdefault("marked", {})
    if emoji not in marked.get(mid, []) and not ever:
        return
    try:
        dc.remove_reaction(ch, mid, emoji)
    except SessionError:
        pass
    if emoji in marked.get(mid, []):
        marked[mid].remove(emoji)
    if mid in marked and not marked[mid]:
        marked.pop(mid)


def clear_marks(dc: "Discord", ch: str, st: dict[str, Any]) -> None:
    """진행 표시를 뗀다(달았던 채널에서 — 스레드 글이면 그 스레드) — 지금 달려 있다고 적힌 것(`marked`)뿐 아니라 **이 지시에 한 번이라도 달았던 것**(`ever`)까지.
    턴 끝 훅이 떼기 전에 빠져나간 턴이 있으면 그 지시엔 표시가 남는데, 그 뒤엔 새 지시가 마지막이 되어
    아무도 옛 지시를 다시 보지 않는다(2026-10-17 #daeun 에 🛑·💬 가 남았다). `ever` 는 성공적으로 뗀 뒤에만
    비우므로 다음 턴 끝이 밀린 것까지 치운다. 이모지 이름으로 짐작하지 않으니 세션이 `react` 로 단 반응은 안 건드린다."""
    everything = st.get("ever") or {}
    chans = st.get("chans") or {}
    for mid in list({**(st.get("marked") or {}), **everything}):
        for e in list(dict.fromkeys(list((st.get("marked") or {}).get(mid) or []) + list(everything.get(mid) or []))):
            _unmark(dc, str(chans.get(mid) or ch), st, mid, e, ever=True)
    st["marked"] = {}
    st["ever"] = {}
    st["chans"] = {}
    st.pop("emoji", None)


def _stopped_after(sd: Path, at: float) -> bool:
    try:
        return at < float((sd / "stopped-at").read_text())
    except (OSError, ValueError):
        return False


_THREAD_TYPES = (10, 11, 12)        # 공지·공개·비공개 스레드
ADOPT_PER_TURN = 1                  # 한 턴에 물어보는 모르는 채널 수 — 훅 예산(10초)을 지킨다


def adopt_prompt_threads(rec: dict[str, Any], sd: Path, prompt: str, chans: set[str]) -> set[str]:
    """넘겨받은 글에 모르는 chat_id 가 있으면 Discord 에 물어 **이 방 채널의 자식 스레드인 것만** 장부에 적는다.
    사람이 방에서 직접 만든 스레드는 봇이 장부에 적기 전에 훅이 먼저 돌 수 있어 첫 글에 표시가 안 붙었다(리뷰 I-C).
    태그의 chat_id 를 그냥 믿으면 안 된다 — 방 사람이 메시지 본문에 가짜 <channel …> 을 적어 넣으면
    마리나가 엉뚱한 채널에 반응·'입력 중…' 을 쏘게 된다. 그래서 부모를 Discord 에 확인한다."""
    ch = str(rec.get("channelId") or "")
    # 가장 최근 태그부터 — 사전순으로 고르면 방 사람이 본문에 적은 가짜 chat_id("1","2")가 앞서서
    # 진짜 새 스레드가 창 밖으로 밀린다(리뷰 I-2)
    order = list(dict.fromkeys(m.group(1) for m in _CHANNEL_TAG.finditer(prompt or "")))
    unknown = [c for c in reversed(order) if c not in chans][:ADOPT_PER_TURN]
    got: set[str] = set()
    for cid in unknown:
        try:
            info = Discord(read_token(load_config()))._req("GET", f"/channels/{cid}")
        except SessionError:
            continue
        if str(info.get("parent_id") or "") == ch and int(info.get("type") or 0) in _THREAD_TYPES:
            remember_room_thread(sd, cid)
            got.add(str(cid))
    return got


ASK_MAX = 60


def _ask_line(prompt: str, mid: str) -> str:
    """받은 글에서 그 메시지 본문의 첫 줄(#상태 작업 중 줄에 '무슨 지시인지'로) — 못 찾으면 빈 문자열."""
    m = re.search(r'message_id=\\?"' + re.escape(mid) + r'\\?"[^>]*>(.*?)</channel>', prompt, re.S)
    line = next((x.strip() for x in (m.group(1) if m else "").splitlines() if x.strip()), "")
    return line if len(line) <= ASK_MAX else line[:ASK_MAX - 1] + "…"


_LAST_MID = re.compile(r'message_id=\\?"(\d+)\\?"')


def _activity_fresh(payload: dict[str, Any], min_gap: float = 5.0) -> bool:
    """도구 호출마다 뜨는 hook-typing 이 떼어 낼 프로세스(python 하나 더)를 띄울 필요가 없는가 — 방금(5초 안) 같은 지시에 표시했으면.
    새 지시(UserPromptSubmit)와 도구 중간에 끼어든 글(기록 끝의 마지막 message_id 가 표시한 것과 다름)은 늘 띄운다(2026-11-09 점검)."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    if not sdir or payload.get("hook_event_name") == "UserPromptSubmit":
        return False
    sd = Path(sdir)
    try:
        if time.time() - (sd / "activity-at").stat().st_mtime >= min_gap:
            return False
        with open(str(payload.get("transcript_path") or "/nonexistent"), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 65536))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    mids = _LAST_MID.findall(tail)
    return bool(mids) and mids[-1] == str(_activity_state(sd).get("mid") or "")


def _hook_activity_locked(payload: dict[str, Any], s: dict[str, Any], sd: Path, ch: str, min_gap: float) -> None:
    at = float(payload.get("_at") or time.time())
    if _stopped_after(sd, at):      # 턴이 끝나기 전에 떠난 훅이 늦게 도착했다 — 끝난 지시에 다시 달지 않는다(실사용)
        return
    prompt = payload.get("hook_event_name") == "UserPromptSubmit"
    # 앱(원격 조작)·터미널에서 직접 들어온 턴은 방에 아무 표시도 하지 않는다 — 그러지 않으면 아무도 말 안 걸었는데
    # '입력 중…' 이 뜨고, 지난 지시에 🛑·도구 이모지가 다시 달린다(방 사람에겐 비서가 혼자 움직이는 것으로 보인다)
    if not prompt and _turn_from_terminal(Path(str(payload.get("transcript_path") or "/nonexistent")), room_chans(s)):
        return
    if prompt:
        clear_suggest(sd, ch, Discord(read_token(load_config())))    # 새 지시 — 지난 추천 버튼은 바로 뗀다
        if (sd / "question.json").exists():                          # 취소돼 PostToolUse 가 안 온 질문도 정리(리뷰 C2)
            import marina_discord_ask
            marina_discord_ask.done(sd, ch, "지나간 질문")
    chans = room_chans(s)
    tr = Path(str(payload.get("transcript_path") or "/nonexistent"))
    pairs = inbound_pairs(tr, chans)
    if prompt:      # 막 받은 메시지는 아직 기록에 없을 수 있다 — 넘겨받은 글에서 직접 읽는다
        text = str(payload.get("prompt") or "")
        def tags() -> list[tuple[str, str]]:
            return [(m.group(2), m.group(1)) for m in _CHANNEL_TAG.finditer(text) if m.group(1) in chans]
        tagged = tags()
        if not tagged:
            # 이 방 글이 하나도 없다 — 사람이 방에서 직접 만든 스레드의 첫 글일 수 있다(봇이 장부에 적기 전).
            # 아는 글이 있을 때는 묻지 않는다: 훅 예산(10초)을 모르는 채널 확인에 뺏기면 그 턴 표시가 다 사라진다(리뷰 I-1)
            new = adopt_prompt_threads(s, sd, text, chans)
            if new:
                chans |= new
                pairs, tagged = inbound_pairs(tr, chans), tags()
        if not tagged or slash_command(text, chans):
            return      # 터미널에서 친 말(옛 메시지에 표시 안 함, 리뷰 B-M3) · /compact(마리나가 🗜️ 로 따로 표시)
        known = {m for m, _ in pairs}
        pairs += [t for t in dict.fromkeys(tagged) if t[0] not in known]
    ids = [m for m, _ in pairs]
    where = dict(pairs)            # 메시지 → 그 글이 있는 채널(스레드면 그 스레드). 반응은 거기에 단다
    mid = ids[-1] if ids else ""
    st = _activity_state(sd)
    stamp = sd / "activity-at"
    try:   # 같은 지시면 5초 간격. 새 지시(끼어든 메시지 포함)는 바로(리뷰 B-M1)
        if not prompt and str(st.get("mid") or "") == mid and time.time() - stamp.stat().st_mtime < min_gap:
            return
    except OSError:
        pass
    stamp.touch()
    dc = Discord(read_token(load_config()))

    def cof(m: str) -> str:      # 그 글이 있는 채널 — 이번 턴에 읽은 것, 없으면 지난번에 적어 둔 것
        return str(where.get(m) or (st.get("chans") or {}).get(m) or ch)
    try:
        dc._req("POST", f"/channels/{cof(mid) if mid else ch}/typing")
    except SessionError:
        pass
    if not mid:
        return
    try:
        acked = (sd / "acked").read_text().strip()
    except OSError:
        acked = ""
    fresh = ids[ids.index(acked) + 1:] if acked in ids else [mid]
    emoji, label, what = ("👀", "받음", "") if prompt else \
        tool_activity(str(payload.get("tool_name") or ""), payload.get("tool_input") or {})
    if st.get("mid") != mid:
        old = str(st.get("mid") or "")
        if old:        # 끼어든 새 지시 — 이전 지시는 '받음'(👀)으로 돌리고, 정지 버튼은 지금 지시에만(리뷰 3·B-I1)
            _unmark(dc, cof(old), st, old, str(st.get("emoji") or ""))
            _unmark(dc, cof(old), st, old, "🛑")
            if old in fresh:
                _mark(dc, cof(old), st, old, "👀")
        for m in fresh[:-1]:                        # 한 번에 읽은 앞 메시지들도 '받음'
            if not (st.get("marked") or {}).get(m):
                _mark(dc, cof(m), st, m, "👀")
        st.update(mid=mid, since=time.time(), ask=_ask_line(str(payload.get("prompt") or ""), mid) if prompt else "")
        st.pop("emoji", None)
        st.pop("doing", None)
        dashboard_signal()
    if not prompt:     # #상태 작업 중 줄의 '지금 하는 일'
        st["doing"] = f"{emoji} {label}" + (f" — {what}" if what else "")
    _mark(dc, cof(mid), st, mid, "🛑")             # 누르면 봇이 이 세션에 Esc(봇 1단계). 턴 끝에 뗀다
    if st.get("emoji") != emoji:
        _mark(dc, cof(mid), st, mid, emoji)
        for o in {str(st.get("emoji") or ""), "👀"} - {"", emoji}:
            _unmark(dc, cof(mid), st, mid, o)
        st["emoji"] = emoji
    try:
        tid = json.loads((sd / "threads.json").read_text(encoding="utf-8")).get(mid)
    except (OSError, ValueError):
        tid = None
    if tid:
        mins = int((time.time() - float(st.get("since") or time.time())) // 60)
        line = f"{emoji} {label}" + (f" — {what}" if what else "") + (f" · {mins}분째" if mins else "")
        try:
            if st.get("status_tid") == tid and st.get("status_msg"):
                dc._req("PATCH", f"/channels/{tid}/messages/{st['status_msg']}",
                        {"content": line, "allowed_mentions": {"parse": []}})
            else:
                r = dc._req("POST", f"/channels/{tid}/messages",
                            {"content": line, "flags": 4096, "allowed_mentions": {"parse": []}})
                st.update(status_tid=tid, status_msg=str(r.get("id") or ""))
        except SessionError:
            pass
    if _stopped_after(sd, at):
        # 잠금을 오래 쥔 사이 턴 끝·정지가 잠금 없이 정리했다 — 방금 단 것을 되돌린다(리뷰 B-I3)
        clear_marks(dc, ch, st)
    _write_json(sd / "activity.json", st)


def notify_exit(ref: str, code: str) -> None:
    try:
        s = find_session(ref)
    except SessionError:
        return                                   # 기동 실패(기록 전) · 이미 rm 된 세션
    mark_down(str(s.get("tmux") or ""))         # 스스로 끝났다 — 봇의 '갑자기 꺼짐' 알림과 겹치지 않게
    if not s.get("channelId"):
        return
    cfg = load_config()
    again = " · 여기에 글을 쓰면 다시 켜져" if cfg.get("wake", True) is not False else ""   # marina_discord_wake 를 import 하지 않는다(알림 경로를 가볍게)
    Discord(read_token_file(token_file(cfg, str(s.get("project") or "")))).send_message(
        str(s["channelId"]), f"⚠ 세션이 꺼졌어 (종료 코드 {code}) — 다시 켜기: `marina session start {ref}`{again}")


def runtime_bin() -> "str | None":
    """runtime(마리나 실행 격리) 명령 — 있으면 `marina` CLI 로만 부른다(스펙 R0·R2, 분리 B). 없으면 None.
    MARINA_RUNTIME_BIN 이 있으면 그것만 본다(테스트·고정 경로, 'none' = 없음). 데몬은 PATH 가 짧아
    ~/.local/bin·플러그인 bin 도 본다."""
    forced = os.environ.get("MARINA_RUNTIME_BIN")
    if forced is not None:
        return forced if forced not in ("", "none") and os.access(forced, os.X_OK) else None
    inst = ""
    try:      # 설치된 marina(runtime) 플러그인의 bin — 데몬 PATH 가 짧아도 찾게(리뷰 D-I3)
        home = Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")
        d = json.loads((home / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))["plugins"]
        es = [e for k, v in d.items() if str(k).startswith("marina@") for e in (v or []) if isinstance(e, dict)]
        es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
        inst = str(Path(str(es[0]["installPath"])) / "bin" / "marina") if es else ""
    except (OSError, ValueError, KeyError, AttributeError):
        inst = ""
    for cand in (shutil.which("marina"), inst, str(Path.home() / ".local" / "bin" / "marina"),
                 str(Path(__file__).resolve().parent.parent.parent / "plugin" / "bin" / "marina")):   # 레포 개발
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def _run_marina(args: list[str], cwd: Path | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
    rb = runtime_bin()
    if not rb:
        raise SessionError("runtime(marina) 이 없어")
    return subprocess.run([rb] + args, cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True, timeout=timeout)


def _git_worktree_add(project: str, task: str, base: str = "") -> Path:
    """runtime 없이 표준 git 워크트리 — runtime 과 같은 위치·브랜치(<root>/.claude/worktrees/<task 의 /:→->, 브랜치=task)."""
    root = project_root(project)
    wt = root / ".claude" / "worktrees" / re.sub(r"[/:]", "-", task)
    if wt.exists():
        raise SessionError(f"이미 있어: {wt}")
    wt.parent.mkdir(parents=True, exist_ok=True)
    has = subprocess.run(["git", "-C", str(root), "show-ref", "--verify", "--quiet", f"refs/heads/{task}"]).returncode == 0
    if not has and not base:
        # runtime 과 같은 규칙 — 원격 기본 브랜치 최신(origin/HEAD), 원격 없거나 실패하면 로컬 HEAD(리뷰 I4: 메인 체크아웃이
        # 다른 브랜치에 있어도 그 커밋을 안고 태어나지 않게)
        rmt = "origin" if subprocess.run(["git", "-C", str(root), "remote", "get-url", "origin"], capture_output=True).returncode == 0 else ""
        if rmt:
            subprocess.run(["git", "-C", str(root), "fetch", "-q", rmt], capture_output=True, timeout=120)
            subprocess.run(["git", "-C", str(root), "remote", "set-head", rmt, "-a"], capture_output=True, timeout=60)
            head = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "--short", f"refs/remotes/{rmt}/HEAD"],
                                  capture_output=True, text=True).stdout.strip()
            if head:
                base = head
    args = ["worktree", "add", str(wt), task] if has else ["worktree", "add", "-b", task, str(wt)] + ([base] if base else [])
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise SessionError("워크트리 생성 실패: " + (r.stderr or r.stdout).strip()[-800:])
    return wt


def worktree_create(project: str, task: str, base: str = "") -> Path:
    if not runtime_bin():
        return _git_worktree_add(project, task, base)
    r = _run_marina(["worktree", "create", task] + ([base] if base else []) + ["--project", project])
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        raise SessionError("워크트리 생성 실패: " + out.strip()[-800:])
    m = re.search(r"✓ 워크트리:\s*(.+)", out)
    if not m:
        raise SessionError("워크트리 경로를 출력에서 찾지 못했어: " + out.strip()[-400:])
    return Path(m.group(1).strip())


def marina_start(root: Path) -> str:
    """실행 환경 시작. 실패해도 세션은 연다 — 실행 환경은 나중에 켜도 된다. 성공이면 빈 문자열.
    runtime 이 없으면 시작할 실행 환경이 없다(조용히 건너뜀)."""
    if not runtime_bin():
        return ""
    try:
        r = _run_marina(["start", "--all"], cwd=root, timeout=900)
    except subprocess.TimeoutExpired:
        return "marina start 가 15분 안에 끝나지 않았어 — marina status 로 확인해"
    if r.returncode == 0:
        return ""
    return "marina start 실패(세션은 열었어): " + (r.stderr or r.stdout or "").strip()[-400:]


# ── 명령 ─────────────────────────────────────────────────────────────────────

def preflight(cfg: dict[str, Any], dc: Discord, project: str, task: str,
              existing: Path | None = None, codex: bool = False, gemini: bool = False) -> dict[str, Any]:
    """아무것도 만들기 전에 전부 본다 — 하나라도 걸리면 SessionError. existing = 옮겨 올 대화의 기존 폴더.
    codex = 코덱스 방: claude 대신 codex 와 계정 폴더(auth.json)를 보고, 채널 겹침은 chat-bot 카테고리에서 본다.
    gemini = 제미나이 방: claude 대신 agy 를 보고, 채널 겹침은 프로젝트 카테고리에서 본다."""
    pc = project_config(cfg, project)
    root = project_root(project)
    tf = project_token_file(cfg, project)     # 프로젝트 토큰이면 전역으로 되돌아가지 않고 분명히 실패한다
    if not _tmux_exe():
        raise SessionError("'tmux' 를 찾지 못했어 (brew install tmux)")
    if codex:
        import marina_codex
        if not shutil.which("codex"):
            raise SessionError("'codex' 를 찾지 못했어 (PATH 확인)")
        auth = marina_codex.codex_home(marina_codex.codex_cfg(cfg)["account"]) / "auth.json"
        if not auth.is_file() or auth.stat().st_size == 0:
            raise SessionError(f"코덱스 계정 로그인이 없어: {auth} (CODEX_HOME={auth.parent} codex login)")
    elif gemini:
        if not shutil.which("agy"):
            raise SessionError("'agy' 를 찾지 못했어 (brew install --cask antigravity-cli)")
    elif not shutil.which("claude"):
        raise SessionError("'claude' 를 찾지 못했어 (PATH 확인)")
    wt = existing or root / ".claude" / "worktrees" / worktree_dirname(task)
    name, sdir, chan = tmux_name(project, task), state_dir(project, task), channel_name(task)
    if existing is None and wt.exists():
        raise SessionError(f"워크트리가 이미 있어: {wt}")
    if existing is not None and any(s.get("kind") not in CHAT_KINDS and _same_root(s, existing) for s in load_sessions()):
        raise SessionError(f"이 폴더엔 이미 세션이 있어: {existing}")
    if tmux_alive(name):
        raise SessionError(f"tmux 세션이 이미 있어: {name}")
    if sdir.exists():
        raise SessionError(f"상태 폴더가 이미 있어: {sdir}")
    if any(s.get("project") == project and s.get("task") == task for s in load_sessions()):
        raise SessionError(f"세션 기록이 이미 있어: {project}/{task}")
    dc.list_channels(cfg["guildId"])      # 토큰·서버 확인 — 워크트리를 만들기 전에(첫 실행에도)
    cat = str((marina_codex.codex_cfg(cfg) if codex else pc).get("categoryId") or "")
    if cat and find_text_channel(dc, cfg["guildId"], cat, chan):
        raise SessionError(f"Discord 채널이 이미 있어: #{chan}")
    return {"root": root, "worktree": wt, "tmux": name, "stateDir": sdir, "channel": chan}


def cmd_new_chat(name: str, from_id: str = "", title: str = "", lobby: bool = False,
                 project: str = CHAT_PROJECT) -> dict[str, Any]:
    """워크트리 없는 채팅 세션. 한 채팅 프로젝트의 세션은 그 프로젝트 폴더 하나(기본 chat = 마리나 모바일 chat 방과
    같은 곳)를 함께 쓴다 — 그동안 만든 파일을 어느 채널에서든 본다. from_id 를 주면 그 대화의 복사본으로 이어 간다."""
    if name.startswith("."):
        raise SessionError(f"채팅 이름은 '.' 으로 시작할 수 없어: {name!r}")
    if not lobby and name == LOBBY_TASK:
        raise SessionError(f"'{LOBBY_TASK}' 는 로비 이름이라 쓸 수 없어")
    if not lobby and sum(1 for s in load_sessions() if s.get("kind") == "chat") >= CHAT_LIMIT:
        raise SessionError(f"채팅방은 최대 {CHAT_LIMIT}개까지야 — 안 쓰는 방을 정리한 뒤 다시 해")
    if from_id:
        try:
            if str(uuid.UUID(from_id)) != from_id.lower():
                raise ValueError
        except ValueError:
            raise SessionError(f"대화 ID 형식이 아니야(UUID): {from_id!r}")
        if not transcript_path(chat_folder(project), from_id.lower()).is_file():
            raise SessionError(f"chat 폴더의 대화가 아니야(기록 없음): {from_id}")
    cfg = load_config()
    if not isinstance(cfg["projects"].get(project), dict):
        cfg["projects"][project] = {"categoryId": None, "allow": []}     # 허용 목록 비움 = chat 역할로만
        save_config(cfg)
    dc = Discord(read_token(cfg))
    tmux, sdir = tmux_name(project, name), state_dir(project, name)
    chan = LOBBY_CHANNEL if lobby else channel_name(name)
    folder = chat_folder(project)
    tf = project_token_file(cfg, project)     # 프로젝트 토큰이면 전역으로 되돌아가지 않고 분명히 실패한다
    if not _tmux_exe():
        raise SessionError("'tmux' 를 찾지 못했어 (brew install tmux)")
    if not shutil.which("claude"):
        raise SessionError("'claude' 를 찾지 못했어 (PATH 확인)")
    if tmux_alive(tmux):
        raise SessionError(f"tmux 세션이 이미 있어: {tmux}")
    if sdir.exists():
        raise SessionError(f"상태 폴더가 이미 있어: {sdir}")
    if any(s.get("project") == project and s.get("task") == name for s in load_sessions()):
        raise SessionError(f"세션 기록이 이미 있어: {project}/{name}")
    dc.list_channels(cfg["guildId"])
    cat = str(cfg["projects"][project].get("categoryId") or "")
    if cat and find_text_channel(dc, cfg["guildId"], cat, chan):
        raise SessionError(f"Discord 채널이 이미 있어: #{chan}")
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    ensure_trusted(folder)
    folder = Path(os.path.realpath(str(folder)))
    record = {"project": project, "task": name, "kind": "chat-lobby" if lobby else "chat", "root": str(folder),
              "tmux": tmux, "stateDir": str(sdir), "rcName": rc_name(project, name), "sessionId": str(uuid.uuid4()),
              "createdAt": int(time.time())}
    if title:
        record["title"] = title
    if from_id:
        record["forkedFrom"] = from_id.lower()
    channel_id = ""
    role_ok = True
    try:
        cat, role_ok = ensure_chat_category(dc, cfg, project)
        ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], chan, cat, LOBBY_TOPIC if lobby else title)
        write_state_dir(sdir, channel_id, cfg["projects"][project].get("allow") or [], tf)
        (sdir / "inbox").mkdir(exist_ok=True)
        write_settings(sdir, chat_root=folder, lobby=lobby, room=channel_id)
        argv = lobby_argv(project, name, record["sessionId"]) if lobby else \
            chat_argv(project, name, record["sessionId"], from_id=from_id.lower(), room_dir=folder)
        tmux_start(tmux, folder, argv, chat_env(sdir), notify_ref=f"{project}/{name}")
    except Exception as exc:
        remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except SessionError:
                pass
        raise SessionError(str(exc))
    record["channelId"] = channel_id
    items = load_sessions()
    items.append(record)
    save_sessions(items)
    warning = "" if role_ok else (
        f"Discord 에 '{project}' 역할이 없어 {project.upper()} 카테고리를 봇과 관리자만 볼 수 있어 — "
        f"역할을 만든 뒤 {project.upper()} 카테고리 권한에 {project} 역할(채널 보기·메시지 보내기·기록 보기)을 추가해")
    try:   # 첫 안내 — 실패해도 방은 연다
        if lobby:
            dc.send_message(channel_id, LOBBY_GUIDE)
        else:      # 방에서 처음 보는 글 — 세션과 같은 봇 명의로
            Discord(read_token_file(tf)).send_message(channel_id, welcome_text(title or name, bool(from_id)))
    except SessionError as exc:
        warning = (warning + " / " if warning else "") + f"안내 메시지 실패: {exc}"
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning=warning)


def welcome_text(title: str, forked: bool) -> str:
    lines = [f"💬 **여기는 '{title}' 대화방이야.** 그냥 편하게 말 걸면 돼."]
    if forked:
        lines.append("• 예전에 하던 대화를 그대로 기억하고 있어. 이어서 얘기하면 돼.")
    lines += ["• 검색, 자료 정리, 문서·표 만들기를 부탁해 봐. 만든 파일은 첨부로 보내 줄게.",
              "• 다른 주제는 #새-대화 에서 새 방을 열어 줘."]
    return "\n".join(lines)


def cmd_dev_lobby(project: str) -> dict[str, Any]:
    """개발 프로젝트 카테고리의 #새-작업 로비. 프로젝트 루트(이미 신뢰된 폴더)에서 도구 없는 제한 세션으로 뜬다.
    첨부 가드 기준은 레포가 아닌 빈 폴더(inbox) — 로비가 레포 파일을 보낼 일은 없다."""
    task = LOBBY_TASK
    if any(s.get("project") == project and s.get("kind") == "dev-lobby" for s in load_sessions()):
        raise SessionError("이 프로젝트엔 로비가 이미 있어 ('marina session ls' 로 확인)")
    cfg = load_config()
    pc = project_config(cfg, project)
    project_root(project)                     # 등록된 프로젝트인지
    dc = Discord(read_token(cfg))
    tmux, sdir = tmux_name(project, task), state_dir(project, task)
    root = sdir / "home"                      # 레포 루트에서 띄우면 레포 설정·훅·CLAUDE.md 가 섞일 수 있다(리뷰) → 빈 폴더
    tf = project_token_file(cfg, project)     # 프로젝트 토큰이면 전역으로 되돌아가지 않고 분명히 실패한다
    if tmux_alive(tmux) or sdir.exists():
        raise SessionError(f"로비 흔적이 남아 있어: {tmux} / {sdir}")
    root.mkdir(parents=True)
    os.chmod(sdir, 0o700)
    root = Path(os.path.realpath(str(root)))
    ensure_trusted(root)          # 새 폴더는 신뢰 확인창에서 멈추고 그동안 플러그인이 안 뜬다(실측)
    record = {"project": project, "task": task, "kind": "dev-lobby", "root": str(root), "tmux": tmux,
              "stateDir": str(sdir), "rcName": rc_name(project, task), "sessionId": str(uuid.uuid4()), "createdAt": int(time.time())}
    channel_id = ""
    try:
        cat = ensure_category(dc, cfg, project)
        ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], DEV_LOBBY_CHANNEL, cat, DEV_LOBBY_TOPIC)
        write_state_dir(sdir, channel_id, pc.get("allow") or [], tf)
        (sdir / "inbox").mkdir(exist_ok=True)
        write_settings(sdir, chat_root=sdir / "inbox", lobby=True)
        tmux_start(tmux, root, lobby_argv(project, task, record["sessionId"], dev=True), chat_env(sdir),
                   notify_ref=f"{project}/{task}")
    except Exception as exc:
        remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except SessionError:
                pass
        raise SessionError(str(exc))
    record["channelId"] = channel_id
    items = load_sessions()
    items.append(record)
    save_sessions(items)
    try:
        dc.send_message(channel_id, DEV_LOBBY_GUIDE)
    except SessionError:
        pass
    try:
        ensure_new_panel(project)
    except SessionError:
        pass                                  # 패널은 봇 틱이 다시 보장한다
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning="")


# ── 새 작업 버튼(스펙 2026-10-05-new-task-button-design) ─────────────────────

CODEX_NEW_TOPIC = "코덱스로 새 작업(워크트리+채널)을 여는 곳 — 버튼을 눌러. 여기선 대화하지 않아"
CODEX_NEW_PANEL_TEXT = "🛠 **코덱스로 새 작업이 필요해?** 프로젝트 버튼을 누르고 뭘 할지 한 줄로 적어 줘 — 워크트리·채널·코덱스 세션을 열어 줄게."
NEW_PANEL_TEXT = "🛠 **새 작업이 필요해?** 버튼을 누르고 뭘 할지 한 줄로 적어 줘 — 워크트리·채널·세션을 열어 줄게."


def ensure_new_panel(project: str) -> bool:
    """dev 로비에 '새 작업 열기' 버튼 패널을 고정으로 하나만. 있으면 그대로(False), 새로 올렸으면 True."""
    lobby = next((s for s in load_sessions() if s.get("project") == project and s.get("kind") == "dev-lobby"), None)
    if not lobby or not lobby.get("channelId"):
        return False
    cfg = load_config()
    pc = project_config(cfg, project)
    dc = Discord(read_token(cfg))
    ch = str(lobby["channelId"])
    cur = pc.get("newPanel")
    if isinstance(cur, dict) and cur.get("channelId") == ch and cur.get("messageId") and \
            dc.message_exists(ch, str(cur["messageId"])):
        return False
    button = {"type": 1, "components": [{"type": 2, "style": 1, "label": "🛠 새 작업 열기",
                                          "custom_id": f"marina-new:{project}"}]}
    mid = dc.post_panel(ch, NEW_PANEL_TEXT, [button])
    if not mid:
        raise SessionError("패널 메시지 ID 를 못 받았어")
    try:
        dc.pin(ch, mid)
    except SessionError:
        pass                                  # pin 실패(권한·50개 제한)해도 패널은 쓸 수 있다
    cfg = load_config()                       # 올리는 사이 바뀐 설정을 덮지 않게 다시 읽어 그 키만 고친다
    project_config(cfg, project)["newPanel"] = {"channelId": ch, "messageId": mid}
    save_config(cfg)
    return True


CODEX_PANEL_MAX = 25                       # 버튼 줄 5개 × 5개


def codex_panel_projects(cfg: dict[str, Any]) -> list[str]:
    """코덱스 #새-작업 버튼의 프로젝트: 설정 codex.projects, 없으면 지금 코덱스 방이 하나라도 있는 프로젝트. 설정에 없는 프로젝트는 뺀다."""
    import marina_codex
    want = marina_codex.codex_cfg(cfg).get("projects")
    if not isinstance(want, list):
        want = [s.get("project") for s in load_sessions() if is_codex(s)]
    out: list[str] = []
    for p in want:
        if isinstance(p, str) and p in cfg["projects"] and p not in out:
            out.append(p)
    return sorted(out)[:CODEX_PANEL_MAX]


def ensure_codex_hub() -> bool:
    """chat-bot(코덱스) 카테고리의 #자료실과 #새-작업 버튼 패널(세션 없음)을 보장한다. 봇 틱이 부른다.
    카테고리가 Discord 에 실제로 없으면 아무것도 안 한다(다시 만드는 건 코덱스 방 만들기뿐). 프로젝트 목록이 비면 자료실·새-작업도 안 만든다.
    패널을 새로 올렸으면 True(목록이 바뀐 옛 패널은 고치기만 해 False)."""
    import marina_codex
    cfg = load_config()
    cat = str(marina_codex.codex_cfg(cfg).get("categoryId") or "")
    if not cat:
        return False
    dc = Discord(read_token(cfg))
    guild = str(cfg["guildId"])
    if not any(str(c.get("id")) == cat and c.get("type") == 4 for c in dc.list_channels(guild)):
        return False
    projects = codex_panel_projects(cfg)
    if not projects:
        return False
    ensure_codex_archive(dc, cfg, cat)

    def codex_now() -> dict[str, Any]:         # 저장 직전 설정을 다시 읽어 그 키만 고친다
        fresh = load_config()
        fresh["codex"] = marina_codex.codex_cfg(fresh)
        return fresh

    cc = cfg["codex"]
    ch = str(cc.get("newChannelId") or "")
    if not (ch and ch in channel_ids(dc, guild)):
        ch = dc.create_text_channel(guild, DEV_LOBBY_CHANNEL, cat, CODEX_NEW_TOPIC)
        fresh = codex_now()
        fresh["codex"]["newChannelId"] = ch
        save_config(fresh)
    cur = cc.get("newPanel")
    rows = [{"type": 1, "components": [{"type": 2, "style": 1, "label": f"🛠 {p} 새 작업 (코덱스)"[:80], "custom_id": f"marina-new:{p}"}
                                        for p in projects[i:i + 5]]} for i in range(0, len(projects), 5)]
    if isinstance(cur, dict) and cur.get("channelId") == ch and cur.get("messageId") and \
            dc.message_exists(ch, str(cur["messageId"])):
        if cur.get("projects") == projects:
            return False
        dc.edit_panel(ch, str(cur["messageId"]), CODEX_NEW_PANEL_TEXT, rows)        # 목록이 바뀌면 옛 패널을 고친다(쌓지 않는다)
        fresh = codex_now()
        fresh["codex"]["newPanel"] = {"channelId": ch, "messageId": str(cur["messageId"]), "projects": projects}
        save_config(fresh)
        return False
    mid = dc.post_panel(ch, CODEX_NEW_PANEL_TEXT, rows)
    if not mid:
        raise SessionError("패널 메시지 ID 를 못 받았어")
    try:
        dc.pin(ch, mid)
    except SessionError:
        pass
    fresh = codex_now()
    fresh["codex"]["newPanel"] = {"channelId": ch, "messageId": mid, "projects": projects}
    save_config(fresh)
    return True


RESERVED_SLUGS = frozenset(("dev", "develop", "main", "master", "prod", "production", "staging", "release", "head"))


def _branches(project: str) -> "set[str]":
    r = subprocess.run(["git", "-C", str(project_root(project)), "for-each-ref", "--format=%(refname)",
                        "refs/heads", "refs/remotes/origin"], capture_output=True, text=True)
    out = set()
    for ref in r.stdout.split() if r.returncode == 0 else []:
        out.add(ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref[len("refs/remotes/origin/"):])
    return out


def suggest_slug(text: str) -> str:
    """haiku 로 영문 slug 한 번(깨끗한 env, 20초). 실패·형식 불일치면 task-MMDD-HHMM."""
    fallback = time.strftime("task-%m%d-%H%M")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"      # 형의 claude.ai 커넥터를 끈다(chat_env 와 같게)
    prompt = ("아래 작업을 나타내는 짧은 영어 이름을 하나만 답해. 영문 소문자·숫자·하이픈만, 40자 이내, 다른 말은 쓰지 마.\n"
              "예: refund-bug-fix\n\n작업: " + text)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(["claude", "-p", "--model", "haiku", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
                                "--no-session-persistence", prompt],
                               capture_output=True, text=True, timeout=20, env=env, cwd=tmp)
    except (OSError, subprocess.SubprocessError):
        return fallback
    lines = (r.stdout or "").strip().splitlines()
    cand = lines[0].strip().strip("`'\"").lower() if r.returncode == 0 and lines else ""
    return cand if _SLUG.fullmatch(cand) and cand not in RESERVED_SLUGS else fallback


def unique_slug(project: str, slug: str) -> str:
    """같은 slug 의 워크트리·세션 기록·상태 폴더·git 브랜치가 이미 있거나 dev·main 같은 예약어면 -2, -3 …"""
    root = project_root(project)
    items = load_sessions()
    branches = _branches(project)
    n = 1
    while True:
        cand = slug if n == 1 else f"{slug}-{n}"
        if not (cand in RESERVED_SLUGS or cand in branches or (root / ".claude" / "worktrees" / worktree_dirname(cand)).exists()
                or any(s.get("project") == project and s.get("task") == cand for s in items)
                or state_dir(project, cand).exists()):
            return cand
        n += 1


def extract_base(project: str, text: str) -> str:
    """'<브랜치>에서' 꼴(여러 개면 '…에서 시작' 우선, 그다음 마지막)이고 실제로 있는 브랜치만. origin 에 있으면 origin/<b>
    (먼저 fetch), 로컬뿐이면 로컬. 없으면 빈 값(기본 = main)."""
    pat = r"(?<![A-Za-z0-9._/-])([A-Za-z0-9][A-Za-z0-9._/-]*)에서"
    cands = re.findall(pat, text)
    if not cands:
        return ""
    cands = [c for c in re.findall(pat + r"\s*시작", text)][::-1] + cands[::-1]      # 우선순위 순
    root = str(project_root(project))
    try:
        subprocess.run(["git", "-C", root, "fetch", "--quiet", "origin"], capture_output=True, timeout=30,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except (OSError, subprocess.SubprocessError):
        pass
    r = subprocess.run(["git", "-C", root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin"],
                       capture_output=True, text=True)
    refs = set(r.stdout.split()) if r.returncode == 0 else set()
    for c in cands:
        if f"refs/remotes/origin/{c}" in refs:
            return f"origin/{c}"
        if f"refs/heads/{c}" in refs:
            return c
    return ""


def task_title(text: str) -> str:
    """채널 주제·제목. open_chat 과 같은 문자(@ < > 줄바꿈 백틱)는 거른다."""
    line = re.sub(r"[@<>`]+", " ", (text.strip().splitlines() or [""])[0])
    line = re.sub(r"\s+", " ", line).strip()
    if not line:
        return "새 작업"
    return line if len(line) <= 40 else line[:40] + "…"


def new_task_first_prompt(text: str, who: str = "형", channel: str = "", mid: str = "") -> str:
    """첫 지시. 메시지 ID 가 있으면 다른 들어오는 메시지와 같은 <channel …> 태그로 감싸 reply_to·progress 가 자연스럽게."""
    note = ("[Discord 새 작업 버튼] 위 메시지는 형이 이 작업으로 채널을 열며 남긴 첫 지시야. 이걸 받아 시작해. "
            "진행·결과·질문은 이 채널 reply 로.")
    if not (channel and mid):
        return f"[Discord 새 작업 버튼] 형이 이 작업으로 채널을 열었어: {text}\n" + note.split("야. ", 1)[1]
    who = re.sub(r"[\s\"<>`@\\]+", " ", who).strip()[:40] or "형"
    body = text.replace("</channel", "<\u200b/channel")
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    return (f'<channel source="plugin:discord:discord" chat_id="{channel}" message_id="{mid}" user="{who}" ts="{ts}">\n'
            f'{body}\n</channel>\n{note}')


def chat_env(sdir: Path) -> dict[str, str]:
    return dict(session_env(sdir, chat=True), ENABLE_CLAUDEAI_MCP_SERVERS="false")   # 형의 claude.ai 커넥터 끔


TAKE_MAX_FILE = 50 * 1024 * 1024          # 첨부 한 개 — 열어보기 서버 상한(marina_view.MAX_BYTES)과 같다(넘으면 페이지에 못 싣는다, 테스트가 강제)
TAKE_MAX_ROOM = 500 * 1024 * 1024         # 방 하나의 assets 합계
_TAKE_NAME_BAD = re.compile(r"[^A-Za-z0-9._\-\u3131-\u318e\uac00-\ud7a3]")
_TAKE_EXTS = frozenset("png jpg jpeg gif webp heic heif bmp tif tiff svg pdf txt md html htm csv json mp4 mov mp3 wav m4a "
                       "doc docx xls xlsx ppt pptx zip".split())      # name 에 준 꼬리가 이 확장자일 때만 버린다(v1.2 의 .2 는 이름의 일부)
_TAKE_RESERVED = _CHAT_CONFIG_NAMES + ("settings.json", "settings.local.json")


def _take_name(want: str, original: str) -> tuple[str, str]:
    """저장 이름 (줄기, 확장자). NFC → 허용 문자 외엔 '_', 확장자는 늘 원본 것.
    최종 이름(줄기+확장자)이 열어보기가 막는 이름(.env·id_ …)이거나 설정 파일 이름(CLAUDE.md·settings.json …)이면 앞에 '_'."""
    ext = re.sub(r"[^A-Za-z0-9]", "", Path(original).suffix)[:8].lower()
    base = unicodedata.normalize("NFC", want.strip() or Path(original).stem)
    if want.strip():
        m = re.search(r"(?<=.)\.([A-Za-z0-9]{1,5})$", base)
        if m and m.group(1).lower() in _TAKE_EXTS:
            base = base[:m.start()]
    stem = _TAKE_NAME_BAD.sub("_", base).lstrip(".")[:80] or "file"
    ext = "." + ext if ext else ""
    import marina_view
    if marina_view.blocked_name(Path(stem + ext)) or (stem + ext).casefold() in _TAKE_RESERVED:
        stem = "_" + stem
    return stem, ext


def _copy_limited(src: Any, dst: Any, size: int) -> None:
    """size 바이트까지만 복사한다 — 재는 사이 원본이 커져도 그만큼만."""
    left = size
    while left > 0:
        chunk = src.read(min(1 << 20, left))
        if not chunk:
            break
        dst.write(chunk)
        left -= len(chunk)


def _take_attachment(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """수신함(<상태 폴더>/inbox)의 일반 파일을 작업 폴더 rooms/<방 channelId>/assets/ 로 복사한다. 채팅방은 Bash 가 없어 직접 못 옮긴다.
    원본은 자기 방 수신함 안만(심볼릭 링크·.. 거절), 대상은 그 방 폴더만(방끼리·공개 링크로 안 섞이게). 돌려주는 것은 방 폴더·작업 폴더 기준 경로."""
    if rec.get("kind") != "chat" or not rec.get("root"):
        raise SessionError("take_attachment 는 채팅방 전용이야")
    raw = str(args.get("path") or "").strip()
    if not raw or "\x00" in raw:
        raise SessionError("path 가 필요해(수신함 파일의 경로나 이름)")
    if ".." in Path(raw).parts:
        raise SessionError("'..' 이 든 경로는 쓸 수 없어")
    inbox = os.path.realpath(str(Path(str(rec["stateDir"])) / "inbox"))
    lex = raw if os.path.isabs(raw) else os.path.join(inbox, raw)
    lex = os.path.normpath(lex)
    for base in (inbox, os.path.join(str(rec["stateDir"]), "inbox")):
        if lex.startswith(base + os.sep):
            rel = os.path.relpath(lex, base)
            break
    else:
        raise SessionError(f"이 방의 수신함 파일만 가져올 수 있어: {raw}")
    cur = inbox
    for part in Path(rel).parts:            # 중간 폴더·파일이 링크면 거절
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise SessionError(f"링크는 가져올 수 없어: {raw}")
    if not os.path.isfile(cur):
        raise SessionError(f"수신함에 그런 파일이 없어: {raw}")
    root = Path(os.path.realpath(str(rec["root"])))
    room = str(rec.get("channelId") or "")
    if not re.fullmatch(r"\d{1,25}", room):
        raise SessionError("이 방의 기록에 채널 id 가 없어")
    dest_dir = root / "rooms" / room / "assets"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise SessionError("이 방의 첨부 폴더를 만들 수 없어 — 이 컴퓨터 주인에게 알려라")
    if os.path.realpath(str(dest_dir)) != str(dest_dir):          # 링크로 다른 곳을 가리키면 거절
        raise SessionError("이 방의 첨부 폴더가 이상해 — 이 컴퓨터 주인에게 알려라")
    try:
        src_fd = os.open(cur, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise SessionError(f"파일을 열 수 없어: {raw}")
    tmp = dest_dir / f".take-{uuid.uuid4().hex}.tmp"
    try:
        size = os.fstat(src_fd).st_size
        if size > TAKE_MAX_FILE:
            raise SessionError(f"파일이 너무 커서({size // 1048576}MB) 가져올 수 없어 — {TAKE_MAX_FILE // 1048576}MB 까지만 돼")
        used = sum(p.stat().st_size for p in dest_dir.rglob("*") if p.is_file())
        if used + size > TAKE_MAX_ROOM:
            raise SessionError("더 못 가져온다 — 이 방에서 받은 사진이 500MB 를 넘었다. 이 컴퓨터 주인에게 정리를 부탁하라고 알려라")
        stem, ext = _take_name(str(args.get("name") or ""), os.path.basename(cur))
        try:
            with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out, \
                    os.fdopen(src_fd, "rb", closefd=False) as src:
                _copy_limited(src, out, size)
            n = 1
            while True:                                      # 같은 이름이 있으면 -2, -3 (link 는 덮어쓰지 않는다)
                fname = f"{stem}{ext}" if n == 1 else f"{stem}-{n}{ext}"
                try:
                    os.link(str(tmp), str(dest_dir / fname))
                    break
                except FileExistsError:
                    n += 1
        except OSError:
            raise SessionError("파일을 가져오지 못했어 — 잠시 뒤 다시 해 보고, 계속 안 되면 이 컴퓨터 주인에게 알려라")
    finally:
        os.close(src_fd)
        with contextlib.suppress(OSError):
            tmp.unlink()
    kb = f"{size / 1048576:.1f}MB" if size >= 1048576 else f"{max(size // 1024, 1)}KB"
    return (f"가져왔어: rooms/{room}/assets/{fname} ({kb})\n"
            f"- 방 폴더 기준: assets/{fname}\n- 작업 폴더 기준: rooms/{room}/assets/{fname}\n"
            f"이 사진을 쓰는 HTML 은 `rooms/{room}/` 폴더 안에 만들어라(예: rooms/{room}/page.html 에서 src=\"assets/{fname}\") — "
            "다른 곳에 두면 미리보기·열어보기 링크에 사진이 안 실린다.")


def _shared_target(args: dict[str, Any]) -> tuple[dict[str, Any], Path, Path, "tuple[str, ...]"]:
    """공유·내보내기가 다룰 파일을 고른다 — (세션, 파일, 렌더 서버가 내줄 뿌리, 막을 폴더).
    방 폴더 밖·설정 파일·다른 방 자료는 여기서 거른다."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
    if not rec:
        raise SessionError("이 세션의 기록을 찾지 못했어")
    root = Path(os.path.realpath(str(rec["root"])))
    raw = str(args.get("path") or "")
    if not raw:
        raise SessionError("path 가 필요해")
    path = Path(os.path.realpath(raw if os.path.isabs(raw) else str(root / raw)))
    if not str(path).startswith(str(root) + os.sep) or not path.is_file():
        raise SessionError(f"이 폴더 안 파일만 공유할 수 있어: {raw}")
    parts_cf = [x.casefold() for x in path.relative_to(root).parts]
    if ".claude" in parts_cf or parts_cf[-1] in _CHAT_CONFIG_NAMES:
        raise SessionError(f"설정 파일은 공유할 수 없어: {raw}")
    serve_root, block = root, ()
    if rec.get("kind") in CHAT_KINDS:
        room = str(rec.get("channelId") or "")
        if _room_violation(_rooms_segments(root, str(path)), room, False):
            raise SessionError("다른 방 폴더의 파일은 공유할 수 없어 — 이 방 폴더(rooms/<이 방 id>/) 안 파일만")
        mine = Path(os.path.realpath(str(root / "rooms" / room))) if room else None
        if mine is not None and str(path).startswith(str(mine) + os.sep):
            serve_root = mine                    # 방 폴더 안 페이지는 그 방 폴더만 내주는 렌더 서버로(다른 방 자료를 싣지 못하게)
        else:
            block = ("rooms",)                   # 맨 위 페이지는 rooms/ 를 못 싣는다
    return rec, path, serve_root, block


def _room_outdir(rec: dict[str, Any], name: str) -> Path:
    """내보낸 것도 그 방 폴더 안에 둔다(rooms/<방 id>/<name>) — 맨 위에 쌓으면 다른 방이 읽고,
    같은 이름 페이지끼리 덮어쓴다(리뷰 I1). 받은 첨부(take_attachment)와 같은 울타리."""
    if rec.get("kind") != "chat" or not rec.get("root"):
        raise SessionError("이 도구는 채팅방 전용이야")
    room = str(rec.get("channelId") or "")
    if not re.fullmatch(r"\d{1,25}", room):        # isdigit() 은 '²' 도 참 — 형제 코드(take_attachment)와 같은 잣대로
        raise SessionError("이 방의 채널을 찾지 못했어")
    return Path(os.path.realpath(str(rec["root"]))) / "rooms" / room / name


def _make_pdf(args: dict[str, Any]) -> str:
    """make_pdf — 인쇄용. 리플렛·제안서는 그림이 아니라 PDF 로 넘긴다(만드는법/리플렛.md)."""
    import marina_share
    rec, path, serve_root, block = _shared_target(args)
    if path.suffix.lower() not in (".html", ".htm"):
        raise SessionError("HTML 만 PDF 로 뽑을 수 있어")
    out, why = marina_share.export_pdf(path, serve_root, _room_outdir(rec, "인쇄본"), block=block)
    if not out:
        raise SessionError(f"PDF 를 뽑지 못했어: {why}")
    return f"인쇄용 PDF 야 — reply 의 files 로 첨부해:\n{out}"


def _make_image(args: dict[str, Any]) -> str:
    """make_image — HTML 을 쇼핑몰에 그대로 올릴 제 크기 PNG 로. 미리보기(폰 폭)와 쓰임이 다르다."""
    import marina_share
    rec, path, serve_root, block = _shared_target(args)
    if path.suffix.lower() not in (".html", ".htm"):
        raise SessionError("HTML 만 이미지로 뽑을 수 있어")
    def num(key: str, default: int, lo: int, hi: int) -> int:
        got = args.get(key)
        try:
            v = default if got is None or got == "" else int(got)      # 0 은 기본값이 아니라 범위 오류다(리뷰 S5)
        except (TypeError, ValueError):
            raise SessionError(f"{key} 는 숫자여야 해")
        if not lo <= v <= hi:
            raise SessionError(f"{key} 는 {lo}~{hi} 사이여야 해")
        return v
    width = num("width", marina_share.UPLOAD_WIDTH, 320, 2000)
    slice_h = num("slice", marina_share.UPLOAD_SLICE, 600, 8000)
    files, why = marina_share.export_html(path, serve_root, _room_outdir(rec, "이미지"),
                                          width=width, slice_h=slice_h, block=block)
    if not files:
        raise SessionError(f"이미지를 뽑지 못했어: {why}")
    return (f"올릴 수 있는 {width}px 이미지야 — reply 의 files 로 첨부해:\n" + "\n".join(str(f) for f in files)
            + (f"\n{why}" if why else ""))


_OPEN_CHAT_SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string", "description": "채널 이름: 영문 소문자·숫자·하이픈 (예: wedding-prep)"},
                   "title": {"type": "string", "description": "한글 제목 (예: 웨딩 준비)"}},
    "required": ["name", "title"]}
_LOBBY_TOOLS = [
    {"name": "open_chat", "description": "CHAT 카테고리에 새 대화방(채널+세션)을 연다. 방 링크를 돌려준다.",
     "inputSchema": _OPEN_CHAT_SCHEMA},
    {"name": "list_chats", "description": "지금 있는 대화방 목록(이름·제목·링크).",
     "inputSchema": {"type": "object", "properties": {}}}]
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


def lobby_tool(name: str, args: dict[str, Any]) -> str:
    """로비 MCP 도구 실행. 실패는 SessionError(사용자에게 그대로 보일 문장)."""
    cfg = load_config()
    link = "https://discord.com/channels/" + str(cfg["guildId"]) + "/{}"
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    me = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
    project = str((me or {}).get("project") or CHAT_PROJECT)
    dev = not is_chat_project(project)
    if name == "list_chats":
        rows = [f"- {s.get('title') or s['task']} ({s['task']}): {link.format(s.get('channelId'))}"
                for s in load_sessions() if s.get("project") == project and s.get("kind") not in LOBBY_KINDS]
        return "\n".join(rows) or ("아직 작업 채널이 없어" if dev else "아직 대화방이 없어")
    if name == "open_chat":
        slug, title = str(args.get("name") or ""), str(args.get("title") or "").strip()
        if not _SLUG.fullmatch(slug):
            raise SessionError("방 이름은 영문 소문자·숫자·하이픈만 (예: wedding-prep)")
        if not title or len(title) > 80:
            raise SessionError("제목이 필요해(80자 이내)")
        if re.search(r"[@<>\n\r`]", title):
            raise SessionError("제목에 @ < > ` 줄바꿈은 쓸 수 없어")
        if dev:
            # 서비스 자동 실행은 수 분 걸려 도구 호출이 끊긴다 — 세션 안에서 marina start
            r = cmd_new(project, slug, start=False, title=title)
            try:
                Discord(read_token(cfg)).send_message(str(r["channelId"]),
                    f"🛠 **'{title}' 작업 채널이야.** 워크트리: `{r['root']}`\n"
                    "• 여기서 지시하면 돼. 서비스가 필요하면 'marina start 해줘' 라고 해.")
            except SessionError:
                pass
            return f"열었어: {title} → {r['url']}"
        r = cmd_new_chat(slug, title=title, project=project)
        return f"열었어: {title} → {r['url']}" + (f"\n(참고: {r['warning']})" if r.get("warning") else "")
    raise SessionError(f"없는 도구: {name}")


_CHAT_TOOLS_MCP = [
    {"name": "share_file",
     "description": "만든 결과물을 Discord 로 보낼 준비를 한다. 열어보기 주소를 만들고(주소를 못 만들 때만 HTML·md 미리보기 사진), #자료실 에도 모아 올린다. "
                    "결과물을 만들면 **시키지 않아도** 하나씩 이걸로 넘기고, 돌려받은 파일을 **전부** reply 의 files 로 "
                    "첨부하고 열어보기 주소를 reply 본문에 넣어라 — 파일 이름만 적어 주는 것은 안 보낸 것이다"
                    "(상대는 이 컴퓨터의 폴더를 볼 수 없다).",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "이 폴더 안 파일 경로(상대·절대)"},
                                    "title": {"type": "string", "description": "결과물 제목(자료실 표시용)"}},
                     "required": ["path"]}},
    {"name": "make_image",
     "description": "다 만든 HTML 을 올릴 수 있는 제 크기 PNG 로 뽑는다(쇼핑몰 상세페이지·리플렛). 미리보기(폰 폭 확인용)와 달리 그대로 올리는 그림이다. "
                    "길면 섹션 경계에서 여러 장으로 나눠 준다. 돌려받은 파일들을 reply 의 files 로 첨부해라.",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "이 방 폴더 안 HTML 경로"},
                                    "width": {"type": "integer", "description": "가로 픽셀(기본 860 — 네이버 스마트스토어. 쿠팡은 780)"},
                                    "slice": {"type": "integer", "description": "한 장의 최대 세로 픽셀(기본 3000)"}},
                     "required": ["path"]}},
    {"name": "make_pdf",
     "description": "다 만든 HTML 을 인쇄용 PDF 로 뽑는다(리플렛·제안서). 페이지에 쓴 @page 규격(A4·재단 여백)을 그대로 지킨다. "
                    "돌려받은 파일을 reply 의 files 로 첨부해라.",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "이 방 폴더 안 HTML 경로"}},
                     "required": ["path"]}},
    {"name": "take_attachment",
     "description": "Discord 로 받은 첨부(수신함)를 이 방 폴더(rooms/<방 id>/assets/)로 가져온다. HTML·문서에 넣을 사진은 먼저 이걸로 가져와라. "
                    "돌려받은 경로 안내대로 HTML 은 rooms/<방 id>/ 안에 만들고 src 는 assets/파일 로 쓴다.",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "수신함 파일의 경로나 파일 이름(download_attachment 가 알려 준 것)"},
                                    "name": {"type": "string", "description": "저장할 파일 이름(선택, 확장자는 원본 것을 쓴다)"}},
                     "required": ["path"]}},
    {"name": "ask_terminal",
     "description": "직접 돌려 봤는데 사람 입력(금고 잠금 해제, 로그인의 비번·2FA, 래퍼의 확인 입력)에 막힌 명령만 Discord 에 [터미널에서 열기] 버튼으로 넘긴다. "
                    "상대가 누르면 이 워크트리 폴더의 터미널에 명령이 입력만 돼 있고 Enter 는 상대가 친다. 개발 세션 전용. 한 줄 명령만.",
     "inputSchema": {"type": "object",
                     "properties": {"command": {"type": "string", "description": "입력해 둘 명령(한 줄, 개행 불가)"},
                                    "why": {"type": "string", "description": "왜 필요한지 한 줄(Discord 메시지에 표시)"}},
                     "required": ["command"]}},
    {"name": "remind_at",
     "description": "한 번만 울리는 알림을 예약한다 — 그 시각에 마리나가 이 방에 글을 넣어 주고, 그때 네가 상대에게 알린다. "
                    "\"내일 9시 30분에 ○○ 알려줘\" 같은 부탁에 쓴다. 매일 같은 시각(아침 브리핑)은 이걸로 하는 게 아니다. "
                    "시각은 네가 오늘 날짜를 보고 'YYYY-MM-DD HH:MM' 으로 바꿔서 준다. 달력 일정과는 별개다 — "
                    "일정에도 넣어야 하면 calendar_add 를 따로 쓴다.",
     "inputSchema": {"type": "object",
                     "properties": {"when": {"type": "string", "description": "알릴 시각 'YYYY-MM-DD HH:MM'(이 컴퓨터 시간)"},
                                    "text": {"type": "string", "description": "그때 알릴 내용(500자 이내). 네가 그 시각에 말할 문구다"}},
                     "required": ["when", "text"]}},
    {"name": "remind_list",
     "description": "이 방에 예약해 둔 알림 목록(시각·내용·번호).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "remind_cancel",
     "description": "예약해 둔 알림을 지운다. 번호는 remind_list 로 확인한다.",
     "inputSchema": {"type": "object",
                     "properties": {"id": {"type": "string", "description": "예약 번호"}},
                     "required": ["id"]}},
    {"name": "open_thread",
     "description": "이 방에 이름 붙인 주제 스레드를 만든다(예: 'cellabo'). 한 주제를 길게 이어 갈 때 — 방이 섞이지 않는다. "
                    "돌려받은 스레드 ID 를 reply 의 chat_id 로 쓰면 그 스레드에 글이 간다. 스레드에서 상대가 하는 말도 이 방으로 들어온다. "
                    "중간 진행 보고(progress)와는 다른 것이다.",
     "inputSchema": {"type": "object",
                     "properties": {"name": {"type": "string", "description": "스레드 이름(90자 이내)"}},
                     "required": ["name"]}},
    {"name": "progress",
     "description": "아직 안 끝난 작업의 중간 보고를 지시 하나당 진행 글 하나에 남긴다(알림 없이). 같은 message_id 면 같은 글의 진행 메시지 하나를 고쳐 쓴다"
                    "(줄마다 새 메시지가 쌓이지 않고, 앞 줄 3개가 작게 남는다). 최종 결과는 진행 글이 아니라 채널에 reply 로 보낸다.",
     "inputSchema": {"type": "object",
                     "properties": {"message_id": {"type": "string", "description": "지시한 Discord 메시지 ID(<channel> 태그의 message_id)"},
                                    "text": {"type": "string", "description": "진행 한 줄"}},
                     "required": ["message_id", "text"]}}]


THREAD_KINDS = ("진행", "조사", "역할", "리드")      # 인덱스 = 순위. 스레드 이름은 '종류 · 내용', 종류는 올라가기만 한다
RENAME_RETRY = 300.0                                 # 이름 바꾸기가 실패(429 등)하면 이만큼 뒤에 다시


def _json_list(path: Path) -> list[Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return d if isinstance(d, list) else []


def _kinds(sd: Path) -> dict[str, Any]:
    """mid → {k: 지금 이름의 종류 순위, retry: 이 시각 전엔 이름 바꾸기를 다시 안 한다}. 깨졌으면 빈 것."""
    try:
        d = json.loads((sd / "threads-kind.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _write_kinds(sd: Path, mid: str, entry: dict[str, Any]) -> None:
    d = _kinds(sd)
    d.pop(mid, None)
    d[mid] = entry
    _write_json(sd / "threads-kind.json", dict(list(d.items())[-50:]))


def _thread_kind(sd: Path, mid: str, text: str) -> tuple[int, str]:
    """그 지시 스레드에 고정된 에이전트(agent-threads.json)로 (종류 순위, 스레드 이름). 에이전트가 없으면 '진행 · 세션 첫 줄'.
    리드 > 역할(researcher 아닌 에이전트, 역할 없는 것 포함) > 조사(researcher 만) > 진행. 내용 = 그 종류를 정한 첫 에이전트의 설명."""
    mine = [v for v in _agent_pins(sd).values() if str(v["mid"]) == mid]
    rank, first = 0, None
    for v in mine:
        r = 3 if v.get("role") == "lead" else 1 if v.get("role") == "researcher" else 2
        if r > rank:
            rank, first = r, v
    if first is None:
        return 0, ("진행 · " + re.sub(r"\s+", " ", text))[:90]
    desc = re.sub(r"\s+", " ", str(first.get("desc") or "")).strip()
    return rank, (THREAD_KINDS[rank] + (" · " + desc if desc else ""))[:90]


def _maybe_rename(dc: "Discord", sd: Path, mid: str, tid: str, rank: int, name: str) -> None:
    """종류가 올라갔으면 스레드 이름을 한 번 바꾼다. 실패는 조용히 — 기록해 두고 RENAME_RETRY 뒤에 다시."""
    cur = _kinds(sd).get(mid) or {}
    if rank <= int(cur.get("k") or 0) or time.time() < float(cur.get("retry") or 0):
        return
    try:
        dc._req("PATCH", f"/channels/{tid}", {"name": name})
        _write_kinds(sd, mid, {"k": rank, "retry": 0})
    except Exception:
        _write_kinds(sd, mid, {"k": int(cur.get("k") or 0), "retry": time.time() + RENAME_RETRY})


def _forum_posts() -> dict[str, Any]:
    try:
        d = json.loads((marina_home() / FORUM_POSTS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _update_forum_posts(change: Any) -> None:
    """forum-posts.json 은 세션 MCP·훅·봇 데몬이 함께 고친다 — 잠금 안에서 다시 읽고, 고치고, 쓴다.
    `change(posts)` 가 False 를 돌려주면 쓰지 않는다. Discord 를 부르는 동안 옛 사본을 들고 있다가 덮어쓰지 않게 호출 쪽은 부른 뒤에 이걸 쓴다."""
    lockf = _wait_lock(marina_home() / "forum-posts.lock")
    try:
        posts = _forum_posts()
        if change(posts) is not False:
            _write_json(marina_home() / FORUM_POSTS, posts)
    finally:
        if lockf:
            lockf.close()


def room_channel(channel: str) -> str:
    """포럼 글 id 면 그 글이 속한 방 채널 id, 아니면 그대로."""
    entry = _forum_posts().get(str(channel))
    return str(entry["channelId"]) if isinstance(entry, dict) and entry.get("channelId") else str(channel)


def remember_forum_post(tid: str, entry: dict[str, Any]) -> None:
    def add(posts: dict[str, Any]) -> None:
        posts.pop(tid, None)
        posts[tid] = entry
        rooms = {k for k, v in posts.items() if isinstance(v, dict) and v.get("kind") == "room"}
        keep = set(list(k for k in posts if k not in rooms)[-FORUM_POSTS_MAX:]) | rooms     # 방끼리 고정 글은 한도 밖 — 밀려나면 새 글이 생기고 옛 글은 무시된다
        for k in [k for k in posts if k not in keep]:
            del posts[k]
    _update_forum_posts(add)


def forget_forum_post(tid: str) -> None:
    _update_forum_posts(lambda posts: posts.pop(tid, None) is not None and None)


def _create_forum_post(dc: "Discord", cfg: dict[str, Any], rec: dict[str, Any], mid: str, text: str) -> str:
    """지시 하나의 포럼 글을 만든다 — 제목 [task] 지시 첫 줄, 첫 글 = 원래 메시지 링크 + 본문, 태그 진행중.
    형 메시지에는 알림 없는 답으로 글 링크만 남긴다. 포럼이나 글을 못 만들면(권한·커뮤니티 아닌 서버 등) ""
    를 돌려 부르는 쪽이 옛 스레드로 가게 한다 — 진행이 사라지지 않는 게 우선."""
    room = str(rec.get("channelId") or "")
    try:
        fid, tags = ensure_forum(dc, cfg, rec)
        try:
            body = str((dc._req("GET", f"/channels/{room}/messages/{mid}") or {}).get("content") or "").strip()
        except SessionError:
            body = ""                       # 지워졌거나 스레드에서 온 글 — 진행 줄로 대신한다
        lines = [ln.strip() for ln in (body or text).splitlines() if ln.strip()] or [text]
        title = f"[{rec.get('task')}] {' '.join(lines[0].split())}"[:100]
        first = f"https://discord.com/channels/{cfg['guildId']}/{room}/{mid}\n" + "\n".join(lines[:6])[:1500]
        made = dc._req("POST", f"/channels/{fid}/threads", {
            "name": title, "auto_archive_duration": 60,
            "applied_tags": [tags["진행중"]] if "진행중" in tags else [],
            "message": {"content": first, "flags": 4096, "allowed_mentions": {"parse": []}}})
        tid = str(made["id"])
    except (SessionError, KeyError, TypeError, OSError):      # 진행이 사라지는 것보다 옛 스레드가 낫다 — 쓰기 실패도 같이
        return ""
    remember_forum_post(tid, {"ref": f"{rec.get('project')}/{rec.get('task')}", "mid": mid, "channelId": room,
                              "sessionId": _live_sid(rec)})         # 이 지시를 받은 대화 — 나중에 이 글에 덧붙이면 그 대화로 돌아간다
    try:
        dc._req("POST", f"/channels/{room}/messages", {
            "content": f"📋 진행 → <#{tid}>", "flags": 4096,
            "message_reference": {"message_id": mid, "fail_if_not_exists": False},
            "allowed_mentions": {"parse": [], "replied_user": False}})
    except SessionError:
        pass                                # 링크 답은 있으면 좋은 것 — 글은 이미 만들어졌다
    return tid


ARCHIVE_AFTER = 24 * 3600.0            # 완료로 닫힌 글을 '완료' 보관 포럼으로 옮기기까지
ARCHIVE_BATCH = 5                      # 한 번에 옮기는 글 수
ARCHIVE_PAGES = 10                     # 원본 메시지를 거슬러 읽는 쪽 수(100개씩)
ARCHIVE_TEXT_MAX = 5700               # 3 메시지(1900자씩)에 들어가는 만큼 — 넘으면 가운데를 줄인다
ARCHIVE_DENIED_WAIT = 24 * 3600.0      # 원본 삭제가 403 이면 이만큼 아무것도 안 한다(복사본만 쌓이지 않게)
FORUM_ARCHIVE_TOPIC = "끝난 지시의 글 — 하루 지나면 마리나가 📋작업 포럼에서 이리 옮겨"


def _archive_holder(cfg: dict[str, Any], forum_id: str) -> "dict[str, Any] | None":
    """포럼 id 가 forumChannelId 인 프로젝트(또는 codex) 설정."""
    import marina_codex
    for h in (cfg.get("projects") or {}).values():
        if isinstance(h, dict) and str(h.get("forumChannelId") or "") == forum_id:
            return h
    holder = marina_codex.codex_cfg(cfg)                # 사본 — cfg 에 붙여야 거기에 적은 forumArchiveChannelId 가 저장된다
    if forum_id and str(holder.get("forumChannelId") or "") == forum_id:
        cfg["codex"] = holder
        return holder
    return None


def _archive_forum(dc: "Discord", cfg: dict[str, Any], holder: dict[str, Any], src: dict[str, Any]) -> str:
    """같은 카테고리의 '<포럼 이름>-완료' 포럼 id — 저장된 게 Discord 에 있으면 그대로, 없으면 만들어 holder 에 적는다."""
    guild = str(cfg["guildId"])
    cid = str(holder.get("forumArchiveChannelId") or "")
    chans = dc.list_channels(guild)
    if cid and any(str(c.get("id")) == cid and c.get("type") == 15 for c in chans):
        return cid
    made = dc.create_forum(guild, f"{src.get('name') or FORUM_CHANNEL.format('')}-완료",
                           str(src.get("parent_id") or holder.get("categoryId") or ""), FORUM_ARCHIVE_TOPIC, ("완료",))
    holder["forumArchiveChannelId"] = str(made["id"])
    save_config(cfg)
    return str(made["id"])


def _archive_body(dc: "Discord", tid: str) -> str:
    """원본 글의 메시지들(시작 메시지 + 답 + 진행 최종본)을 시간순으로 이은 본문."""
    rows: list[Any] = []
    before = ""
    for _ in range(ARCHIVE_PAGES):                  # 최근 것부터 before= 로 거슬러 — 100개 넘는 글도 처음까지
        page = dc._req("GET", f"/channels/{tid}/messages?limit=100" + (f"&before={before}" if before else "")) or []
        page = [r for r in page if isinstance(r, dict) and str(r.get("id") or "").isdigit()]
        rows += page
        if len(page) < 100:
            break
        before = str(min(int(r["id"]) for r in page))
    try:                                            # 포럼 글 id == 시작 메시지 id — 쪽수 한도에 걸려도 시작 메시지는 빠지지 않게
        first = dc._req("GET", f"/channels/{tid}/messages/{tid}")
        if isinstance(first, dict) and first.get("content"):
            rows.append(first)
    except SessionError:
        pass
    rows = sorted({str(r["id"]): r for r in rows}.values(), key=lambda r: int(r["id"]))
    text = "\n\n".join(str(r.get("content") or "").strip() for r in rows if str(r.get("content") or "").strip())
    if len(text) > ARCHIVE_TEXT_MAX:
        head = 1500
        text = text[:head] + "\n…\n" + text[-(ARCHIVE_TEXT_MAX - head - 3):]
    return text or "(빈 글)"


def _forget_instruction(entry: dict[str, Any], tid: str) -> None:
    """옮긴 글을 방의 지시→글 연결에서 뺀다 — 늦게 오는 줄이 지운 글로 가지 않게. 못 해도 옮김은 끝난 것."""
    rec = next((x for x in load_sessions() if str(x.get("channelId")) == str(entry.get("channelId"))), None)
    mid = str(entry.get("mid") or "")
    if not rec or not mid or not rec.get("stateDir"):
        return
    sd = Path(str(rec["stateDir"]))
    try:
        threads = json.loads((sd / "threads.json").read_text(encoding="utf-8"))
        if str(threads.get(mid)) == tid:
            del threads[mid]
            _write_json(sd / "threads.json", threads)
        live = _read_live(sd)
        if live.pop(mid, None) is not None:
            _write_json(sd / PROGRESS_LIVE, live)
    except (OSError, ValueError, AttributeError):
        pass


def move_done_posts(now: "float | None" = None, limit: int = ARCHIVE_BATCH) -> list[str]:
    """태그 '완료' 로 닫힌 지 하루 지난 포럼 글을 '완료' 보관 포럼으로 옮긴다(복사 → 원본 삭제). 옮긴 글 id 들.
    형(2026-12-03): «삭제 대신 완료 포럼으로 옮기기». 원본 삭제가 403 이면 원본은 두고 하루 동안 아무것도 안 한다."""
    now = time.time() if now is None else now
    picked: list[str] = []
    blocked = [False]

    def pick(posts: dict[str, Any]) -> "bool | None":
        changed = False
        due = []
        for tid, e in posts.items():
            if not isinstance(e, dict) or e.get("kind") == "room" or e.get("tag") != "완료":
                continue
            if now - float(e.get("deniedAt") or 0) < ARCHIVE_DENIED_WAIT and e.get("deniedAt"):
                blocked[0] = True
            if not e.get("doneAt"):
                e["doneAt"] = now           # 옛 완료 글 — 처음 본 시각부터 하루
                changed = True
            elif now - float(e["doneAt"]) >= ARCHIVE_AFTER:
                due.append((float(e["doneAt"]), tid))
        picked.extend(t for _, t in sorted(due))
        return None if changed else False

    _update_forum_posts(pick)
    if blocked[0]:
        return []
    cfg = load_config()
    dc = Discord(read_token(cfg))
    moved: list[str] = []
    failed = 0

    def is_done(t: str) -> bool:                    # 그 사이 다시 열렸으면(태그가 완료가 아니면) 건드리지 않는다
        cur = _forum_posts().get(t)
        return isinstance(cur, dict) and cur.get("tag") == "완료"

    for tid in picked:
        if len(moved) >= max(0, limit) or failed >= 3:
            break
        entry = _forum_posts().get(tid)
        if not isinstance(entry, dict) or entry.get("tag") != "완료":
            continue
        try:
            copied = str(entry.get("copiedTo") or "")
            if not copied:
                try:
                    src = dc._req("GET", f"/channels/{tid}") or {}
                except DiscordError as exc:
                    if exc.code != 404:
                        raise
                    forget_forum_post(tid)          # 원본이 이미 없다 — 장부만 정리
                    _forget_instruction(entry, tid)
                    continue
                holder = _archive_holder(cfg, str(src.get("parent_id") or ""))
                if holder is None:                  # 어느 프로젝트의 포럼도 아니다 — 영영 못 옮기니 대기열에서 뺀다
                    forget_forum_post(tid)
                    continue
                afid = _archive_forum(dc, cfg, holder, dc._req("GET", f"/channels/{src.get('parent_id')}") or {})
                text = _archive_body(dc, tid)
                chunks = [text[i:i + 1900] for i in range(0, len(text), 1900)][:3]
                made = dc._req("POST", f"/channels/{afid}/threads", {
                    "name": str(src.get("name") or "완료")[:100], "auto_archive_duration": 60,
                    "message": {"content": chunks[0], "flags": 4096, "allowed_mentions": {"parse": []}}})
                copied = str(made["id"])
                _update_forum_posts(lambda p, t=tid, c=copied: p[t].__setitem__("copiedTo", c) if t in p else False)   # 이어 쓰다 실패해도 다시 복사하지 않게
                for c in chunks[1:]:
                    dc._req("POST", f"/channels/{copied}/messages", {"content": c, "flags": 4096, "allowed_mentions": {"parse": []}})
            if not is_done(tid):                    # 복사하는 사이 다시 열렸다 — 복사본은 지우고 원본은 둔다
                try:
                    dc._req("DELETE", f"/channels/{copied}")
                    _update_forum_posts(lambda p, t=tid: p[t].pop("copiedTo", None) and None if t in p else False)
                except SessionError:
                    pass
                continue
            try:
                dc._req("DELETE", f"/channels/{tid}")
            except DiscordError as exc:
                if exc.code == 403:         # 스레드 관리 권한이 없다 — 원본은 두고 하루 쉰다
                    _update_forum_posts(lambda p, t=tid: p[t].__setitem__("deniedAt", now) if t in p else False)
                    sys.stderr.write(f"move_done_posts: {tid} 삭제 권한 없음(403) — 복사본 {copied} 은 남는다\n")
                    break
                if exc.code != 404:
                    raise
            forget_forum_post(tid)
            _forget_instruction(entry, tid)
            moved.append(tid)
        except DiscordError as exc:                 # 이 글만 안 된다 — 뒤 글은 계속(세 번 연달아 안 되면 그만)
            failed += 1
            sys.stderr.write(f"move_done_posts: {tid} 실패: {exc!r}\n")
        except (SessionError, KeyError, TypeError, ValueError, OSError) as exc:    # 연결 자체가 안 된다
            sys.stderr.write(f"move_done_posts: {tid} 실패: {exc!r}\n")
            break
    return moved


PROGRESS_LIVE = "progress-live.json"   # 방 상태 폴더 — 지시(mid) → {msg, tid, lines, t0, project, done}
PROGRESS_LIVE_MAX = 50
PROGRESS_PREV = 3                      # 머리 줄 아래에 작게 보이는 앞 줄 수
PROGRESS_LOCK_WAIT = 20.0              # progress.lock 대기 — 못 잡으면 이번 줄은 버린다(첫 POST 가 둘이 되지 않게)
PROGRESS_LINE_MAX = 1400              # 줄 하나 — 머리 + 앞 3줄 + 끝 줄이 1900자 안에 들어가게


def _read_live(sd: Path) -> dict[str, Any]:
    try:
        d = json.loads((sd / PROGRESS_LIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _progress_text(e: dict[str, Any], done: bool = False) -> str:
    """진행 메시지 본문 — `⏳ 지금 줄` / 앞 줄 3개(최근 것 위)를 작게 / `시작 HH:MM · N분째`. 끝났으면 머리가 ✅."""
    lines = [str(x) for x in e.get("lines") or []] or [""]
    t0 = float(e.get("t0") or time.time())
    mins = max(1, int((time.time() - t0) / 60))
    prev = [f"-# · {' '.join(x.split())[:120]}" for x in reversed(lines[-1 - PROGRESS_PREV:-1])]
    foot = f"-# 시작 {time.strftime('%H:%M', time.localtime(t0))} · {mins}분 걸림" if done \
        else f"-# 시작 {time.strftime('%H:%M', time.localtime(t0))} · {mins}분째"
    return "\n".join([("✅ " if done else "⏳ ") + lines[-1][:PROGRESS_LINE_MAX], *prev, foot])[:1900]


def _progress_patch(dc: "Discord", e: dict[str, Any], content: str) -> str:
    """진행 메시지를 고친다 → ok · gone(404, 지워짐) · denied(403, 남의 글) · error(일시 오류).
    닫힌 스레드(400 50083)는 스레드를 열고 한 번 더 — 닫힌 스레드의 메시지는 고칠 수 없다."""
    path = f"/channels/{e['tid']}/messages/{e['msg']}"
    for attempt in (0, 1):
        try:
            dc._req("PATCH", path, {"content": content, "allowed_mentions": {"parse": []}})
            return "ok"
        except DiscordError as exc:
            if exc.code == 404:
                return "gone"
            if exc.code == 403:
                return "denied"
            if exc.code != 400 or attempt:
                return "error"
            try:
                dc._req("PATCH", f"/channels/{e['tid']}", {"archived": False})
            except SessionError:
                return "error"
        except SessionError:
            return "error"
    return "error"


def _progress_line(dc: "Discord", sd: Path, project: str, tid: str, mid: str, text: str) -> None:
    """지시 하나의 진행 메시지에 한 줄을 더한다 — 처음만 POST(알림 없이), 그 뒤는 그 메시지를 PATCH.
    404(지워짐)일 때만 새로 쓴다. 그 밖의 일시 오류는 줄만 기록한다(새 글을 만들어 도배하지 않게).
    MCP(방)·봇 데몬(서브에이전트 줄)·Stop 훅이 겹치니 progress.lock 안에서 읽고-고치고-쓴다.
    잠금을 못 잡으면 이번 줄은 버린다 — 잠금 없이 들어가 첫 POST 가 둘이 되는 것보다 낫다."""
    lockf = _try_lock(sd / "progress.lock", PROGRESS_LOCK_WAIT)
    if lockf is None:
        return
    try:
        live = _read_live(sd)
        e = live.get(mid)
        if isinstance(e, dict) and str(e.get("tid")) == tid and e.get("msg"):
            e["lines"] = (list(e.get("lines") or []) + [text[:PROGRESS_LINE_MAX]])[-(PROGRESS_PREV + 1):]
            e.pop("done", None)                       # 끝난 글에 늦게 온 줄 — ⏳ 로 되살린다(닫을 때 다시 ✅)
            res = _progress_patch(dc, e, _progress_text(e))
        else:
            e = {"msg": "", "tid": tid, "lines": [text[:PROGRESS_LINE_MAX]], "t0": time.time(), "project": project}
            res = "gone"
        if res == "gone":
            made = dc._req("POST", f"/channels/{tid}/messages",
                           {"content": _progress_text(e), "flags": 4096, "allowed_mentions": {"parse": []}})   # 4096 = 알림 없이
            e["msg"] = str((made or {}).get("id") or "")
        live.pop(mid, None)
        live[mid] = e
        _write_json(sd / PROGRESS_LIVE, dict(list(live.items())[-PROGRESS_LIVE_MAX:]))
    finally:
        if lockf:
            lockf.close()


def finish_progress(sd: Path, mid: str) -> None:
    """지시가 끝났다 — 진행 메시지 머리를 ✅ 로. 닫기 **전에** 부른다(닫힌 스레드의 메시지는 고칠 수 없다).
    그 글을 쓴 방의 봇 토큰으로 고친다(다른 봇의 글은 403) — 부르는 쪽이 어떤 토큰을 들고 있든.
    성공·404·403 이면 done, 일시 오류면 done 이 아니라 다음 기회에 다시(잠금을 못 잡은 것도 같다)."""
    if not mid:
        return
    lockf = _try_lock(sd / "progress.lock", PROGRESS_LOCK_WAIT)
    if lockf is None:
        return
    try:
        live = _read_live(sd)
        e = live.get(mid)
        if not isinstance(e, dict) or e.get("done") or not e.get("msg"):
            return
        try:
            dc = Discord(read_token_file(token_file(load_config(), str(e.get("project") or ""))))
        except (SessionError, KeyError, OSError):
            return
        if _progress_patch(dc, e, _progress_text(e, done=True)) != "error":
            e["done"] = True
            _write_json(sd / PROGRESS_LIVE, live)
    finally:
        if lockf:
            lockf.close()


def _progress(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """지시 메시지에 스레드를 열고(처음 한 번) 진행 한 줄을 알림 없이 남긴다."""
    mid, text = str(args.get("message_id") or ""), str(args.get("text") or "").strip()
    if not re.fullmatch(r"\d{1,25}|M\d+", mid):
        raise SessionError("message_id 는 지시 메시지의 숫자 ID 여야 해")
    if not text:
        raise SessionError("text 가 비었어")
    cfg = load_config()
    dc = Discord(read_token_file(token_file(cfg, str(rec.get("project") or ""))))   # 세션 자신이 부르는 도구 — 세션과 같은 봇
    tf = Path(str(rec["stateDir"])) / "threads.json"
    try:
        threads = json.loads(tf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        threads = {}
    tid = str(threads.get(mid) or "")
    sd = Path(str(rec["stateDir"]))
    rank, name = _thread_kind(sd, mid, text)
    created = not tid
    forum_post = bool(tid) and tid in _forum_posts()
    if created:
        tid = _create_forum_post(dc, cfg, rec, mid, text)        # 포럼을 못 쓰면 "" — 옛 스레드로
        forum_post = bool(tid)
        if not tid:
            try:
                tid = str(dc._req("POST", f"/channels/{rec['channelId']}/messages/{mid}/threads",
                                  {"name": name, "auto_archive_duration": 60})["id"])
            except DiscordError as exc:
                if exc.code == 403:
                    return ("스레드를 만들 권한이 없어(봇 역할에 '공개 스레드 만들기' 필요) — "
                            "이번엔 채널에 진행 메시지 하나를 reply 로 보내고 edit_message 로 갱신해")
                if exc.code == 404:
                    return ("그 메시지에는 스레드를 달 수 없어(스레드에서 온 글이거나 지워진 글) — "
                            "진행 상황은 그 글이 온 곳에 reply 로 한 줄 보내면 돼")
                raise
            _write_kinds(sd, mid, {"k": rank, "retry": 0})
        threads[mid] = tid
        tf.write_text(json.dumps(dict(list(threads.items())[-50:]), ensure_ascii=False) + "\n", encoding="utf-8")
    af = tf.with_name("threads-archived.json")
    was_archived = mid in _json_list(af)
    if forum_post and not created and (_forum_posts().get(tid) or {}).get("tag") in ("완료", "끊김"):
        set_post_state(dc, tid, "진행중", archived=False)       # 완료로 닫힌 글·끊겼다 이어진 글은 다시 연다
    _progress_line(dc, sd, str(rec.get("project") or ""), tid, mid, text)       # 글 안 진행 메시지 하나를 고쳐 쓴다
    if not created and not was_archived and not forum_post:      # 포럼 글 제목은 지시를 그대로 둔다
        _maybe_rename(dc, sd, mid, tid, rank, name)           # 종류가 올라갔을 때만 — 접힌 스레드는 건드리지 않는다
    af = tf.with_name("threads-archived.json")                 # 다시 열렸으니 턴이 끝나면 다시 접는다
    try:
        arch = json.loads(af.read_text(encoding="utf-8"))
        if mid in arch:
            _write_json(af, [m for m in arch if m != mid])
    except (OSError, ValueError, TypeError):
        pass
    return f"스레드에 남겼어(thread {tid}). 끝나면 결과는 채널에 reply 로."


REMINDERS = "reminders.json"        # 한 번만 울리는 알림 예약 — 매일 같은 시각은 brief.json(아침 브리핑)이 맡는다
REMINDERS_MAX = 50                  # 방 하나가 들 수 있는 예약 수
REMIND_LATE_S = 2 * 3600.0          # 이만큼 늦으면 '늦었다'고 알려 주고 보낸다(맥이 꺼져 있었던 등)
REMIND_GIVEUP_S = 24 * 3600.0       # 이만큼 지난 건 보내지 않는다 — 지난 알림이 다음날 울리면 더 헷갈린다
REMIND_TRIES = 8                    # 보내다 실패하면 이만큼까지 다시(백오프와 함께 — 재시작 중 1~2분에 버리지 않게)
REMIND_BACKOFF_S = 60.0             # 실패 뒤 다시 해 볼 때까지 — tries 에 따라 배로, REMIND_BACKOFF_MAX_S 까지
REMIND_BACKOFF_MAX_S = 1800.0
REMIND_MAX_AHEAD_S = 366 * 86400.0  # 이보다 먼 미래는 받지 않는다(오타로 2099년을 넣는 것 방지)
REMIND_POLL_S = 30.0                # 데몬이 알림 때를 보는 주기 — at 이 분 단위라 이보다 늦지 않게
_WHEN_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})$")


def reminders_path() -> Path:
    return marina_home() / REMINDERS


@contextlib.contextmanager
def reminders_lock() -> Any:
    """`reminders.json` 을 읽고 쓰는 **모든** 경로가 이 잠금 안에서 한다 — 보내는 쪽이 say 를 기다리는
    동안(최대 30분) 방이 예약을 더 하면, 끝에서 옛 스냅샷을 통째로 쓰며 그 예약이 사라졌다(리뷰 C1).
    보내기 자체는 잠금 밖에서 하고, 한 건의 결과만 이 잠금 안에서 반영한다.
    **기다리는 잠금이고 다시 들어갈 수 없다(flock)** — 이 안에서 또 이 잠금을 잡는 함수를
    (예: _update_one) 부르면 그 방은 영구히 멈춘다."""
    import fcntl
    marina_home().mkdir(parents=True, exist_ok=True)
    f = open(marina_home() / "reminders.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f
    finally:
        f.close()


def load_reminders() -> list[dict[str, Any]]:
    """예약 목록(이른 것부터). 깨졌으면 빈 목록 — 알림 때문에 데몬이 멈추지 않게.
    **id 가 없는 줄은 들이지 않는다** — 보내는 쪽이 id 로 그 한 건만 고치므로, id 가 없으면
    보낸 뒤에도 목록에 남아 30초마다 영구히 다시 보낸다(리뷰 A)."""
    try:
        d = json.loads(reminders_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [r for r in d if isinstance(r, dict) and r.get("id") and r.get("ref")
            and r.get("at") and r.get("text")] if isinstance(d, list) else []
    seen: set[str] = set()                      # 손으로 고쳐 id 가 겹치면 _update_one 이 둘 다 건드린다
    rows = [r for r in rows if not (str(r["id"]) in seen or seen.add(str(r["id"])))]
    rows.sort(key=lambda r: str(r.get("at")))
    return rows


def save_reminders(rows: list[dict[str, Any]]) -> None:
    _write_json(reminders_path(), rows)


def parse_when(when: str) -> "datetime.datetime":
    """'2026-10-27T09:30' 또는 '2026-10-27 09:30' 만 받는다 — 상대적인 말('내일')은 부르는 쪽이 날짜로 바꿔 넘긴다."""
    m = _WHEN_RE.match(str(when).strip())
    if not m:
        raise SessionError("시각은 '2026-10-27 09:30' 처럼 날짜와 시:분으로 줘")
    y, mo, d, h, mi = (int(x) for x in m.groups())
    try:
        return datetime.datetime(y, mo, d, h, mi)
    except ValueError:
        raise SessionError("없는 날짜·시각이야") from None


def _remind_at(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """한 번만 울리는 알림을 예약한다. 그 시각에 마리나가 이 방에 글을 넣고, 세션이 상대에게 알린다."""
    ref = f"{rec.get('project')}/{rec.get('task')}"
    text = " ".join(str(args.get("text") or "").split())
    if not text:
        raise SessionError("알릴 내용(text)이 필요해")
    if len(text) > 500:
        raise SessionError("알릴 내용은 500자까지야")
    at = parse_when(str(args.get("when") or ""))
    now = datetime.datetime.now()
    if at <= now:
        raise SessionError(f"지난 시각이야(지금 {now:%Y-%m-%d %H:%M}) — 앞으로의 시각을 줘")
    if (at - now).total_seconds() > REMIND_MAX_AHEAD_S:
        raise SessionError("1년 뒤까지만 예약할 수 있어 — 연도를 잘못 쓴 게 아닌지 봐")
    rid = uuid.uuid4().hex[:6]
    with reminders_lock():
        rows = load_reminders()
        if len([r for r in rows if r.get("ref") == ref]) >= REMINDERS_MAX:
            raise SessionError(f"이 방 예약이 {REMINDERS_MAX}개 꽉 찼어 — 필요 없는 걸 먼저 지워(remind_cancel)")
        rows.append({"id": rid, "ref": ref, "channelId": str(rec.get("channelId") or ""),
                     "at": at.strftime("%Y-%m-%dT%H:%M"), "text": text, "madeAt": time.time()})
        save_reminders(rows)
    return (f"예약했어: {at:%m월 %d일 %H:%M} — \"{text}\" (번호 {rid})\n"
            "그 시각에 마리나가 이 방에 넣어 줄 테니, 그때 상대에게 알려 주면 돼. 지우려면 remind_cancel 에 이 번호를.")


def _remind_list(rec: dict[str, Any], args: dict[str, Any]) -> str:
    ref = f"{rec.get('project')}/{rec.get('task')}"
    mine = [r for r in load_reminders() if r.get("ref") == ref]
    if not mine:
        return "예약해 둔 알림이 없어"
    return "\n".join(f"- {r['at'].replace('T', ' ')} · {r['text']} (번호 {r.get('id') or '?'})" for r in mine)


def _remind_cancel(rec: dict[str, Any], args: dict[str, Any]) -> str:
    ref, rid = f"{rec.get('project')}/{rec.get('task')}", str(args.get("id") or "").strip()
    if not rid:
        raise SessionError("지울 예약 번호(id)가 필요해 — remind_list 로 확인해")
    with reminders_lock():
        rows = load_reminders()
        gone = [r for r in rows if r.get("ref") == ref and str(r.get("id")) == rid]
        if not gone:
            raise SessionError(f"이 방에 번호 {rid} 예약이 없어")
        save_reminders([r for r in rows if not (r.get("ref") == ref and str(r.get("id")) == rid)])
    return f"지웠어: {gone[0]['at'].replace('T', ' ')} · {gone[0]['text']}"


TOPIC_ARCHIVE_MINS = 10080      # 주제 스레드는 7일 열어 둔다(진행 스레드의 60분과 다르다 — 사람이 이어서 말하는 곳)


def _put_members(dc: "Discord", tid: str, uids: list[str], tried: list[str]) -> int:
    """스레드에 사람을 넣는다(넣은 수). 개별 실패는 넘어간다 — 역할이 없어 채널을 못 보는 사람 등."""
    n = 0
    for uid in uids:
        if uid in tried:
            continue
        tried.append(uid)
        try:
            dc._req("PUT", f"/channels/{tid}/thread-members/{uid}")
            n += 1
        except SessionError:
            pass
    return n


def _join_thread(dc: "Discord", sd: Any, channel: str, tid: str, members: int = 0) -> str:
    """방 사람을 스레드에 넣고 안내 한 줄을 돌려준다. Discord 스레드는 **들어가 있는 사람의** 사이드바에만
    뜬다 — 넣어 주지 않으면 방 사람이 채널 옆 스레드 목록을 뒤져야 찾는다(형 2026-10-21: "왜 왼쪽 채널 밑에
    안 나와?"). `PUT …/thread-members/{uid}` 는 멱등이라 이미 있는 스레드에 다시 불러도 안전하다
    (리뷰 I-1: 그래서 '이미 있어' 경로도 이걸 부른다 — 안 그러면 먼저 만든 스레드는 복구할 길이 없다).
    `members` = 지금 스레드 멤버 수(아는 경우). 1(봇만)보다 많으면 **열어 달라고 한 사람만** 넣는다 —
    Leave Thread 를 누른 사람을 부를 때마다 다시 끌어오지 않게(리뷰 S-1)."""
    tried: list[str] = []
    asker = asker_id(dc, sd, channel)
    joined = _put_members(dc, tid, [asker] if asker else [], tried)      # 열어 달라고 한 사람은 늘 1순위
    if members <= 1:
        # 허용 목록이 있으면 그게 명시적 명단이다 — 관측(최근 발화자)은 그게 없거나,
        # 낡아서 한 명도 못 넣었을 때만 쓴다(리뷰 S-3·S-6)
        joined += _put_members(dc, tid, room_people(sd, channel), tried)
        if joined == 0:
            joined += _put_members(dc, tid, recent_room_people(dc, channel), tried)
    if joined:
        return f"방 사람 {joined}명이 들어가 있어(사이드바에 보인다). "
    if members > 1:
        return "이미 사람이 들어가 있어. "
    if tried:
        return ("방 사람을 스레드에 넣지 못했어 — 사이드바엔 안 보일 수 있으니 "
                "채널 이름 옆 스레드 목록에서 열라고 알려 줘. ")
    return "사이드바엔 안 보일 수 있어 — 채널 이름 옆 스레드 목록에서 열라고 알려 줘. "


def _open_thread(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """이 방에 이름 붙인 주제 스레드를 만든다. 진행 스레드(_progress)와 달리 머리 메시지가 없고 접히지 않는다."""
    if rec.get("kind") not in CHAT_KINDS:
        raise SessionError("open_thread 는 대화방 전용이야")
    flat = re.sub(r"\s+", " ", str(args.get("name") or ""))      # 줄바꿈·탭은 공백으로(Cc 라서 먼저 지우면 단어가 붙는다)
    name = "".join(c for c in flat if unicodedata.category(c) not in ("Cc", "Cf")).strip()
    if not name:
        raise SessionError("스레드 이름이 필요해")
    if len(name) > 90:
        raise SessionError("스레드 이름은 90자까지야")
    if re.search(r"[<>@`]", name):                      # 줄바꿈은 위에서 이미 공백으로 바뀐다
        raise SessionError("스레드 이름에 @ < > ` 는 쓸 수 없어")
    cfg = load_config()
    sd = str(rec.get("stateDir") or "/nonexistent")
    link = f"https://discord.com/channels/{cfg['guildId']}/"
    dc = Discord(read_token_file(token_file(cfg, str(rec.get("project") or ""))))   # 세션 자신이 부르는 도구 — 세션과 같은 봇
    same = [t for t, v in room_threads(sd).items() if str(v.get("name") or "") == name]
    if same:      # 봇은 스레드를 지울 수 없다(Manage Threads 없음) — 같은 이름을 또 만들면 영구히 쌓인다
        try:      # 사람이 손으로 지웠을 수도 있다 — 그때만 장부에서 빼고 새로 만든다(리뷰 I-3·S7)
            info = dc._req("GET", f"/channels/{same[-1]}")
            # 먼저 만든 스레드도 멤버를 채운다. 이미 사람이 있으면(member_count > 1) 지시자만 — 리뷰 S-1
            note = _join_thread(dc, sd, str(rec["channelId"]), same[-1],
                                int((info or {}).get("member_count") or 0))
            return (f"'{name}' 스레드는 이미 있어 (id {same[-1]})\n{link}{same[-1]}\n"
                    + note + "reply 의 chat_id 를 이 id 로 보내면 돼.")
        except DiscordError as exc:
            if exc.code != 404:
                raise
            forget_room_threads(sd, same, keep_named=False)
    try:
        tid = str(dc._req("POST", f"/channels/{rec['channelId']}/threads",
                          {"name": name, "type": 11, "auto_archive_duration": TOPIC_ARCHIVE_MINS})["id"])
    except DiscordError as exc:
        if exc.code == 403:
            raise SessionError("스레드를 만들 권한이 없어 — 봇 역할에 '공개 스레드 만들기'가 필요해") from None
        raise
    remember_room_thread(sd, tid, name)      # 훅·깨우기가 이 스레드 글을 이 방 지시로 보게(쓰기 실패는 안 터진다 —
                                             # 여기서 터지면 세션이 방금 만든 id 를 잃고 또 만든다, 리뷰 I-E)
    note = _join_thread(dc, sd, str(rec["channelId"]), tid)
    return (f"'{name}' 스레드를 열었어 (id {tid})\n{link}{tid}\n"
            "이 주제 글은 reply 의 chat_id 를 이 스레드 id 로 보내. 스레드에서 상대가 하는 말도 이 방 세션으로 들어온다. "
            + note + "한 번 만든 스레드는 지울 수 없으니 같은 주제면 이 id 를 계속 써라. "
            f"{TOPIC_ARCHIVE_MINS // 1440}일 동안 아무 말이 없으면 Discord 가 접는데, 그땐 방에 쓰거나 글을 보내면 다시 열린다.")


def _ask_terminal(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """사람이 직접 실행할 명령을 [터미널에서 열기] 링크 버튼으로 채널에 보낸다. 대시보드·runtime 없이 discord 플러그인(marina_termbridge)이 혼자 한다."""
    if rec.get("kind") in CHAT_KINDS:
        raise SessionError("ask_terminal 은 개발 세션 전용이야")
    command, why = str(args.get("command") or ""), str(args.get("why") or "").strip()
    if not command.strip():
        raise SessionError("command 가 필요해")
    import marina_termbridge as tb
    import marina_view as mv
    ask_human = "이 명령은 맥 앞에서 직접 실행해 달라고 형에게 reply 로 부탁해(명령 원문을 같이 적어)"
    cfg = load_config()
    if mv.term_url(cfg, "x") is None:      # 공개 주소(view.publicBase)가 없으면 폰에서 열 링크를 못 만든다 — 터미널도 안 띄운다
        raise SessionError(f"터미널 링크를 만들지 못했어(view.publicBase 가 설정돼 있지 않아) — {ask_human}")
    try:
        token = tb.create(str(rec["root"]), command, why, str(rec.get("channelId") or ""))   # 개행·제어 문자·1500자 초과는 여기서 거부
    except ValueError as exc:
        raise SessionError(f"터미널을 만들지 못했어({str(exc)[:200]}) — {ask_human}")
    url = str(mv.term_url(cfg, token))
    # 보이는 명령 = 실제 명령: 자르지 않고, 명령 안의 백틱보다 긴 울타리로 감싼다
    fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", command)), default=0) + 1)
    why = "".join(c for c in re.sub(r"\s+", " ", why) if unicodedata.category(c) not in ("Cc", "Cf"))   # 한 줄·보이지 않는 문자 제거
    esc_why = re.sub(r"([\\`*_~|>#\[\]()])", r"\\\1", why.replace("@", ""))[:300]   # 마크다운 링크·서식이 렌더되지 않게
    head = ("🖥 " + esc_why + "\n") if why else "🖥 터미널에서 직접 실행해 줘\n"
    try:
        Discord(read_token(cfg))._req("POST", f"/channels/{rec['channelId']}/messages", {
            "content": f"{head}{fence}\n{command}\n{fence}", "allowed_mentions": {"parse": []},
            "components": [{"type": 1, "components": [{"type": 2, "style": 5, "label": "터미널에서 열기", "url": url}]}]})
    except Exception as exc:        # 버튼을 못 보내도 세션이 막히지 않게 — 같은 안내로(떠 있던 터미널은 치운다)
        tb.revoke(token)
        raise SessionError(f"터미널 버튼을 못 보냈어({str(exc)[:200]}) — {ask_human}")
    return "버튼 보냈어 — 명령이 끝나면 알림이 와. 결과는 형이 넘겨 줄 때까지 기다려."


PREVIEW_KEEP_S = 3600.0


def prune_previews(max_age: float = PREVIEW_KEEP_S) -> int:
    """개발 방 미리보기 그림은 디스코드 첨부로 올라가면(사본이 디스코드에) 다 쓴 중간 파일 — 1시간 지난 것은 지운다.
    정리 없이 1001장·511MB 가 쌓였다(형 2026-11-09 "파일로 던지고 지우면"). 새 미리보기를 만들 때마다 전체를 한 번 훑는다."""
    base = marina_home() / "share-previews"
    cut, n = time.time() - max_age, 0
    try:
        dirs = list(base.iterdir())
    except OSError:
        return 0
    for d in dirs:
        try:
            for f in d.iterdir():
                if f.is_file() and f.stat().st_mtime < cut:
                    f.unlink()
                    n += 1
        except OSError:
            continue
    return n


def _dev_preview_dir(rec: dict[str, Any]) -> Path:
    """개발 세션 미리보기 폴더 — 워크트리 밖(git add 로 딸려 가지 않게) + 상태 폴더 밖(공식 Discord 플러그인이 자기 상태 폴더 안
    파일 첨부를 'refusing to send channel state' 로 거부한다, 2026-10-05 실측)."""
    return marina_home() / "share-previews" / f"{rec.get('project')}-{rec.get('task')}"


def _codex_tool_names() -> "frozenset[str]":
    import marina_codex
    return marina_codex.DISCORD_TOOL_NAMES


def chat_tool(name: str, args: dict[str, Any]) -> str:
    """채팅·개발 세션 MCP 도구. 실패는 SessionError."""
    if name in _codex_tool_names():
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not is_codex(rec):
            raise SessionError(f"없는 도구: {name}")
        import marina_codex
        return marina_codex.discord_tool(rec, name, args)
    if name == "ask_terminal":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise SessionError("이 세션의 기록을 찾지 못했어")
        return _ask_terminal(rec, args)
    if name == "take_attachment":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec:
            raise SessionError("이 세션의 기록을 찾지 못했어")
        return _take_attachment(rec, args)
    if name in ("remind_at", "remind_list", "remind_cancel"):
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise SessionError("이 세션의 기록을 찾지 못했어")
        if rec.get("kind") != "chat":
            raise SessionError("알림 예약은 대화방 전용이야")
        return {"remind_at": _remind_at, "remind_list": _remind_list, "remind_cancel": _remind_cancel}[name](rec, args)
    if name == "open_thread":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise SessionError("이 세션의 기록을 찾지 못했어")
        return _open_thread(rec, args)
    if name == "progress":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise SessionError("이 세션의 기록을 찾지 못했어")
        return _progress(rec, args)
    if name in ("make_image", "make_pdf"):
        return _make_image(args) if name == "make_image" else _make_pdf(args)
    if name != "share_file":
        raise SessionError(f"없는 도구: {name}")
    import marina_share
    rec, path, serve_root, block = _shared_target(args)
    root = Path(os.path.realpath(str(rec["root"])))
    files, notes = [path], []
    if rec.get("kind") not in CHAT_KINDS:
        prune_previews()
    cfg = load_config()
    view_url = ""
    if path.suffix.lower() in _VIEW_SUFFIXES:
        # 폰·다른 사람이 여는 보기 주소 — discord 가 혼자 한다(링크가 열쇠, 기한 없음). 개발·채팅 세션 둘 다
        import marina_view
        if not marina_view.public_url(cfg, "x"):
            notes.append("(열어보기 주소는 아직 설정 전이라 생략 — 첨부만 보내. 설정은 형이 `marina-session view-setup`)")
        else:
            try:
                url = marina_view.public_url(cfg, marina_view.create(str(root), str(path), str(rec.get("channelId") or "")))
                view_url = url
                notes.append(f"열어보기: {url} — reply 본문에 이 주소를 넣어")
            except (ValueError, OSError) as exc:
                notes.append(f"열어보기 링크를 만들지 못했어({exc}) — 첨부만 보내")
    if not view_url:
        # 미리보기 사진은 열어보기 주소가 없을 때만 — 주소가 있으면 폰에서 바로 열린다(형 2026-12-06 "전부 다 찍지 말자", 크롬 렌더 아낌)
        if path.suffix.lower() in (".html", ".htm"):
            # 개발 세션은 레포 밖(상태 폴더)에 — 워크트리에 두면 git add 로 커밋에 딸려 간다(리뷰)
            # 채팅방 미리보기는 아직 방 폴더 밖(맨 위)이라 다른 방이 읽을 수 있다 — make_image·make_pdf 는 rooms/<방>/ 안으로 옮겼다(별건)
            outdir = root / "미리보기" if rec.get("kind") in CHAT_KINDS else _dev_preview_dir(rec)
            prev, why = marina_share.render_html(path, serve_root, outdir, block=block)
            if not prev:
                notes.append(f"미리보기를 만들지 못했어({why}) — HTML 파일만 보내")
            else:
                files = [marina_share.compact_image(prev)] + files     # 보기용이라 WebP·JPEG 로 줄여 보낸다(4MB PNG)
                if why:
                    notes.append(why)
        if path.suffix.lower() in (".md", ".markdown"):
            outdir = root / "미리보기" if rec.get("kind") in CHAT_KINDS else _dev_preview_dir(rec)
            imgs, why = marina_share.render_md(path, serve_root, outdir, block=block)
            if not imgs:
                notes.append(f"미리보기를 만들지 못했어({why}) — md 파일만 보내")
            else:
                files = [marina_share.compact_image(i) for i in imgs] + files
                if why:
                    notes.append(why)
    title = str(args.get("title") or path.stem).replace("@", "").replace("\n", " ")[:80]
    if is_codex(rec):
        import marina_codex
        arch = str(marina_codex.codex_cfg(cfg).get("archiveChannelId") or "")
    else:
        arch = str((cfg["projects"].get(str(rec.get("project"))) or {}).get("archiveChannelId") or "")
    if arch:
        room = str(rec.get("title") or rec.get("task")).replace("@", "")
        big = [f for f in files if f.stat().st_size > 10 * 1024 * 1024]
        # 원래 대화로 바로 가는 링크 — 지금 답하고 있는 지시 메시지(답은 그 바로 아래에 달린다). 형 2026-10-06
        mid = str(_activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("mid") or "")
        och = str((_activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("chans") or {}).get(mid)
                  or rec.get("channelId") or "")      # 스레드 글이면 그 스레드 — 방 채널로 쓰면 죽은 링크가 된다
        origin = (f" · [원문 보기](<https://discord.com/channels/{cfg['guildId']}/{och}/{mid}>)"
                  if re.fullmatch(r"\d{5,25}", mid) else "")
        try:
            marina_share.upload_message(Discord(read_token(cfg)).base, read_token(cfg), arch,
                                        f"📎 [{room}] {title}\n원래 방: <#{rec.get('channelId')}>{origin}" + (f"\n열어보기: <{view_url}>" if view_url else ""),
                                        [f for f in files if f not in big])
            notes.append("#자료실 에도 올렸어")
        except Exception as exc:
            notes.append(f"#자료실 올리기 실패: {exc}")
    if rec.get("kind") not in CHAT_KINDS and not agent_mod(rec):
        _remember_share(Path(str(rec.get("stateDir") or "/nonexistent")), files)
    return "reply 의 files 로 첨부할 파일:\n" + "\n".join(str(f) for f in files) + \
        ("\n" + "\n".join(notes) if notes else "")


_SHARE_PENDING = "share-pending.json"
_REPLY_MAX_FILES = 10
_REPLY_MAX_BYTES = 25 * 1024 * 1024
_REPLY_AUTO_BYTES = 20 * 1024 * 1024    # 훅이 자동으로 붙이는 첨부의 합계 한도(직접 넣은 것 포함)


def _fsize(f: str) -> int:
    try:
        return os.path.getsize(f)
    except OSError:
        return 0


def _remember_share(sd: Path, files: list) -> None:
    """share_file 이 돌려준 첨부를 적어 둔다 — 다음 답장에 빠졌으면 훅이 붙인다(형 2026-11-09 "어디는 첨부 보이고 어디는 안 보이고":
    방 답의 첨부를 모델에 맡겨 13/284 건이 빈손으로 나갔다)."""
    if not sd.is_dir():
        return
    try:
        old = json.loads((sd / _SHARE_PENDING).read_text(encoding="utf-8"))
        prev = [str(x) for x in old.get("files") or []] if time.time() - float(old.get("ts") or 0) < PREVIEW_KEEP_S else []
    except (OSError, ValueError, AttributeError, TypeError):
        prev = []
    merged = list(dict.fromkeys(prev + [str(f) for f in files]))
    try:
        _write_json(sd / _SHARE_PENDING, {"files": merged, "ts": time.time()})
    except OSError:
        pass


def _take_share_pending(sd: Path) -> list[str]:
    f = sd / _SHARE_PENDING
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
    except (OSError, ValueError):
        return []
    if not isinstance(d, dict) or time.time() - float(d.get("ts") or 0) >= PREVIEW_KEEP_S:
        return []
    out = []
    for x in d.get("files") or []:
        try:
            if os.path.isfile(str(x)) and os.path.getsize(str(x)) <= _REPLY_MAX_BYTES:
                out.append(str(x))
        except OSError:
            continue
    return out


def mcp_lobby(stdin: Any = None, stdout: Any = None) -> None:
    mcp_serve(_LOBBY_TOOLS, lobby_tool, stdin, stdout)


def chat_tools_for(rec: "dict[str, Any] | None") -> list[dict[str, Any]]:
    """mcp-chat 의 도구 목록 — 대화방 전용인 것들은 개발 세션에 보이지 않는다(개발 세션은 Bash 가 있다).
    보여 주면 개발 세션이 부르다 권한 창에서 멈추고, 승인해도 chat_tool 이 거부한다(리뷰 I5)."""
    chat = bool(rec) and (rec or {}).get("kind") == "chat"
    room_only = ("take_attachment", "make_image", "make_pdf", "remind_at", "remind_list", "remind_cancel")
    tools = [t for t in _CHAT_TOOLS_MCP if chat or t["name"] not in room_only]
    if is_codex(rec):          # 코덱스 방엔 공식 Discord 플러그인이 없다 — 답·반응·고치기·이력·첨부 받기를 이 서버가 맡는다
        import marina_codex
        tools += marina_codex.DISCORD_TOOLS
    return tools


def mcp_chat(stdin: Any = None, stdout: Any = None) -> None:
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((x for x in load_sessions() if sdir and x.get("stateDir") == sdir), None)
    if rec is None and os.environ.get("MARINA_ROOM_KIND") == "codex":
        rec = {"kind": "codex"}      # 새로 만든 방은 서버가 뜰 때 기록이 아직 없다 — 띄운 쪽이 준 표식으로 도구 목록을 정한다(호출 땐 chat_tool 이 기록을 다시 본다)
    mcp_serve(chat_tools_for(rec), chat_tool, stdin, stdout)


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
    new = _newest_scripts()
    if new is None:
        return
    ok = _HOP_OK.get(str(new))
    if ok is None:
        try:
            ok = "MARINA_MCP_REPLAY" in (new / "marina_session.py").read_text(encoding="utf-8") and _preflight(new)[0]
        except OSError:
            ok = False
        _HOP_OK[str(new)] = ok
    if not ok:
        return
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix="mcp-replay-", dir=str(marina_home()))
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
            except SessionError as exc:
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


LOCK_OWNER = "marina-session"
GONE_GRACE_S = 120          # 워크트리가 이만큼 넘게 계속 없을 때만 채널을 정리(잠깐 옮기거나 디스크가 안 보일 때 오탐 방지)


def _dev(s: dict[str, Any]) -> bool:
    return s.get("kind") not in CHAT_KINDS and bool(s.get("root"))


def _git_lock_info(root: Path) -> "dict[str, Any] | None":
    """git 표준 잠금 정보 — runtime 의 판정과 같은 규칙(사본, 스펙 R3): 이유 첫 낱말 = 주인, `(pid N` 이 있고
    그 프로세스가 죽었으면 낡은 잠금."""
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, timeout=10)
        reason = (Path(r.stdout.strip()) / "locked").read_text(encoding="utf-8").strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        reason = None
    if reason is None:
        return None
    m = re.search(r"\(pid (\d+)", reason)
    pid = int(m.group(1)) if m else None
    stale = False
    if pid:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            stale = True
        except OSError:
            pass
    return {"reason": reason, "owner": (reason.split() or [""])[0], "pid": pid, "stale": stale}


def lock_root(s: dict[str, Any]) -> str:
    """개발 세션 워크트리를 git 표준 잠금으로 '쓰는 중' 표시(스펙 3장) — runtime 삭제·7일 정리가 건너뛴다.
    메인 체크아웃(잠글 수 없음)·남이 잠근 것은 조용히 넘긴다. 반환: 실패 이유(성공이면 "")."""
    if not _dev(s):
        return ""
    try:
        root = Path(str(s["root"]))
        cur = _git_lock_info(root)
        if cur and cur["owner"] == LOCK_OWNER:
            return ""
        if cur and cur["owner"] == "claude":
            # 데스크톱 claude --worktree 대화를 adopt — Claude 자기 잠금은 /exit 때 스스로 무시하고 지우므로(실측) 지켜 주지
            # 못한다. marina-session 잠금으로 바꿔 건다(리뷰 I4).
            subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
        if cur and cur["owner"] not in (LOCK_OWNER, "claude") and not cur["stale"]:
            return f"이미 잠김: {cur['reason']}"
        if cur and cur["owner"] != "claude":     # 낡은 잠금
            subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
        r = subprocess.run(["git", "-C", str(root), "worktree", "lock", "--reason",
                            f"{LOCK_OWNER} {s.get('project')}/{s.get('task')}", str(root)],
                           capture_output=True, text=True, timeout=10)
        return "" if r.returncode == 0 else (r.stderr or r.stdout).strip()
    except Exception as exc:
        return str(exc)


def unlock_root(s: dict[str, Any]) -> None:
    if not _dev(s):
        return
    try:
        root = Path(str(s["root"]))
        cur = _git_lock_info(root)
        if cur and cur["owner"] == LOCK_OWNER:
            subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
    except Exception:
        pass


ARCHIVE_MARKS_STALE_S = 7 * 86400     # 방 기록과 안 맞는 표식(채팅 방·방 없는 워크트리)은 이만큼 지나면 청소
TOPIC_ARCHIVED = "📦 보관됨 · "
_TOPIC_ARCHIVED = re.compile(r"^📦 보관됨 ·(?: |$)")
TOPIC_ACCOUNT = re.compile(r"^🔑 \S+ ·(?: |$)")     # Discord 가 끝 공백을 잘라 "🔑 B ·" 로 저장한다 — 그것도 잡는다


def compose_topic(topic: str, archived: "bool | None" = None, account: "str | None" = None) -> str:
    """채널 주제의 접두를 한 순서로 맞춘다: `📦 보관됨 · ` → `🔑 <계정> · ` → 본문. None = 지금 것 그대로,
    archived True/False = 붙임/뗌, account "" = 뗌·글자 = 그 계정으로. 보관 쪽·계정 쪽 어느 쪽이 다시 써도 같은 결과."""
    m = _TOPIC_ARCHIVED.match(topic)
    was_archived, rest = bool(m), topic[m.end():] if m else topic
    m = TOPIC_ACCOUNT.match(rest)
    prev_account, rest = (m.group(0) if m else ""), (rest[m.end():] if m else rest)
    arch = was_archived if archived is None else archived
    acc = prev_account if account is None else (f"🔑 {account} · " if account else "")
    return ((TOPIC_ARCHIVED if arch else "") + acc + rest)[:1024]


def set_archived_topic(dc: "Discord", channel_id: str, on: bool) -> bool:
    """채널 주제 앞의 📦 를 붙이거나(on) 뗀다(되살릴 때). 이름은 안 바꾼다(레이트리밋). 실패는 경고만 — 성공 여부를 돌려준다."""
    try:
        cur = str((dc._req("GET", f"/channels/{channel_id}") or {}).get("topic") or "")
        new = compose_topic(cur, archived=on)
        if new != cur:
            dc._req("PATCH", f"/channels/{channel_id}", {"topic": new})
        return True
    except Exception as exc:
        print(f"marina session: 보관 표시(주제) 실패 {channel_id}: {exc}", file=sys.stderr)
        return False


def archive_marks_dir() -> Path:
    """자동 GC 가 폴더를 지우기 직전에 root 마다 파일 하나로 남기는 표식 — <sha1(realpath(root))>.json =
    {root, branch, head, backup, at, reason}. 파일 하나씩이라 GC 와 데몬이 서로 덮어쓸 일이 없다."""
    return marina_home() / "worktree-archive"


def archive_mark_file(root: "str | Path") -> Path:
    return archive_marks_dir() / (hashlib.sha1(os.path.realpath(str(root)).encode()).hexdigest() + ".json")


def _read_mark(f: Path) -> "dict[str, Any] | None":
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None          # 깨진 파일은 무시 — 지우지 않는다
    return d if isinstance(d, dict) else None


def _purge_stale_marks(keep: "set[Path]", now: float) -> None:
    """방 기록과 안 맞는 낡은 표식(채팅 방·방 없는 워크트리) 파일을 지운다 — 파일 단위."""
    try:
        files = list(archive_marks_dir().glob("*.json"))
    except OSError:
        return
    for f in files:
        d = _read_mark(f)
        if f in keep or d is None or now - _mark_at(d, now) < ARCHIVE_MARKS_STALE_S:
            continue
        try:
            f.unlink()
        except OSError:
            pass


def reconcile_gone(now: float | None = None) -> list[str]:
    """밖에서(대시보드 force·git) 지워진 워크트리의 세션을 정리한다 — runtime 은 Discord 를 모르므로(스펙 R1)
    discord 가 스스로 본다. 두 번 관찰(≥ GONE_GRACE_S 간격)해야 정리. 절대 예외를 올리지 않는다.
    자동 GC 가 표식을 남기고 지운 폴더(worktree-archive.json)의 방, 그리고 이미 보관된 방(archived)은 채널을 지우지 않는다 —
    보관 처리(채널·상태 폴더·기록·sessionId 는 남김, tmux 만 내림). 돌려주는 것은 teardown 한 방뿐."""
    now = time.time() if now is None else now
    done: list[str] = []
    try:
        items = load_sessions()
    except Exception:
        return done
    used: set[Path] = set()
    archived_now: list[dict[str, Any]] = []
    changed = False
    for s in items:
        if not _dev(s):
            continue
        if Path(str(s["root"])).is_dir():
            if s.pop("goneSince", None) is not None:
                changed = True
            lock_root(s)      # 배포 전부터 돌던 세션도 알아서 잠근다(멱등, 리뷰 I5)
            continue
        mf = archive_mark_file(s["root"])
        mark = None if s.get("archived") else _read_mark(mf)
        if s.get("archived") or mark is not None:      # 보관 방은 폴더가 없어도 지우지 않는다(이게 빠지면 2분 뒤 채널이 지워진다)
            if mark is not None:
                tmux_stop(str(s.get("tmux") or ""))      # 폴더가 없으니 잠금은 풀 것도 없다
                s["archived"] = {"at": int(mark.get("at") or now), "branch": mark.get("branch"),
                                 "head": mark.get("head"), "backup": mark.get("backup"),
                                 **({"cleanupArchive": mark["cleanupArchive"]} if "cleanupArchive" in mark else {})}
                archived_now.append(s)
                used.add(mf)
                changed = True
            if s.pop("goneSince", None) is not None:
                changed = True
            continue
        since = s.get("goneSince")
        if since is None:
            s["goneSince"] = now
            changed = True
        elif now - float(since) >= GONE_GRACE_S:
            done.append(f"{s.get('project')}/{s.get('task')}")
    if changed:
        try:
            save_sessions(items)
        except Exception:
            return []
    if archived_now:
        try:
            dc = Discord(read_token(load_config()))
            for s in archived_now:
                if s.get("channelId"):
                    set_archived_topic(dc, str(s["channelId"]), True)
        except Exception as exc:
            print(f"marina session: 보관 표시(주제) 실패: {exc}", file=sys.stderr)
    for f in used:
        try:
            f.unlink()
        except OSError:
            pass
    _purge_stale_marks(used, now)
    for ref in done:
        try:
            teardown(find_session(ref))
        except Exception:
            pass
    return done


def _mark_at(mark: dict[str, Any], default: float) -> float:
    try:
        return float(mark.get("at"))
    except (TypeError, ValueError):
        return default


def cmd_new(project: str, task: str, base: str = "", start: bool = True, from_id: str = "",
            title: str = "", first: Any = "", codex: bool = False, gemini: bool = False) -> dict[str, Any]:
    """first = 첫 지시 글, 또는 채널 ID 를 받아 글을 돌려주는 함수(채널을 만든 뒤 조립 — 세션이 자기 채널·메시지를 알게).
    codex = 코덱스 방: 채널은 chat-bot 카테고리, tmux 안에서 claude 대신 codex."""
    if codex and gemini:
        raise SessionError("--codex 와 --gemini 는 같이 못 써")
    if codex or gemini:
        if from_id or is_chat_project(project):
            raise SessionError("--codex·--gemini 는 개발 방(워크트리)만 — --from·채팅 프로젝트와 같이 못 써")
        return _cmd_new_codex(project, task, base, start, title, first) if codex else \
            _cmd_new_gemini(project, task, base, start, title, first)
    if is_chat_project(project):
        return cmd_new_chat(task, from_id, title=title, project=project)
    if from_id:
        return cmd_adopt(project, task, from_id)
    cfg = load_config()
    dc = Discord(read_token(cfg))
    plan = preflight(cfg, dc, project, task)
    wt = worktree_create(project, task, base)
    warning = marina_start(wt) if start else ""
    sdir: Path = plan["stateDir"]
    channel_id = ""
    try:
        cat = ensure_category(dc, cfg, project)
        ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], plan["channel"], cat, title)
        write_state_dir(sdir, channel_id, project_config(cfg, project).get("allow") or [], token_file(cfg, project))
        write_settings(sdir)
        if callable(first):
            try:
                first = first(channel_id)
            except Exception:
                first = ""
        tmux_start(plan["tmux"], wt, claude_argv(project, task, first=first), session_env(sdir),
                   notify_ref=f"{project}/{task}")
    except Exception as exc:
        remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except SessionError:
                pass
        raise SessionError(f"{exc}\n워크트리는 남겨 뒀어: {wt} (필요 없으면 대시보드에서 삭제)")
    record = {"project": project, "task": task, "root": str(wt), "channelId": channel_id,
              "tmux": plan["tmux"], "stateDir": str(sdir), "rcName": rc_name(project, task),
              "createdAt": int(time.time())}
    if title:
        record["title"] = title
    items = load_sessions()
    items.append(record)
    save_sessions(items)
    lock_root(record)
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning=warning)


def _cmd_new_gemini(project: str, task: str, base: str, start: bool, title: str, first: Any = "") -> dict[str, Any]:
    """제미나이 방 만들기 — _cmd_new_codex 와 같은 순서·같은 되돌리기. 달라지는 곳: 채널은 프로젝트 카테고리(코덱스는 chat-bot),
    tmux 안에서 agy, 첫 안내는 @제미나이 봇 이름으로."""
    import marina_mention
    mod = agent_mod({"kind": "gemini"})
    if "gemini" not in marina_mention.available():
        raise SessionError("@제미나이 봇 토큰이 없어 — 멘션 봇 설정부터")
    cfg = load_config()
    dc = Discord(read_token(cfg))
    plan = preflight(cfg, dc, project, task, gemini=True)
    wt = worktree_create(project, task, base)
    warning = marina_start(wt) if start else ""
    sdir: Path = plan["stateDir"]
    record = {"project": project, "task": task, "root": str(wt), "kind": mod.KIND,
              "tmux": plan["tmux"], "stateDir": str(sdir), "createdAt": int(time.time())}
    if title:
        record["title"] = title
    channel_id = ""
    try:
        cat = ensure_category(dc, cfg, project)
        ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], plan["channel"], cat, title or "제미나이 작업 방")
        write_state_dir(sdir, channel_id, project_config(cfg, project).get("allow") or [], mod.room_token_file(cfg, project))
        record["channelId"] = channel_id
        if callable(first):
            try:
                first = first(channel_id)
            except Exception:
                first = ""
        tmux_start(plan["tmux"], wt, _agent_argv(record, mod, first=first), _agent_env(record, mod, sdir),
                   notify_ref=f"{project}/{task}", account=mod.KIND)
    except Exception as exc:
        remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except SessionError:
                pass
        raise SessionError(f"{exc}\n워크트리는 남겨 뒀어: {wt} (필요 없으면 대시보드에서 삭제)")
    items = load_sessions()
    items.append(record)
    save_sessions(items)
    lock_root(record)
    try:
        marina_mention.post_as("gemini", channel_id,
                               "♊ 제미나이 작업 방이야. 여기 쓰는 글은 멘션 없이 내가 다 받아서 이 방 워크트리에서 일해. "
                               "일하는 동안 온 글은 대기열에 넣었다가 끝난 뒤 이어서 받아.")
    except Exception as exc:
        warning = (warning + " / " if warning else "") + f"안내 메시지 실패: {exc}"
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning=warning)


def _cmd_new_codex(project: str, task: str, base: str, start: bool, title: str, first: Any) -> dict[str, Any]:
    """코덱스 방 만들기 — cmd_new 와 같은 순서·같은 되돌리기. 달라지는 곳: 카테고리·자료실(chat-bot 의 것)·claude 설정 파일 없음."""
    import marina_codex
    cfg = load_config()
    dc = Discord(read_token(cfg))
    plan = preflight(cfg, dc, project, task, codex=True)
    account = marina_codex.codex_cfg(cfg)["account"]
    wt = worktree_create(project, task, base)
    warning = marina_start(wt) if start else ""
    sdir: Path = plan["stateDir"]
    record = {"project": project, "task": task, "root": str(wt), "kind": marina_codex.KIND, "codexAccount": account,
              "tmux": plan["tmux"], "stateDir": str(sdir), "createdAt": int(time.time())}
    if title:
        record["title"] = title
    channel_id = ""
    try:
        cat = ensure_codex_category(dc, cfg)
        ensure_codex_archive(dc, cfg, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], plan["channel"], cat, title)
        write_state_dir(sdir, channel_id, project_config(cfg, project).get("allow") or [], token_file(cfg, project))
        record["channelId"] = channel_id
        if callable(first):
            try:
                first = first(channel_id)
            except Exception:
                first = ""
        tmux_start(plan["tmux"], wt, marina_codex.codex_argv(record, first=first), marina_codex.codex_env(sdir, account),
                   notify_ref=f"{project}/{task}", account=account)
    except Exception as exc:
        remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except SessionError:
                pass
        raise SessionError(f"{exc}\n워크트리는 남겨 뒀어: {wt} (필요 없으면 대시보드에서 삭제)")
    items = load_sessions()
    items.append(record)
    save_sessions(items)
    lock_root(record)
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning=warning)


def cmd_adopt(project: str, task: str, from_id: str) -> dict[str, Any]:
    """하던 개발 대화를 Discord 채널로 옮긴다: 워크트리를 만들지 않고 그 대화가 돌던 폴더에서 복사본으로 잇는다.
    실행 환경(marina start)은 건드리지 않는다 — 이미 떠 있을 수 있다."""
    _check_task(task)
    from_id = _check_uuid(from_id)
    tr = find_transcript(from_id)
    if not tr:
        raise SessionError(f"대화를 찾지 못했어: {from_id}")
    cwd = conversation_home(tr)
    root = project_root(project)
    here = Path(os.path.realpath(cwd)) if cwd else None
    wtroot = root / ".claude" / "worktrees"
    if here is not None and str(here).startswith(str(wtroot) + os.sep) and here.parent != wtroot:
        raise SessionError(f"워크트리 안 하위 폴더에서 띄운 대화는 옮길 수 없어(워크트리 폴더에서 띄운 대화만): {here}")
    inside = here is not None and (here == root or here.parent == wtroot)   # 워크트리 경계 = 세션 root(리뷰 1)
    if not inside:
        raise SessionError(f"그 대화는 프로젝트 '{project}' 의 폴더에서 한 게 아니야: {cwd or '?'}")
    if not here.is_dir():
        raise SessionError(f"그 대화의 폴더가 지워졌어(워크트리 삭제됨): {here}")
    cfg = load_config()
    dc = Discord(read_token(cfg))
    plan = preflight(cfg, dc, project, task, existing=here)
    sdir: Path = plan["stateDir"]
    record = {"project": project, "task": task, "root": str(here), "tmux": plan["tmux"], "stateDir": str(sdir),
              "rcName": rc_name(project, task), "sessionId": str(uuid.uuid4()), "forkedFrom": from_id,
              "createdAt": int(time.time())}
    channel_id = ""
    try:
        cat = ensure_category(dc, cfg, project)
        ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], plan["channel"], cat)
        write_state_dir(sdir, channel_id, project_config(cfg, project).get("allow") or [], token_file(cfg, project))
        write_settings(sdir)
        tmux_start(plan["tmux"], here, claude_argv(project, task, session_id=record["sessionId"], from_id=from_id),
                   session_env(sdir), notify_ref=f"{project}/{task}")
    except Exception as exc:
        remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except SessionError:
                pass
        raise SessionError(str(exc))
    record["channelId"] = channel_id
    items = load_sessions()
    items.append(record)
    save_sessions(items)
    lock_root(record)
    try:
        dc.send_message(channel_id, f"🔁 하던 대화를 이어받았어 — `{here}`. 여기서 이어서 지시하면 돼.")
    except SessionError:
        pass
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning="")


def cmd_ls() -> list[dict[str, Any]]:
    items = load_sessions()
    ids: set[str] | None = None
    if items:
        try:
            cfg = load_config()
            ids = channel_ids(Discord(read_token(cfg)), cfg["guildId"])
        except SessionError:
            ids = None                       # Discord 를 못 봐도 목록은 보여준다
    return [dict(s, alive=tmux_alive(str(s.get("tmux") or "")), alias=room_alias_of(s),
                 channel=None if ids is None else str(s.get("channelId")) in ids) for s in items]


IDLE_DOCKER_FILE = "idle-docker.json"     # 쉰 방을 내리며 멈춘 이 방의 compose 프로젝트 — 방이 다시 뜰 때 켠다


def _docker_exe() -> str:
    """launchd 데몬은 PATH 가 짧다 — 흔한 자리도 본다."""
    for p in (shutil.which("docker"), "/usr/local/bin/docker", "/opt/homebrew/bin/docker",
              str(Path.home() / ".docker" / "bin" / "docker"), "/Applications/Docker.app/Contents/Resources/bin/docker",
              str(Path.home() / ".orbstack" / "bin" / "docker")):
        if p and Path(p).exists():
            return p
    return ""


def _try_lock(path: Path, timeout: float) -> Any:
    """잡으면 파일, 못 잡으면 None(_wait_lock 과 달리 못 잡고 진행하지 않는다)."""
    import fcntl
    try:
        f = open(path, "w")
    except OSError:
        return None
    end = time.time() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() > end:
                f.close()
                return None
            time.sleep(0.2)


def _room_projects(exe: str, root: str) -> list[str]:
    """이 워크트리(compose working_dir 라벨, realpath 비교)에서 떠 있는 compose 프로젝트들."""
    r = subprocess.run([exe, "ps", "--format", '{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}'],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return []
    want = os.path.realpath(root)
    out: list[str] = []
    for line in (r.stdout or "").splitlines():
        proj, _, wd = line.partition("\t")
        if proj and wd and os.path.realpath(wd) == want and proj not in out:
            out.append(proj)
    return out


def _idle_projects(sd: Path) -> list[str]:
    try:
        return [str(p) for p in json.loads((sd / IDLE_DOCKER_FILE).read_text(encoding="utf-8")).get("projects") or []]
    except (OSError, ValueError, AttributeError):
        return []


def stop_room_docker(rec: dict[str, Any], sd: Path) -> list[str]:
    """(형 2026-10-23) 쉰 방을 내려도 그 방 도커는 떠 있었다(skeleton 10일). 그 워크트리의 compose 프로젝트를 멈추고 적어 둔다.
    채팅방(공용 폴더)·같은 폴더를 쓰는 다른 방이 떠 있으면·그새 방이 다시 떴으면 건드리지 않는다.
    한계: sessions.json 에 없는 claude(형이 터미널에서 직접 띄운 것)는 모른다. 원격 런타임 컨테이너는 이 맥 도커에 없어 빠진다."""
    root, exe = str(rec.get("root") or ""), _docker_exe()
    if not root or not exe or rec.get("kind") in CHAT_KINDS:
        return []
    lockf = _try_lock(sd / "docker.lock", 30.0)
    if not lockf:
        return []                            # 방이 뜨는 중 — 멈추지 않는다
    try:
        me = (rec.get("project"), rec.get("task"))
        if any(tmux_alive(str(o.get("tmux") or "")) for o in load_sessions()
               if os.path.realpath(str(o.get("root") or "")) == os.path.realpath(root)
               and ((o.get("project"), o.get("task")) == me or o.get("kind") not in CHAT_KINDS)):
            return []                        # 이 방이 그새 떴거나 같은 폴더 방이 떠 있다
        projs = _room_projects(exe, root)
        if not projs:
            return []
        keep = _idle_projects(sd)
        _write_json(sd / IDLE_DOCKER_FILE, {"projects": keep + [p for p in projs if p not in keep], "at": time.time()})   # 먼저 적는다(합집합)
        for p in projs:
            subprocess.run([exe, "compose", "-p", p, "stop", "-t", "10"], capture_output=True, timeout=90)
        return projs
    except (OSError, subprocess.SubprocessError):
        return []
    finally:
        lockf.close()


def idle_docker_note(sd: Path) -> str:
    """깨울 때 알려 줄 한 줄 — 도커는 자동으로 안 켠다(형 2026-10-23: 진짜 필요할 때만, 자원 아깝다). 한 번 알리면 기록을 지운다."""
    projs = _idle_projects(sd)
    if not projs:
        return ""
    try:
        (sd / IDLE_DOCKER_FILE).unlink()
    except OSError:
        pass
    names = ", ".join(projs)
    return (f"[마리나] 쉬는 동안 이 방 도커(compose 프로젝트 {names})를 멈춰 뒀어. 자동으로 안 켠다 — "
            f"DB·서버가 진짜 필요할 때만 켜(마리나가 관리하는 서비스는 `marina start <서비스>`, "
            f"그 밖엔 `docker compose -p <프로젝트> start`). 필요 없으면 그대로 둬.")


ROOM_INBOX_FILE = "room-inbox.jsonl"     # 잠든 방에 room-send 로 온 글 보관함 — 한 줄에 {"ts","text"}. 방이 뜰 때(cmd_start) 첫 지시에 붙여 비운다
ROOM_INBOX_MAX_AGE_S = 7 * 86400.0        # 이보다 오래된 글은 버린다
ROOM_INBOX_KEEP = 30                      # 한 번에 전하는 최대 — 넘치면 최근 것만


def room_inbox_add(sd: Path, text: str, now: "float | None" = None) -> None:
    """보관함에 한 줄 덧붙인다(O_APPEND 한 번의 짧은 쓰기라 동시에 와도 줄이 섞이지 않는다)."""
    line = json.dumps({"ts": time.time() if now is None else now, "text": text}, ensure_ascii=False) + "\n"
    fd = os.open(str(sd / ROOM_INBOX_FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def room_inbox_take(sd: Path) -> "tuple[str, Path | None]":
    """보관함을 통째로 떼어 와 (첫 지시에 붙일 글, 떼어 낸 파일)을 돌려준다. 없거나 다 만료면 ("", None).
    전달이 끝나면 room_inbox_done, 못 띄웠으면 room_inbox_restore."""
    src, taken = sd / ROOM_INBOX_FILE, sd / f"{ROOM_INBOX_FILE}.taking.{os.getpid()}"
    try:
        os.replace(src, taken)
    except OSError:
        return "", None
    now, msgs = time.time(), []
    try:
        for ln in taken.read_text(encoding="utf-8").splitlines():
            try:
                o = json.loads(ln)
                if now - float(o["ts"]) < ROOM_INBOX_MAX_AGE_S and str(o["text"]).strip():
                    msgs.append(str(o["text"]))
            except (ValueError, KeyError, TypeError):
                continue
    except OSError:
        pass
    if not msgs:
        room_inbox_done(taken)
        return "", None
    skipped = max(0, len(msgs) - ROOM_INBOX_KEEP)
    msgs = msgs[-ROOM_INBOX_KEEP:]
    head = f"[마리나] 이 방이 잠든 동안 다른 방이 남긴 글 {len(msgs)}개야(오래된 순" + (f", 더 오래된 {skipped}개는 뺐어" if skipped else "") + ") — 일을 시킨 게 아니면 알아만 두고, 질문·요청만 처리해:"
    return head + "\n" + "\n".join(f"- {m}" for m in msgs), taken


def room_inbox_done(taken: "Path | None") -> None:
    if taken:
        try:
            taken.unlink()
        except OSError:
            pass


def room_inbox_restore(sd: Path, taken: "Path | None") -> None:
    """방을 못 띄웠다 — 떼어 낸 글을 보관함에 도로 붙인다."""
    if not taken:
        return
    try:
        fd = os.open(str(sd / ROOM_INBOX_FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, taken.read_bytes())
        finally:
            os.close(fd)
    except OSError:
        return
    room_inbox_done(taken)


def _promote_headless(s: dict[str, Any]) -> None:
    """tmux·상태 폴더 없이 만들어진 옛 제미나이 방 기록(헤드리스, 2026-12-04 이전)을 tmux 방으로 — 처음 띄울 때 상태 폴더를 만들어 채운다.
    채널이 없으면 못 한다(SessionError). 이미 tmux·상태 폴더가 있으면 아무것도 안 한다."""
    if not is_gemini(s) or (s.get("tmux") and s.get("stateDir")):
        return
    project, task = str(s.get("project") or ""), str(s.get("task") or "")
    if not s.get("channelId"):
        raise SessionError("채널 기록이 없어 상태 폴더를 못 만들어")
    cfg = load_config()
    sdir = state_dir(project, task)
    write_state_dir(sdir, str(s["channelId"]), project_config(cfg, project).get("allow") or [], agent_mod(s).room_token_file(cfg, project))
    items = load_sessions()
    hit = next((x for x in items if x.get("project") == project and x.get("task") == task), None)
    for rec in (s, hit):
        if rec is not None:
            rec.setdefault("tmux", tmux_name(project, task))
            rec.setdefault("stateDir", str(sdir))
    if hit is not None:
        save_sessions(items)


def _git_ok(repo: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=30).returncode == 0


def _project_subrepos(project: str) -> list[str]:
    try:
        data = json.loads((marina_home() / "projects.json").read_text(encoding="utf-8"))
        for item in data.get("projects", []):
            if str(item.get("id")) == project:
                return [str(x) for x in item.get("subrepos") or []]
    except (OSError, ValueError, AttributeError):
        pass
    return []


def _restore_archived_files(root: Path, cdir: str, project: str = "") -> str:
    """자동 정리가 지우기 전 cleanup-archive 에 묶어 둔 안 올린 파일을 되돌린다 — diff.patch(HEAD 대비 전체)를 working 에, staged.patch 는
    index 에만(diff.patch 가 이미 working 에 담고 있어 --index 로 다시 적용하면 충돌한다), untracked.tgz 는 기존 파일을 덮지 않고 푼다.
    프로젝트 서브레포 경로 아래 항목은 풀지 않는다(나중에 서브레포를 붙일 때 폴더가 겹쳐 충돌) — 안내에 남긴다.
    돌려주는 것: 채널에 알릴 한 줄(문제 없으면 빈 문자열)."""
    d = Path(cdir)
    if not d.is_dir():
        return f"보관본 폴더가 없어졌다: {cdir} — 직접 되돌려야 함"
    bad: list[str] = []
    for name, flags in (("diff.patch", ["--whitespace=nowarn"]), ("staged.patch", ["--cached", "--whitespace=nowarn"])):
        f = d / name
        if f.is_file() and f.stat().st_size:
            r = subprocess.run(["git", "-C", str(root), "apply", *flags, str(f)], capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                bad.append(f"{name}: {(r.stderr or r.stdout).strip()[-120:]}")
    tgz = d / "untracked.tgz"
    if tgz.is_file():
        subs = [s.strip("/") for s in _project_subrepos(project) if s.strip("/")] if project else []
        skipped, held = 0, 0
        try:
            base = os.path.realpath(root)
            with tarfile.open(tgz, "r:gz") as tf:
                for m in tf.getmembers():
                    dest = os.path.realpath(os.path.join(base, m.name))
                    if not (m.isfile() or m.isdir()) or not dest.startswith(base + os.sep) or os.path.lexists(dest):
                        skipped += 1                              # 기존 파일은 덮지 않는다 · 경로 탈출·링크는 풀지 않는다
                        continue
                    rel = os.path.relpath(dest, base)
                    if any(rel == x or rel.startswith(x + os.sep) for x in subs):
                        held += 1
                        continue
                    try:
                        tf.extract(m, base)
                    except (OSError, tarfile.TarError):
                        skipped += 1                              # 한 항목이 깨져도 나머지는 푼다
        except (OSError, tarfile.TarError) as exc:
            bad.append(f"untracked.tgz: {exc}")
        if skipped:
            bad.append(f"이미 있거나 링크·경로 밖이라 {skipped}개 건너뜀")
        if held:
            bad.append(f"서브레포({', '.join(subs)}) 경로 항목 {held}개는 안 풀었다")
    return f"일부만 되돌렸다({'; '.join(bad)})" + f" — 보관본: {cdir}, 직접 되돌려야 함" if bad else ""


def _find_cleanup_archive(root: Path, head: str = "") -> str:
    """표식·레코드에 cleanupArchive 키가 아예 없을 때(옛 표식) MARINA_HOME/cleanup-archive/<날짜>/<프로젝트>/<이름>/meta.json 중
    root 가 같고 head 가 방 기록의 head 와 같은 가장 최근(날짜 폴더·mtime) 보관본을 찾는다. 없으면 빈 문자열."""
    best, best_key = "", ("", 0.0)
    want = os.path.realpath(str(root))
    if not head:
        return ""
    for mj in (marina_home() / "cleanup-archive").glob("*/*/*/meta.json"):
        day = mj.parent.parent.parent.name
        if not re.fullmatch(r"\d{8}", day):
            continue
        try:
            meta = json.loads(mj.read_text(encoding="utf-8"))
            if os.path.realpath(str(meta.get("root") or "")) != want or str(meta.get("head") or "") != head:
                continue
            key = (day, mj.stat().st_mtime)
        except (OSError, ValueError, AttributeError):
            continue
        if key >= best_key:
            best, best_key = str(mj.parent), key
    return best


def _restore_workspace_meta(s: dict[str, Any], cdir: str) -> None:
    """보관본의 workspace-meta/(방 별칭 meta.json·overrides.env)를 방의 세션 폴더로 돌려놓는다. 이미 있으면 덮지 않는다."""
    src = Path(cdir) / "workspace-meta"
    dest = _room_meta_file(s)
    if not dest or not src.is_dir():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file() and not (dest.parent / f.name).exists():
            shutil.copy2(f, dest.parent / f.name)


def restore_archived_worktree(s: dict[str, Any]) -> None:
    """보관된 방(자동 GC 가 폴더만 지움)의 작업 폴더를 **같은 경로**에 되살린다 — 대화 기록 폴더 키가 같아야 이어진다.
    브랜치 → backup 브랜치 → head sha(방 이름으로 새 브랜치) 순. 설치(pnpm install 등)는 안 한다(에이전트가 필요할 때).
    성공하면 채널에 한 줄·📦 해제·레코드의 archived 제거. 실패는 SessionError(archived 는 그대로 — 방은 안 지운다)."""
    arch = s.get("archived") or {}
    root, repo = Path(str(s["root"])), project_root(str(s.get("project") or ""))
    if os.path.lexists(root):
        raise SessionError(f"되살릴 경로에 이미 다른 것이 있어: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    ref = next((r for r in (arch.get("branch"), arch.get("backup")) if r and _git_ok(repo, "rev-parse", "--verify", "-q", f"refs/heads/{r}")), None)
    if ref:
        cmd = ["worktree", "add", str(root), str(ref)]
    elif arch.get("head") and _git_ok(repo, "rev-parse", "--verify", "-q", f"{arch['head']}^{{commit}}"):
        name = str(s.get("task") or "restore")
        if _git_ok(repo, "rev-parse", "--verify", "-q", f"refs/heads/{name}"):
            name = f"backup/restore-{name}"
        cmd = ["worktree", "add", "-b", name, str(root), str(arch["head"])]
    else:
        raise SessionError("브랜치도 head 커밋도 없어 작업 폴더를 못 되살려 — 보관 상태로 둠")
    r = subprocess.run(["git", "-C", str(repo), *cmd], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise SessionError(f"git worktree add 실패: {(r.stderr or r.stdout).strip()}")
    subs = _project_subrepos(str(s.get("project") or ""))
    s["_restoreNote"] = (f"루트만 되살렸다 — 서브레포({', '.join(subs)})는 안 붙었어. 대시보드의 서브레포 붙이기(attach)나 "
                         f"attach-detached-subrepos.sh 로 붙여야 해") if subs else ""
    cdir = str(arch.get("cleanupArchive") or "") if "cleanupArchive" in arch else _find_cleanup_archive(root, str(arch.get("head") or ""))    # None = 보관할 것 없음 확정
    if cdir:                                             # 실패해도 방은 계속 띄운다 — 안내 한 줄만
        try:
            lost = _restore_archived_files(root, cdir, str(s.get("project") or ""))
            _restore_workspace_meta(s, cdir)
        except Exception as exc:
            lost = f"보관 파일 되돌리기 실패({exc!r}) — 보관본: {cdir}, 직접 되돌려야 함"
        if lost:
            s["_restoreNote"] = (s["_restoreNote"] + "\n" if s["_restoreNote"] else "") + lost
    if s.get("channelId"):
        try:
            dc = Discord(read_token(load_config()))
            try:
                dc.send_message(str(s["channelId"]), "📦 작업 폴더 되살리는 중 — 설치가 필요하면 시간이 걸릴 수 있어" + (f"\n{s['_restoreNote']}" if s["_restoreNote"] else ""))
            except Exception:
                pass
            set_archived_topic(dc, str(s["channelId"]), False)
        except Exception as exc:
            print(f"marina session: 보관 해제 표시 실패: {exc}", file=sys.stderr)
    s.pop("archived", None)
    items = load_sessions()
    for x in items:
        if x.get("project") == s.get("project") and x.get("task") == s.get("task"):
            x.pop("archived", None)
    save_sessions(items)


def cmd_start(ref: str = "", all_: bool = False, first: str = "", adopt: bool = True) -> tuple[list[str], list[str]]:
    targets = [x for x in load_sessions() if not x.get("archived")] if all_ else [find_session(ref)]      # 보관 방은 --all 이 되살리지 않는다(말을 걸 때만)
    started: list[str] = []
    failed: list[str] = []
    for s in targets:
        try:
            _promote_headless(s)        # tmux 이름이 없으면 tmux_alive("") 가 늘 거짓 — 승격하지 않으면 claude 를 띄운다(리뷰 치명)
        except SessionError as exc:
            failed.append(f"{s.get('project')}/{s.get('task')}: {exc}")
            continue
        label = f"{s.get('project')}/{s.get('task')}"
        name = str(s.get("tmux") or "")
        chat = s.get("kind") in CHAT_KINDS
        if tmux_alive(name):
            continue
        root = Path(str(s.get("root") or ""))
        mark_used: "Path | None" = None
        if not s.get("archived") and s.get("root") and not root.is_dir() and _dev(s):
            mark = _read_mark(archive_mark_file(s["root"]))      # reconcile_gone 이 표식을 옮기기 전에 말이 오면 — 표식을 먼저 반영
            if mark is not None:
                s["archived"] = {"at": int(mark.get("at") or time.time()), "branch": mark.get("branch"), "head": mark.get("head"),
                                 "backup": mark.get("backup"), **({"cleanupArchive": mark["cleanupArchive"]} if "cleanupArchive" in mark else {})}
                mark_used = archive_mark_file(s["root"])
        if s.get("archived") and s.get("root") and not root.is_dir():
            try:
                restore_archived_worktree(s)
                if mark_used:                              # 표식만 보고 되살렸으면 표식도 지운다 — 남으면 다음 쉼 때 옛 표식이 되살아난다
                    mark_used.unlink(missing_ok=True)
                note = s.pop("_restoreNote", "")
                if note:
                    first = f"[마리나] {note}\n\n{first}" if first else f"[마리나] {note}"
            except (SessionError, OSError, subprocess.SubprocessError) as exc:
                failed.append(f"{label}: 보관된 방 — {exc}")
                continue
        if not s.get("root") or not root.is_dir():
            failed.append(f"{label}: {'폴더' if chat else '워크트리'}가 없어 건너뜀")
            continue
        try:
            sdir = Path(str(s.get("stateDir") or ""))
            mod = agent_mod(s)
            if s.get("stateDir") and sdir.is_dir():
                # 업데이트로 바뀐 스크립트 경로를 다시 적는다 — 코덱스·제미나이 방은 설정 파일이 없고(훅·MCP 는 띄울 때 인자·전역 플러그인) 건너뛴다
                guard = sdir / "inbox" if s.get("kind") == "dev-lobby" else root
                if not mod:
                    write_settings(sdir, chat_root=guard if chat else None, lobby=s.get("kind") in LOBBY_KINDS,
                                   room=str(s.get("channelId") or ""))
                _drop_ack_reaction(sdir / "access.json")
                try:                              # 설정에서 바꾼 봇이 재시작으로 따라온다 — 실패해도 재시작은 막지 않는다
                    cfg_now, proj = load_config(), str(s.get("project") or "")
                    relink_token(sdir, cfg_now, proj, mod.room_token_file(cfg_now, proj) if is_gemini(s) else None)
                except Exception:
                    pass
            if chat:
                ensure_trusted(root)
            elif not mod and adopt:
                adopt_live_session_id(s)      # /clear 로 갈아탄 대화면 지금 것으로 — 지운 대화를 되살리지 않게
            inbox, taken = room_inbox_take(sdir) if s.get("stateDir") and sdir.is_dir() else ("", None)     # 잠든 동안 온 room-send 글 — 뜰 때 첫 지시에 같이
            try:
                cwd, argv = session_launch(s, resume=True, first=(first + "\n\n" + inbox) if first and inbox else (first or inbox))
                t_launch = time.time()
                if mod:
                    acct = str(s.get("codexAccount") or mod.DEFAULT_ACCOUNT) if is_codex(s) else mod.KIND
                    tmux_start(name, cwd, argv, _agent_env(s, mod, sdir), notify_ref=label, account=acct)
                else:
                    tmux_start(name, cwd, argv,
                               chat_env(sdir) if chat else session_env(sdir), notify_ref=label)
            except BaseException:
                room_inbox_restore(sdir, taken)
                raise
            room_inbox_done(taken)
            lock_root(s)
            started.append(label)
            if is_codex(s) and not s.get("sessionId"):      # 훅(SessionStart)이 놓쳤을 때를 위해 띄운 뒤 rollout 에서 sid 를 찾는다(제미나이는 SessionStart 훅이 적는다)
                try:
                    mod.adopt_after_start(s, t_launch)
                except Exception:
                    pass
            if not first:           # 첫 지시가 있으면 그것이 이어받기까지 맡는다(턴 하나)
                try:
                    resume_unanswered(s)      # 재시작 전에 받고 못 답한 메시지가 있으면 이어서 답하게
                except Exception:
                    pass
        except SessionError as exc:
            failed.append(f"{label}: {exc}")
    return started, failed


def _remove_room_dir(s: dict[str, Any]) -> None:
    """채팅 방을 지울 때 작업 폴더의 rooms/<channelId>/ 를 지운다. 숫자 id 이고, 링크가 아니며, realpath 가 s["root"]/rooms/<id> 일 때만."""
    if s.get("kind") not in CHAT_KINDS:
        return
    cid = str(s.get("channelId") or "")
    if not re.fullmatch(r"\d{1,25}", cid):
        return
    base = Path(os.path.realpath(str(Path(str(s.get("root") or "/nonexistent")) / "rooms")))
    d = base / cid
    if d.is_symlink() or not d.is_dir() or os.path.realpath(str(d)) != str(d):
        return
    shutil.rmtree(d, ignore_errors=True)


def teardown(s: dict[str, Any]) -> list[str]:
    """tmux · 채널 · 상태 폴더 · 기록을 지운다(워크트리는 안 건드림). 채널 404 는 이미 지워진 것."""
    warnings: list[str] = []
    tmux_stop(str(s.get("tmux") or ""))
    unlock_root(s)
    if s.get("channelId"):
        try:
            cfg = load_config()
            Discord(read_token(cfg)).delete_channel(str(s["channelId"]))
        except DiscordError as exc:
            if exc.code != 404:
                warnings.append(f"채널 삭제 실패: {exc}")
        except Exception as exc:          # 무슨 실패든 나머지 정리는 끝까지 한다
            warnings.append(f"채널 삭제 실패: {exc}")
    try:       # 결과물 보기 링크 — 그 방에서 만든 것(채팅 폴더는 방끼리 공유라 channel 로), 개발 세션은 워크트리 전체
        import marina_view
        if s.get("channelId"):
            marina_view.revoke(channel=str(s["channelId"]))
        if s.get("root") and s.get("kind") not in CHAT_KINDS:
            marina_view.revoke(all_in=str(s["root"]))
    except Exception as exc:
        warnings.append(f"보기 링크 정리 실패: {exc}")
    try:       # 그 방에서 넘긴 터미널(tmux 세션째)도 끊는다
        import marina_termbridge
        if s.get("channelId"):
            marina_termbridge.revoke_channel(str(s["channelId"]))
    except Exception as exc:
        warnings.append(f"터미널 정리 실패: {exc}")
    try:       # 이 방이 받은 사진·결과물(rooms/<channelId>/)
        _remove_room_dir(s)
    except Exception as exc:
        warnings.append(f"방 폴더 정리 실패: {exc}")
    if s.get("stateDir"):
        remove_state_dir(Path(str(s["stateDir"])))
    save_sessions([x for x in load_sessions()
                   if not (x.get("project") == s.get("project") and x.get("task") == s.get("task"))])
    return warnings


def _same_root(s: dict[str, Any], target: Path) -> bool:
    return bool(s.get("root")) and Path(str(s["root"])).resolve() == target


def teardown_for_root(root: Path) -> list[str]:
    """remove_worktree 가 부른다. 절대 예외를 올리지 않는다 — 워크트리 삭제를 막으면 안 된다."""
    warnings: list[str] = []
    try:
        target = Path(root).resolve()
        for s in load_sessions():
            if _same_root(s, target):
                warnings += teardown(s)
    except Exception as exc:
        warnings.append(f"세션 정리 실패: {exc}")
    return warnings


def has_live_session(root: Path) -> bool:
    """idle_verdict(데몬)가 부른다. 절대 예외를 올리지 않는다."""
    try:
        target = Path(root).resolve()
        return any(_same_root(s, target) and tmux_alive(str(s.get("tmux") or "")) for s in load_sessions())
    except Exception:
        return False


def _tailscale_bin() -> "str | None":
    """MARINA_TAILSCALE(테스트·고정 경로, 'none' = 없음) → PATH(데몬 PATH 포함) → macOS 앱 번들."""
    forced = os.environ.get("MARINA_TAILSCALE")
    if forced is not None:
        return forced if forced not in ("", "none") and os.access(forced, os.X_OK) else None
    found = shutil.which("tailscale", path=os.environ.get("PATH", "") + ":" + daemon_path())
    if found:
        return found
    app = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    return app if os.access(app, os.X_OK) else None


def _tailscale_argv(ts: str) -> "list[str]":
    """맥에 오픈소스 tailscaled 와 Tailscale 앱이 같이 떠 있으면 --socket 없는 CLI 는 **앱**을 본다(2026-09-28 사고) —
    형 Funnel 은 tailscaled 쪽. MARINA_TAILSCALE_SOCKET 이 있으면 그것, 없으면 맥 기본 소켓이 있을 때 그것(runtime marina_remote 와 같은 규칙)."""
    sock = os.environ.get("MARINA_TAILSCALE_SOCKET") or ""
    if (not sock and not os.environ.get("MARINA_TAILSCALE") and sys.platform == "darwin"   # 고정 경로(테스트 등)면 자동 소켓 안 붙임
            and os.path.exists("/var/run/tailscaled.socket")):
        sock = "/var/run/tailscaled.socket"
    return [ts, "--socket", sock] if sock else [ts]


def cmd_view_setup(force: bool = False) -> int:
    """결과물 보기 서버(127.0.0.1:<port>)를 Tailscale Funnel(https 10000)로 공개하고 discord.json view.publicBase 를 저장한다.
    형이 허락한 뒤 한 번 실행한다 — 외부 공개 설정을 바꾸는 명령이라 자동으로 돌리지 않는다."""
    import marina_view
    ts = _tailscale_bin()
    if not ts:
        print("marina session: tailscale 을 찾지 못했어 — 설치한 뒤 다시 하거나, discord.json 의 view.publicBase 를 직접 적어 "
              f"(예: \"view\": {{\"port\": {marina_view.DEFAULT_PORT}, \"publicBase\": \"https://<맥>.ts.net:10000\"}})", file=sys.stderr)
        return 1
    cfg = load_config()
    raw_port = (cfg.get("view") or {}).get("port") if isinstance(cfg.get("view"), dict) else None
    try:
        port = int(raw_port or marina_view.DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(port)
    except (TypeError, ValueError):
        print(f"marina session: discord.json 의 view.port 가 올바른 포트 번호가 아니야: {raw_port!r}", file=sys.stderr)
        return 1
    target = f"http://127.0.0.1:{port}"
    if not force:      # 10000 에 이미 다른 매핑이 있으면 덮지 않는다(다른 서비스를 끊을 수 있다)
        try:
            fs = subprocess.run([*_tailscale_argv(ts), "funnel", "status", "--json"], capture_output=True, text=True, timeout=20)
            info = json.loads(fs.stdout or "{}")
        except (OSError, subprocess.SubprocessError, ValueError):
            info = {}
        web = info.get("Web") if isinstance(info, dict) and isinstance(info.get("Web"), dict) else {}
        tcp = info.get("TCP") if isinstance(info, dict) and isinstance(info.get("TCP"), dict) else {}
        proxies = [str(h.get("Proxy") or h.get("Path") or h.get("Text") or "?")
                   for k, v in web.items() if str(k).endswith(":10000") and isinstance(v, dict)
                   for h in (v.get("Handlers") or {}).values() if isinstance(h, dict)]
        if proxies and any(x.rstrip("/") != target for x in proxies):
            print(f"marina session: https 10000 에 이미 다른 Funnel 매핑이 있어: {', '.join(proxies)}\n"
                  "  덮으면 그 서비스가 끊겨 — 확인한 뒤 덮으려면 `marina-session view-setup --force`", file=sys.stderr)
            return 1
        if "10000" in tcp and not proxies:
            print("marina session: https 10000 이 이미 쓰이고 있는데 내용을 못 읽었어 — 확인한 뒤 덮으려면 `marina-session view-setup --force`", file=sys.stderr)
            return 1
    try:
        st = subprocess.run([*_tailscale_argv(ts), "status", "--json"], capture_output=True, text=True, timeout=20)
        dns = str((json.loads(st.stdout or "{}").get("Self") or {}).get("DNSName") or "").rstrip(".")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"marina session: tailscale 상태를 읽지 못했어: {exc}", file=sys.stderr)
        return 1
    if not dns:
        print("marina session: tailscale 이 로그인돼 있지 않아(DNSName 없음)", file=sys.stderr)
        return 1
    try:
        fr = subprocess.run([*_tailscale_argv(ts), "funnel", "--bg", "--https=10000", f"http://127.0.0.1:{port}"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"marina session: funnel 설정 실패: {exc}", file=sys.stderr)
        return 1
    if fr.returncode != 0:
        print(f"marina session: funnel 설정 실패: {(fr.stderr or fr.stdout or '').strip()[:300]}", file=sys.stderr)
        return 1
    base = f"https://{dns}:10000"
    cfg["view"] = dict(cfg["view"], port=port, publicBase=base) if isinstance(cfg.get("view"), dict) else {"port": port, "publicBase": base}
    save_config(cfg)
    print(f"✓ 결과물 보기: {base}  (데몬이 127.0.0.1:{port} 를 열어 줘 — 데몬은 다음 한 바퀴 안에 반영)")
    _ensure_daemon_quiet()
    return 0


def cmd_view_revoke(target: str, all_in: str) -> int:
    import marina_view
    if not target and not all_in:
        print("marina session: view-revoke <토큰|파일 경로> 또는 --all-in <폴더>", file=sys.stderr)
        return 2
    n = marina_view.revoke(target or None, all_in or None)
    if not n:
        print("marina session: 끊을 링크가 없어", file=sys.stderr)
        return 1
    print(f"✓ 링크 {n}개 끊음")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="marina session",
                                 description="워크트리 하나 = Discord 채널 하나 = tmux 안의 claude 하나")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("new")
    p.add_argument("project")
    p.add_argument("task")
    p.add_argument("--base", default="")
    p.add_argument("--no-start", action="store_true")
    p.add_argument("--from", dest="from_id", default="", help="채팅 세션: 이어 갈 기존 대화 ID(복사본으로)")
    p.add_argument("--title", default="", help="채팅 세션: 한글 제목(채널 설명·첫 안내)")
    p.add_argument("--codex", action="store_true", help="코덱스 방: chat-bot 카테고리 + tmux 안 codex(개발 방만)")
    p.add_argument("--gemini", action="store_true", help="제미나이 방: 프로젝트 카테고리 채널, 글마다 @제미나이 봇이 워크트리에서 agy 로 일한다")
    sub.add_parser("lobby", help="카테고리에 로비를 연다(인자 없음 = CHAT #새-대화, 프로젝트 = #새-작업)") \
        .add_argument("project", nargs="?", default="")
    sub.add_parser("mcp-lobby")
    sub.add_parser("mcp-chat")
    p = sub.add_parser("ls")
    p.add_argument("--json", action="store_true")
    for name in ("attach", "stop", "rm"):
        sub.add_parser(name).add_argument("ref")
    sub.add_parser("lock-all")
    sub.add_parser("daemon")
    sub.add_parser("daemon-ensure")
    sub.add_parser("daemon-uninstall")
    sub.add_parser("daemon-install", help="daemon-uninstall 로 끈 자동 기동을 다시 켠다")
    p = sub.add_parser("say", help="채팅방에 사람이 말한 것처럼 글을 넣는다(꺼진 방은 띄우면서 첫 지시로)")
    p.add_argument("ref")
    p.add_argument("text", nargs="+")
    p = sub.add_parser("main", help="프로젝트의 메인 방(형과 얘기하며 다른 방을 지휘)을 정한다 — 그 방의 room-send 는 '메인 지시'로 간다")
    p.add_argument("ref")
    p.add_argument("--off", action="store_true", help="메인 지정을 끈다")
    p = sub.add_parser("read", help="아무 채널 글을 읽기만 한다(관제) — 채널·메시지 링크나 채널 ID. 메시지 링크면 그 글까지")
    p.add_argument("target")
    p.add_argument("-n", type=int, default=20, help="몇 개(최대 100, 기본 20)")
    p = sub.add_parser("rename", help="방 별칭을 정한다(빈 이름 = 지움) — 꼬리표·ls 에 같이 보이고 room-send 주소로도 쓴다. 대시보드·폰 rename 과 같은 자리")
    p.add_argument("ref")
    p.add_argument("name")
    p = sub.add_parser("room-send", help="다른 개발 방(클로드·코덱스)에 말을 건다 — 알림만 입력창으로, 긴 내용은 레포 공통 파일(docs/handoff/…md). 잠든 방은 깨우지 않고 보관(--wake 면 깨운다)")
    p.add_argument("--wake", action="store_true", help="잠든 방이면 이 글을 첫 지시로 줘 깨운다(정말 일을 시킬 때만 — 깨우면 토큰이 든다)")
    p.add_argument("ref")
    p.add_argument("text", nargs="+")
    p = sub.add_parser("renew", help="(훅이 부른다) 지시 하나 = 세션 하나 — 이 방을 새 세션으로 갈아타며 그 글을 넘긴다. 실패하면 옛 세션이 받는다")
    p.add_argument("ref")
    p.add_argument("mid")
    p.add_argument("--target-sid", default="", help="새로 열지 않고 이 대화로 돌아간다(옛 지시의 포럼 글)")
    sub.add_parser("brief-install", help="~/.marina/brief.json 의 시각에 방에 글을 넣는 LaunchAgent(marina.brief) 설치 — 시각을 바꾸면 다시 실행")
    sub.add_parser("brief-uninstall", help="예약 브리핑 LaunchAgent 해제")
    sub.add_parser("brief-status", help="예약 브리핑 설정·등록 상태")
    sub.add_parser("brief-run", help="(launchd 가 부른다) 오늘 몫을 보낸다 — 평일·하루 한 번")
    sub.add_parser("remind-run", help="(데몬이 부른다) 때가 된 알림 예약을 방에 넣는다")
    p = sub.add_parser("idle-check", help="방마다 유휴 내림 대상인지·아니면 왜(읽기만, 아무것도 안 내린다)")
    p.add_argument("--hours", type=float, default=None)
    p = sub.add_parser("view-setup", help="결과물 보기 서버를 Tailscale Funnel 로 공개하고 publicBase 를 저장")
    p.add_argument("--force", action="store_true", help="https 10000 에 이미 다른 매핑이 있어도 덮는다")
    p = sub.add_parser("view-revoke", help="결과물 보기 링크 끊기(토큰·파일 경로·--all-in 폴더)")
    p.add_argument("target", nargs="?", default="")
    p.add_argument("--all-in", dest="all_in", default="")
    p = sub.add_parser("start")
    p.add_argument("ref", nargs="?", default="")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("restart")
    p.add_argument("refs", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--wait", type=float, default=30 * 60.0)
    p.add_argument("--status", action="store_true", help="돌고 있는 재시작 대기 현황")
    p.add_argument("--cancel", action="store_true", help="돌고 있는 재시작 대기를 끝낸다")
    p.add_argument("--force", action="store_true", help="막는 이유를 무시하고 바로 재시작(이름으로 준 세션만, --all 불가)")
    p.add_argument("--account-switch", action="store_true", help="계정 바꿈 재시작: 진행 중 턴만 3분 기다리고 강제, 방 채널에 알림(/account 가 쓴다)")
    sub.add_parser("hook-stop")
    sub.add_parser("hook-codex-start")
    sub.add_parser("hook-gemini").add_argument("event")
    sub.add_parser("mcp-chat-gemini")
    sub.add_parser("hook-typing")
    sub.add_parser("hook-reply-to")
    sub.add_parser("hook-reply-done")
    sub.add_parser("hook-rm-guard")
    sub.add_parser("hook-prompt")
    sub.add_parser("hook-question").add_argument("--wait", type=float, default=QUESTION_HOOK_DEFAULT_WAIT)
    sub.add_parser("hook-permission")
    sub.add_parser("hook-question-done")
    sub.add_parser("hook-activity-run")
    p = sub.add_parser("hook-chat-guard")
    p.add_argument("root")
    p.add_argument("inbox")
    p.add_argument("--room", default="")
    p = sub.add_parser("notify-exit")
    p.add_argument("ref")
    p.add_argument("code")
    a = ap.parse_args(argv)
    if a.cmd == "hook-stop":
        try:   # 훅은 어떤 실패에도 세션을 방해하지 않는다
            hook_stop(json.loads(sys.stdin.read() or "{}"))
        except Exception:
            pass
        return 0
    if a.cmd in ("hook-gemini", "mcp-chat-gemini"):      # 전역 agy 플러그인 marina 의 훅·MCP — 본체는 marina_gemini_hook
        try:
            import marina_gemini_hook
            marina_gemini_hook.main(a.event) if a.cmd == "hook-gemini" else marina_gemini_hook.mcp()
        except Exception:
            if a.cmd == "hook-gemini":
                print(json.dumps({"decision": "allow"} if a.event in ("PreToolUse", "Stop") else {}))
        return 0
    if a.cmd == "hook-codex-start":
        try:
            import marina_codex
            marina_codex.hook_start(json.loads(sys.stdin.read() or "{}"))
        except Exception:
            pass
        return 0
    if a.cmd == "mcp-lobby":
        mcp_lobby()
        return 0
    if a.cmd == "mcp-chat":
        mcp_chat()
        return 0
    if a.cmd == "hook-reply-done":
        try:
            hook_reply_done(json.loads(sys.stdin.read() or "{}"))
        except Exception:
            pass
        return 0
    if a.cmd in ("hook-question", "hook-question-done"):
        try:
            body = json.loads(sys.stdin.read() or "{}")
            out = hook_question(body, wait=a.wait) if a.cmd == "hook-question" else hook_question_done(body)
            if out:
                print(json.dumps(out, ensure_ascii=False))
        except Exception:
            pass
        return 0
    if a.cmd == "hook-permission":
        try:
            out = hook_permission(json.loads(sys.stdin.read() or "{}"))
            if out:
                print(json.dumps(out, ensure_ascii=False))
        except Exception:
            pass
        return 0
    if a.cmd in ("hook-reply-to", "hook-prompt", "hook-rm-guard"):
        # 실패해도 도구 호출·입력은 그대로 지나가게 — 출력이 없으면 하네스는 아무것도 바꾸지 않는다
        try:
            fn = {"hook-reply-to": hook_reply_to, "hook-rm-guard": hook_rm_guard}.get(a.cmd, hook_prompt)
            out = fn(json.loads(sys.stdin.read() or "{}"))
            if out:
                print(json.dumps(out, ensure_ascii=False))
        except Exception:
            pass
        return 0
    if a.cmd == "hook-typing":
        # 표시용 — 도구 실행을 기다리게 하지 않는다: 입력만 넘기고 떼어 낸 프로세스가 Discord 를 부른다(리뷰 1)
        try:
            try:
                pl = dict(json.loads(sys.stdin.read() or "{}"), _at=time.time())
            except (ValueError, TypeError):
                pl = {}
            data = json.dumps(pl)
            if pl and _activity_fresh(pl):
                return 0
            p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "hook-activity-run"],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            p.stdin.write(data.encode())
            p.stdin.close()
        except Exception:
            pass
        return 0
    if a.cmd == "hook-activity-run":
        try:
            hook_activity(json.loads(sys.stdin.read() or "{}"))
        except Exception:
            pass
        return 0
    if a.cmd == "hook-chat-guard":
        # 판정 실패는 거절로(첨부를 막는 쪽이 안전) — 잘못된 입력이면 exit 2 로 도구 호출을 막는다
        try:
            decision = chat_guard(Path(a.root), Path(a.inbox), json.loads(sys.stdin.read() or "{}"), room=a.room)
        except Exception as exc:
            print(f"첨부 확인 실패: {exc}", file=sys.stderr)
            return 2
        if decision:
            print(json.dumps(decision, ensure_ascii=False))
        return 0
    if a.cmd == "notify-exit":
        try:   # 알림 실패가 아무것도 막지 않게
            notify_exit(a.ref, a.code)
        except Exception:
            pass
        return 0
    try:
        if a.cmd == "lobby" and a.project and not is_chat_project(a.project):
            r = cmd_dev_lobby(a.project)
            print(f"✓ 로비: #{DEV_LOBBY_CHANNEL} ({a.project})")
            print(f"  Discord: {r['url']}")
        elif a.cmd == "lobby":
            lobby_project = a.project or CHAT_PROJECT
            if any(s.get("kind") == "chat-lobby" and s.get("project") == lobby_project for s in load_sessions()):
                raise SessionError("로비가 이미 있어 ('marina session ls' 로 확인)")
            r = cmd_new_chat(LOBBY_TASK, lobby=True, project=lobby_project)
            print(f"✓ 로비: #{LOBBY_CHANNEL}")
            print(f"  Discord: {r['url']}")
            if r["warning"]:
                print("  ⚠ " + r["warning"], file=sys.stderr)
        elif a.cmd == "new":
            r = cmd_new(a.project, a.task, a.base, start=not a.no_start, from_id=a.from_id, title=a.title, codex=a.codex,
                       gemini=a.gemini)
            print(f"✓ 세션: {r['project']}/{r['task']}")
            print(f"  Discord: {r['url']}")
            if r.get("kind") == "chat":
                print(f"  폴더: {r['root']}")
                if not r["warning"]:
                    print(f"  {r['project'].upper()} 카테고리는 {r['project']} 역할에게만 보여 — "
                          f"여기에 들일 사람에게 Discord 에서 {r['project']} 역할만 붙이면 돼")
            elif r.get("rcName"):
                print(f"  Remote Control: {r['rcName']}  (claude.ai/code · 모바일 앱)")
            if r.get("tmux"):
                print(f"  들여다보기: marina session attach {r['project']}/{r['task']}  (나오기: Ctrl-b d)")
            if r["warning"]:
                print("  ⚠ " + r["warning"], file=sys.stderr)
        elif a.cmd == "ls":
            if not a.json:
                _off_notice()
            rows = cmd_ls()
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            elif not rows:
                print("세션 없음")
            for s in ([] if a.json else rows):
                ch = "채널 ?" if s["channel"] is None else ("채널 있음" if s["channel"] else "채널 없음")
                name = room_label(f"{s['project']}/{s['task']}", alias=s.get("alias") or "")
                print(f"{name}\t{'켜짐' if s['alive'] else '꺼짐'}\t{ch}\t{s['root']}")
        elif a.cmd == "read":
            print(read_channel_text(a.target, a.n))
        elif a.cmd == "rename":
            s, alias = set_room_alias(a.ref, a.name)
            ref = f"{s['project']}/{s['task']}"
            print(f"✓ {ref} 별칭: {alias}" if alias else f"✓ {ref} 별칭을 지웠어")
        elif a.cmd == "attach":
            s = find_session(a.ref)
            if not s.get("tmux"):
                raise SessionError("이 방은 아직 tmux 세션이 없어 — marina session start 로 먼저 띄워")
            os.execvp("tmux", _tmux_base() + ["attach", "-t", f"={s['tmux']}"])
        elif a.cmd == "start":
            _off_notice()
            if not a.all and not a.ref:
                raise SessionError("start <작업> 또는 start --all")
            started, failed = cmd_start(a.ref, a.all)
            for x in started:
                print(f"✓ 시작: {x}")
            for x in failed:
                print(f"✗ {x}", file=sys.stderr)
            return 1 if failed else 0
        elif a.cmd == "restart":
            # 안전 재시작: 쉬고(턴 끝)·뒤에서 도는 일·질문·권한 대기가 없을 때만. 아니면 풀릴 때까지 기다린다
            import marina_discord_bot as mb
            if a.status or a.cancel:
                st = mb.restart_status()
                if not st:
                    print("돌고 있는 재시작 대기 없음")
                    return 0
                when = time.strftime("%m-%d %H:%M:%S", time.localtime(float(st.get("startedAt") or 0)))
                print(f"재시작 대기 pid {st['pid']} · 시작 {when} · 남은 세션: {', '.join(st.get('remaining') or []) or '(없음)'}")
                if a.cancel:
                    print(f"✓ 취소: pid {mb.restart_cancel()}")
                return 0
            if a.force and a.all:
                raise SessionError("--force 는 세션 이름을 줘야 한다(--all 과 같이 못 씀)")
            refs = [f"{x['project']}/{x['task']}" for x in load_sessions() if not x.get("archived")] if a.all else \
                [f"{find_session(r)['project']}/{find_session(r)['task']}" for r in a.refs]
            refs = list(dict.fromkeys(refs))          # 별칭+정식 이름이 같은 세션이면 한 번만
            me = _session_from_env()                  # 세션 안에서 부르면 자기 자신은 빼고(자기를 기다리며 멈춘다, 리뷰 I8)
            if me:
                mine = f"{me['project']}/{me['task']}"
                if mine in refs:
                    refs = [r for r in refs if r != mine]
                    print(f"⚠ 자기 세션({mine})은 빼고 한다 — 다른 곳에서 restart 해 줘", file=sys.stderr)
            if not refs:
                raise SessionError("restart <작업…> 또는 restart --all")
            if a.account_switch:
                return 0 if all([mb.account_switch_restart(r) for r in refs]) else 1      # 하나 실패해도 나머지는 띄운다
            if a.force:
                done, failed = mb.force_restart(refs, log=print)
                for x in failed:
                    print(x, file=sys.stderr)
                return 1 if failed else 0
            why: dict[str, str] = {}
            done, waiting = mb.safe_restart(refs, wait=a.wait, log=print, reasons=why)
            for x in waiting:
                print(f"✗ 못 함(계속 바쁨): {x}" + (f" — {why[x]}" if why.get(x) else ""), file=sys.stderr)
            return 1 if waiting else 0
        elif a.cmd == "stop":
            s = find_session(a.ref)
            if not s.get("tmux"):
                raise SessionError("이 방은 tmux 세션이 없어(옛 제미나이 방) — 지우려면 marina session rm")
            tmux_stop(str(s["tmux"]))
            # (의도) 턴 도중 stop → start 하면 이어받기(resume_unanswered)가 안 걸린다 — 형이 끈 방은 '끊긴 방'이 아니다
            try:         # 끈 방은 '끊긴 방'(turn-at > stopped-at)이 아니다 — 재부팅 뒤 첫 훑기가 형이 끈 방을 살리지 않게
                (Path(str(s["stateDir"])) / "stopped-at").write_text(f"{time.time()}\n")
            except (OSError, KeyError):
                pass
            print(f"✓ 정지: {s['project']}/{s['task']}")
        elif a.cmd == "daemon":
            if _daemon_adopt_launchd():
                return 0                     # launchd 가 띄운 데몬이 맡는다
            _trim_daemon_log()
            _hook_entry(fast=True)           # 배포 뒤 첫 기동 — 훅 빠른 입구가 쓸 .path 를 새 설치본으로(2026-11-09)
            daemon_pid_path().write_text(f"{os.getpid()}\n")
            import marina_discord_bot
            marina_discord_bot.run_forever(stop=_daemon_stop_check)
            _daemon_handoff()
        elif a.cmd == "say":
            import marina_discord_wake as mw
            os.environ["PATH"] = daemon_path() + ":" + os.environ.get("PATH", "")      # 띄우는 claude·tmux·git 을 찾게(wake CLI 와 같다)
            how = mw.say(a.ref, " ".join(a.text))
            s = find_session(a.ref)
            what = {"started": "첫 지시로 줘서 방을 띄웠어", "delivered": "입력창에 넣었어",
                    "typed": "입력창에 쳤지만 들어갔는지 확인하지 못했어(글이 입력창에 남아 있을 수 있어)"}[how]
            print(f"✓ {s['project']}/{s['task']} 에 글을 {what}")
        elif a.cmd == "main":
            if os.environ.get("DISCORD_STATE_DIR"):        # 방이 스스로 메인이 되면 '형이 맡긴 지시' 권위를 아무나 붙인다(리뷰 I1)
                raise SessionError("메인 방은 사람이 정한다 — 방 안에서는 못 바꿔. 형에게 터미널에서 `marina session main <방>` 을 부탁해")
            set_main_room(a.ref, on=not a.off)
            s = find_session(a.ref)
            print(f"✓ {s['project']} 메인 방: " + (f"{s['project']}/{s['task']}" if not a.off else "없음"))
        elif a.cmd == "renew":
            import marina_discord_wake as mw
            os.environ["PATH"] = daemon_path() + ":" + os.environ.get("PATH", "")      # 띄우는 claude·tmux 를 찾게(room-send 와 같다)
            print(mw.cmd_renew(a.ref, a.mid, a.target_sid))
        elif a.cmd == "room-send":
            import marina_discord_wake as mw
            os.environ["PATH"] = daemon_path() + ":" + os.environ.get("PATH", "")      # 띄우는 claude·codex·tmux·git 을 찾게(say 와 같다)
            how = mw.room_send(a.ref, " ".join(a.text), wake=a.wake)
            s = find_session(mw.room_alias(a.ref))
            what = {"started": "잠들어 있어서 이 글을 첫 지시로 줘 깨웠어", "delivered": "입력창에 전달했어",
                    "stored": "잠들어 있어서 보관했어 — 다음에 깰 때 같이 받는다(바로 깨워 일을 시키려면 --wake)",
                    "queued": "지금 바빠서 대기열에 넣었어(쉬는 순간·다음 도구 호출 뒤에 읽어)",
                    "typed": "입력창에 쳤지만 들어갔는지 확인하지 못했어(글이 입력창에 남아 있을 수 있어)"}[how]
            print(f"✓ {s['project']}/{s['task']} 에 글을 {what}")
        elif a.cmd == "remind-run":
            import marina_discord_brief as mbr
            os.environ["PATH"] = daemon_path() + os.pathsep + os.environ.get("PATH", "")   # say 분기와 같게
            print(mbr.run_reminders())
        elif a.cmd in ("brief-install", "brief-uninstall", "brief-status", "brief-run"):
            import marina_discord_brief as mbr
            if a.cmd == "brief-install":
                if mbr.load() is None:
                    print(f"{mbr.config_path()} 가 없어 — 만들면 설치돼(ref·hour·minute·weekdays·message)")
                    return 0
                program = _launchd_program()
                if not program:
                    raise SessionError("설치본(마리나 플러그인)에서 실행해야 해 — 작업 트리를 가리키면 그 트리를 지우는 순간 브리핑이 죽어")
                r = mbr.install(program[:-1] + ["brief-run"])
                if r.startswith("failed"):
                    raise SessionError("예약 브리핑 설치 실패 — " + r[7:])
                print(mbr.describe())
            elif a.cmd == "brief-uninstall":
                print(mbr.uninstall())
            elif a.cmd == "brief-status":
                print(mbr.describe())
            else:
                print(mbr.run())
        elif a.cmd == "daemon-ensure":
            print(ensure_daemon())
        elif a.cmd == "idle-check":
            import marina_discord_idle as mi
            print(mi.summary(a.hours))
            for r in mi.check_all(a.hours):
                state = "꺼짐" if not r["alive"] else ("내림 대상" if r["stop"] else "그대로")
                idle = "-" if r["idleHours"] is None else f"{r['idleHours']}h"
                print(f"{r['ref']}\t{state}\t{idle}\t{' · '.join(r['why'])}")
        elif a.cmd == "daemon-uninstall":
            import marina_discord_launchd as ld
            if ld.managed():
                _stop_daemon()                 # 떼어 띄운 데몬(pid 파일)도 멈춘다 — launchd 만 내리면 그 데몬이 남는다
            print(ld.uninstall(permanent=True))
        elif a.cmd == "daemon-install":
            import marina_discord_launchd as ld
            ld.clear_off()
            print(ensure_daemon())
        elif a.cmd == "view-setup":
            return cmd_view_setup(a.force)
        elif a.cmd == "view-revoke":
            return cmd_view_revoke(a.target, a.all_in)
        elif a.cmd == "lock-all":
            for x in load_sessions():
                why = lock_root(x)
                if why and _dev(x):
                    print(f"· {x.get('project')}/{x.get('task')}: 안 잠금({why.splitlines()[0][:120]})")
            print("✓ 개발 세션 워크트리 잠금")
        elif a.cmd == "rm":
            s = find_session(a.ref)
            for x in teardown(s):
                print("⚠ " + x, file=sys.stderr)
            kept = f"폴더는 그대로: {s['root']}" if s.get("kind") in CHAT_KINDS else "워크트리는 그대로"
            print(f"✓ 정리: {s['project']}/{s['task']} ({kept})")
    except SessionError as exc:
        print(f"marina session: {exc}", file=sys.stderr)
        return 1
    if a.cmd in ("new", "start", "restart", "lobby"):
        _ensure_daemon_quiet()          # 세션을 띄우면 봇도(대시보드가 안 띄운다, 분리 B)
    return 0


if __name__ == "__main__":
    sys.exit(main())
