#!/usr/bin/env bash
# 엔진 계약 — 엔진 나누기(docs/handoff/2026-12-18-engine-split-spec.md 9절 S0·S1)의 안전망.
# 클로드(개발·채팅·로비·resume·새 sid)·코덱스·제미나이가 지금 띄우는 argv 를 스냅샷으로 못 박는다.
# 엔진 코드를 어댑터로 옮기는 동안 이 시험이 계속 통과해야 한다(동작 변화 0).
# 긴 규칙 글(CHANNEL_RULES 등)은 이름표로 바꿔 비교한다 — 글 내용이 아니라 인자의 모양·순서를 지킨다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd -P)"

# 실 홈·실 클로드·실 코덱스 설정을 건드리지 않게 전부 임시로
_tr="${TMPDIR:-/tmp}"; T="$(mktemp -d "${_tr%/}/engine-contract.XXXXXX")"
trap 'rm -rf "${T:?}"' EXIT
export HOME="$T/home" CLAUDE_CONFIG_DIR="$T/claude" CODEX_HOME="$T/codex" MARINA_CHANNELS_DIR="$T/ch" MARINA_CLAUDE_JSON="$T/home/.claude.json"
mkdir -p "$HOME" "$CLAUDE_CONFIG_DIR" "$CODEX_HOME" "$MARINA_CHANNELS_DIR" "$T/wt"
echo '{"projects":{}}' > "$MARINA_CLAUDE_JSON"     # 채팅 argv 가 inbox 를 신뢰 등록한다 — 임시 파일에
export T

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import os, sys
from pathlib import Path
import marina_session as ms
import marina_codex as mc
import marina_discord_tools as dt
import marina_discord_deliver as dd
import marina_gemini as mg

T = Path(os.environ["T"])
CH = str(ms.channels_root())
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def norm(argv):
    """경로(임시 폴더)·긴 글을 이름표로 — 인자 모양만 비교한다."""
    named = {ms.CHANNEL_RULES: "<CHANNEL_RULES>", ms.CHAT_RULES: "<CHAT_RULES>", ms.LOBBY_RULES: "<LOBBY_RULES>",
             ms.DEV_LOBBY_RULES: "<DEV_LOBBY_RULES>", mg.GEMINI_RULES: "<GEMINI_RULES>"}
    out = []
    for a in argv:
        for text, tag in named.items():
            a = a.replace(text, tag)
        if a.startswith(("mcp_servers.marina=", "developer_instructions=", "hooks=")):
            out.append(a.split("=", 1)[0] + "=<...>")      # 설치 경로·긴 글이 든다 — 키만
            continue
        for src, dst in ((CH, "<CH>"), (os.path.realpath(str(T)), "<T>"), (str(T), "<T>")):
            a = a.replace(src, dst)
        out.append(a)
    return out


def same(label, got, want):
    got = norm(got)
    check(got == want, f"{label}\n    got : {got}\n    want: {want}")


PL = "plugin:discord@claude-plugins-official"
SD = "<CH>/discord-p-feat-x"
SID = "11111111-1111-4111-8111-111111111111"
FROM = "22222222-2222-4222-8222-222222222222"
TAIL = ["--channels", PL, "--remote-control", "p/feat/x", "--append-system-prompt", "<CHANNEL_RULES>",
        "--mcp-config", f"{SD}/mcp.json", "--settings", f"{SD}/settings.json"]

# ── 클로드 · 개발 방 ──
same("개발 새로(sid 없음)", ms.claude_argv("p", "feat/x"), ["claude"] + TAIL)
same("개발 --continue", ms.claude_argv("p", "feat/x", resume=True), ["claude", "--continue"] + TAIL)
same("개발 새 sid + 첫 지시", ms.claude_argv("p", "feat/x", session_id=SID, first="hi"),
     ["claude", "--session-id", SID] + TAIL + ["hi"])
same("개발 resume sid", ms.claude_argv("p", "feat/x", resume=True, session_id=SID), ["claude", "--resume", SID] + TAIL)
same("개발 fork", ms.claude_argv("p", "feat/x", session_id=SID, from_id=FROM),
     ["claude", "--resume", FROM, "--fork-session", "--session-id", SID] + TAIL)

# ── 클로드 · 채팅 ──
def chat_tail(rules="<CHAT_RULES>", tools=ms.CHAT_TOOLS):
    return ["--channels", PL, "--restricted", "--remote-control", "p/feat/x", "--permission-mode", "dontAsk",
            "--tools", tools, "--add-dir", f"{SD}/inbox", "--append-system-prompt", rules,
            "--mcp-config", f"{SD}/mcp.json", "--settings", f"{SD}/settings.json", "--disallowedTools", "AskUserQuestion"]


same("채팅 새 sid", ms.chat_argv("p", "feat/x", SID), ["claude", "--session-id", SID] + chat_tail())
same("채팅 resume", ms.chat_argv("p", "feat/x", SID, resume=True), ["claude", "--resume", SID] + chat_tail())
same("채팅 fork + 첫 지시", ms.chat_argv("p", "feat/x", SID, from_id=FROM, first="hi"),
     ["claude", "--resume", FROM, "--fork-session", "--session-id", SID] + chat_tail() + ["--", "hi"])

# ── 클로드 · 로비 ──
same("로비(채팅)", ms.lobby_argv("p", "feat/x", SID), ["claude", "--session-id", SID] + chat_tail("<LOBBY_RULES>", ""))
same("로비(개발) resume", ms.lobby_argv("p", "feat/x", SID, resume=True, dev=True),
     ["claude", "--resume", SID] + chat_tail("<DEV_LOBBY_RULES>", ""))

# ── 클로드 · 방 기록에서(session_argv) ──
root = T / "wt"
dev_rec = {"project": "p", "task": "feat/x", "root": str(root)}
same("기록 개발 sid 없음", ms.session_argv(dev_rec), ["claude"] + TAIL)
same("기록 개발 resume(대화 기록 없음 → 새로)", ms.session_argv(dev_rec, resume=True), ["claude"] + TAIL)
same("기록 개발 sid, 기록 파일 없음 → 새 sid", ms.session_argv(dict(dev_rec, sessionId=SID)),
     ["claude", "--session-id", SID] + TAIL)
same("기록 채팅 새 sid", ms.session_argv(dict(dev_rec, kind="chat", sessionId=SID)),
     ["claude", "--session-id", SID] + chat_tail())
same("기록 로비", ms.session_argv(dict(dev_rec, kind="chat-lobby", sessionId=SID)),
     ["claude", "--session-id", SID] + chat_tail("<LOBBY_RULES>", ""))

# ── 코덱스 ──
sd = T / "sd"
crec = {"project": "p", "task": "feat/x", "sessionId": "abc", "stateDir": str(sd), "root": str(root), "kind": "codex"}
CX_HEAD = ["-C", "<T>/wt", "-a", "never", "-c", "check_for_update_on_startup=false",
           "-c", 'projects={"<T>/wt"={trust_level="trusted"}}', "--dangerously-bypass-hook-trust"]
mh = norm([str(ms.marina_home())])[0]        # MARINA_HOME 은 harness 가 정한 경로
CX_TAIL = ["-c", "mcp_servers.marina=<...>",
           "-c", 'shell_environment_policy.set.DISCORD_STATE_DIR="<T>/sd"',
           "-c", f'shell_environment_policy.set.MARINA_HOME="{mh}"']
CX_TAIL += ["-c", 'shell_environment_policy.set.MARINA_ROOM_KIND="codex"',
            "-c", 'shell_environment_policy.set.MARINA_CHANNELS_DIR="<CH>"',
            "-c", "developer_instructions=<...>", "-c", "hooks=<...>"]
same("코덱스 새로(sid 있어도 resume 아니면 새 대화)", mc.codex_argv(crec), ["codex"] + CX_HEAD + CX_TAIL)
same("코덱스 resume", mc.codex_argv(crec, True), ["codex", "resume", "abc"] + CX_HEAD + CX_TAIL)
same("코덱스 sid 없이 resume → 새 대화", mc.codex_argv(dict(crec, sessionId=""), True), ["codex"] + CX_HEAD + CX_TAIL)
same("코덱스 첫 지시", mc.codex_argv(crec, False, "hi"), ["codex"] + CX_HEAD + CX_TAIL + ["hi"])
cenv = mc.codex_env(sd, "b")
check(cenv == {"DISCORD_STATE_DIR": str(sd), "MARINA_HOME": str(ms.marina_home()), "MARINA_ROOM_KIND": "codex",
               "MARINA_CHANNELS_DIR": CH, "CODEX_HOME": str(ms.marina_home() / "accounts" / "codex-b")},
      f"코덱스 env: {cenv}")

# ── 제미나이 ──
grec = {"project": "p", "task": "feat/x", "sessionId": "abc", "stateDir": str(sd), "root": str(root), "kind": "gemini"}
_told, _where = root / "gemini-told.jsonl", mg.transcript_of
mg.transcript_of = lambda rec: _told
_told.write_text('{"type":"gemini","model":"gemini-3.8-flash"}\n{"type":"user"}\n')
check(mg.answered_by(grec) == {"model": "gemini-3.8-flash", "effort": ""}, "제미나이 답한 모델")
_told.write_text('{"type":"gemini","model":"gemini-3.8-flash"}\n{"type":"gemini","model":"gemini-4-neon"}\n')
check(mg.answered_by(grec) == {"model": "gemini-4-neon", "effort": ""}, "제미나이 바뀐 모델")
mg.transcript_of = _where
GM = ["agy", "--dangerously-skip-permissions"]
same("제미나이 새로", mg.gemini_argv(grec), GM)
same("제미나이 모델", mg.gemini_argv(dict(grec, model="m1")), GM + ["--model", "m1"])
same("제미나이 resume", mg.gemini_argv(grec, True), GM + ["--conversation", "abc"])
same("제미나이 sid 없이 resume", mg.gemini_argv(dict(grec, sessionId=""), True), GM)
same("제미나이 첫 지시(tmux 없음 → -i 에 규칙+지시)", mg.gemini_argv(grec, False, "hi"),
     GM + ["-i", "<GEMINI_RULES>\nhi"])
same("제미나이 첫 지시(tmux 있음 → 대기 파일로, argv 엔 없음)", mg.gemini_argv(dict(grec, tmux="t1"), False, "hi"), GM)
check(mg._pending_first("t1").read_text(encoding="utf-8") == mg.GEMINI_RULES + "\nhi", "제미나이 첫 지시 대기 파일 내용")
genv = mg.gemini_env(sd)
check(genv == {"DISCORD_STATE_DIR": str(sd), "MARINA_HOME": str(ms.marina_home()), "MARINA_ROOM_KIND": "gemini",
               "MARINA_CHANNELS_DIR": CH}, f"제미나이 env: {genv}")

# ── 어댑터 뼈대(marina_engine) — 세 모듈이 REQUIRED 를 다 갖고, 기존 함수와 같은 값을 낸다 ──
import importlib
import marina_engine as me

