#!/usr/bin/env python3
"""marina_worklog.py — 대화 기록에서 업무일지·반복 지적을 만든다 (+ CLI `marina worklog daily|corrections`).

근거(2026-12-06 형 결정): 요약 메모리보다 디스크에 쌓인 원본을 스크립트로 거르고, 그 위에 업무일지를 쓴다.
**원본은 스크립트가 거른다**(토큰 0) — 요약만 작은 모델(`claude -p --model haiku`)에 맡긴다.

원본: Claude 세션 $CLAUDE_CONFIG_DIR(없으면 ~/.claude)/projects/*/*.jsonl (하위 에이전트 폴더는 제외),
코덱스 $CODEX_HOME(없으면 ~/.codex)/sessions/**/rollout-*.jsonl. mtime 이 그날 이전인 파일은 열지 않고, 한 줄씩 스트리밍한다
(1GB 넘는 파일이 있다). 줄 timestamp 가 현지 시각으로 그 기간 안인 것만 본다.
세션마다: cwd(→프로젝트/워크트리) · 사람 메시지(Discord `<channel …>` 본문, 터미널에서 친 글) · 방끼리 글(`[마리나 · … 방에서]`, 표시만 다르게)
· 에이전트의 Discord 답(`…discord…reply` 도구의 text). 도구 결과·system-reminder·훅 출력·`[마리나]` 알림은 사람이 아니다.
저장: MARINA_HOME/worklog/ (폴더 700·파일 600, git 밖). 요약기: env MARINA_WORKLOG_SUMMARIZER(명령, 입력은 stdin) — 없으면 claude haiku.
요약기는 전용 cwd(worklog/.run)에서 돌고 그 프로젝트 폴더는 원본에서 뺀다 — 자기 기록이 다음 날 일지에 섞이지 않게.
데몬 틱(auto_tick): daily = 현지 04시 이후 전날 한 번, corrections = 월요일 04시 이후 지난 7일 한 번.
**옵트인**: MARINA_HOME/worklog/config.json `{"enabled": true, "users": [Discord 사용자 이름…], "room": "<알림 받을 방>"}` 이 있어야만 돈다
(없으면 skipped:off — 팀원 데몬은 안 돈다). users 의 Discord 글만 '형'으로 친다(그 밖의 사용자 글은 일지에 넣지 않는다). room 이 비면 알림을 안 보낸다.
MARINA_WORKLOG=0 은 config 와 상관없이 강제 끄기."""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from marina_state import MARINA_HOME, _bin

PER_SESSION_CHARS = 4000       # 세션당 요약 입력 상한
TOTAL_CHARS = 60000            # 전체 상한
CORRECTIONS_CHARS = 30000
HUMAN_MSG_CHARS = 300          # 메시지 하나 상한
REPLY_CHARS = 200
GIT_MAX = 30                   # 레포당 커밋 줄 수
SUMMARY_TIMEOUT_S = 300
HUMAN_SHARE = 0.7              # 세션 상한 중 사람 글 몫 — 나머지는 에이전트 답
START_HOUR = 4                 # 이 시각 이후에 전날 몫을 만든다
CORRECTION_MARKERS = (";;", "왜 ", "하지 말", "하지마", "몇 번", "또 ", "하라니까", "말했잖", "아직도")
TOP_N = 5
ENV_DROP_PREFIX = "CLAUDE_CODE_"       # 부모 세션 표식 — 물려받으면 이 claude 가 자식으로 취급돼 기록이 안 남는다
ENV_KEEP = ("CLAUDE_CODE_OAUTH_TOKEN",)  # 계정 인증은 남긴다

_TS_RE = re.compile(r'"timestamp":\s*"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)')
_CHANNEL_USER_RE = re.compile(r'<channel [^>]*\buser="([^"]*)"')
_CHANNEL_MID_RE = re.compile(r'<channel [^>]*\bmessage_id="([^"]*)"')
_CHANNEL_RE = re.compile(r'<channel [^>]*>\n?(.*?)\n?</channel>', re.S)
_CODEX_SKIP = ('"function_call_output"', '"custom_tool_call_output"', '"reasoning"')

