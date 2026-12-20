#!/usr/bin/env python3
"""Discord 세션 — 워크트리 하나 = Discord 채널 하나 = tmux 안의 `claude --channels` 하나.

설계: docs/superpowers/specs/2026-10-01-discord-sessions-design.md
마리나는 실행 계층(worktree create · start)만 부른다. 대화 배달은 Claude Code Channels(공식 플러그인)가 한다.
데몬(python3.9)이 remove_worktree · idle_verdict 경로로 import 하므로 3.9 호환을 지킨다."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path


# 재내보내기(marina_room_launch) — move_defs.py
from marina_room_launch import (
    ACCOUNT_STATE_MAX_AGE,
    _account_free_at,
    launch_account,
    session_env,
    ACCOUNT_DEFAULT,
    notify_exit,
    runtime_bin,
    _run_marina,
    _git_worktree_add,
    worktree_create,
    marina_start,
)

# 재내보내기(marina_room_threads) — move_defs.py
from marina_room_threads import (
    _CHANNEL_TAG,
    ROOM_THREADS,
    ROOM_THREADS_KEEP,
    ROOM_THREAD_TOUCH_S,
    room_threads,
    room_thread_ids,
    _trim_room_threads,
    remember_room_thread,
    forget_room_threads,
    ROOM_PEOPLE_MAX,
    room_people,
    asker_id,
    recent_room_people,
    _live_sid,
    room_chans,
    _chans,
    SLASH_ALLOWED,
    _SLASH_ARG,
    slash_emoji,
    slash_allowed,
    _CHANNEL_MSG,
    slash_command,
    _session_from_env,
    chat_home,
    chat_project_items,
    is_chat_project,
    chat_folder,
    chat_roots,
    room_mcp_servers,
)

# 재내보내기(marina_room_store) — move_defs.py
from marina_room_store import (
    SessionError,
    _CTRL,
    _SECRET,
    clean_output,
    marina_home,
    channels_root,
    _check_task,
    worktree_dirname,
    channel_name,
    tmux_name,
    rc_name,
    state_dir,
    config_path,
    load_config,
    save_config,
    project_config,
    token_file,
    read_token_file,
    read_token,
    project_token_file,
    relink_token,
    project_root,
    sessions_path,
    load_sessions,
    _keep_bad_sessions,
    _write_json,
    save_sessions,
    ROOM_ALIAS_MAX,
    _is_dev_room,
    _room_meta_file,
    room_alias_of,
    room_label,
    set_room_alias,
    find_session,
    DiscordError,
    _explain,
    _check_uuid,
    session_launch,
    write_state_dir,
    remove_state_dir,
)

# 재내보내기(marina_room_rules) — move_defs.py
from marina_room_rules import (
    PLUGIN,
    API_DEFAULT,
    _TASK_RE,
    _KEEP_ENV,
    ROOM_SEND_RULE,
    REPORT_RULE,
    MAIN_ROOM_FILE,
    main_room,
    set_main_room,
    _ENGINE_BITS,
    channel_rules,
    CHANNEL_RULES,
    CHAT_TOOLS,
    _REPLY_TOOL,
    CHAT_RULES,
    CHAT_LIMIT,
    LOBBY_KINDS,
    CHAT_KINDS,
    DEV_LOBBY_CHANNEL,
    DEV_LOBBY_TOPIC,
    DEV_LOBBY_GUIDE,
    DEV_LOBBY_RULES,
    LOBBY_TASK,
    LOBBY_CHANNEL,
    LOBBY_TOPIC,
    LOBBY_GUIDE,
    LOBBY_RULES,
)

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
    claude_json_path,
    ensure_trusted,
    write_settings,
    room_rules,
    _room_mcp_names,
)

# 재내보내기(marina_engine_claude_transcript)
from marina_engine_claude_transcript import (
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
)


# ── 명령 → 본문이 있는 모듈 ───────────────────────────────────────────────────────
# 하위 명령 본문은 맞는 모듈의 cli_* 함수(argparse 결과 `a` 를 받는다)에 있다. 입구는 파서와 이 표만 가진다.

# 훅 — 표준 입력의 JSON 을 본문 함수에 넘기고, 돌려준 것이 있으면 JSON 으로 찍는다. 어떤 실패에도 세션을 방해하지 않는다
_STDIN_HOOKS = {
    "hook-stop": ("marina_hooks_stop", "hook_stop"),
    "hook-reply-done": ("marina_hooks_stop", "hook_reply_done"),
    "hook-codex-start": ("marina_codex", "hook_start"),
    "hook-question": ("marina_hooks_turn", "hook_question"),
    "hook-question-done": ("marina_hooks_turn", "hook_question_done"),
    "hook-permission": ("marina_hooks_turn", "hook_permission"),
    "hook-prompt": ("marina_hooks_turn", "hook_prompt"),
    "hook-reply-to": ("marina_guards", "hook_reply_to"),
    "hook-rm-guard": ("marina_guards", "hook_rm_guard"),
    "hook-activity-run": ("marina_hooks_activity", "hook_activity"),
}
# 자기 종료 코드를 정하는 훅·알림 — 세션 오류 안내를 붙이지 않는다
_DIRECT = {
    "hook-typing": ("marina_hooks_activity", "cli_hook_typing"),
    "hook-chat-guard": ("marina_guards", "cli_hook_chat_guard"),
    "hook-gemini": ("marina_gemini_hook", "cli_hook"),
    "mcp-chat-gemini": ("marina_gemini_hook", "cli_hook"),
    "notify-exit": ("marina_room_launch", "cli_notify_exit"),
}
# 사람이 치는 명령 — 돌려준 정수는 그대로 종료 코드, None 이면 아래 마무리(봇 띄우기)까지 간다
_CMDS = {
    "lobby": ("marina_room_new", "cli_lobby"),
    "new": ("marina_room_new", "cli_new"),
    "ls": ("marina_room_new", "cli_ls"),
    "read": ("marina_discord_rest", "cli_read"),
    "rename": ("marina_room_store", "cli_rename"),
    "main": ("marina_room_store", "cli_main"),
    "attach": ("marina_room_life", "cli_attach"),
    "start": ("marina_room_life", "cli_start"),
    "stop": ("marina_room_life", "cli_stop"),
    "lock-all": ("marina_room_life", "cli_lock_all"),
    "rm": ("marina_room_life", "cli_rm"),
    "restart": ("marina_discord_restart", "cli_restart"),
    "daemon": ("marina_daemon", "cli_daemon"),
    "daemon-ensure": ("marina_daemon", "cli_daemon_ensure"),
    "daemon-uninstall": ("marina_daemon", "cli_daemon_uninstall"),
    "daemon-install": ("marina_daemon", "cli_daemon_install"),
    "say": ("marina_discord_wake", "cli_say"),
    "renew": ("marina_discord_wake", "cli_renew"),
    "room-send": ("marina_discord_wake", "cli_room_send"),
    "remind-run": ("marina_discord_brief", "cli_remind_run"),
    "brief-install": ("marina_discord_brief", "cli_brief"),
    "brief-uninstall": ("marina_discord_brief", "cli_brief"),
    "brief-status": ("marina_discord_brief", "cli_brief"),
    "brief-run": ("marina_discord_brief", "cli_brief"),
    "idle-check": ("marina_discord_idle", "cli_idle_check"),
    "view-setup": ("marina_room_view", "cli_view_setup"),
    "view-revoke": ("marina_room_view", "cli_view_revoke"),
}


def _run_stdin_hook(a: argparse.Namespace) -> int:
    try:
        mod, fn = _STDIN_HOOKS[a.cmd]
        body = json.loads(sys.stdin.read() or "{}")
        out = getattr(importlib.import_module(mod), fn)(body, **({"wait": a.wait} if a.cmd == "hook-question" else {}))
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except Exception:
        pass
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
    if a.cmd in _STDIN_HOOKS:
        return _run_stdin_hook(a)
    if a.cmd in _DIRECT:
        mod, fn = _DIRECT[a.cmd]
        rc = getattr(importlib.import_module(mod), fn)(a)
        return 0 if rc is None else rc
    if a.cmd in ("mcp-lobby", "mcp-chat"):
        import marina_room_mcp
        (marina_room_mcp.mcp_lobby if a.cmd == "mcp-lobby" else marina_room_mcp.mcp_chat)()
        return 0
    try:
        mod, fn = _CMDS[a.cmd]
        rc = getattr(importlib.import_module(mod), fn)(a)
        if rc is not None:
            return rc
    except SessionError as exc:
        print(f"marina session: {exc}", file=sys.stderr)
        return 1
    if a.cmd in ("new", "start", "restart", "lobby"):
        _ensure_daemon_quiet()          # 세션을 띄우면 봇도(대시보드가 안 띄운다, 분리 B)
    return 0


if __name__ == "__main__":
    sys.exit(main())