check(me.REQUIRED == ("NAME", "PROGRAM", "PROC_NAMES", "argv", "launch", "env", "install", "boot_check",
                      "CAPTURE_ARGS", "busy", "input_empty", "selecting", "input_holds_text", "shells", "born_after",
                      "PUT_IN_LOCK", "put_text", "deliver_missed", "transcript_of", "ctx_percent", "answered_by", "unanswered_mid", "HAS_SUBAGENTS", "orphan_waits", "turn_busy",
                      "HAS_ACCOUNTS", "account_label", "usage_windows", "DISCORD_TOOLS", "discord_tool", "owns_hook", "hook_target",
                      "HAS_CHANNEL_PLUGIN", "HAS_ACCOUNT_FAILOVER", "WATCHES_PANE", "MENTION_BOT_CHANNEL_GUARD", "HAS_OWN_HUB", "is_dev_room", "config_holder",
                      "room_token_file", "tmux_account", "after_start", "adopt_live_session", "has_unanswered", "unanswered_on_resume", "promote_headless"), f"REQUIRED: {me.REQUIRED}")
check(me.TUI_REQUIRED == ("screen_of", "queued_count", "type_text", "rollout_of", "adopt_transcript", "refresh_transcript", "screen_accepted", "confirm_timeout"), f"TUI_REQUIRED: {me.TUI_REQUIRED}")
for modname in ("marina_codex", "marina_gemini"):
    for req in me.TUI_REQUIRED:
        check(callable(getattr(importlib.import_module(modname), req, None)), f"{modname}.{req} 없음(TUI_REQUIRED)")
check(mc.screen_accepted("Messages to be submitted\n  \u21b3 hello", "hello", 0, True, 0.0) and not mc.screen_accepted("hello", "hello", 0, True, 0.0)
      and mc.refresh_transcript(crec) is None and mg.adopt_transcript(grec, 0.0) is None, "코덱스 screen_accepted·refresh, 제미나이 adopt 는 없음")
check(me.ENGINES == {"claude": "marina_engine_claude", "codex": "marina_codex", "gemini": "marina_gemini"}, f"ENGINES: {me.ENGINES}")
# 엔진 모듈의 공개 이름(밑줄 없는 최상위) = 계약(REQUIRED·TUI_REQUIRED) + 모듈별 허용 목록. 새 공개 이름이 필요하면 흐름을 공통 모듈로 두고 입출력만 내는지부터 본다.
import ast
_EXTRA = {
    "marina_engine_claude": "chat_argv claude_argv claude_json_path ensure_trusted lobby_argv room_rules session_argv session_argv_simple write_settings",
    "marina_engine_claude_transcript": "adopt_live_session_id conversation_home find_transcript inbound_messages inbound_pairs sync_session_id transcript_path transcript_unanswered_mid unanswered",
    "marina_codex": "BUSY_STALE_S BUSY_TAIL CODEX_RULES DEFAULT_ACCOUNT DEFAULT_CATEGORY INBOUND_TAIL KIND LIVE_TIMEOUT_S LIVE_TTL_S PANE_BLOCKING PANE_BUSY_RE PANE_CONFIRM "
                    "PANE_INPUT_RE PANE_QUEUED PANE_TAIL RATE_TAIL RATE_TTL_S TURN_ERR_TAIL adopt_timing background_terminals codex_argv codex_cfg codex_env codex_home discover_sid "
                    "find_rollout hook_args hook_start inbound_ids inbound_pairs is_codex_payload is_room last_turn_error live_rate_limits mcp_args pane_busy rate_windows "
                    "room_from_env rules_args sessions_root shell_env_args trust_args turn_error_raw turn_from_terminal",
    "marina_gemini": "BUSY_STALE_S GCP_USD_PER_IMAGE GEMINI_RULES KIND PANE_BLOCKING QUEUED_HINT QUEUED_LINE TAIL TTL USD_KRW brain_root claude_windows clean_screen context_percent "
                     "gemini_argv gemini_env images_today inbound_ids inbound_pairs install_rules pane_busy parse_usage rate_windows screen_busy screen_idle",
}
for modname, extra in _EXTRA.items():
    _tree = ast.parse(Path(importlib.import_module(modname).__file__).read_text(encoding="utf-8"))
    _pub = set()
    for _n in _tree.body:
        if isinstance(_n, (ast.FunctionDef, ast.ClassDef)):
            _pub.add(_n.name)
        elif isinstance(_n, ast.Assign):
            _pub.update(t.id for t in _n.targets if isinstance(t, ast.Name))
        elif isinstance(_n, ast.AnnAssign) and isinstance(_n.target, ast.Name):
            _pub.add(_n.target.id)
    _stray = sorted(x for x in _pub if not x.startswith("_") and x not in set(me.REQUIRED) | set(me.TUI_REQUIRED) | set(extra.split()))
    check(not _stray, f"{modname} 에 계약·허용 목록 밖 공개 이름: {_stray}")
for ename, modname in me.ENGINES.items():
    m = importlib.import_module(modname)
    for req in me.REQUIRED:
        check(hasattr(m, req), f"{modname} 에 {req} 없음")
    check(getattr(m, "NAME", None) == ename, f"{modname}.NAME {getattr(m, 'NAME', None)!r} != {ename!r}")
    check(isinstance(getattr(m, "PROC_NAMES", None), tuple) and m.PROC_NAMES, f"{modname}.PROC_NAMES 가 비어 있음")
    for fn in ("argv", "launch", "env", "install", "boot_check", "busy", "input_empty", "selecting", "input_holds_text", "shells", "born_after", "put_text", "deliver_missed", "transcript_of", "ctx_percent", "answered_by", "unanswered_mid", "orphan_waits", "account_label", "usage_windows", "discord_tool", "owns_hook", "hook_target"):
        check(callable(getattr(m, fn, None)), f"{modname}.{fn} 호출 불가")

# engine_name: rec.engine → kind(codex·gemini) → "claude". engine_of 는 None 을 돌려주지 않는다
for rec, want in [(None, "claude"), ({}, "claude"), (dev_rec, "claude"), ({"kind": "chat"}, "claude"), ({"kind": "chat-lobby"}, "claude"),
                  (crec, "codex"), (grec, "gemini"), ({"engine": "gemini"}, "gemini"), ({"engine": "codex", "kind": ""}, "codex"),
                  ({"engine": "claude", "kind": "codex"}, "claude"), ({"engine": "nope", "kind": "codex"}, "codex"),
                  ({"engine": "nope"}, "claude")]:
    check(me.engine_name(rec) == want, f"engine_name({rec}) = {me.engine_name(rec)!r}, want {want!r}")
    check(me.engine_of(rec) is not None, f"engine_of({rec}) 가 None")
check(me.engine_of(crec) is mc and me.engine_of(grec) is mg, "engine_of 코덱스·제미나이 모듈")
ec = me.engine_of(dev_rec)
import marina_engine_claude_transcript as mect
check(ec.__name__ == "marina_engine_claude", f"engine_of 클로드: {ec.__name__}")
check((ec.NAME, ec.PROGRAM) == ("claude", "claude"), "클로드 NAME·PROGRAM")
check((mc.PROGRAM, mc.PROC_NAMES, mg.PROGRAM, mg.PROC_NAMES) == ("codex", ("codex",), "agy", ("agy",)), "코덱스·제미나이 PROGRAM·PROC_NAMES")

# argv — 어댑터가 기존 함수와 같은 값을 낸다
sdir_dev = T / "sd-dev"
rec_sid = dict(dev_rec, sessionId=SID)
# 클로드 argv 는 고정 스냅샷(어댑터가 어느 함수를 부르든 이 모양이어야 한다) — 같은 함수끼리 비교하지 않는다
same("클로드 argv 개발(sid 없음)", ec.argv(dev_rec, first="hi"), ["claude"] + TAIL + ["hi"])
same("클로드 argv 개발(sid)", ec.argv(rec_sid, first="hi"), ["claude", "--session-id", SID] + TAIL + ["hi"])
same("클로드 argv 개발 resume(기록 없음 → 새 sid)", ec.argv(rec_sid, resume=True), ["claude", "--session-id", SID] + TAIL)
chat_rec = dict(dev_rec, kind="chat", sessionId=SID)
same("클로드 argv 채팅", ec.argv(chat_rec, first="hi"), ["claude", "--session-id", SID] + chat_tail() + ["--", "hi"])
lob_rec = dict(dev_rec, kind="dev-lobby", sessionId=SID)
same("클로드 argv 로비 resume(기록 없음 → 새 sid)", ec.argv(lob_rec, resume=True), ["claude", "--session-id", SID] + chat_tail("<DEV_LOBBY_RULES>", ""))
# 대화 기록(transcript)이 있는 개발 방 — resume 이면 --resume SID, 기록 폴더(=방 root)에서 띄운다
tkey = __import__("re").sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(root)))
(T / "projects" / tkey).mkdir(parents=True)
(T / "projects" / tkey / f"{SID}.jsonl").write_text('{"cwd": "%s"}\n' % os.path.realpath(str(root)), encoding="utf-8")
os.environ["MARINA_CLAUDE_PROJECTS"] = str(T / "projects")
same("클로드 argv 개발 resume(기록 있음)", ec.argv(rec_sid, resume=True), ["claude", "--resume", SID] + TAIL)
check(ec.launch(rec_sid, resume=True)[0] == Path(os.path.realpath(str(root))), "클로드 launch 기록 있음 → 기록 폴더")
same("클로드 argv 개발 비resume(기록 있음 → 새로 fork 아님, 같은 sid 로 다시 새 대화)", ec.argv(rec_sid, first="hi"),
     ["claude", "--session-id", SID] + TAIL + ["hi"])
del os.environ["MARINA_CLAUDE_PROJECTS"]
# launch = (띄울 폴더, argv) — session_launch 가 어댑터로 가는 길. 코덱스·제미나이 폴더는 방 root
for resume in (False, True):
    check(ms.session_launch(crec, resume, "hi") == (root, mc.codex_argv(crec, resume, "hi")), f"session_launch 코덱스 resume={resume}")
    check(ms.session_launch(grec, resume, "hi") == (root, mg.gemini_argv(grec, resume, "hi")), f"session_launch 제미나이 resume={resume}")
    check(ms.session_launch(rec_sid, resume, "hi") == ms._claude_launch(rec_sid, resume, "hi"), f"session_launch 클로드 resume={resume}")
    check(mc.argv(crec, first="hi", resume=resume) == mc.codex_argv(crec, resume, "hi"), f"코덱스 argv resume={resume}")
    check(mg.argv(grec, first="hi", resume=resume) == mg.gemini_argv(grec, resume, "hi"), f"제미나이 argv resume={resume}")

