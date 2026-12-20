#!/usr/bin/env python3
"""Discord 세션 — 워크트리 하나 = Discord 채널 하나 = tmux 안의 `claude --channels` 하나.

설계: docs/superpowers/specs/2026-10-01-discord-sessions-design.md
마리나는 실행 계층(worktree create · start)만 부른다. 대화 배달은 Claude Code Channels(공식 플러그인)가 한다.
데몬(python3.9)이 remove_worktree · idle_verdict 경로로 import 하므로 3.9 호환을 지킨다."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import marina_engine          # 방 엔진 어댑터 고르기 — 이 모듈은 marina_session 을 import 하지 않아 순환이 없다

# 재내보내기(marina_room_life) — move_defs.py
# 재내보내기(marina_room_view)
from marina_room_view import (
    _tailscale_bin,
    _tailscale_argv,
    cmd_view_setup,
    cmd_view_revoke,
)
from marina_room_life import (
    LOCK_OWNER,
    GONE_GRACE_S,
    _dev,
    _git_lock_info,
    lock_root,
    unlock_root,
    ARCHIVE_MARKS_STALE_S,
    TOPIC_ARCHIVED,
    _TOPIC_ARCHIVED,
    TOPIC_ACCOUNT,
    compose_topic,
    set_archived_topic,
    archive_marks_dir,
    archive_mark_file,
    _read_mark,
    _purge_stale_marks,
    reconcile_gone,
    _mark_at,
    IDLE_DOCKER_FILE,
    _docker_exe,
    _try_lock,
    _room_projects,
    _idle_projects,
    stop_room_docker,
    idle_docker_note,
    ROOM_INBOX_FILE,
    ROOM_INBOX_MAX_AGE_S,
    ROOM_INBOX_KEEP,
    room_inbox_add,
    room_inbox_take,
    room_inbox_done,
    room_inbox_restore,
    _promote_headless,
    _git_ok,
    _project_subrepos,
    _restore_archived_files,
    _find_cleanup_archive,
    _restore_workspace_meta,
    restore_archived_worktree,
    cmd_start,
    _remove_room_dir,
    teardown,
    _same_root,
    teardown_for_root,
    has_live_session,
)

# 재내보내기(marina_room_new) — move_defs.py
from marina_room_new import (
    preflight,
    cmd_new_chat,
    welcome_text,
    cmd_dev_lobby,
    CODEX_NEW_TOPIC,
    CODEX_NEW_PANEL_TEXT,
    NEW_PANEL_TEXT,
    ensure_new_panel,
    CODEX_PANEL_MAX,
    codex_panel_projects,
    ensure_codex_hub,
    RESERVED_SLUGS,
    _branches,
    suggest_slug,
    unique_slug,
    extract_base,
    task_title,
    new_task_first_prompt,
    cmd_new,
    _cmd_new_gemini,
    _cmd_new_codex,
    cmd_adopt,
    cmd_ls,
)

# 재내보내기(marina_hooks_turn) — move_defs.py
from marina_hooks_turn import (
    clear_suggest,
    _SENT_IDS,
    last_reply_id,
    _spawn_suggest,
    PERM_WAIT,
    _turn_from_terminal,
    _log_perm_request,
    hook_permission,
    QUESTION_WAIT,
    QUESTION_HOOK_DEFAULT_WAIT,
    hook_question,
    hook_question_done,
    _spawn_question_done,
    _spawn_slash,
    RESUME_TEXT,
    NUDGE_TEXT,
    NUDGE_TRIES,
    KEEPALIVE_MARK,
    KEEPALIVE_TEXT,
    COMPACT_KEEP_TEXT,
    FLUSH_TEXT,
    CONTINUE_TEXT,
    _keepalive_flag,
    FLUSH_MAX_WAIT,
    KEEPALIVE_FLAG_FRESH,
    is_keep_prompt,
    nudge_unanswered,
    resume_unanswered,
    GIT_SYNC_NOTES,
    take_git_sync_note,
    hook_prompt,
    _mention_gate,
    session_per_task_on,
    _renew_gate,
    _hook_prompt,
    _drop_ack_reaction,
    _PLUGIN_KEYS,
    _shim_choice,
    _hook_entry,
    _FAST_HOOK_BODY,
    STOP_CHECK_PROMPT,
    SUBAGENT_STOP_CHECK_PROMPT,
)

# 재내보내기(marina_hooks_activity) — move_defs.py
from marina_hooks_activity import (
    _TEST_CMD,
    tool_activity,
    dashboard_signal_path,
    dashboard_signal,
    _activity_state,
    hook_activity,
    _mark,
    _unmark,
    clear_marks,
    _stopped_after,
    _THREAD_TYPES,
    ADOPT_PER_TURN,
    adopt_prompt_threads,
    ASK_MAX,
    _ask_line,
    _LAST_MID,
    _activity_fresh,
    _hook_activity_locked,
)

# 재내보내기(marina_hooks_stop) — move_defs.py
from marina_hooks_stop import (
    _hook_target,
    hook_stop,
    _wait_lock,
    _clear_locked,
    _running_agent_ids,
    _turn_end_archive,
    AGENT_PIN_LIVE,
    _agent_pins,
    _live_pinned_mids,
    _archive_threads,
    close_instruction,
    hook_reply_done,
)

# 재내보내기(marina_guards) — move_defs.py
from marina_guards import (
    _RM_WORD,
    _SAFE_VAR,
    _HEREDOC,
    _RM_LEAD,
    _RM_PREV,
    _RM_FIX,
    _quote_map,
    _rm_args,
    _rm_unsafe,
    hook_rm_guard,
    _inferred_reply_to,
    _outgoing_guard,
    hook_reply_to,
    _VIEW_SUFFIXES,
    _deny,
    _inside,
    _public_host,
    _GLOB_CHARS,
    _rooms_segments,
    _room_violation,
    chat_guard,
)

# 재내보내기(marina_room_mcp) — move_defs.py
from marina_room_mcp import (
    mcp_lobby,
    chat_tools_for,
    mcp_chat,
    _mcp_lines,
    _mcp_replay,
    _mcp_hop,
    _HOP_OK,
    mcp_serve,
)

# 재내보내기(marina_room_tools) — move_defs.py
from marina_room_tools import (
    _CHAT_CONFIG_NAMES,
    chat_env,
    TAKE_MAX_FILE,
    TAKE_MAX_ROOM,
    _TAKE_NAME_BAD,
    _TAKE_EXTS,
    _TAKE_RESERVED,
    _take_name,
    _copy_limited,
    _take_attachment,
    _shared_target,
    _room_outdir,
    _make_pdf,
    _make_image,
    _OPEN_CHAT_SCHEMA,
    _LOBBY_TOOLS,
    _SLUG,
    lobby_tool,
    _CHAT_TOOLS_MCP,
    TOPIC_ARCHIVE_MINS,
    _put_members,
    _join_thread,
    _open_thread,
    _ask_terminal,
    PREVIEW_KEEP_S,
    prune_previews,
    _dev_preview_dir,
    chat_tool,
    _SHARE_PENDING,
    _REPLY_MAX_FILES,
    _REPLY_MAX_BYTES,
    _REPLY_AUTO_BYTES,
    _fsize,
    _remember_share,
    _take_share_pending,
)

# 재내보내기(marina_reminders) — move_defs.py
from marina_reminders import (
    REMINDERS,
    REMINDERS_MAX,
    REMIND_LATE_S,
    REMIND_GIVEUP_S,
    REMIND_TRIES,
    REMIND_BACKOFF_S,
    REMIND_BACKOFF_MAX_S,
    REMIND_MAX_AHEAD_S,
    REMIND_POLL_S,
    _WHEN_RE,
    reminders_path,
    reminders_lock,
    load_reminders,
    save_reminders,
    parse_when,
    _remind_at,
    _remind_list,
    _remind_cancel,
)

# 재내보내기(marina_forum) — move_defs.py
from marina_forum import (
    THREAD_KINDS,
    RENAME_RETRY,
    _json_list,
    _kinds,
    _write_kinds,
    _thread_kind,
    _maybe_rename,
    _forum_posts,
    _update_forum_posts,
    room_channel,
    remember_forum_post,
    forget_forum_post,
    _create_forum_post,
    ARCHIVE_AFTER,
    ARCHIVE_BATCH,
    ARCHIVE_PAGES,
    ARCHIVE_TEXT_MAX,
    ARCHIVE_DENIED_WAIT,
    FORUM_ARCHIVE_TOPIC,
    _archive_holder,
    _archive_forum,
    _archive_body,
    _forget_instruction,
    move_done_posts,
    PROGRESS_LIVE,
    PROGRESS_LIVE_MAX,
    PROGRESS_PREV,
    PROGRESS_LOCK_WAIT,
    PROGRESS_LINE_MAX,
    _read_live,
    _progress_text,
    _progress_patch,
    _progress_line,
    finish_progress,
    _progress,
    set_post_state,
    current_post,
    complete_post,
)

# 스크립트로 돌 때(__main__) 떼어 낸 모듈이 `import marina_session as ms` 하면 둘째 사본이 뜬다 — 예외 클래스·상태가
# 갈라지므로 같은 객체로 묶는다(떼어 낸 모듈이 ms.X 로 이 파일의 이름을 부르기 때문).
sys.modules.setdefault("marina_session", sys.modules[__name__])      # import 로 불렸으면 이미 같은 객체라 아무 일 없다

# 재내보내기(marina_daemon) — move_defs.py
from marina_daemon import (
    daemon_pid_path,
    _DAEMON_ENV_KEEP,
    daemon_path,
    _daemon_env,
    _spawn_daemon,
    _is_daemon_cmd,
    _off_notice,
    _stop_daemon,
    _daemon_alive,
    _launchd_program,
    ensure_daemon,
    _code_updated,
    _newest_scripts,
    UPDATE_EVERY_S,
    _DISCORD_PLUGIN,
    _PREFLIGHT_MODULES,
    _claude_home,
    _marketplace_scripts,
    _run_claude,
    PREFLIGHT_ENV,
    _preflight,
    _marketplace_sha,
    self_update_tick,
    _self_update_locked,
    _UPDATE_LOCK,
    _update_in_background,
    _daemon_stop_check,
    _daemon_adopt_launchd,
    _trim_daemon_log,
    _daemon_handoff,
    _ensure_daemon_quiet,
)

# 재내보내기(marina_accounts) — move_defs.py
from marina_accounts import (
    ACCOUNT_TOKEN_ENV,
    _ACCOUNT_NAME,
    accounts_dir,
    accounts,
    account_label,
    failover_order,
    account_token_file,
    _read_name,
    default_account,
    _project_accounts,
    project_account,
    set_project_account,
    _project_of,
    account_of,
    ACCOUNT_LAST,
    _last_account,
    _check_account,
    ACCOUNT_ORIGIN,
    set_account,
    clear_account,
    fallback_account,
    account_origin,
    restore_account,
    set_default_account,
    running_account,
)

# 재내보내기(marina_tmux) — move_defs.py
from marina_tmux import (
    _tmux_exe,
    _tmux_base,
    _TICK,
    _TICK_READS,
    TICK_TTL,
    tmux_tick_cache,
    tmux_tick_fresh,
    _run_tmux,
    _tmux,
    tmux_leave_mode,
    tmux_alive,
    tick_sessions,
    clean_env_prefix,
    TMUX_RETRY_OVER,
    _launch_script,
    tmux_start,
    _LAUNCH_ENV_KEYS,
    LOGIN_ENV_TTL,
    LOGIN_ENV_TIMEOUT,
    LOGIN_ENV_RETRY,
    _LOGIN_ENV_PASS,
    BOT_MARK,
    _RC_FILES,
    _DAEMON_DEPTH,
    daemon_context,
    launched_by,
    _login_env_path,
    _login_env_fail_path,
    _login_env_read,
    _login_shell,
    _login_env_run,
    login_env,
    _bot_path_entries,
    _launch_record_is_human,
    _save_launch_env,
    apply_launch_env,
    launch_env_scope,
    start_with_launch_env,
    ROOM_LOCK_WAIT,
    room_lock,
    _down_mark,
    mark_down,
    tmux_down_at,
    tmux_stop,
)

# 재내보내기(marina_discord_rest) — move_defs.py
from marina_discord_rest import (
    CHAT_PROJECT,
    Discord,
    ensure_category,
    ensure_codex_category,
    _VIEW,
    _TALK,
    ensure_chat_category,
    ARCHIVE_CHANNEL,
    ARCHIVE_TOPIC,
    _ensure_archive_in,
    ensure_archive,
    ensure_codex_archive,
    FORUM_CHANNEL,
    FORUM_TOPIC,
    FORUM_TAGS,
    FORUM_POSTS,
    FORUM_POSTS_MAX,
    ensure_forum,
    find_text_channel,
    channel_ids,
    _DISCORD_LINK,
    read_channel_text,
)

# 재내보내기(marina_engine_claude) — move_defs.py
from marina_engine_claude import (
    claude_argv,
    chat_argv,
    lobby_argv,
    session_argv,
    session_argv_simple,
    _claude_launch,
    transcript_path,
    find_transcript,
    conversation_home,
    _SID_RE,
    sync_session_id,
    _record_session_id,
    adopt_live_session_id,
    unanswered,
    transcript_unanswered_mid as unanswered_mid,
    inbound_pairs,
    inbound_messages,
    claude_json_path,
    ensure_trusted,
    write_settings,
    room_rules,
    _room_mcp_names,
)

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


def _write_json(path: Path, data: Any) -> None:
    """동시에 도는 훅이 반쯤 쓴 파일을 읽지 않게 tmp 에 쓰고 바꾼다."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_sessions(items: list[dict[str, Any]]) -> None:
    p = sessions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}")      # 여럿이 한 tmp 를 쓰면 반쯤 쓴 파일이 rename 된다(_write_json 과 같은 결)
    tmp.write_text(json.dumps({"sessions": items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


ROOM_ALIAS_MAX = 40       # marina_paths.write_meta 와 같은 한도


def _is_dev_room(rec: dict[str, Any]) -> bool:
    """개발 방(kind 없음 = 클로드, 또는 코덱스·제미나이) — 채팅·비서·로비는 폴더 하나를 여럿이 같이 써서 별칭 자리가 없다."""
    return marina_engine.engine_of(rec).is_dev_room(rec)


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


# ── tmux ─────────────────────────────────────────────────────────────────────

def _check_uuid(value: str) -> str:
    try:
        if str(uuid.UUID(value)) == value.lower():
            return value.lower()
    except ValueError:
        pass
    raise SessionError(f"대화 ID 형식이 아니야(UUID): {value!r}")


def session_launch(s: dict[str, Any], resume: bool = False, first: str = "") -> tuple[Path, list[str]]:
    """(띄울 폴더, 인자) — 엔진 어댑터(marina_engine.engine_of)의 launch 로 간다. 클로드 본문은 _claude_launch."""
    import marina_engine
    return marina_engine.engine_of(s).launch(s, resume=resume, first=first)


# ── 관제 읽기 — 아무 채널 글을 읽기만 한다(형 2026-12-04) ─────────────────────
# 채널 플러그인은 방마다 자기 채널만 허용 목록에 둔다(넣으면 그 채널 글이 방으로 들어온다).
# 다른 채널을 보려면 이걸로 — 마리나 전역 봇 토큰으로 GET 만 한다.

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
                             # (본체의 marina_selfupdate.UNAVAILABLE 과 같은 장치. 플러그인 경계 때문에
                             #  import 하지 않고 따로 뒀다 — 셋째가 생기지 않게 둘을 같이 볼 것)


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

# ── 새 작업 버튼(스펙 2026-10-05-new-task-button-design) ─────────────────────

def main(argv: list[str] | None = None) -> int:
    import marina_discord_failover
    import marina_discord_restart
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
                st = marina_discord_restart.restart_status()
                if not st:
                    print("돌고 있는 재시작 대기 없음")
                    return 0
                when = time.strftime("%m-%d %H:%M:%S", time.localtime(float(st.get("startedAt") or 0)))
                print(f"재시작 대기 pid {st['pid']} · 시작 {when} · 남은 세션: {', '.join(st.get('remaining') or []) or '(없음)'}")
                if a.cancel:
                    print(f"✓ 취소: pid {marina_discord_restart.restart_cancel()}")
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
                return 0 if all([marina_discord_failover.account_switch_restart(r) for r in refs]) else 1      # 하나 실패해도 나머지는 띄운다
            if a.force:
                done, failed = marina_discord_restart.force_restart(refs, log=print)
                for x in failed:
                    print(x, file=sys.stderr)
                return 1 if failed else 0
            why: dict[str, str] = {}
            done, waiting = marina_discord_restart.safe_restart(refs, wait=a.wait, log=print, reasons=why)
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
