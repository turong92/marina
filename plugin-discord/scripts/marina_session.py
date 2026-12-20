#!/usr/bin/env python3
"""Discord 세션 — 워크트리 하나 = Discord 채널 하나 = tmux 안의 `claude --channels` 하나.

설계: docs/superpowers/specs/2026-10-01-discord-sessions-design.md
마리나는 실행 계층(worktree create · start)만 부른다. 대화 배달은 Claude Code Channels(공식 플러그인)가 한다.
데몬(python3.9)이 remove_worktree · idle_verdict 경로로 import 하므로 3.9 호환을 지킨다."""
from __future__ import annotations

import argparse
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

# ── 경로·이름 ────────────────────────────────────────────────────────────────

# ── 설정 discord.json ────────────────────────────────────────────────────────

# ── 기록 sessions.json ───────────────────────────────────────────────────────

# ── Discord REST ─────────────────────────────────────────────────────────────

# ── tmux ─────────────────────────────────────────────────────────────────────

# ── 관제 읽기 — 아무 채널 글을 읽기만 한다(형 2026-12-04) ─────────────────────
# 채널 플러그인은 방마다 자기 채널만 허용 목록에 둔다(넣으면 그 채널 글이 방으로 들어온다).
# 다른 채널을 보려면 이걸로 — 마리나 전역 봇 토큰으로 GET 만 한다.

# ── 상태 폴더 · 마리나 실행 계층 ─────────────────────────────────────────────

                                    # 열어 달라고 한 사람은 이 상한 밖에서 따로 넣는다(빠지면 안 되니까)


                             # (본체의 marina_selfupdate.UNAVAILABLE 과 같은 장치. 플러그인 경계 때문에
                             #  import 하지 않고 따로 뒀다 — 셋째가 생기지 않게 둘을 같이 볼 것)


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