# 상태 묶음 — 화면 캡처 옵션(제미나이만 색 코드 빼기)·셸 수·턴 하한이 옮기기 전 분기와 같다
check((ec.CAPTURE_ARGS, mc.CAPTURE_ARGS, mg.CAPTURE_ARGS) == (("-e",), ("-e",), ()), "CAPTURE_ARGS")
check(mg.shells("x") == 0 and ec.born_after("x") == 0.0, "제미나이 셸 0 · 클로드 born_after 0")
check(ec.input_holds_text("", "hi") is not True and mc.input_holds_text("", "hi") is False and mg.input_holds_text("", "hi") is False, "input_holds_text 호출 꼴")

# 말 넣기 묶음 — 클로드만 잠금 밖에서 넣고, 못 받은 글은 클로드가 "alive"(채널 플러그인이 받는다)
check((ec.PUT_IN_LOCK, mc.PUT_IN_LOCK, mg.PUT_IN_LOCK) == (False, True, True), "PUT_IN_LOCK")
check(ec.deliver_missed(dev_rec, {}, "1", "") == "alive", "클로드 deliver_missed alive")
check(mg.deliver_missed.__module__ == "marina_gemini" and callable(mc.deliver_missed), "deliver_missed 제미나이는 코덱스 본문에 위임")

# 기록 묶음 — 엔진별 기록 위치·컨텍스트 %·못 답한 글이 옮기기 전 호출부와 같다(기록 없음 → None)
import marina_discord_bot as mb
import marina_discord_failover
import marina_board
check(mb._session_transcript(crec) == mc.rollout_of(crec) and mc.transcript_of(crec) == mc.rollout_of(crec), "코덱스 transcript_of")
check(mb._session_transcript(grec) == mg.transcript_of(grec) and mg.ctx_percent(grec) is None and mc.ctx_percent(crec) is None, "제미나이 transcript·% 기록 없음")
import pathlib
_orig_isfile = pathlib.Path.is_file
def _eacces(self):
    raise PermissionError(13, "denied")
pathlib.Path.is_file = _eacces
try:
    check(mg.transcript_of({"sessionId": "abc"}) is None and mb._session_transcript(grec) is None, "제미나이 transcript_of: OSError(EACCES) → None")
    try:
        mg._transcript_raw({"sessionId": "abc"}); check(False, "모듈 안 호출(_transcript_raw)은 OSError 그대로")
    except OSError:
        check(True, "")
finally:
    pathlib.Path.is_file = _orig_isfile
check(mb._ctx_percent(crec) is None and mb._ctx_percent(grec) is None, "_ctx_percent 어댑터 경유")

# 하위 에이전트 묶음 — 클로드만 서브에이전트 기록(subagents/)이 있다. 코덱스·제미나이는 옛 호출부처럼 건너뛴다(빈 목록)
check((ec.HAS_SUBAGENTS, mc.HAS_SUBAGENTS, mg.HAS_SUBAGENTS) == (True, False, False), "HAS_SUBAGENTS")
check(mc.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == [] and mg.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == [], "코덱스·제미나이 orphan_waits 빈 목록")
check(ec.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == marina_discord_failover.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == [], "클로드 orphan_waits 는 bot 스캔 위임")
_seen = []
_real = marina_discord_failover.orphan_waits
marina_discord_failover.orphan_waits = lambda tr, now: _seen.append(tr) or []       # 시험이 marina_discord_failover.orphan_waits 를 갈아 끼워도 어댑터가 따라온다
ec.orphan_waits(Path("/x"), 1.0)
marina_discord_failover.orphan_waits = _real
check(_seen == [Path("/x")], "클로드 orphan_waits 가 부를 때 marina_discord_failover.orphan_waits 를 찾는다")
_ticked = []
_real_load = ms.load_sessions
ms.load_sessions = lambda: [crec, grec, dict(dev_rec, stateDir=str(T), tmux="dev-t")]
marina_discord_failover.orphan_wait_tick(now=1.0, transcript=lambda r: _ticked.append(str(r.get("tmux") or r.get("kind"))) or None)
ms.load_sessions = _real_load
check(_ticked == ["dev-t"], f"orphan_wait_tick 은 클로드 방만 훑는다: {_ticked}")

# 계정·사용량·도구 묶음 — 갈아타기 전 호출부와 같은 값
check((ec.HAS_ACCOUNTS, mc.HAS_ACCOUNTS, mg.HAS_ACCOUNTS) == (True, True, False), "HAS_ACCOUNTS")
check(mc.account_label(crec, "b") == ("코덱스", True), "코덱스 account_label")
check(ec.account_label(dev_rec, ms.ACCOUNT_DEFAULT) == (ms.account_label(ms.ACCOUNT_DEFAULT), False), "클로드 기본 계정은 표시 안 함")
check(ec.account_label(dev_rec, "b") == (ms.account_label("b"), True), "클로드 다른 계정은 표시")
_w = [{"label": "x", "usedPercent": 1.0}]
_rc, _rg, _cu = mc.rate_windows, mg.rate_windows, marina_board.claude_usage
mc.rate_windows = lambda recs, account, now=None: [dict(_w[0], account=account)]
mg.rate_windows = lambda run=None, wait=False: _w
marina_board.claude_usage = lambda: _w
_lc = ms.load_config
ms.load_config = lambda: {}
check(mc.usage_windows("c")[0]["account"] == "c" and mc.usage_windows()[0]["account"] == mc.DEFAULT_ACCOUNT, "코덱스 usage_windows 계정")
ms.load_config = _lc
check(mg.usage_windows() == _w and ec.usage_windows() == _w, "제미나이·클로드 usage_windows 위임(부를 때 찾는다)")
mc.rate_windows, mg.rate_windows, marina_board.claude_usage = _rc, _rg, _cu
# 클로드 usage_windows 는 계정을 본다 — 기본(a)·빈 값은 claude_usage, 토큰 계정은 token_windows, 토큰 없으면 []
import marina_discord_usage as _du
_tf, _tw = ms.account_token_file, _du.token_windows
ms.account_token_file = lambda n: None
check(ec.usage_windows("b") == [], "클로드 b: 토큰 없으면 빈 목록")
ms.account_token_file = lambda n: Path("/x/tok")
_du.token_windows = lambda n, f, d: [{"label": "b-" + n}]
marina_board.claude_usage = lambda: _w
check(ec.usage_windows("b") == [{"label": "b-b"}] and ec.usage_windows(ms.ACCOUNT_DEFAULT) == _w and ec.usage_windows("") == _w, "클로드 usage_windows 계정별")
ms.account_token_file, _du.token_windows, marina_board.claude_usage = _tf, _tw, _cu
# DISCORD_TOOLS — 코덱스·제미나이는 같은 한 벌, 클로드는 공식 플러그인이라 없음. 제미나이 discord_tool 은 코덱스에 위임
check(ec.DISCORD_TOOLS == [] and mc.DISCORD_TOOLS and mc.DISCORD_TOOLS is dt.DISCORD_TOOLS and mg.DISCORD_TOOLS is dt.DISCORD_TOOLS, "DISCORD_TOOLS")
_dtool = dt.discord_tool
dt.discord_tool = lambda rec, name, args: f"dt:{name}"
check(mg.discord_tool(grec, "reply", {}) == "dt:reply" and mc.discord_tool(grec, "reply", {}) == "dt:reply", "코덱스·제미나이 discord_tool 은 공통 도구 모듈로 위임")
dt.discord_tool = _dtool
try:
    ec.discord_tool(dev_rec, "reply", {})
    check(False, "클로드 discord_tool 은 거절")
except ms.SessionError as exc:
    check("없는 도구: reply" in str(exc), f"거절 문구 {exc}")
check(me.engine_by_name("codex") is mc and me.engine_of(crec) is mc, "engine_by_name")
check(ms.chat_tools_for(crec)[-len(mc.DISCORD_TOOLS):] == mc.DISCORD_TOOLS and not any(t in ms.chat_tools_for(dev_rec) for t in mc.DISCORD_TOOLS), "chat_tools_for 코덱스만 더함")
check(ms.chat_tools_for(grec)[-len(mc.DISCORD_TOOLS):] == mc.DISCORD_TOOLS and sum(t in mc.DISCORD_TOOLS for t in ms.chat_tools_for(grec)) == len(mc.DISCORD_TOOLS), "제미나이 도구는 한 번만")
# 훅 입력 → 엔진·방: 코덱스(rollout-*) 는 상태 폴더로만, 그 밖은 클로드 길(상태 폴더, 없으면 cwd — 제미나이·채팅 방은 제외)
cx_pl, cl_pl = {"transcript_path": "/a/rollout-1.jsonl", "cwd": str(root)}, {"transcript_path": "/a/u.jsonl", "cwd": str(root)}
check(me.engine_of_payload(cx_pl) is mc and me.engine_of_payload(cl_pl) is ec and me.engine_of_payload({}) is ec, "engine_of_payload")
_old = os.environ.get("DISCORD_STATE_DIR")
os.environ["DISCORD_STATE_DIR"] = ""
_items = [grec, dev_rec]
check(ec.hook_target(cl_pl, _items) is dev_rec and mc.hook_target(cx_pl, _items) is None, "cwd 짐작: 클로드만 · 제미나이 방 제외")
os.environ["DISCORD_STATE_DIR"] = str(sd)
check(mc.hook_target(cx_pl, [dev_rec, crec]) is crec and ms._hook_target(cx_pl, [dev_rec, crec]) is crec, "코덱스 훅: 상태 폴더 + 코덱스 방")
check(ec.hook_target(cl_pl, [dict(dev_rec, stateDir=str(sd))])["task"] == "feat/x", "클로드 훅: 상태 폴더")
if _old is None: del os.environ["DISCORD_STATE_DIR"]
else: os.environ["DISCORD_STATE_DIR"] = _old

# env — 갈아타기 전 호출부(codex_env·gemini_env·session_env·chat_env)와 같은 값
sdir_dev.mkdir()
for rec in (dict(dev_rec, stateDir=str(sdir_dev)),):
    check(ec.env(rec) == ms.session_env(sdir_dev), "클로드 env 개발")
check(ec.env(dict(chat_rec, stateDir=str(sdir_dev))) == ms.chat_env(sdir_dev), "클로드 env 채팅")
check(ec.env(dict(lob_rec, stateDir=str(sdir_dev))) == ms.chat_env(sdir_dev), "클로드 env 로비")
check(mc.env(crec) == mc.codex_env(sd, mc.DEFAULT_ACCOUNT), "코덱스 env")
check(mc.env(dict(crec, codexAccount="c")) == mc.codex_env(sd, "c"), "코덱스 env 계정")
check(mg.env(grec) == mg.gemini_env(sd), "제미나이 env")