Item = Tuple[str, str, str]              # (줄의 timestamp 원문(UTC, Z), kind, text) — kind: discord|term|room|reply


def work_dir() -> Path:
    return MARINA_HOME / "worklog"


def run_dir() -> Path:
    return work_dir() / ".run"


def state_file() -> Path:
    return MARINA_HOME / "worklog-state.json"


def claude_projects() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")) / "projects"


def codex_sessions() -> Path:
    return Path(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")) / "sessions"


def load_config() -> Dict[str, Any]:
    try:
        d = json.loads((work_dir() / "config.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def users() -> List[str]:
    u = load_config().get("users")
    return [str(x) for x in u] if isinstance(u, list) else []


# ── 한 줄 해석 ───────────────────────────────────────────────

def classify(text: str, users_: Optional[List[str]] = None) -> Optional[Tuple[str, str]]:
    """텍스트 블록 하나 → (kind, 본문). 사람이 한 말이 아니면 None. Discord 글은 users_ 에 든 사용자만 '형'(그 밖은 None)."""
    t = re.sub(r'^📱 \d+ (?=<channel )', "", text.strip())      # 모도리 tell 글 머리 — 터미널 말로 적지 않게
    if not t:
        return None
    if t.startswith('<channel source="plugin:discord:discord"'):
        u = _CHANNEL_USER_RE.match(t)
        if not u or u.group(1) not in (users_ or []):
            return None
        m = _CHANNEL_RE.match(t)
        body = (m.group(1) if m else t).strip()
        return ("discord", body) if body else None
    if t.startswith("[마리나 · "):
        return ("room", t)
    if t.startswith("[마리나") or t.startswith("<") or t.startswith("# AGENTS.md") \
            or t.startswith("Caveat:") or t.startswith("This session is being continued") or t.startswith("[Request interrupted"):
        return None
    return ("term", t)


def _text_blocks(content: Any) -> List[str]:
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return []
    return [str(b.get("text") or "") for b in content
            if isinstance(b, dict) and b.get("type") in ("text", "input_text")]


def _is_reply_tool(name: Any) -> bool:
    n = str(name or "")
    return n == "mcp__marina__reply" or ("discord" in n and n.endswith("reply"))


def _claude_items(d: Dict[str, Any], ts: str, users_: List[str], seen: Optional[set] = None) -> List[Item]:
    """seen: 이 파일에서 이미 담은 Discord 글 id — 대기열 글은 첨부로 한 번, 나중에 user 줄로 또 한 번 남는다."""
    msg = d.get("message") or {}
    att = d.get("attachment") or {}
    if d.get("type") == "user" or (d.get("type") == "attachment" and att.get("type") == "queued_command"):
        if d.get("isSidechain"):
            return []
        # Discord 글은 isMeta 로 기록되기도 하고, 일하는 중에 오면 queued_command 첨부로 먼저 남는다 — 둘 다 형의 말이다.
        # isMeta 인 다른 글(시스템이 넣은 것)은 여전히 버린다.
        blocks = _text_blocks(msg.get("content") if d.get("type") == "user" else att.get("prompt"))
        out = []
        for t in blocks:
            c = classify(t, users_)
            if not c or (d.get("isMeta") and c[0] != "discord"):
                continue
            if c[0] == "discord" and seen is not None:
                mid = _CHANNEL_MID_RE.match(t.strip())
                if mid:
                    if mid.group(1) in seen:
                        continue
                    seen.add(mid.group(1))
            if not (c[0] == "term" and d.get("entrypoint") == "sdk-cli"):   # sdk-cli(claude -p 등) 가 받은 글은 사람이 친 게 아니다
                out.append((ts, c[0], c[1]))
        return out
    out = []
    content = msg.get("content")
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_use" and _is_reply_tool(b.get("name")):
            text = (b.get("input") or {}).get("text")
            if isinstance(text, str) and text.strip():
                out.append((ts, "reply", text.strip()))
    return out


def _codex_items(d: Dict[str, Any], ts: str, users_: List[str], exec_: bool) -> List[Item]:
    p = d.get("payload") or {}
    if p.get("type") == "message" and p.get("role") == "user":
        out = []
        for t in _text_blocks(p.get("content")):
            c = classify(t, users_)
            if c and not (c[0] == "term" and exec_):       # codex exec 로 넘어온 글은 사람이 친 게 아니다(Discord 태그만 위 규칙)
                out.append((ts, c[0], c[1]))
        return out
    if p.get("type") in ("function_call", "custom_tool_call") and _is_reply_tool(p.get("name")):
        raw = p.get("arguments") if p.get("arguments") is not None else p.get("input")
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
            text = (args or {}).get("text")
        except (ValueError, AttributeError):
            return []
        if isinstance(text, str) and text.strip():
            return [(ts, "reply", text.strip())]
    return []


# ── 원본 수집 ────────────────────────────────────────────────

def _utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _stream(path: Path, s: str, e: str, codex: bool):
    """창 안의 줄만 (ts, 객체) 로. JSON 파싱 전에 싼 검사로 대부분의 줄(도구 결과 등)을 건너뛴다."""
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for line in fh:
            if codex:
                if '"response_item"' not in line or any(k in line for k in _CODEX_SKIP):
                    continue
            elif '"type":"tool_result"' in line or not ('"type":"user"' in line or '"queued_command"' in line
                                                         or ('"type":"assistant"' in line and "reply" in line)):
                continue
            m = _TS_RE.search(line)
            if not m or not (s <= m.group(1) < e):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            yield str(d.get("timestamp") or ""), d


def project_label(cwd: str) -> Tuple[str, str]:
    """cwd → (프로젝트, 워크트리). `<root>/.claude/worktrees/<이름>` 이면 root 이름·이름, 아니면 폴더 이름·빈 값."""
    if "/.claude/worktrees/" in cwd:
        root, _, rest = cwd.partition("/.claude/worktrees/")
        return (os.path.basename(root.rstrip("/")) or root, rest.split("/")[0])
    return (os.path.basename(cwd.rstrip("/")) or cwd or "?", "")


def _codex_meta(path: Path) -> Tuple[str, bool]:
    """첫 줄 session_meta → (cwd, codex exec 로 뜬 세션인가)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            p = json.loads(fh.readline()).get("payload") or {}
        return str(p.get("cwd") or ""), p.get("originator") == "codex_exec"
    except (OSError, ValueError):
        return "", False


def collect(start: datetime, end: datetime, kinds: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
    """[start, end) 현지 시각 안의 사람·방끼리·답을 세션별로. kinds 를 주면 그 종류만 담는다."""
    s, e = _utc_str(start), _utc_str(end)
    floor = start.timestamp()
    skip_dir = re.sub(r"[^A-Za-z0-9]", "-", str(run_dir()))
    people = users()
    sessions: List[Dict[str, Any]] = []
    by_cwd: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def add(src: str, path: Path, cwd: str, items: List[Item]) -> None:
        """같은 cwd 의 세션은 한 덩어리로 — 이어 쓴 세션·반복 호출(codex exec 수백 개)이 줄 수만 불리지 않게."""
        if kinds:
            items = [i for i in items if i[1] in kinds]
        if not items:
            return
        if (src, cwd) in by_cwd:
            by_cwd[(src, cwd)]["items"] += items
            return
        proj, wt = project_label(cwd)
        sess = {"src": src, "id": path.stem, "cwd": cwd, "project": proj, "wt": wt, "items": list(items)}
        by_cwd[(src, cwd)] = sess
        sessions.append(sess)

    root = claude_projects()
    if root.is_dir():
        for pdir in sorted(root.iterdir()):
            if not pdir.is_dir() or pdir.name == skip_dir:
                continue
            for f in sorted(pdir.glob("*.jsonl")):          # 하위 에이전트는 <sid>/subagents/ 아래라 안 걸린다
                try:
                    if f.stat().st_mtime < floor:
                        continue
                except OSError:
                    continue
                items: List[Item] = []
                cwd = ""
                seen_dc: set = set()
                for ts, d in _stream(f, s, e, False):
                    cwd = cwd or str(d.get("cwd") or "")
                    items += _claude_items(d, ts, people, seen_dc)
                if cwd.startswith(str(run_dir())):
                    continue
                add("claude", f, cwd, items)
    croot = codex_sessions()
    if croot.is_dir():
        for f in sorted(croot.rglob("rollout-*.jsonl")):
            try:
                if f.stat().st_mtime < floor:
                    continue
            except OSError:
                continue
            items = []
            cwd, exec_ = _codex_meta(f)
            for ts, d in _stream(f, s, e, True):
                items += _codex_items(d, ts, people, exec_)
            add("codex", f, cwd, items)
    return {"sessions": sessions, "commits": commits_for(sessions, start, end)}


def commits_for(sessions: List[Dict[str, Any]], start: datetime, end: datetime) -> Dict[str, List[str]]:
    """프로젝트 이름 → 그 기간 git 커밋 한 줄들. 레포(공통 git 디렉터리)마다 한 번만 묻는다(워크트리끼리 같은 레포)."""
    seen: Dict[str, str] = {}
    out: Dict[str, List[str]] = {}
    fmt = "%Y-%m-%d %H:%M:%S"
    for sess in sessions:
        cwd = sess["cwd"]
        if not cwd or not os.path.isdir(cwd):
            continue
        try:
            common = subprocess.run(["git", "-C", cwd, "rev-parse", "--git-common-dir"], capture_output=True, text=True, timeout=10)
            if common.returncode != 0:
                continue
            key = os.path.realpath(os.path.join(cwd, common.stdout.strip()))
            if key in seen:
                continue
            email = subprocess.run(["git", "-C", cwd, "config", "user.email"], capture_output=True, text=True, timeout=10).stdout.strip()
            log = subprocess.run(["git", "-C", cwd, "log", "--all", "--no-merges", "--oneline", f"-n{GIT_MAX}"]
                                 + ([f"--author={re.escape(email)}"] if email else [])
                                 + [f"--since={start.strftime(fmt)}", f"--until={end.strftime(fmt)}"],
                                 capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        seen[key] = sess["project"]
        lines = [ln for ln in log.stdout.splitlines() if ln.strip()]
        if lines:
            out.setdefault(sess["project"], []).extend(lines)
    return out


# ── 추린 원문 만들기 ─────────────────────────────────────────

def _local_hm(ts: str) -> str:
    try:
        dt = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone()
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return "?"


_WHO = {"discord": "형(디스코드)", "term": "형(터미널)", "room": "방끼리", "reply": "답"}


_SECRET_RES = [re.compile(p) for p in (
    r"sk-[A-Za-z0-9_\-]{16,}", r"gh[pousr]_[A-Za-z0-9]{20,}", r"xox[bpa]-[A-Za-z0-9-]{10,}", r"AKIA[0-9A-Z]{16}",
    r"(?i)Bearer\s+[A-Za-z0-9._~+/=\-]{8,}", r"BW_SESSION=\S+", r"(?i)\b(?:token|key|password|passwd)\s*=\s*\S+",
    r"\b[A-Fa-f0-9]{40,}\b", r"\b(?=[A-Za-z0-9+]*\d)(?=[A-Za-z0-9+]*[A-Za-z])[A-Za-z0-9+]{40,}={0,2}")]


def redact(text: str) -> str:
    for r in _SECRET_RES:
        text = r.sub("[가림]", text)
    return text


def _clip(text: str, n: int) -> str:
    t = " ".join(redact(text).split())
    return t if len(t) <= n else t[:n] + "…"


def _session_block(sess: Dict[str, Any], budget: int) -> str:
    head = f"### {sess['wt'] or sess['project']} [{sess['src']}]"
    humans = [i for i in sess["items"] if i[1] != "reply"]
    replies = [i for i in sess["items"] if i[1] == "reply"]
    keep: List[Item] = []
    skipped = 0
    seen = set()                      # 같은 글은 한 번만(자동 반복 호출 대비)
    for group, cap, lim in ((humans, int(budget * HUMAN_SHARE), HUMAN_MSG_CHARS), (replies, budget - int(budget * HUMAN_SHARE), REPLY_CHARS)):
        g_used = 0
        for ts, kind, text in group:
            t = _clip(text, lim)
            if (kind, t) in seen:
                continue
            seen.add((kind, t))
            if g_used + len(t) > cap:
                skipped += 1
                continue
            g_used += len(t)
            keep.append((ts, kind, t))
    keep.sort(key=lambda i: i[0])
    lines = [head] + [f"- {_local_hm(ts)} {_WHO.get(kind, kind)}: {t}" for ts, kind, t in keep]
    if skipped:
        lines.append(f"- (…{skipped}건 생략)")
    return "\n".join(lines)


def render_raw(ex: Dict[str, Any], label: str, per_session: int = PER_SESSION_CHARS, total: int = TOTAL_CHARS) -> str:
    """추출 결과 → 요약 입력 텍스트. 프로젝트별로 묶고, 세션·전체 글자 상한을 지킨다(사람 글이 많은 세션 먼저)."""
    sessions = sorted(ex["sessions"], key=lambda x: -sum(1 for i in x["items"] if i[1] != "reply"))
    by_proj: Dict[str, List[str]] = {}
    used, omitted = 0, 0
    for sess in sessions:
        block = _session_block(sess, per_session)
        if used + len(block) > total:
            omitted += 1
            continue
        used += len(block)
        by_proj.setdefault(sess["project"], []).append(block)
    parts = [f"# {label} 원본 추림 (세션 {len(sessions)}개)"]
    for proj, blocks in by_proj.items():
        parts.append(f"## {proj}")
        parts += blocks
        commits = ex["commits"].get(proj)
        if commits:
            parts.append("커밋:\n" + "\n".join("- " + c for c in commits[:GIT_MAX]))
    if omitted:
        parts.append(f"(…세션 {omitted}개는 글자 상한으로 생략)")
    return "\n".join(parts) + "\n"


def corrections_raw(ex: Dict[str, Any]) -> Tuple[str, int]:
    """질책 표현이 든 형의 글(디스코드·터미널)만 — (텍스트, 건수). 같은 글은 한 번만."""
    seen = set()
    rows: List[Tuple[str, str]] = []
    for sess in ex["sessions"]:
        for ts, kind, text in sess["items"]:
            if kind not in ("discord", "term") or not any(m in text for m in CORRECTION_MARKERS):
                continue
            key = " ".join(text.split())
            if key in seen:
                continue
            seen.add(key)
            rows.append((ts, f"- [{_local_hm(ts)} {sess['project']}] {_clip(text, HUMAN_MSG_CHARS)}"))
    rows.sort()
    out, used = [], 0
    for _, r in rows:
        if used + len(r) > CORRECTIONS_CHARS:
            break
        out.append(r)
        used += len(r)
    return "\n".join(out) + ("\n" if out else ""), len(rows)


# ── 요약기 ──────────────────────────────────────────────────

# 형 말투 — 요약기가 오독한 적 있는 말(2026-12-07: "애들 윈도우도 활용"을 아이들로 읽어 틀린 메모리 후보를 냄)
GLOSSARY = ("말뜻: '형'은 이 컴퓨터 주인(지시하는 사람)이다. '애들'·'쟤'·'얘'는 에이전트(방·서브에이전트)를 가리킨다 — 사람 아이가 아니다. "
            "'방'은 Discord 채널마다 붙은 에이전트 세션이다.\n")
DAILY_PROMPT = (
    "아래는 {label} 하루 동안 모든 방의 대화에서 스크립트로 추린 원본이다. 업무일지 한 장을 한국어로 써라.\n"
    "형식: 맨 위에 '## 3줄 요약'(정확히 3줄). 이어서 프로젝트마다 '## <프로젝트>' 아래에 "
    "'- 한 일', '- 형이 정한 것'(형 원문을 짧게 인용), '- 커밋', '- 막힌 것' — 해당 없는 항목은 생략.\n"
    "원문에 없는 내용은 지어내지 마라. 도구를 쓰지 말고 완성된 글만 출력해라.\n" + GLOSSARY + "\n---\n")
CORRECTIONS_PROMPT = (
    "아래는 최근 {label} 동안 형이 에이전트에게 한 말 중 질책·반복 지적 표현이 든 것만 모은 원본이다.\n"
    "같은 지적끼리 묶어서 한국어로 정리해라. 맨 위에 횟수가 많은 순으로 `TOP: <횟수>회 · <지적 한 줄>` 줄을 5개 이하로 쓰고, "
    "그 아래에 묶음마다 '## 지적 한 줄' + 횟수 + 대표 원문 한두 개 + '재발을 막을 훅/규칙 후보'를 써라.\n"
    "원문에 없는 건 지어내지 마라. 도구를 쓰지 말고 완성된 글만 출력해라.\n" + GLOSSARY + "\n---\n")


_LAST: Dict[str, str] = {"fail": ""}     # 마지막 요약 실패 이유 — auto_tick 이 데몬 로그에 싣는다


def summarize(prompt: str, data: str) -> Optional[str]:
    """요약기를 전용 cwd·새 프로세스 그룹에서 돌려 stdout 을 돌려준다. 실패(없음·시간 초과·0 아닌 종료·빈 출력)는 None + _LAST['fail'] 에 이유."""
    _LAST["fail"] = ""
    cmd = os.environ.get("MARINA_WORKLOG_SUMMARIZER")
    argv = shlex.split(cmd) if cmd else [_bin("claude"), "-p", "--model", "haiku", "--no-session-persistence", "--tools", ""]
    if not argv:
        _LAST["fail"] = "요약기 명령이 비었다"
        return None
    env = {k: v for k, v in os.environ.items()
           if k != "CLAUDECODE" and k != "DISCORD_STATE_DIR"
           and not (k.startswith(ENV_DROP_PREFIX) and k not in ENV_KEEP)}
    try:
        _private_dir(run_dir())
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(run_dir()),
                                env=env, text=True, start_new_session=True)
    except (OSError, ValueError) as exc:
        _LAST["fail"] = f"실행 실패: {exc}"
        return None
    try:
        stdout, stderr = proc.communicate(prompt + data, timeout=SUMMARY_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)       # 요약기가 띄운 자식까지
        except OSError:
            pass
        proc.communicate()
        _LAST["fail"] = f"시간 초과 {SUMMARY_TIMEOUT_S}s"
        return None
    except (OSError, ValueError) as exc:
        _LAST["fail"] = f"입출력 실패: {exc}"
        return None
    out = (stdout or "").strip()
    if proc.returncode == 0 and out:
        return out
    _LAST["fail"] = f"종료 코드 {proc.returncode} · stderr: {' '.join((stderr or '').split())[:300]}"
    return None


# ── 저장 ────────────────────────────────────────────────────

def _private_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)
    for d in (work_dir(), p):
        os.chmod(d, 0o700)


def _write_private(path: Path, text: str) -> None:
    _private_dir(work_dir())
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _day_bounds(day: date) -> Tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day)
    return start, start + timedelta(days=1)


def run_daily(day: date, dry_run: bool = False) -> str:
    start, end = _day_bounds(day)
    ex = collect(start, end)
    raw = render_raw(ex, day.isoformat())
    if dry_run:
        return raw
    path = work_dir() / f"{day.isoformat()}.md"
    if not ex["sessions"]:
        _write_private(path, f"# 업무일지 {day.isoformat()}\n\n기록 없음.\n")
        return str(path)
    summary = summarize(DAILY_PROMPT.format(label=day.isoformat()), raw)
    if summary:
        _write_private(path, f"# 업무일지 {day.isoformat()}\n\n{summary}\n")
    else:
        _write_private(path, f"# 업무일지 {day.isoformat()} (요약 실패 — 추린 원문)\n\n{raw}")
    return str(path)


def run_corrections(today: date, days: int = 7, dry_run: bool = False) -> Tuple[str, str]:
    """today 0시까지 지난 days 일. (파일 경로 또는 dry-run 원문, 요약 텍스트 — 실패·없음이면 '')."""
    end = datetime(today.year, today.month, today.day)
    ex = collect(end - timedelta(days=days), end, kinds=("discord", "term"))
    raw, n = corrections_raw(ex)
    if dry_run:
        return raw, ""
    path = work_dir() / f"corrections-{today.isoformat()}.md"
    label = f"{days}일"
    if not n:
        _write_private(path, f"# 반복 지적 {today.isoformat()}\n\n지난 {label} 질책 표현이 든 글 없음.\n")
        return str(path), ""
    summary = summarize(CORRECTIONS_PROMPT.format(label=label), raw)
    if summary:
        _write_private(path, f"# 반복 지적 {today.isoformat()} (지난 {label}, 원문 {n}건)\n\n{summary}\n")
    else:
        _write_private(path, f"# 반복 지적 {today.isoformat()} (요약 실패 — 추린 원문 {n}건)\n\n{raw}")
    return str(path), summary or ""


def top_lines(summary: str, n: int = TOP_N) -> List[str]:
    return [ln.split("TOP:", 1)[1].strip() for ln in summary.splitlines() if ln.startswith("TOP:")][:n]


# ── Discord 알림 — runtime 모듈은 discord 모듈을 import 하지 않는다(경계): `marina session` CLI 로만 ──

def _notify(text: str) -> None:
    entry = Path(__file__).resolve().parent / "marina-entrypoint.sh"
    try:
        room = str(load_config().get("room") or "")       # 비면 알림을 안 보낸다
        if room:
            subprocess.run([str(entry), "session", "room-send", room, text], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


# ── 데몬 틱 ─────────────────────────────────────────────────

def _load_state() -> Dict[str, Any]:
    try:
        d = json.loads(state_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    p = state_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def auto_tick(now: Optional[datetime] = None, primary: bool = False) -> str:
    """데몬 루프 한 틱. 예외를 밖으로 안 낸다. **옵트인**: config.json enabled 가 true 여야 한다.
    하루 한 번 보장: 실행 **전에** `<종류>_tried` 를 저장한다 — 실패·중간 종료여도 그날은 다시 안 돈다."""
    if os.environ.get("MARINA_WORKLOG") == "0" or load_config().get("enabled") is not True:
        return "skipped:off"
    if not primary:
        return "skipped:not-primary"
    now = now or datetime.now()
    if now.hour < START_HOUR:
        return "skipped:early"
    try:
        today = now.date()
        state = _load_state()
        ran: List[str] = []
        target = (today - timedelta(days=1)).isoformat()
        if state.get("daily_tried") != target:
            state["daily_tried"] = target
            _save_state(state)
            _LAST["fail"] = ""
            run_daily(today - timedelta(days=1))
            ran.append("daily" + (f"(요약 실패: {_LAST['fail']})" if _LAST["fail"] else ""))
        if today.weekday() == 0 and state.get("corrections_tried") != today.isoformat():
            state["corrections_tried"] = today.isoformat()
            _save_state(state)
            _LAST["fail"] = ""
            path, summary = run_corrections(today)
            ran.append("corrections" + (f"(요약 실패: {_LAST['fail']})" if _LAST["fail"] else ""))
            top = top_lines(summary)
            if top:
                _notify("📋 이번 주 형이 반복한 지적 — 훅·규칙 후보\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(top)) + f"\n{path}")
        return "ran:" + "+".join(ran) if ran else "skipped:not-due"
    except Exception as exc:
        return f"failed:{exc}"


USAGE = ("usage: marina worklog daily [--date YYYY-MM-DD] [--dry-run]    (기본 어제)\n"
         "       marina worklog corrections [--days 7] [--dry-run]       (오늘 0시까지 지난 N일)")


def main(argv: List[str]) -> int:
    if not argv or argv[0] not in ("daily", "corrections"):
        print(USAGE, file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    dry, date_arg, days = False, None, 7
    try:
        while rest:
            a = rest.pop(0)
            if a == "--dry-run":
                dry = True
            elif a == "--date" and cmd == "daily":
                date_arg = date.fromisoformat(rest.pop(0))
            elif a == "--days" and cmd == "corrections":
                days = int(rest.pop(0))
            else:
                raise ValueError(a)
    except (ValueError, IndexError):
        print(USAGE, file=sys.stderr)
        return 2
    if cmd == "daily":
        out = run_daily(date_arg or (date.today() - timedelta(days=1)), dry_run=dry)
    else:
        out, _ = run_corrections(date.today(), days=days, dry_run=dry)
    print(out, end="" if out.endswith("\n") else "\n")
    if dry:
        print(f"dry-run: {len(out)}자", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