# install — 클로드는 write_settings 와 같은 파일, 코덱스·제미나이는 방 폴더에 아무것도 안 쓴다
for kind, rec in (("dev", dev_rec), ("chat", dict(dev_rec, kind="chat")), ("dev-lobby", dict(dev_rec, kind="dev-lobby")),
                  ("chat-lobby", dict(dev_rec, kind="chat-lobby"))):
    rec = dict(rec, channelId="123")
    a, b = T / f"inst-a-{kind}", T / f"inst-b-{kind}"
    a.mkdir(); b.mkdir()
    chat = rec.get("kind") in ms.CHAT_KINDS
    guard = b / "inbox" if rec.get("kind") == "dev-lobby" else root
    ms.write_settings(b, chat_root=guard if chat else None, lobby=rec.get("kind") in ms.LOBBY_KINDS, room="123")
    ec.install(rec, a)
    got = (a / "settings.json").read_text().replace(str(a), "<S>") if (a / "settings.json").is_file() else None   # 상태 폴더 경로만 다르다
    check(got is not None and got == (b / "settings.json").read_text().replace(str(b), "<S>"), f"클로드 install {kind}")
before = sorted(p.name for p in root.iterdir())
check(mc.install(crec, sd) is None and mg.install(grec, sd) is None, "코덱스·제미나이 install 은 None")
check(sorted(p.name for p in root.iterdir()) == before, "코덱스·제미나이 install 이 방 폴더에 쓰지 않음")

# boot_check — 클로드는 막는 화면 검사가 없다("" = 지금 클로드 흐름과 같음). 코덱스·제미나이는 기존 함수 그대로
check(ec.boot_check("no-such-tmux") == "", "클로드 boot_check 는 \"\"")
check(mc.boot_check.__module__ == "marina_codex" and mg.boot_check.__module__ == "marina_gemini", "boot_check 는 기존 함수")

# ── E3a: 방 종류 게이트·판정을 어댑터 이름으로(ms.is_codex·is_gemini·agent_mod 대신) ──
for _n in ("HAS_CHANNEL_PLUGIN", "HAS_ACCOUNT_FAILOVER", "WATCHES_PANE"):
    check((getattr(ec, _n), getattr(mc, _n), getattr(mg, _n)) == (True, False, False), _n)
check((ec.MENTION_BOT_CHANNEL_GUARD, mc.MENTION_BOT_CHANNEL_GUARD, mg.MENTION_BOT_CHANNEL_GUARD) == (True, True, False), "MENTION_BOT_CHANNEL_GUARD")
check((ec.HAS_OWN_HUB, mc.HAS_OWN_HUB, mg.HAS_OWN_HUB) == (False, True, False), "HAS_OWN_HUB")
check(not hasattr(ms, "agent_mod") and not hasattr(ms, "is_codex") and not hasattr(ms, "is_gemini"), "ms 에 방 종류 판정 함수가 남지 않음")
check(mc.is_room(crec) and not mc.is_room(dev_rec) and not mc.is_room(grec) and not mc.is_room(None), "코덱스 is_room")
# 개발 방 판정 — 클로드는 kind 없음만, 코덱스·제미나이는 늘
check((ec.is_dev_room(dev_rec), ec.is_dev_room({"kind": "chat"}), ec.is_dev_room({"kind": "dev-lobby"}), mc.is_dev_room(crec), mg.is_dev_room(grec))
      == (True, False, False, True, True), "is_dev_room")
check((ms._is_dev_room(dev_rec), ms._is_dev_room({"kind": "chat"}), ms._is_dev_room(crec), ms._is_dev_room(grec)) == (True, False, True, True), "ms._is_dev_room")
# 설정 자리 — 클로드·제미나이는 프로젝트, 코덱스는 최상위 "codex"(기본값을 채워 cfg 에 건다)
_cfg = {"projects": {"p": {"categoryId": "1"}}, "codex": {"categoryId": "9"}}
check(ec.config_holder(_cfg, dev_rec) is _cfg["projects"]["p"] and mg.config_holder(_cfg, grec) is _cfg["projects"]["p"], "클로드·제미나이 config_holder 는 프로젝트")
_h = mc.config_holder(_cfg, crec)
check(_h is _cfg["codex"] and _h["categoryId"] == "9" and _h["account"] == mc.DEFAULT_ACCOUNT, "코덱스 config_holder 는 cfg['codex']")
try:
    ec.config_holder({"projects": {}}, dev_rec)
    check(False, "프로젝트가 없으면 SessionError")
except ms.SessionError:
    pass
check(ec.room_token_file({}, "p") is None and mc.room_token_file({}, "p") is None and mg.room_token_file.__module__ == "marina_gemini", "room_token_file")
check((ec.tmux_account(dev_rec), mc.tmux_account(crec), mc.tmux_account(dict(crec, codexAccount="c")), mg.tmux_account(grec))
      == ("", mc.DEFAULT_ACCOUNT, "c", "gemini"), "tmux_account")
# 띄운 뒤 sid 줍기 — 코덱스만, sid 가 아직 없을 때만
_seen = []
_aas = dd.adopt_after_start
dd.adopt_after_start = lambda rec, t: _seen.append((rec.get("task"), t))
mc.after_start(dict(crec, sessionId=""), 5.0); mc.after_start(crec, 6.0); ec.after_start(dev_rec, 7.0); mg.after_start(grec, 8.0)
dd.adopt_after_start = _aas
check(_seen == [("feat/x", 5.0)], f"after_start: {_seen}")
_adopted = []
_ala = mect.adopt_live_session_id
mect.adopt_live_session_id = lambda rec: _adopted.append(rec.get("task"))
ec.adopt_live_session(dev_rec); mc.adopt_live_session(crec); mg.adopt_live_session(grec)
mect.adopt_live_session_id = _ala
check(_adopted == ["feat/x"], f"adopt_live_session 은 클로드만: {_adopted}")
# 못 답한 지시 — 클로드는 mect.unanswered, 코덱스·제미나이는 자기 unanswered_mid(replied.json 기준)
_ms_un, _mg_un, _mc_un = mect.unanswered, mg.unanswered_mid, mc.unanswered_mid
mect.unanswered = lambda tr: str(tr) == "yes"
mc.unanswered_mid = lambda rec, tr: "5" if str(tr) == "codex-yes" else ""
mg.unanswered_mid = lambda rec, tr: "7" if str(tr) == "yes" else ""
check([ec.has_unanswered(dev_rec, Path(x)) for x in ("yes", "no")] == [True, False] and not ec.has_unanswered(dev_rec, None), "클로드 has_unanswered")
check([mc.has_unanswered(crec, Path(x)) for x in ("codex-yes", "yes")] == [True, False] and not mc.has_unanswered(crec, None), "코덱스 has_unanswered 는 코덱스 unanswered_mid")
check([mg.has_unanswered(grec, Path(x)) for x in ("yes", "no")] == [True, False] and not mg.has_unanswered(grec, None), "제미나이 has_unanswered 는 unanswered_mid")
# 다시 띄운 뒤 이어받을 글 — 클로드는 sid 기록, 코덱스·제미나이는 rollout
_ft, _ro, _mcu = mect.find_transcript, mc.rollout_of, mc.unanswered_mid
mect.find_transcript = lambda sid: Path("yes") if sid == "abc" else None
mc.rollout_of = lambda rec: Path("yes"); mc.unanswered_mid = lambda rec, tr: "9"
check(ec.unanswered_on_resume(dict(dev_rec, sessionId="abc")) is True and ec.unanswered_on_resume(dict(dev_rec, sessionId="")) is False
      and ec.unanswered_on_resume(dict(dev_rec, sessionId="zzz")) is False, "클로드 unanswered_on_resume")
check(mc.unanswered_on_resume(crec) is True, "코덱스 unanswered_on_resume")
mect.find_transcript, mc.rollout_of, mc.unanswered_mid, mect.unanswered, mg.unanswered_mid = _ft, _ro, _mc_un, _ms_un, _mg_un
# 옛 헤드리스 기록 승격 — 제미나이만 하고, tmux·상태 폴더가 이미 있으면 아무것도 안 한다
_before = dict(grec, tmux="t", stateDir=str(sd))
check(mg.promote_headless(_before) is None and ec.promote_headless(dev_rec) is None and mc.promote_headless(crec) is None, "promote_headless")
check(ms._promote_headless(_before) is None, "ms._promote_headless 는 엔진에 맡긴다")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
PY
# ── 로컬 모델(젬마) 방 — docs/handoff/2026-12-23-local-gemma-room-spec.md ──
export MARINA_CLAUDE_PROJECTS="$T/projects"
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import marina_session as ms
import marina_room_store as mst
import marina_local_model as mlm
import marina_engine_claude as ec
import marina_hooks_turn as mht
import marina_modori_control as mmc
import marina_room_tools as mrt_tools

T = Path(os.environ["T"]); H = mst.marina_home(); fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def _rules_text(argv):
    return argv[argv.index("--append-system-prompt") + 1]


up = T / "tunnel-up"; up.write_text("")


class Model(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": [{"id": mlm.MODELS["gemma"]["server"]}]}).encode() if up.exists() else b"{}"
        self.send_response(200); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
(T / "bin").mkdir(exist_ok=True)
(T / "bin" / "ssh").write_text(f"""#!/bin/sh
echo "$*" >> "{T}/ssh.log"
[ -e "{T}/ssh-dead" ] && exit 255
case "$*" in *"docker inspect"*) echo "10.0.0.9 " ;; *" -f "*) [ -e "{T}/ssh-forward-dead" ] && exit 255; : > "{up}" ;; esac
""")
os.chmod(T / "bin" / "ssh", 0o755)
os.environ["PATH"] = f"{T}/bin:" + os.environ["PATH"]

H.mkdir(parents=True, exist_ok=True)
base_cfg = {"guildId": "1", "tokenFile": "/dev/null", "projects": {}}
(H / "discord.json").write_text(json.dumps(base_cfg))
opus = [{"id": "opus", "title": "Opus"}]
mmc._tool = lambda *a: "--model <model> Model (e.g. 'opus') --effort <level> Effort (low, high)"
check(mmc._read_claude()["models"] == opus, "설정 없으면 목록은 지금과 같다")
conf = {"gemma": {"ssh": "box", "container": "llm", "port": 18201, "localPort": port}}
(H / "discord.json").write_text(json.dumps(dict(base_cfg, localModels=conf)))
check([m["id"] for m in mmc._read_claude()["models"]] == ["opus", "gemma"], "설정 있으면 젬마가 목록에")

root = T / "wt"; sd = T / ".claude" / "channels" / "discord-p-t"; (sd / "inbox" / "7-8").mkdir(parents=True)
F = H / "local-files" / "discord-p-t"      # 작업 폴더는 .claude 밖 — claude 가 그 안 쓰기를 거절한다
for n, body in (("modori-abcd1234-up.txt", "orig"), ("7-8/pic.csv", "d"), ("modori-123.txt", "long"),
                ("discord-55.txt", "long"), ("tag-9.txt", "raw")):
    (sd / "inbox" / n).write_text(body)
(T / "outside.txt").write_text("o"); os.symlink(T / "outside.txt", sd / "inbox" / "modori-abcd1234-link.txt")
(sd / "account-running").write_text("b\n")
rec = {"project": "p", "task": "t", "root": str(root), "stateDir": str(sd), "channelId": "7", "tmux": "x",
       "sessionId": "orig-sid", "forkedFrom": "", "model": "gemma", "effort": "high"}
ms.save_sessions([dict(rec)])
(H / "session-per-task.json").write_text(json.dumps({"rooms": ["*"]}))

import marina_journal as mj
mj._channels = lambda: set()
try:
    ec.launch(dict(rec), resume=True); fails.append("꺼진 방(마리나 reply 없음)인데 띄워짐")
except mst.SessionError:
    pass
mj._channels = lambda: {"7"}
cwd, argv = ec.launch(rec, resume=True, first="hi")
env = ec.env(rec)
saved = ms.load_sessions()[0]
check(cwd == Path(os.path.realpath(F)) and ".claude" not in cwd.parts, f"cwd 는 .claude 밖: {cwd}")
got = sorted(str(p.relative_to(F)) for p in F.rglob("*") if not p.is_dir())
check(got == ["7-8/pic.csv", "modori-abcd1234-up.txt"], f"올린 파일만 복사: {got}")
(F / "modori-abcd1234-up.txt").write_text("gemma"); (F / "7-8" / "pic.csv").unlink()
ec.launch(rec, resume=True)
check((F / "modori-abcd1234-up.txt").read_text() == "gemma" and (F / "7-8" / "pic.csv").is_file()
      and (sd / "inbox" / "modori-abcd1234-up.txt").read_text() == "orig", "없는 파일만 다시 복사, 고친 것과 원본은 그대로")
tools = argv[argv.index("--tools") + 1]
check(tools == "Read,Edit,Write,Glob,Grep", f"도구: {tools}")
for flag in ("--restricted", "dontAsk", "--strict-mcp-config"):
    check(flag in argv, f"argv {flag}")
for flag in ("--effort", "--remote-control", "--channels", "--add-dir", "orig-sid"):
    check(flag not in argv, f"argv 에 {flag} 없어야")
check(argv[-2:] == ["--", "hi"], "첫 지시는 -- 뒤")
check(saved["sessionId"] == "orig-sid" and saved["localSessionId"] == argv[argv.index("--session-id") + 1], "원래 sessionId 보존")
check(env["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:{port}" and env["ANTHROPIC_AUTH_TOKEN"] == "local", "env 주소")
check(not any("TOKEN_FILE" in k or k == "CLAUDE_CODE_OAUTH_TOKEN" or k == ms.ACCOUNT_TOKEN_ENV for k in env), "계정 토큰 없음")
check(env["CLAUDE_CONFIG_DIR"] == str(H / "local-claude") and env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "65536", "전용 홈·문맥")
check(ec.tmux_account(rec) == "b", "방의 계정 기록은 그대로")
conf_dir = H / "local-claude"
check(os.readlink(conf_dir / "projects") == os.environ["MARINA_CLAUDE_PROJECTS"], "대화 기록 자리")
trusted = json.loads((conf_dir / ".claude.json").read_text())
check(trusted["projects"][str(cwd)]["hasTrustDialogAccepted"], "신뢰")
check("cachedGrowthBookFeatures" not in trusted and not (conf_dir / "plugins").exists(), "플러그인·기능 플래그를 옮기지 않는다")
check(env.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") == "1", "곁가지 통신 끔")
st = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
allow = st["permissions"]["allow"]
check(allow == ["Read", "Edit", "Write", "Glob", "Grep", "mcp__marina__reply"], f"allow: {allow}")
check("mcp__marina__share_file" in argv[argv.index("--disallowedTools"):] and "share_file" not in _rules_text(argv), "share_file 은 뺀다")
import marina_room_mcp as mrm
names = [t["name"] for t in mrm.chat_tools_for(saved)]
check("share_file" not in names and "reply" in names, f"도구 목록: {names}")
check("share_file" in [t["name"] for t in mrm.chat_tools_for(dict(saved, model="opus", stateDir=str(T / "no")))], "클로드 방은 그대로")
check("enabledPlugins" not in st, "플러그인 안 켠다")
check(any("mcp__marina__reply" in g["matcher"] and any("hook-chat-guard" in h["command"] for h in g["hooks"]) for g in st["hooks"]["PreToolUse"]), "답장 첨부도 가드를 거친다")
guards = [h["command"] for g in st["hooks"]["PreToolUse"] for h in g["hooks"] if "hook-chat-guard" in h["command"]]
check(len(guards) == 1 and f"hook-chat-guard {F} {F} --only" in guards[0] and guards[0].endswith("|| exit 2"), f"가드: {guards}")
check("hook-local-tunnel" in st["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"], "글마다 터널 확인")
check(not any(h.get("type") == "prompt" for g in st["hooks"]["Stop"] for h in g["hooks"]), "Stop 확인 프롬프트 없음")
check(mlm.view(saved)["sessionId"] == saved["localSessionId"], "로컬로 도는 동안 기록은 로컬 대화")
check(mht.session_per_task_on(saved) is False, "젬마 중엔 새 세션 규칙 없음")

# 첨부 내보내기도 inbox 만
root.mkdir(exist_ok=True); (root / "secret.txt").write_text("s"); (F / "note.txt").write_text("n")
os.symlink(root / "secret.txt", F / "link.txt")
os.environ["DISCORD_STATE_DIR"] = str(sd)
check(mrt_tools._shared_target({"path": "note.txt"})[1].name == "note.txt", "inbox 파일은 공유")
for bad in (str(root / "secret.txt"), "link.txt", "../../../wt/secret.txt"):
    try:
        mrt_tools._shared_target({"path": bad}); fails.append(f"밖 파일이 공유됨: {bad}")
    except mst.SessionError:
        pass

# 두 번째 자물쇠 — 설정에 실린 가드 명령을 그대로 돌려 파일 도구가 inbox 밖(심링크 폴더 포함)으로 못 가는지
import subprocess
box = F; (box / "sub").mkdir(exist_ok=True); (box / "rooms" / "x").mkdir(parents=True); (box / "sub" / "a.txt").write_text("a")
(root / "dir").mkdir(parents=True, exist_ok=True); (root / "dir" / "s.txt").write_text("s")
(box / "link.txt").unlink()      # 밖 링크가 없는 평소 inbox 부터


def guard(tool, **ti):
    r = subprocess.run(["sh", "-c", guards[0]], input=json.dumps({"tool_name": tool, "tool_input": ti}),
                       capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and '"deny"' not in r.stdout


def both(denied, allowed):
    for tool, ti in allowed:
        check(guard(tool, **ti), f"inbox 안인데 거절: {tool} {ti}")
    for tool, ti in denied:
        check(not guard(tool, **ti), f"inbox 밖인데 통과: {tool} {ti}")


both([("Read", {"file_path": str(root / "secret.txt")}), ("Read", {"file_path": "../../../wt/secret.txt"}),
      ("Read", {"file_path": "~/.ssh/config"}), ("Grep", {"pattern": "s", "path": str(root)}),
      ("Glob", {"pattern": str(root) + "/*"}), ("Glob", {"pattern": "../*"}), ("Glob", {"pattern": "{sub,/etc}/*"}),
      ("Glob", {"pattern": "*", "path": str(root)}), ("Write", {"file_path": str(root / "x.txt")}),
      ("Edit", {"file_path": str(box / ".." / "x.txt")}), ("mcp__marina__reply", {"files": [str(root / "secret.txt")]}),
      ("Read", {"file_path": str(sd / "inbox" / "modori-abcd1234-up.txt")}), ("Glob", {"pattern": str(box) + "/sub/*"}),
      ("Glob", {"pattern": "~/*"}), ("mcp__marina__reply", {"files": ["../x.txt"]})],
     [("Read", {"file_path": str(box / "sub" / "a.txt")}), ("Grep", {"pattern": "a..b"}),
      ("Grep", {"pattern": "a", "path": "sub"}), ("Glob", {"pattern": "**/*.txt"}), ("Read", {"file_path": "rooms/x/a.txt"}), ("Write", {"file_path": "rooms/x/b.txt"}),
      ("mcp__marina__reply", {"files": ["sub/a.txt"]}),
      ("Write", {"file_path": "new.txt"}), ("Edit", {"file_path": str(box / "sub" / "a.txt")}),
      ("mcp__marina__reply", {"files": [str(box / "sub" / "a.txt")]})])
os.symlink(root / "dir", box / "sub" / "out"); os.symlink(root / "secret.txt", box / "link.txt")
both([("Read", {"file_path": "sub/out/s.txt"}), ("Write", {"file_path": "sub/out/new.txt"}), ("Edit", {"file_path": "link.txt"}),
      ("Grep", {"pattern": "s", "path": "sub/out"}), ("Grep", {"pattern": "s"}), ("Glob", {"pattern": "sub/out/*"}),
      ("Glob", {"pattern": "*/*/*"}), ("Glob", {"pattern": "*", "path": "sub/out"}),
      ("mcp__marina__reply", {"files": [str(box / "link.txt")]})], [("Read", {"file_path": "sub/a.txt"})])
(box / "sub" / "out").unlink()

# 터널: 끊겨 있으면 다시 연다(127.0.0.1 만), 못 열면 띄우지 않는다
up.unlink()
check(mlm.ensure_tunnel("gemma") == f"http://127.0.0.1:{port}", "터널 다시 열기")
log = (T / "ssh.log").read_text()
check(f"-L 127.0.0.1:{port}:10.0.0.9:18201 box" in log, f"ssh: {log}")
up.unlink(missing_ok=True); (T / "ssh-dead").write_text("")
try:
    ec.launch(saved, resume=True); fails.append("터널 없이 띄워짐")
except mst.SessionError as exc:
    check("젬마 서버에 못 붙었어" in str(exc), str(exc))
(H / "discord.json").write_text(json.dumps(base_cfg))
try:
    ec.launch(saved, resume=True); fails.append("설정 없이 띄워짐(클로드 계정으로 샘)")
except mst.SessionError:
    pass

# 앱 첨부·긴 글도 작업 폴더로, 같은 이름이 있으면 덮지 않는다
(H / "discord.json").write_text(json.dumps(dict(base_cfg, localModels=conf)))
import marina_modori_bridge as mbr
import marina_modori_reply as mmr
import marina_discord_deliver as mdd
(T / "src.txt").write_text("v1")
att = {"attachments": [{"filename": "a.txt", "id": "zz112233", "path": str(T / "src.txt")}]}
p1 = Path(mbr.Bridge._files(None, sd, att, saved)[0][0])
p1.write_text("edited")
p2 = Path(mbr.Bridge._files(None, sd, att, saved)[0][0])
check(p1.parent == F and p2.parent == F and p1.read_text() == "edited" and p2.read_text() == "v1", f"앱 첨부: {p1} {p2}")
check(mbr.Bridge._files(None, T / "cl", att, dict(saved, model="opus", stateDir=str(T / "cl")))[0][0].startswith(str(T / "cl" / "inbox")), "클로드 방 첨부는 inbox")
line = mdd.local_prompt(saved, [{"id": "41", "channel_id": "7", "content": "a\nb", "author": {}}])
check(str(F / "modori-41.txt") in line, f"긴 글은 작업 폴더에: {line}")
big = mdd.local_prompt(saved, [{"id": str(50 + i), "channel_id": "7", "content": "x" * 1100, "author": {}} for i in range(8)])
check(str(F / "discord-57.txt") in big, "긴 묶음도 작업 폴더에")
keep = mmr._guard, mmr._find, mmr._put, ms.tmux_alive, ms.Discord, ms.read_token_file, ms.token_file, ms.load_config
typed = []


class Dc:
    base = "http://x"

    def _req(self, method, path, body=None):
        sent.append(body)
        return {"id": "900"}


sent = []
mmr._guard, mmr._find, mmr._put = lambda: None, lambda ref: dict(saved), lambda r, n, t: (typed.append(t) or "delivered")
ms.tmux_alive, ms.Discord = lambda n: False, lambda token: Dc()
ms.read_token_file, ms.token_file, ms.load_config = lambda p: "tok", lambda c, p: T / "tok", lambda: {}
mmr.tell("p/t", "한 줄\n두 줄", long=True)
check(typed and f"{F}/modori-" in typed[-1] and f"{sd}/inbox" not in typed[-1], f"tell 긴 글: {typed}")

# 답 누락 — 턴이 끝났는데 성공한 reply 가 없으면 마지막 말을 대신 보낸다(젬마 방만, 한 번)
import marina_hooks_stop as mhst
import marina_guards as mgd
ms._ensure_daemon_quiet = lambda: None
mst.read_token = lambda cfg: "tok"
os.environ["DISCORD_STATE_DIR"] = str(sd)
tag = lambda mid: f'<channel source="plugin:discord:discord" chat_id="7" message_id="{mid}"> 해 줘 </channel>'
user = lambda text, **k: dict({"type": "user", "message": {"content": text}}, **k)
say = lambda text: {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
use = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u1", "name": "mcp__marina__reply", "input": {"chat_id": "7", "text": "r"}}]}}
res = lambda err: user([{"type": "tool_result", "tool_use_id": "u1", "content": "x", "is_error": err}])


def stop(rows, **extra):
    del sent[:]
    tr = T / "stop.jsonl"
    tr.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    mhst.hook_stop(dict({"transcript_path": str(tr), "session_id": saved["localSessionId"], "cwd": str(F)}, **extra))
    return [b["content"] for b in sent if b and "content" in b]


rows = [user(tag("601")), say("다 고쳤어")]
check(stop(rows) == ["다 고쳤어"], f"답 대신 보내기: {sent}")
check(sent and sent[0]["message_reference"]["message_id"] == "601", "지시에 답으로")
check(stop(rows) == [], "같은 지시에 두 번 안 보낸다")
check(stop([user(tag("602")), use, res(False), say("보냈어")]) == [], "reply 성공이면 안 보낸다")
check(stop([user(tag("603")), use, res(True), say("거절됐어")]) == ["거절됐어"], "거절된 reply 는 답이 아니다")
check(stop([user(tag("604")), say("")]) == ["답을 못 만들었어 — 다시 말해 줘"], f"빈 말: {sent}")
check(stop([user(tag("605")), say("옛"), user("요약", isCompactSummary=True)], last_assistant_message="끝말") == ["끝말"], "압축 뒤·payload 말")
check(stop([user(tag("606")), say("a"), user("터미널에 친 글"), say("b")]) == [], "지시 없는 턴은 안 보낸다")
ms.load_sessions_keep = ms.load_sessions()
(sd / "local-active").unlink()
check(stop([user(tag("607")), say("클로드")]) == [], "클로드 방은 그대로")
(sd / "local-active").write_text("gemma\n")

# share_file 자동 첨부는 건너뛰고, 상대 경로 첨부는 작업 폴더 기준
(sd / "share-pending.json").write_text(json.dumps({"ts": __import__("time").time(), "files": [str(F / "note.txt")]}))
out = mgd.hook_reply_to({"tool_name": "mcp__marina__reply", "tool_input": {"chat_id": "7", "text": "완료", "reply_to": "601"}})
check(not out or "files" not in out["hookSpecificOutput"].get("updatedInput", {}), f"자동 첨부 안 함: {out}")
import marina_discord_tools as mdt
import marina_share
uploaded = []
marina_share.upload_message = lambda base, token, chat, part, files, **k: (uploaded.extend(files) or {"id": "901"})
os.chdir(str(T))
mdt._reply(saved, Dc(), "tok", {"chat_id": "7", "text": "파일", "files": ["sub/a.txt"]}, close=False)
check(uploaded == [F / "sub" / "a.txt"], f"상대 경로: {uploaded}")
mmr._guard, mmr._find, mmr._put, ms.tmux_alive, ms.Discord, ms.read_token_file, ms.token_file, ms.load_config = keep

# 새 할 일에서 젬마 — 지시를 Anthropic 에 보내지 않고, 터널이 안 되면 워크트리를 안 만든다
made, slugs = [], []
keep = ms.suggest_slug, ms.cmd_new, ms.unique_slug, ms.extract_base, mst.project_root, mmc._catalog
ms.suggest_slug = lambda text: slugs.append(text) or "asked"
ms.cmd_new = lambda project, slug, *a, **k: made.append(slug) or {"channelId": "8"}
ms.unique_slug, ms.extract_base, mst.project_root = lambda p, s: s, lambda p, t: "", lambda p: root
mmc._catalog = lambda engine, wait=0: {"models": [{"id": "gemma"}, {"id": "opus"}], "efforts": []}
new = lambda model: mmc._new_task(mbr, {"project": "p", "text": "비밀 지시", "model": model, "at": __import__("time").time()}, "n1")
mmc._age = lambda e: 0
up.write_text(""); (T / "ssh-dead").unlink(missing_ok=True)
new("gemma")
check(not slugs and __import__("re").fullmatch(r"task-\d{4}-\d{4}", made[-1]), f"젬마 새 할 일: {slugs} {made}")
up.unlink(missing_ok=True); (T / "ssh-dead").write_text("")
try:
    new("gemma"); fails.append("터널 없이 새 할 일을 받음")
except mmc.Refused:
    pass
check(len(made) == 1, f"워크트리를 만들면 안 됨: {made}")
(T / "ssh-dead").unlink(); up.write_text("")
new("opus")
check(slugs == ["비밀 지시"] and made[-1] == "asked", "클로드 새 할 일은 그대로")
ms.suggest_slug, ms.cmd_new, ms.unique_slug, ms.extract_base, mst.project_root, mmc._catalog = keep

# 터널 — 낡은 소켓을 지우고, ssh -f 실패는 바로 끝내고, 잠금은 무한정 안 기다린다
import fcntl, time
lm_sock = Path(f"/tmp/marina-lm-{os.getuid()}-{port}.sock")
up.unlink(missing_ok=True); lm_sock.write_text("")
mlm.ensure_tunnel("gemma")
check(not lm_sock.exists(), "낡은 소켓 삭제")
up.unlink(missing_ok=True); (T / "ssh-forward-dead").write_text("")
t0 = time.monotonic()
try:
    mlm.ensure_tunnel("gemma"); fails.append("ssh -f 실패인데 성공")
except mlm.TunnelError:
    pass
check(time.monotonic() - t0 < 3, "ssh -f 실패는 기다리지 않는다")
(T / "ssh-forward-dead").unlink()
mlm._LOCK_WAIT_S = 0.3
with open(H / "local-tunnel.lock", "w") as held:
    fcntl.flock(held, fcntl.LOCK_EX)
    t = threading.Thread(target=lambda: slugs.append(_locked()), daemon=True)


    def _locked():
        try:
            mlm.ensure_tunnel("gemma")
        except mlm.TunnelError:
            return "refused"
        return "ok"

    t.start(); t.join(5)
check(slugs[-1] == "refused", "잠금 대기 상한")
up.write_text("")

# HTTP 가 아닌 포트·진짜 projects 폴더는 SessionError
import socket
raw = socket.socket(); raw.bind(("127.0.0.1", 0)); raw.listen(1)
threading.Thread(target=lambda: (lambda c: (c.recv(100), c.sendall(b"SSH-2.0\r\n"), c.close()))(raw.accept()[0]), daemon=True).start()
try:
    check(mlm._probe(f"http://127.0.0.1:{raw.getsockname()[1]}", "x") is False, "HTTP 아닌 포트")
except Exception as exc:
    fails.append(f"HTTP 아닌 포트에서 터짐: {exc!r}")
link = H / "local-claude" / "projects"; link.unlink(); link.mkdir()
try:
    mlm._prepare_home(F); fails.append("진짜 projects 폴더인데 통과")
except mst.SessionError:
    pass
except Exception as exc:
    fails.append(f"projects 폴더: {exc!r}")
link.rmdir()

# 다른 모델을 고르면 원래 대화
back = dict(saved, model="opus")
_, argv2 = ec.launch(back, resume=True)
check("orig-sid" in argv2 and "--restricted" not in argv2, f"원래 대화로: {argv2}")
check(not mlm.active(back) and mlm.view(back)["sessionId"] == "orig-sid" and mht.session_per_task_on(back), "표식 해제")
check(ec.tmux_account(back) == "" and "ANTHROPIC_BASE_URL" not in ec.env(back), "클로드 env")
srv.shutdown()
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
PY

# ── 젬마 글 넣기 — 채널 플러그인이 없는 방: 디코·앱 글은 입력창으로, 사라지지도 두 번 들어가지도 않게 ──
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import json, os, sys, time
from pathlib import Path
import marina_session as ms
import marina_room_store as mst
import marina_discord_bot as mb
import marina_discord_wake as mw
import marina_discord_slash as mds
import marina_discord_ask as mda
import marina_hooks_turn as mht
import marina_modori_reply as mmr
import marina_room_threads as mth

T = Path(os.environ["T"]); fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


n = [0]


def mid(age=0.0):
    n[0] += 1
    return str((int((time.time() - age) * 1000) - 1420070400000 << 22) + n[0])


def post(text, atts=(), bot=False, age=0.0):
    m = {"id": mid(age), "channel_id": "7", "type": 0, "content": text, "attachments": list(atts),
         "author": {"id": "999" if bot else "42", "username": "me", "bot": bot}}
    rows.append(m)
    return m


rows, reacts, puts, typed = [], [], [], []


class Dc:
    def get_messages(self, ch, after):
        return [dict(m) for m in rows if m["channel_id"] == ch and int(m["id"]) > int(after)]

    def get_message(self, ch, i):
        return next((dict(m) for m in rows if m["id"] == i), {})

    def add_reaction(self, ch, i, e):
        reacts.append((i, e))

    def remove_reaction(self, ch, i, e):
        pass

    def me(self):
        return "999"

    def _req(self, method, path, body=None):
        return {"id": post(str((body or {}).get("content") or ""), bot=True)["id"]} if path.endswith("/messages") else {}


def put(rec, name, text):
    if (T / "put-fails").exists():
        raise mst.SessionError("입력창에 못 넣었어")
    puts.append(text)
    return "delivered"


alive = [True]
mb._dc = lambda cfg: Dc()
mmr._put = put
ms.tmux_alive = lambda name: alive[0]
ms.load_config = lambda: {"guildId": "1", "projects": {}}
mb._spawn_type = lambda *a, **k: typed.append(a)

sd = T / "ch" / "discord-p-in"; (sd / "inbox").mkdir(parents=True)
(sd / "access.json").write_text(json.dumps({"groups": {"7": {"requireMention": False, "allowFrom": []}}}))
rec = {"project": "p", "task": "in", "root": str(T / "wt"), "stateDir": str(sd), "channelId": "7", "tmux": "x",
       "sessionId": "orig-sid", "model": "gemma"}
ms.save_sessions([dict(rec)])


def woke():
    return mw._woke(rec).get("delivered") or []


# 젬마가 아닌(표식 없는) 켜진 방은 지금과 같다
post("plain")
check(mw.wake("7", "42", rows[-1]["id"]) == "alive" and not puts, f"클로드 방은 alive 그대로: {puts}")
(sd / "local-active").write_text("gemma\n")
rows.clear()

a = post("첫 글")
r = mw.wake("7", "42", a["id"])
check(r == "delivered" and len(puts) == 1, f"젬마 방은 입력창에: {r} {puts}")
line = puts[-1]
check("\n" not in line and f'message_id="{a["id"]}"' in line and "첫 글" in line and "</channel>" in line, f"한 줄 태그: {line}")
check("fetch_messages" not in line, "없는 도구를 시키지 않는다")
check(a["id"] in woke(), "delivered 기록")
check(mw.wake("7", "42", a["id"]) == "nothing" and len(puts) == 1, "같은 글 두 번 안 넣음")

b = post("", atts=[{"filename": "x.png", "content_type": "image/png", "size": 2048}])
mw.wake("7", "42", b["id"])
check("파일은 앱에서 올려야" in puts[-1], f"첨부 표시: {puts[-1]}")

c = post("줄1\n줄2")
mw.wake("7", "42", c["id"])
f = __import__("marina_room_store").marina_home() / "local-files" / sd.name / f"modori-{c['id']}.txt"
check("\n" not in puts[-1] and str(f) in puts[-1] and f.read_text() == "줄1\n줄2", f"여러 줄은 파일로: {puts[-1]}")

d = post("못 넣을 글"); (T / "put-fails").write_text("")
r = mw.wake("7", "42", d["id"])
check(r.startswith("failed") and d["id"] not in woke() and (d["id"], "⚠️") in reacts, f"실패: {r} {woke()} {reacts}")
(T / "put-fails").unlink()
before = len(puts)
check(mw.wake("7", "42", d["id"]) == "delivered" and len(puts) == before + 1 and "못 넣을 글" in puts[-1], "실패한 글은 다시")

mmr._put = lambda *a: "started"      # 치는 사이 방이 꺼져 _put 이 깨워 넣었다 — 성공이다
s_ = post("깨워 넣은 글")
check(mw.wake("7", "42", s_["id"]) == "started" and s_["id"] in woke() and (s_["id"], "⚠️") not in reacts, f"started: {reacts}")
mmr._put = put

# 앱(tell) 글: 넣는 동안 온 디코 글이 그 글을 또 넣지 않는다
seen_in_put = []


def put_during(r_, name, text):
    e = post("치는 사이 온 글")
    mmr._put = put
    mw.wake("7", "42", e["id"])
    seen_in_put.append(puts[-1])
    return put(r_, name, text)


mmr._put = put_during
ms.read_token_file = lambda p: "tok"
ms.token_file = lambda cfg, project: T / "tok"
ms.Discord = lambda token: Dc()
os.environ.pop("DISCORD_STATE_DIR", None)
mmr.tell("p/in", "앱에서 보낸 글")
check(seen_in_put and "앱에서 보낸 글" not in seen_in_put[0] and "치는 사이 온 글" in seen_in_put[0], f"두 번 넣음: {seen_in_put}")
check(rows[-2]["content"].endswith("앱에서 보낸 글") and rows[-2]["id"] in woke(), f"tell 은 delivered 에: {woke()}")

# 깨운 뒤 살피기도 입력창으로
late = post("늦게 온 글")
before = len(puts)
r = mw.wake_settle("7", time.time() - 3, wait=False)
check(r == "nudged" and len(puts) == before + 1 and "늦게 온 글" in puts[-1] and not typed, f"settle: {r} {puts[before:]} {typed}")

# 꺼진 젬마 방의 첫 지시
firsts = []
mw._start_with_launch_env = lambda ref, sd_, first, **k: (firsts.append(first) or [ref], [])
mw._spawn_settle = lambda *a: None
alive[0] = False
time.sleep(0.01)
g = post("자는 방 글", atts=[{"filename": "y.pdf", "size": 10}])
r = mw.wake("7", "42", g["id"])
check(r == "woke" and "파일은 앱에서 올려야" in firsts[-1] and "fetch_messages" not in firsts[-1], f"첫 지시: {r} {firsts}")
big = [post("가" * 1100) for _ in range(8)]
mw.wake("7", "42", big[-1]["id"])
check(len(mw.shlex.quote(firsts[-1]).encode()) <= mw.WAKE_PROMPT_MAX and f'message_id="{big[-1]["id"]}"' in firsts[-1]
      and "fetch_messages" not in firsts[-1], f"긴 첫 지시: {len(firsts[-1])}")
dumps = list((__import__("marina_room_store").marina_home() / "local-files" / sd.name).glob("discord-*.txt"))
check(len(dumps) == 1 and str(dumps[0]) in firsts[-1] and dumps[0].read_text().count("<channel ") >= 8, f"긴 글은 파일: {dumps}")
alive[0] = True

# 슬래시·훅·코덱스 넘기기
check(not mth.slash_allowed("/model gemma") and mth.slash_allowed("/model opus"), "slash_allowed")
mb._allowed = lambda *a: True
for name, value in (("model", "opus"), ("effort", "high"), ("skill", "x")):
    out = mds.slash("7", "42", name, value)
    check("젬마" in out, f"/{name} 거절: {out}")
ms.save_sessions([dict(rec, model="opus")])
(sd / "local-active").unlink()
check("앱에서 골라" in mds.slash("7", "42", "model", "gemma"), "젬마는 앱에서")
ms.save_sessions([dict(rec)])
(sd / "local-active").write_text("gemma\n")
spawned = []
ms._ensure_daemon_quiet = lambda: None
ms._session_from_env = lambda: dict(rec)
ms._spawn_slash = lambda *a: spawned.append(a[1])
for cmd in ("/model opus", "/compact"):
    mht._hook_prompt({"prompt": f'<channel source="plugin:discord:discord" chat_id="7" message_id="5"> {cmd} </channel>'})
check(spawned == ["/compact"], f"젬마 방은 /compact 만: {spawned}")
(sd / mda.ROUTE_FIRST).write_text("x")
check("젬마" in mda._route_stale(sd, rec, {}), "코덱스로 안 넘김")
(sd / "local-active").unlink()
check(mda._route_stale(sd, dict(rec, model="opus"), {}) == "", "클로드 방은 그대로")

# ── 대화·계정·알림(2026-12-23 리뷰 묶음 2) ──
import marina_discord_renew as mrn
import marina_discord_deliver as dd
import marina_discord_tools as mdt
import marina_forum as mfo
import marina_journal as mj
import marina_local_model as mlm
import marina_modori_control as mmc


def reset(active=True, **kv):
    r = dict(rec, localSessionId="loc-sid", **kv)
    ms.save_sessions([dict(r)])
    (sd / "local-active").unlink(missing_ok=True)
    if active:
        (sd / "local-active").write_text("gemma\n")
    (sd / "woke.json").unlink(missing_ok=True)
    rows.clear(); puts.clear(); typed.clear()
    return r


def saved():
    return ms.load_sessions()[0]


def transcript(sid, *ids):
    d = Path(os.environ["MARINA_CLAUDE_PROJECTS"]) / "-bundle2"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("".join(json.dumps({"type": "user", "message": {"role": "user", "content":
        f'<channel source="plugin:discord:discord" chat_id="7" message_id="{i}" user="me" user_id="42">\nx\n</channel>'}}) + "\n" for i in ids))


def part(label, fn):
    try:
        fn()
    except Exception as exc:
        fails.append(f"{label}: {exc!r}")


alive[0] = True
(sd / mda.ROUTE_FIRST).unlink(missing_ok=True)


def i1_forum_sid():
    r = reset()
    check(mth._live_sid(r) == "orig-sid", f"I1 포럼 글에 적는 대화는 원래 sessionId: {mth._live_sid(r)}")
    r = reset(active=False, model="opus")
    renews, old = [], (mw.cmd_renew, mfo._forum_posts, ms.find_transcript, mht.session_per_task_on)
    mw.cmd_renew = lambda *a, **k: renews.append(k) or "renewed"
    mfo._forum_posts = lambda: {"55": {"channelId": "7", "sessionId": "loc-sid", "mid": "1"}}
    ms.find_transcript = lambda sid: Path("x")
    mht.session_per_task_on = lambda r_: True
    mw._busy_reason = lambda r_: ""
    post("덧붙임")
    mw.wake_forum_post("55", "42", rows[-1]["id"])
    mw.cmd_renew, mfo._forum_posts, ms.find_transcript, mht.session_per_task_on = old
    check(not renews, f"I1 로컬 대화로 갈아타지 않는다: {renews}")


def i1_renew():
    for active, kv, target in ((True, {}, "other"), (False, {"model": "gemma"}, ""), (False, {"model": "opus"}, "loc-sid")):
        reset(active=active, **kv)
        locked, old = [], mrn._renew_locked
        mrn._renew_locked = lambda *a, **k: locked.append(a) or "renewed"
        (sd / mrn.RENEWING).write_text(str(time.time()))
        got = mrn.cmd_renew("p/in", mid(), target_sid=target, first="덧붙인 글")
        mrn._renew_locked = old
        check(not locked and saved()["sessionId"] == "orig-sid" and not (sd / mrn.RENEWING).exists(), f"I1 renew 거절: {active} {kv} {got}")
        handed = [t[1] for t in typed] + puts
        check(any("덧붙인 글" in t for t in handed), f"I1 거절해도 글은 남는다: {active} {kv} {handed}")


def i2_claude_to_gemma():
    reset()
    a, b = post("클로드가 끝낸 지시"), post("새 지시")
    transcript("orig-sid", a["id"])
    mw.wake("7", "42", a["id"])
    check(len(puts) == 1 and "새 지시" in puts[0] and "클로드가 끝낸" not in puts[0], f"I2 두 번 실행: {puts}")


def i2_back_to_claude():
    r = reset(active=False, model="opus")
    a, b = post("클로드가 받은"), post("젬마가 받은")
    transcript("orig-sid", a["id"])
    transcript("loc-sid", b["id"])
    c = post("아직 못 받은")
    got, _ = mw.missed(r, Dc(), time.time() - 600, trigger=b["id"])
    check([m["id"] for m in got] == [c["id"]], f"I2 반대 방향: {[m['content'] for m in got]}")


def i2_interrupted():
    eng = mw.marina_engine.engine_of(rec)
    old = eng.has_unanswered
    eng.has_unanswered = lambda *a: True
    (sd / "turn-at").write_text(str(time.time())); (sd / "stopped-at").write_text("0")
    for active, model, want in ((False, "gemma", False), (True, "opus", False), (True, "gemma", True), (False, "opus", True)):
        r = reset(active=active, model=model)
        check(mw.interrupted(r, time.time()) is want, f"I2 이어서 답: active={active} {model}")
    eng.has_unanswered = old
    (sd / "turn-at").unlink(); (sd / "stopped-at").unlink()


def i3_account():
    import marina_accounts as mac
    old = (ms._tmux, ms.dashboard_signal)
    ms._tmux = lambda *a: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    ms.dashboard_signal = lambda: None
    os.environ["MARINA_SESSION_BOOT_WAIT"] = "0.01"
    env = {"DISCORD_STATE_DIR": str(sd)}
    last, running = sd / ms.ACCOUNT_LAST, sd / "account-running"
    for before, want in (("", "-"), ("b", "b")):
        reset()
        last.unlink(missing_ok=True); running.unlink(missing_ok=True)
        if before:
            running.write_text(before + "\n")
        ms.tmux_start("x", sd, ["claude"], env)
        got = last.read_text().strip() if last.exists() else ""
        check(got == want, f"I3 젬마 기동 뒤 account-last: 전={before!r} {got!r}")
    reset(active=False, model="opus")
    ms.tmux_start("x", sd, ["claude"], env, account="b")
    check(running.read_text().strip() == "b", "I3 클로드 방 account-running")
    ms.tmux_start("x", sd, ["claude"], env)
    check(last.read_text().strip() == mac.mla.ACCOUNT_DEFAULT, f"I3 클로드 방은 그대로: {last.read_text()}")
    ms._tmux, ms.dashboard_signal = old


notes, said = [], []


def i6_tunnel_notice():
    old = (mj.record, ms.Discord, mlm.ensure_tunnel, mw._start_with_launch_env)
    mj.record = lambda room, kind, **k: notes.append((room, kind, k.get("text"))) or 1
    Dc.send_message = lambda self, ch, text: said.append(text)
    why = "젬마 서버에 못 붙었어 — 사무실 피시와 ssh 연결을 확인해"
    reset()
    alive[0] = False
    mw._start_with_launch_env = lambda ref, sd_, first, **k: ([], [f"p/in: {why}"])
    time.sleep(0.01)
    post("자는 젬마 방")
    mw.wake("7", "42", rows[-1]["id"])
    check(any(why in t for t in said) and any(k == "note" and why in t for _, k, t in notes), f"I6 깨우기 실패: {said} {notes}")
    notes.clear(); said.clear()
    reset(active=False, model="opus")
    mw._start_with_launch_env = lambda ref, sd_, first, **k: ([], ["p/in: /Users/x 비밀 경로"])
    mw.wake("7", "42", post("클로드 방")["id"])
    check(said == [mw.WAKE_FAIL_NOTICE] and not notes, f"I6 클로드 방 문구는 그대로: {said} {notes}")
    alive[0] = True
    notes.clear(); said.clear()

    def down(model):
        raise mlm.TunnelError(why)
    mlm.ensure_tunnel = down
    reset()
    os.environ["DISCORD_STATE_DIR"] = str(sd)
    ms.Discord = lambda token: Dc()
    mlm.cli_hook_tunnel(None)
    os.environ.pop("DISCORD_STATE_DIR")
    check(any(why in t for t in said) and any(k == "note" and why in t for _, k, t in notes), f"I6 훅 터널: {said} {notes}")
    mj.record, ms.Discord, mlm.ensure_tunnel, mw._start_with_launch_env = old


def model_list():
    old = (mmc._tool, mlm.settings, dict(mmc._cache))
    mmc._tool = lambda *a: ""
    mlm.settings = lambda: {"gemma": {}}
    mmc._cache.clear()
    got = mmc._catalog("claude", wait=5.0)
    check([m["id"] for m in got["models"]] == ["gemma"], f"목록: 젬마는 보인다: {got}")
    at = mmc._cache["claude"][0]
    check(time.time() - at > mmc.CACHE_S - 70, f"목록: 젬마만 든 목록을 10분 두지 않는다: {time.time() - at}")
    mmc._tool, mlm.settings = old[0], old[1]
    mmc._cache.clear(); mmc._cache.update(old[2])


def guide_text():
    r = reset()
    msgs = [post("첨부 글", atts=[{"filename": "a", "size": 1}]), post("긴" * 1300)]
    bodies = [m.group(3) for m in mth._CHANNEL_MSG.finditer(dd.local_prompt(r, msgs))]
    check(len(bodies) == 2 and "첨부 글" == bodies[0].strip() and "파일에" not in bodies[1] and "마리나" not in "".join(bodies), f"안내는 태그 밖: {bodies}")
    big_ = [post("가" * 1100) for _ in range(8)]
    text = dd.local_prompt(r, big_)
    bodies = [m.group(3).strip() for m in mth._CHANNEL_MSG.finditer(text)]
    check(len(bodies) == 1 and bodies[0].startswith("가") and "파일" not in bodies[0] and "discord-" in text, f"긴 글 안내도 태그 밖: {bodies}")


def ops_and_sid():
    old = (mmc._catalog, mj.enabled, mj.record, mj.quick)
    mmc._catalog = lambda engine, wait=0.0: {"models": [{"id": "opus"}], "efforts": [{"id": "high"}]}
    check(mmc.ops(reset(), True) == ["model", "compact", "sleep"], f"ops 젬마: {mmc.ops(reset(), True)}")
    check(mmc.ops(reset(active=False, model="opus"), True) == ["model", "effort", "account", "compact", "sleep"], "ops 클로드")
    sids = []
    mj.enabled = lambda room: True
    mj.record = lambda room, kind, **k: sids.append(k.get("sid")) or None
    mj.quick = lambda dc, room: dc
    mdt._reply(reset(), Dc(), "tok", {"chat_id": "7", "text": "답"}, close=False)
    check(sids and set(sids) == {"loc-sid"}, f"답 sid: {sids}")
    mmc._catalog, mj.enabled, mj.record, mj.quick = old


def route_talk():
    import marina_modori_route as mrt
    old = mj.route_rows
    mj.route_rows = lambda rooms, *a, **k: {ch: [{"kind": "owner", "text": "비밀글", "at": 1000.0}] for ch in rooms}
    try:
        got = {r["name"]: r["talk"] for r in mrt.candidates({"7": dict(reset(), task="gem"), "8": {"project": "p", "task": "cla"}}, set(), 1001.0)}
        rows = mrt.candidates({"9": dict(reset(active=False), task="new", title="비밀제목", localSessionId=None)}, set(), 1001.0)
    finally:
        mj.route_rows = old
    check(got == {"p/gem": [], "p/cla": ["형: 비밀글"]}, f"젬마 대화는 판단 모델에 안 보낸다: {got}")
    seen, ask = [], mrt.ask_model
    mrt.ask_model = lambda prompt: seen.append(prompt) or ""
    try:
        mrt.decide("새 글", rows, ["p"])
    finally:
        mrt.ask_model = ask
    check(rows and rows[0]["title"] == "비밀제목" and seen and "비밀" not in seen[0], "아직 못 뜬 젬마 방의 대화·제목도 안 보낸다")


def missed_app():
    import marina_discord_wake as mw
    rec = reset()
    both = [T / "tr-orig.jsonl", T / "tr-loc.jsonl"]
    both[0].write_text('{"type":"user","message":{"content":"message_id=\\"mid-1\\""}}\n'); both[1].write_text("")
    old = (mw._transcripts, mw.mj.echo_ids, mw.mb._session_transcript)
    mw._transcripts, mw.mj.echo_ids, mw.mb._session_transcript = lambda r: both, lambda: {"55": "mid-1"}, lambda r: both[1]
    try:
        got = mw._put_in_room(rec, [{"id": "55"}])
    finally:
        mw._transcripts, mw.mj.echo_ids, mw.mb._session_transcript = old
    check(got == {"55"}, f"클로드가 받은 앱 지시는 젬마로 바꿔도 받은 것: {got}")


def turn_marks():
    import marina_local_model as mlm
    tag = lambda mid: f'<channel source="plugin:discord:discord" chat_id="7" message_id="{mid}" user="u" user_id="1" ts="t">글</channel>'
    user = lambda text: {"type": "user", "message": {"content": text}}
    said = lambda text: {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    reply = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "r1", "name": "mcp__marina__reply", "input": {}}]}}
    done = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "r1", "content": "ok"}]}}
    cut = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": tag(102)}}
    f = T / "turn.jsonl"

    def turn(*rows):
        f.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        return mlm._turn(f, {"7"})
    check(turn(user(tag(101)), reply, done, cut, said("B 답")) == ("7", "102", False, "B 답"), f"끼어든 글: {mlm._turn(f, {'7'})}")
    check(turn(user(tag(101)), user(mht.RESUME_TEXT), said("이어서")) == ("7", "101", False, "이어서"), f"이어받기: {mlm._turn(f, {'7'})}")
    check(turn(user(tag(101)), user("터미널 글"), said("x")) is None, "터미널에서 친 턴은 안 보낸다")


def seed_again():
    import marina_local_model as mlm
    sd, folder = T / "seed-sd", T / "seed-files"
    (sd / "inbox").mkdir(parents=True); folder.mkdir()
    (sd / "inbox" / "modori-aa-a.txt").write_text("1"); mlm._seed(sd, folder)
    (folder / "modori-aa-a.txt").write_text("젬마가 고침"); (sd / "inbox" / "modori-bb-b.txt").write_text("2"); mlm._seed(sd, folder)
    check((folder / "modori-bb-b.txt").is_file() and (folder / "modori-aa-a.txt").read_text() == "젬마가 고침", "다시 고르면 새로 올린 것만 더한다")


for fn in (i1_forum_sid, i1_renew, i2_claude_to_gemma, i2_back_to_claude, i2_interrupted, i3_account,
           i6_tunnel_notice, model_list, guide_text, ops_and_sid, route_talk, missed_app, turn_marks, seed_again):
    part(fn.__name__, fn)
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
PY
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/media_pipeline_checks.py"
echo "PASS test-engine-contract"
