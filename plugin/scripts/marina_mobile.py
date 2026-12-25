"""Mobile control surface: token-protected, minimal phone UI for sending prompts."""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from marina_registry import discover_all_roots
from marina_rooms import build_room, finalize_room, room_has_changes, room_own_changes
from marina_agent_events import latest_agent_event
from marina_sessions import (
    _live_agent_cwds,
    _live_agent_tids,
    _native_agent_status,
    _root_has_live_agent,
    agent_runtime_settings,
    agent_transcript_path,
    agent_usage_from_path,
    AGENTS_MAX_PER_ROOT,
    agents_payload,
    claude_model_catalog,
    resolve_session_liveness,
    safe_root,
    worktree_info,
    worktree_labels,
)
from marina_login import api_retry, extract_login_url, login_stage
from marina_paths import write_meta
from marina_state import MARINA_HOME, MOBILE_UPLOADS_DIR, PORT
from marina_term import (_agent_cli, _project_lean, _project_profile,
                         term_await_redraw, term_input, term_kill, term_list,
                         term_open, term_output_mark, term_tail)


TOKEN_FILE = MARINA_HOME / "mobile-token"
CLAUDE_HOME = Path(os.environ.get("CLAUDE_HOME", str(Path.home() / ".claude")))
CODEX_USER_HOME = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
AGENTS_HOME = Path(os.environ.get("AGENTS_HOME", str(Path.home() / ".agents")))
PENDING_SETTINGS_FILE = MARINA_HOME / "mobile-pending-agent-settings.json"
# 라이브로 먹인 설정의 기억. current 는 트랜스크립트의 마지막 assistant 행에서 읽는데, /model 을
# 쳐도 다음 응답 전엔 새 행이 없다 — 그 공백 동안 화면이 옛 모델로 되돌아가 "안 먹었다"로 보인다.
APPLIED_SETTINGS_FILE = MARINA_HOME / "mobile-applied-agent-settings.json"
CODEX_MODELS_FILE = CODEX_USER_HOME / "models_cache.json"
_SESSION_SETTINGS_LOCK = threading.Lock()
_AGENT_SEND_LOCK = threading.Lock()
AGENT_INPUT_SETTLE_S = 0.16
# 인수인계(takeover): SIGTERM 후 이만큼 기다렸다가 안 죽으면 SIGKILL.
TAKEOVER_TIMEOUT_S = float(os.environ.get("MARINA_TAKEOVER_TIMEOUT_S", "3"))
_SERVER_INSTANCE = secrets.token_hex(8)   # 프로세스마다 새 값 — 데몬 재시작 감지용(모바일이 바뀌면 자동 새로고침)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _session_settings_key(root: Path, source: str, sid: str) -> str:
    return f"{root.resolve()}\n{source}\n{sid}"


def mobile_pending_session_settings(root: Path, source: str, sid: str) -> dict[str, str]:
    raw = _read_json(PENDING_SETTINGS_FILE).get(_session_settings_key(root, source, sid))
    if not isinstance(raw, dict):
        return {"model": "", "effort": ""}
    return {"model": str(raw.get("model") or ""), "effort": str(raw.get("effort") or "")}


def _settings_file_update(path: Path, key: str, value: Any) -> None:
    """키 하나짜리 JSON 파일의 원자적 갱신 — value=None 이면 삭제.

    pending/applied 세션 설정과 방 아카이브가 같이 쓴다(값은 dict 든 숫자든 상관없다).
    직접 write 하지 않는 이유: 임시파일 → chmod 0600 → replace 를 락 안에서 해야 동시에
    두 요청이 들어와도 파일이 반쪽으로 남지 않는다."""
    with _SESSION_SETTINGS_LOCK:
        payload = _read_json(path)
        if value is None:
            if key not in payload:
                return
            payload.pop(key, None)
        else:
            payload[key] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def _persist_pending_session_settings(root: Path, source: str, sid: str,
                                      value: dict[str, str]) -> None:
    _settings_file_update(PENDING_SETTINGS_FILE, _session_settings_key(root, source, sid), value)


def _diff_against_current(root: Path, source: str, sid: str,
                          value: dict[str, str]) -> dict[str, str]:
    """이미 현재값과 같은 항목은 지운다 — **바꾼 것만** 슬래시로 친다(형: "바꾼것만 보고 바로
    적용돼야"). 모델만 바꿨는데 강도까지 다시 치면 느리고, 예약 배지도 안 바꾼 항목까지 물고
    늘어진다. 현재값을 모르면(빈 문자열) 지우지 않는다 — 모르는 것과 같은 것은 다르다."""
    current = mobile_current_session_settings(root, source, sid)
    return {key: ("" if value[key] and value[key] == current.get(key) else value[key])
            for key in ("model", "effort")}


def mobile_update_session_settings(body: dict[str, Any]) -> dict[str, str]:
    root = safe_root(str(body.get("root") or ""))
    source = str(body.get("source") or "")
    sid = str(body.get("sid") or "")
    value = {"model": str(body.get("model") or ""), "effort": str(body.get("effort") or "")}
    _agent_cli(source, sid, model=value["model"], effort=value["effort"])
    with _AGENT_SEND_LOCK:
        wanted = _diff_against_current(root, source, sid, value)
        if not (wanted["model"] or wanted["effort"]):
            _clear_pending_session_settings(root, source, sid)   # 이미 그 값 — 남은 예약도 무의미
            return {**value, "applyMode": "live"}
        tid = _live_agent_tid(root, source, sid)
        try:
            if _apply_live_agent_settings(root, source, sid, tid, wanted["model"], wanted["effort"]):
                _clear_pending_session_settings(root, source, sid)
                return {**value, "applyMode": "live"}
        except (OSError, ValueError):
            pass
        # 왜 미뤘는지까지 말해야 한다. 살아있는 세션에 "다음 Marina 연결에 적용합니다"라고만 하면
        # 그 '다음'이 언제인지 알 수 없고, 실제로 오지 않을 수도 있다.
        # unverified = 쳤는데 트랜스크립트에 실행 행이 안 보였다 — 드레이너가 유휴 때 재시도한다.
        if not tid:
            reason = "detached"
        elif _native_agent_active(root, source, sid):
            reason = "busy"
        else:
            reason = "unverified"
        _persist_pending_session_settings(
            root, source, sid, {**wanted, "attempts": 1} if reason == "unverified" else wanted)
    return {**value, "applyMode": "pending", "pendingReason": reason}


def _clear_pending_session_settings(root: Path, source: str, sid: str) -> None:
    _settings_file_update(PENDING_SETTINGS_FILE, _session_settings_key(root, source, sid), None)


def _record_applied_session_settings(root: Path, source: str, sid: str,
                                     model: str, effort: str) -> None:
    """라이브 적용 성공을 기억한다 — 트랜스크립트가 따라잡을 때까지 current 를 이 값으로 보인다.

    base = 적용 시점의 트랜스크립트 값. 다음 턴이 기록되면(어느 모델이든) current 가 base 에서
    벗어나고, 그 순간부터는 트랜스크립트가 진실이다(기록은 지운다). CLI 에서 직접 바꾼 경우도
    같은 규칙으로 자연히 트랜스크립트가 이긴다."""
    base = agent_runtime_settings(root, source, sid)
    _settings_file_update(APPLIED_SETTINGS_FILE, _session_settings_key(root, source, sid), {
        "model": model, "effort": effort,
        "baseModel": base["model"], "baseEffort": base["effort"], "ts": time.time(),
    })


def mobile_current_session_settings(root: Path, source: str, sid: str) -> dict[str, str]:
    """화면의 '현재 모델·강도'. 트랜스크립트 값 위에, 방금 라이브로 먹인 값을 덮는다."""
    current = agent_runtime_settings(root, source, sid)
    key = _session_settings_key(root, source, sid)
    record = _read_json(APPLIED_SETTINGS_FILE).get(key)
    if not isinstance(record, dict):
        return current
    caught_up = current != {"model": str(record.get("baseModel") or ""),
                            "effort": str(record.get("baseEffort") or "")}
    if caught_up:
        _settings_file_update(APPLIED_SETTINGS_FILE, key, None)
        return current
    return {"model": str(record.get("model") or "") or current["model"],
            "effort": str(record.get("effort") or "") or current["effort"]}


def mobile_agent_options() -> dict[str, Any]:
    codex_models: list[dict[str, Any]] = []
    for item in (_read_json(CODEX_MODELS_FILE).get("models") or []):
        if not isinstance(item, dict):
            continue
        value = str(item.get("slug") or "")
        if not value:
            continue
        efforts = [
            str(level.get("effort")) for level in (item.get("supported_reasoning_levels") or [])
            if isinstance(level, dict) and level.get("effort")
        ]
        codex_models.append({"value": value, "label": str(item.get("display_name") or value), "efforts": efforts})
    # Claude 는 codex 의 models_cache.json 같은 완전한 캐시가 없어 큐레이트 카탈로그로 드롭다운을 채운다
    # (marina_sessions.CLAUDE_MODEL_CATALOG — 컨텍스트 윈도우 폴백과 같은 출처). manualModel 로 "직접 입력"도 유지.
    # 모바일 표기 통일: 실모델은 "Claude Opus 4.8" 처럼 브랜드 포함(default 안내문구는 그대로). 데스크톱 카탈로그(CLAUDE_MODEL_CATALOG)는 불변.
    claude_models = [
        {"value": m["value"], "label": m["label"] if m["value"] == "default" else f"Claude {m['label']}"}
        for m in claude_model_catalog()
    ]
    return {
        "codex": {"models": codex_models, "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"], "manualModel": True},
        "claude": {"models": claude_models, "efforts": ["low", "medium", "high", "xhigh", "max"], "manualModel": True},
    }


def _definition(path: Path) -> tuple[str, str]:
    try:
        raw = path.read_text(encoding="utf-8")[:16_384]
    except OSError:
        return "", ""
    data: dict[str, Any] = {}
    if path.suffix == ".toml":
        for match in re.finditer(r'(?m)^(name|description)\s*=\s*(["\'])(.*?)\2\s*$', raw):
            data[match.group(1)] = match.group(3)
    elif raw.startswith("---"):
        for line in raw.splitlines()[1:]:
            if line.strip() == "---":
                break
            match = re.match(r"^(name|description):\s*(.*?)\s*$", line)
            if match:
                data[match.group(1)] = match.group(2).strip("'\"")
    fallback = path.parent.name if path.name == "SKILL.md" else path.stem
    return str(data.get("name") or fallback), str(data.get("description") or "")


def _catalog_item(path: Path, insert_prefix: str, scope: str = "") -> dict[str, str] | None:
    name, description = _definition(path)
    if not name:
        return None
    scoped = f"{scope}:{name}" if scope else name
    return {"name": scoped, "insert": f"{insert_prefix}{scoped}" if insert_prefix else "", "description": description}


def _dedupe_catalog(items: list[dict[str, str]]) -> list[dict[str, str]]:
    deduped: dict[str, dict[str, str]] = {}
    for item in items:
        key = item.get("insert") or item.get("name") or ""
        if key and key not in deduped:
            deduped[key] = item
    return sorted(deduped.values(), key=lambda item: item.get("name", "").lower())


def _claude_plugin_roots(root: Path) -> list[tuple[str, Path]]:
    enabled_state: dict[str, bool] = {}
    for settings_path in (CLAUDE_HOME / "settings.json", root / ".claude" / "settings.json", root / ".claude" / "settings.local.json"):
        settings = _read_json(settings_path)
        for name, value in (settings.get("enabledPlugins") or {}).items():
            if isinstance(value, bool):
                enabled_state[str(name)] = value
    enabled = {name for name, value in enabled_state.items() if value}
    installed = (_read_json(CLAUDE_HOME / "plugins" / "installed_plugins.json").get("plugins") or {})
    roots: list[tuple[str, Path]] = []
    for key in sorted(enabled):
        records = installed.get(key) if isinstance(installed, dict) else None
        if not isinstance(records, list) or not records:
            continue
        path = Path(str((records[-1] or {}).get("installPath") or ""))
        if path.is_dir():
            roots.append((key.split("@", 1)[0], path))
    return roots


def _codex_plugin_roots() -> list[tuple[str, Path]]:
    try:
        config = (CODEX_USER_HOME / "config.toml").read_text(encoding="utf-8")
    except OSError:
        config = ""
    roots: list[tuple[str, Path]] = []
    sections = re.finditer(r'(?ms)^\[plugins\."([^"]+)"\]\s*(.*?)(?=^\[|\Z)', config)
    for section in sections:
        key, body = section.group(1), section.group(2)
        if not re.search(r"(?m)^enabled\s*=\s*true\s*$", body):
            continue
        name, _, marketplace = str(key).partition("@")
        base = CODEX_USER_HOME / "plugins" / "cache" / marketplace / name
        versions = [path for path in base.iterdir() if path.is_dir()] if base.is_dir() else []
        if versions:
            roots.append((name, max(versions, key=lambda path: path.stat().st_mtime)))
    return roots


def _native_catalog(root: Path, source: str) -> dict[str, list[dict[str, str]]]:
    skills: list[dict[str, str]] = []
    agents: list[dict[str, str]] = []
    if source == "claude":
        for base in (CLAUDE_HOME, root / ".claude"):
            for path in base.glob("skills/*/SKILL.md"):
                item = _catalog_item(path, "/")
                if item:
                    skills.append(item)
            for path in base.glob("commands/*.md"):
                item = _catalog_item(path, "/")
                if item:
                    skills.append(item)
            for path in base.glob("agents/**/*.md"):
                item = _catalog_item(path, "@agent-")
                if item:
                    agents.append(item)
        for plugin, plugin_root in _claude_plugin_roots(root):
            for path in plugin_root.glob("skills/*/SKILL.md"):
                item = _catalog_item(path, "/", plugin)
                if item:
                    skills.append(item)
            for path in plugin_root.glob("commands/*.md"):
                item = _catalog_item(path, "/", plugin)
                if item:
                    skills.append(item)
            for path in plugin_root.glob("agents/**/*.md"):
                item = _catalog_item(path, "@agent-", plugin)
                if item:
                    agents.append(item)
    elif source == "codex":
        for base in (AGENTS_HOME, CODEX_USER_HOME, root / ".agents", root / ".codex"):
            for path in base.glob("skills/*/SKILL.md"):
                item = _catalog_item(path, "$")
                if item:
                    skills.append(item)
        for base in (CODEX_USER_HOME, root / ".codex"):
            for path in base.glob("agents/*.toml"):
                item = _catalog_item(path, "")
                if item:
                    agents.append(item)
        for plugin, plugin_root in _codex_plugin_roots():
            for path in plugin_root.glob("skills/*/SKILL.md"):
                item = _catalog_item(path, "$", plugin)
                if item:
                    skills.append(item)
    return {"skills": _dedupe_catalog(skills), "agents": _dedupe_catalog(agents)}


def mobile_catalog(root: Path, source: str, query: str = "") -> dict[str, Any]:
    if source not in ("claude", "codex"):
        raise ValueError("unknown source")
    query = query.strip().lower()[:120]
    files: list[dict[str, str]] = []
    if query:
        try:
            output = subprocess.check_output(
                ["git", "-C", str(root), "ls-files"], text=True, stderr=subprocess.DEVNULL, timeout=2,
            )
        except Exception:
            output = ""
        for name in output.splitlines():
            if query not in name.lower():
                continue
            files.append({"name": name, "insert": f"@{name}", "description": "file"})
            if len(files) >= 30:
                break
    return {**_native_catalog(root, source), "files": files}


def mobile_token() -> str:
    env = os.environ.get("MARINA_MOBILE_TOKEN", "").strip()
    if env:
        return env
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_mobile_token() -> str:
    token = mobile_token()
    if token:
        return token
    MARINA_HOME.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    try:
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass
    return token


def rotate_mobile_token() -> str:
    MARINA_HOME.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    try:
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass
    return token


def disable_mobile_token() -> bool:
    try:
        TOKEN_FILE.unlink()
        return True
    except FileNotFoundError:
        return False


def mobile_url(host: str = "") -> str:
    token = ensure_mobile_token()
    host = (host or os.environ.get("MARINA_MOBILE_HOST") or os.environ.get("MARINA_CONTROL_HOST") or "localhost").strip()
    if "://" in host:
        base = host.rstrip("/")
    else:
        port = os.environ.get("MARINA_CONTROL_PORT") or str(PORT)
        base = f"http://{host}:{port}"
    return f"{base}/mobile?token={urllib.parse.quote(token)}"


def mobile_access_status(
    remote_status: dict[str, Any],
    control_host: str,
    control_port: int,
    auth_enabled: bool = False,
) -> dict[str, Any]:
    token = mobile_token()
    remote_url = str(remote_status.get("url") or "").rstrip("/")
    host = str(control_host or "localhost").strip()
    port = int(control_port)
    network_bind = host in ("0.0.0.0", "::", "") or host not in ("localhost", "127.0.0.1", "::1")
    transport = "local"
    if remote_url:
        base = remote_url
        transport = str(remote_status.get("mode") or "tailscale")
    else:
        ips = remote_status.get("ips") if isinstance(remote_status.get("ips"), list) else []
        ip = next((str(value) for value in ips if value and ":" not in str(value)), "")
        if network_bind and bool(remote_status.get("online")) and ip:
            base = f"http://{ip}:{port}"
            transport = "tailscale-ip"
        else:
            display_host = "localhost" if host in ("0.0.0.0", "::", "") else host
            if ":" in display_host and not display_host.startswith("["):
                display_host = f"[{display_host}]"
            base = f"http://{display_host}:{port}"
            if network_bind:
                transport = "network"
    address = base + "/mobile"
    login_url = address
    if token and not auth_enabled:
        login_url += "?token=" + urllib.parse.quote(token)
    reachable = bool(remote_url or (network_bind and transport != "local"))
    return {
        "enabled": bool(auth_enabled or token),
        "tokenEnabled": bool(token),
        "authEnabled": bool(auth_enabled),
        "address": address,
        "loginUrl": login_url if auth_enabled or token else "",
        "reachable": reachable,
        "transport": transport,
        "tailscaleInstalled": bool(remote_status.get("installed")),
        "tailscaleOnline": bool(remote_status.get("online")),
    }


def request_mobile_token(handler: Any, parsed: urllib.parse.ParseResult) -> str:
    header = handler.headers.get("x-marina-mobile-token", "").strip()
    if header:
        return header
    auth = handler.headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    query = urllib.parse.parse_qs(parsed.query)
    return (query.get("token", [""])[0] or "").strip()


def mobile_request_ok(handler: Any, parsed: urllib.parse.ParseResult) -> bool:
    expected = mobile_token()
    supplied = request_mobile_token(handler, parsed)
    return bool(expected and supplied and hmac.compare_digest(expected, supplied))


AGENT_QUESTIONS_DIR = MARINA_HOME / "agent-questions"
# 질문 파일은 PostToolUse(답함)·UserPromptSubmit·Stop(중단) 때 훅이 지운다 — 그게 정상 경로다.
# 이 상한은 그 신호가 **영영 안 오는 경우**(세션이 죽었다)를 위한 안전장치다.
# 나이만 보고 내리면 안 된다: 형이 15분 안에 폰을 못 보면 살아 있는 질문이 사라지고, 터미널엔
# 그대로 떠 있다(2026-08-18 형 지적: "ask UI 아예 안뜨고 터미널 가야 보였거든").
# 그래서 **세션이 살아 있으면 상한을 적용하지 않는다** — 살아 있다면 그 질문은 여전히 형을
# 기다리는 중이다.
_QUESTION_STALE_S = 900


def _question_state_token(sid: str) -> str:
    """pending AskUserQuestion 상태파일의 식별 토큰(없으면 "").

    답이 실제로 먹혔는지 판정하는 유일한 서버측 진실이다 — PostToolUse 훅이 답변 완료 때 파일을
    지우므로, 토큰이 바뀌거나 사라지면 그 질문은 끝난 것이다. PTY 에 키를 쓰는 건 무조건 성공하니까
    (200) 이 확인이 없으면 "안 갔는데 갔다고 하는" 상태를 구분할 수가 없다."""
    if not sid:
        return ""
    try:
        data = json.loads((AGENT_QUESTIONS_DIR / f"claude-{sid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return f"{data.get('toolUseId') or ''}:{data.get('ts') or ''}"


def mobile_pending_question(source: str, sid: str) -> dict[str, Any] | None:
    # PreToolUse 훅(marina_question.py)이 기록한 pending AskUserQuestion 을 읽는다.
    # 트랜스크립트엔 답 전까지 질문이 없으므로, pending 창 동안 카드를 그리는 유일한 라이브 소스.
    if source != "claude" or not sid:
        return None
    try:
        data = json.loads((AGENT_QUESTIONS_DIR / f"claude-{sid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    questions = data.get("questions")
    if not isinstance(questions, list) or not questions:
        return None
    나이 = time.time() - float(data.get("ts") or 0)
    if 나이 > _QUESTION_STALE_S and not _agent_proc_lookup("claude", sid):
        # 상한을 넘겼고 그 세션도 살아 있지 않다 = 답할 상대가 없는 카드. 눌러봐야 아무 일도
        # 안 나므로 내린다. 반대로 살아 있으면 몇 시간이 지나도 보여준다.
        return None
    return {"questions": questions, "toolUseId": str(data.get("toolUseId") or ""),
            "token": f"{data.get('toolUseId') or ''}:{data.get('ts') or ''}"}


def _agent_proc_lookup(source: str, sid: str) -> dict[str, Any] | None:
    """그 세션이 지금 살아 있나(등록 기록 기준). 모르면 None.

    함수로 감싼 이유는 둘이다: import 실패에도 질문 카드가 죽지 않게, 그리고 테스트가
    살아있음/죽음을 갈아끼울 수 있게."""
    try:
        import marina_agent_procs

        return marina_agent_procs.lookup(source, sid)
    except Exception:
        return None


PINS_FILE = MARINA_HOME / "pinned-worktrees.json"


def mobile_pins() -> list[str]:
    """고정한 워크트리 목록. **서버 저장** — 폰에서 꽂은 핀이 웹에도 보여야 "다시 찾아가기"가 된다.
    핀은 워크트리에만 붙인다(세션은 7일 미활동이면 목록에서 사라져 대상이 증발한다)."""
    try:
        data = json.loads(PINS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    roots = data.get("roots") if isinstance(data, dict) else None
    if not isinstance(roots, list):
        return []
    return [str(item) for item in roots if isinstance(item, str) and item.strip()]


def mobile_set_pin(body: dict[str, Any]) -> dict[str, Any]:
    root = safe_root(str(body.get("root", "")))     # 등록된 워크트리만 — 임의 경로 저장 금지
    pinned = bool(body.get("pinned"))
    key = str(root.resolve())
    roots = [item for item in mobile_pins() if item != key and item != str(root)]
    if pinned:
        roots.insert(0, key)
    PINS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PINS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"roots": roots}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PINS_FILE)
    return {"ok": True, "roots": roots}


_ROOM_LOG_SEEN: set[str] = set()


def _room_log_once(message: str) -> None:
    """방 조립 실패를 **처음 한 번만** 남긴다.

    방 조립은 폴마다 워크트리 수만큼 돈다 — 매번 찍으면 로그가 못 쓰게 되고, 아예 안 찍으면
    방이 영영 안 보이는데 이유를 알 수 없다."""
    if message in _ROOM_LOG_SEEN:
        return
    _ROOM_LOG_SEEN.add(message)
    print(f"[marina] 방 조립 실패: {message}", file=sys.stderr, flush=True)


# 아카이브 = 방을 접어둔다(스펙 §7). 모바일의 '숨김'을 여기로 흡수한다 — 비슷한 개념 둘을
# 따로 둘 이유가 없고, 숨김은 세션 키 단위라 "방이 단위"라는 원칙과 어긋난다.
ARCHIVE_FILE = MARINA_HOME / "archived-rooms.json"


def room_archive() -> dict[str, dict[str, Any]]:
    """접어둔 방들 — 워크트리 경로 → {at: 접은 시각, status: 접을 때 상태}.

    옛 형식(숫자만)도 읽는다 — 형이 이미 접어둔 방이 배포 한 번에 다 펴지면 안 된다."""
    out: dict[str, dict[str, Any]] = {}
    for key, value in _read_json(ARCHIVE_FILE).items():
        if isinstance(value, (int, float)):
            out[str(key)] = {"at": float(value), "mark": None}
        elif isinstance(value, dict) and isinstance(value.get("at"), (int, float)):
            mark = value.get("mark")
            out[str(key)] = {"at": float(value["at"]),
                             "mark": None if mark is None else str(mark)}
    return out


def _archive_entry(root: Path, archive: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """저장 키와 조회 키의 모양이 달라도 찾는다.

    저장은 safe_root() 가 resolve 한 경로, 조회는 discover_all_roots() 가 준 원본 경로다.
    지금은 우연히 같지만 프로젝트가 심볼릭 링크 아래로 하나만 들어와도 갈라진다 —
    그러면 접기 버튼이 200 OK 를 받고 파일에도 써지는데 방은 안 접힌다(핀 저장은 이미
    같은 함정을 알고 두 모양을 다 본다)."""
    return archive.get(str(root)) or archive.get(str(Path(root).resolve()))


# 접어둔 방을 도로 펴는 상태 — **형을 부르는 것들만**이다.
# 작업중·대기는 여기 없다: 접는 순간에도 에이전트는 계속 움직여 lastAt 이 갱신되므로,
# '활동이 있으면 편다'로 두면 작업 중인 방은 접자마자 튀어나온다(버튼이 고장 나 보인다).
# "접어둠"은 지금 안 본다는 뜻이지 멈추라는 뜻이 아니다.
_ROOM_ATTENTION = ("응답필요", "문제")
# 완료도 "접어둔 뒤에 그렇게 됐다면" 보여준다 — 접어둘 때 이미 완료였다면 그대로 접힌 채다.
_ROOM_ATTENTION_OR_DONE = _ROOM_ATTENTION + ("완료",)


def room_unarchives(root: Path, archive: dict[str, dict[str, Any]], status: str = "",
                    mark: str = "") -> bool:
    """접어둔 방을 지금 펴야 하나 — **접을 때와 상태가 달라져 형을 부르면** 편다.

    활동 시각(lastAt)을 안 보는 이유가 핵심이다. 시각은 세션 파일의 mtime 인데, 답을
    기다리는 AskUserQuestion 은 **트랜스크립트에 안 써진다**(그래서 PreToolUse 훅으로
    따로 잡는다). 시각으로 관문을 만들면 질문이 떠도 통과를 못 하고, 형은 방이 안 보여서
    답을 못 하고, 답을 안 해서 시각이 안 움직이는 **교착**이 된다.

    상태 문자열이 아니라 **부르는 내용(mark)**을 비교한다. 상태만 보면 "질문 뜬 방을 접었는데
    더 급한 걸 새로 묻는" 경우가 통째로 사라진다 — 상태는 여전히 응답필요라 영영 안 펴진다.
    접기의 취지가 정확히 반대로 작동하는 셈이다.

    접을 때와 같은 내용이면 접힌 채다 — 완료인 채로 치운 방을 파일이 한 번 갱신됐다고 다시
    들이밀면 접기가 무의미하다.

    판정이 서면 호출자가 기록을 **지운다**(끈적한 복귀). 그래야 질문이 15분 뒤 만료돼 상태가
    내려가도 방이 슬그머니 다시 접히지 않는다 — 형이 못 본 채로 잃는 게 최악이다."""
    entry = _archive_entry(root, archive)
    if entry is None:
        return False
    text = str(status)
    if text not in _ROOM_ATTENTION_OR_DONE:
        return False
    if entry["mark"] is None:
        # 접을 때 무엇이었는지 못 적었다(옛 기록이거나 계산 실패). 그때는 **부르는 것만** 편다 —
        # 완료까지 펴면 "접었는데 바로 튀어나온다"가 된다.
        return text in _ROOM_ATTENTION
    return str(mark) != entry["mark"]


def is_source_root(root: Path) -> bool:
    """원본(main) 체크아웃인가 — 지울 수 없는 자리다."""
    try:
        from marina_registry import is_source_checkout, project_for

        project = project_for(root)
        return bool((project and project["root"].resolve() == root.resolve()) or is_source_checkout(root))
    except Exception:
        return True     # 모르면 못 지우는 쪽으로 — 되돌릴 수 없는 동작이다


def canonical_room_agents(root: Path, refresh: bool = False,
                          hide: set[str] | None = None) -> list[dict[str, Any]]:
    """**기준 방**을 이루는 세션들 — 방의 상태·지문은 언제나 이 집합으로 정한다.

    정의를 한 곳에 못 박는 이유: 방 상태를 재는 자리가 둘(목록 조립, 접을 때 기록)인데 서로
    다른 조건으로 재는 실수가 반복됐다. 한쪽은 숨김을 빼고 한쪽은 안 뺐고, 그다음엔 한쪽만
    '7일 넘은 세션까지'를 봤다. 그때마다 증상은 같다 — 접기 버튼이 안 먹는다.

    기준은 **전체보기 아님 + 숨김 제외**다. 전체보기는 더 보여주기만 할 뿐, 무엇이 형을
    부르는지를 바꾸지 않는다."""
    hidden = set(mobile_hidden()) if hide is None else hide
    # 지운 대화는 **기준에서도** 뺀다. 여기 남으면 방 상태·접기 지문이 지운 것에 끌려가고,
    # 전체보기 경로가 이 함수를 다시 부르기 때문에 지운 대화가 탭으로 되살아난다(실측 지적).
    gone = set(forgotten_chats())
    return [item for item in agents_payload(root, refresh, False, limit=0)
            if f"{item.get('source')}:{item.get('sid')}" not in hidden
            and f"{item.get('source')}:{item.get('sid')}" not in gone]


def current_room_mark(root: Path) -> str | None:
    """이 워크트리가 **지금 무엇으로 형을 부르고 있나** — 접을 때 그걸 적어둬야 나중에
    "같은 것"과 "새로 온 것"을 구별한다.

    방 하나만 조립하므로 목록 전체를 만드는 것보다 훨씬 싸다(실측 warm 1ms). 숨김은 항상
    적용한다 — 목록 쪽 계산과 잣대가 같아야 전체보기에서 접은 방이 바로 펴지지 않는다.

    실패하면 None: "모른다"는 뜻이고, 그때는 부르는 상태(질문·실패)에만 펴진다 — 완료로 접은
    방이 바로 튀어나오는 쪽보다, 부르는 방이 한 번 더 보이는 쪽으로 틀린다."""
    try:
        agents = canonical_room_agents(root)
        # 목록(mobile_state)과 **같은 잣대** — 갈라지면 접은 방이 다음 폴에 펴진다.
        changed = (room_own_changes(root, agents)[0]
                   if any(str(a.get("status") or "") == "completed" for a in agents)
                   and room_has_changes(root) else False)
        return str(build_room(root, worktree_labels(root), agents, has_changes=changed,
                              questions=mobile_pending_question).get("mark") or "")
    except Exception:
        return None


def mobile_set_archived(body: dict[str, Any]) -> dict[str, Any]:
    """방을 접거나 편다. 펼 때는 기록을 지운다 — 남겨두면 왜 안 보이는지 알 수 없다.

    접을 때의 상태를 같이 적는다. "완료인 채로 접었다"와 "접어둔 뒤에 완료가 됐다"를
    구별해야 하기 때문이다(전자는 계속 접힌 채, 후자는 펴진다)."""
    root = safe_root(str(body.get("root") or ""))
    archived = bool(body.get("archived"))
    # 상태는 **서버가 직접 잰다.** 폰이 보낸 값을 믿으면 규칙 전체가 클라이언트 손에 넘어간다 —
    # 안 보내면 ""가 되어 완료로 접은 방이 다음 폴에 바로 펴지고, "완료"를 보내면 영원히
    # 안 펴지는 방을 만들 수 있다. 서버는 이 순간 그 방의 상태를 계산할 수 있다.
    value = {"at": time.time(), "mark": current_room_mark(root)} if archived else None
    _settings_file_update(ARCHIVE_FILE, str(root), value)
    return {"ok": True, "archived": archived, "root": str(root)}


_RELOGIN_STEP_TIMEOUT_S = 12.0     # 브라우저를 열어보고 URL 을 그리기까지 — 실측 5~8초


def mobile_relogin(body: dict[str, Any]) -> dict[str, Any]:
    """폰에서 클로드 로그인을 끝낸다.

    예전엔 로그인이 풀리면 맥에 가야만 했다 — 모바일에 터미널 화면이 없어서 CLI 가 띄우는
    로그인 URL 을 볼 방법이 아예 없었기 때문이다. 여기서 그 화면을 대신 읽어 URL 만 건네주면,
    형은 폰에서 링크를 열고 받은 코드를 입력창에 붙여넣으면 된다.

    step="start" → /login 을 치고 방식을 고른 뒤 URL 을 돌려준다.
    step="code"  → 형이 받은 코드를 그 화면에 넣는다.

    **화면을 보고 넘어간다**(고정 sleep 이 아니라) — 느린 화면에서 어긋나면 엉뚱한 키가
    엉뚱한 자리에 들어간다. 질문 응답 경로에서 같은 실수를 이미 했다."""
    root = safe_root(str(body.get("root") or ""))
    source = str(body.get("source") or "claude")
    sid = str(body.get("sid") or "")
    step = str(body.get("step") or "start")
    if source != "claude":
        raise ValueError("클로드 세션만 지원해요")
    tid = _live_agent_tid(root, source, sid)
    if not tid:
        # 마리나가 쥔 PTY 가 없으면 화면을 못 읽는다 — 손으로 띄운 세션이 그렇다.
        raise ValueError("이 대화는 마리나가 쥐고 있지 않아 폰에서 로그인할 수 없어요")
    # **일하는 중이면 안 친다.** 그 입력은 프롬프트가 아니라 진행 중인 대화에 들어가서
    # 그대로 제출된다. 화면만으로는 판단이 안 선다(평범한 작업 화면은 아무 표식이 없다) —
    # 세션 상태를 본다.
    if step == "start":
        try:
            상태 = next((str(item.get("status") or "")
                         for item in agents_payload(root, False, False, limit=0)
                         if str(item.get("sid") or "") == sid), "")
        except Exception:
            상태 = ""      # 못 물어봤다고 로그인을 막지는 않는다 — 이 기능의 목적과 반대다
        if 상태 == "working":
            raise ValueError("그 대화가 일하는 중이에요 — 끝나면 다시 해주세요")

    def 화면() -> str:
        return term_tail(tid)

    def 기다린다(원하는: tuple[str, ...]) -> str:
        마감 = time.time() + _RELOGIN_STEP_TIMEOUT_S
        상태 = ""
        while time.time() < 마감:
            상태 = login_stage(화면())
            if 상태 in 원하는:
                return 상태
            time.sleep(0.4)
        return 상태

    if step == "code":
        code = " ".join(str(body.get("code") or "").split())
        if not code:
            raise ValueError("코드를 넣어주세요")
        term_input(tid, code + "\r")
        상태 = 기다린다(("done", "logged_out", ""))
        return {"ok": True, "stage": 상태 or "unknown"}

    term_input(tid, "/login\r")
    상태 = 기다린다(("method", "url"))
    if 상태 == "method":
        # 기본 선택이 1번(구독 계정)이다 — 실측으로 ❯ 가 거기 있다.
        term_input(tid, "\r")
        상태 = 기다린다(("url",))
    url = extract_login_url(화면())
    if not url:
        _room_log_once("relogin: URL 을 못 읽었다 ↓↓↓\n%s" % 화면()[-800:])
        raise ValueError("로그인 화면을 읽지 못했어요. 맥에서 /login 해주세요")
    return {"ok": True, "stage": "url", "url": url}


def mobile_rename_room(body: dict[str, Any]) -> dict[str, Any]:
    """방 이름을 바꾼다 — 저장 자리는 **워크트리 별칭**이다.

    별칭은 웹 대시보드가 이미 쓰는 자리다. 새 저장소를 만들면 같은 것이 두 군데 살고, 웹에서
    고친 이름과 폰에서 고친 이름이 갈라진다. 빈 이름은 지우기 — 자동 이름으로 돌아간다.

    돌려주는 값은 **실제로 저장된 값**이다(write_meta 가 길이를 자른다). 입력을 그대로
    돌려주면 폰에는 긴 이름이 떴다가 다음 폴에 짧게 바뀌어, 안 먹은 것처럼 보인다."""
    root = safe_root(str(body.get("root") or ""))
    # 폰 자판에서 공백이 잘 딸려 온다 — 가운데 중복 공백까지 한 번에 다듬는다.
    name = " ".join(str(body.get("name") or "").split())
    saved = write_meta(root, {"alias": name})
    return {"ok": True, "root": str(root), "name": str(saved.get("alias") or "")}


# 대화 삭제 = **마리나에서만 치우기**. 원본은 그대로 둔다(스펙 §7) — 마리나가 남의 도구
# 데이터를 지우면 사용량·재개·감사 근거가 통째로 없어진다. CLI 로 resume 하면 그대로 이어진다.
#
# 함정: 마리나는 세션을 **파일 스캔으로 발견한다**. 그래서 "목록에서 뺀다"는 잊는 걸로는 안 되고
# **묘비를 저장해야** 한다 — 안 그러면 다음 폴에 되살아난다.
FORGOTTEN_FILE = MARINA_HOME / "forgotten-chats.json"


def forgotten_chats() -> list[str]:
    """지운 대화 키("source:sid"). 서버 저장 — 폰에서 지운 게 웹에도 반영돼야 한다."""
    raw = _read_json(FORGOTTEN_FILE)
    keys = raw.get("keys") if isinstance(raw, dict) else None
    return [str(item) for item in keys or [] if isinstance(item, str) and item.strip()]


def mobile_remove_room(body: dict[str, Any]) -> dict[str, Any]:
    """방을 지운다 — **먼저 보관하고** 지운다(스펙 §7, 형 결정 "1. 따로 빼 2. 지웠다고 해").

    막지 않는 이유: 차단은 사람의 주의력에 기대는 설계라, 형이 안 보면 그 방은 영영 안 치워진다.
    목표는 삭제를 막는 게 아니라 **작업을 잃지 않는 것**이다.

    돌려주는 말에 보관 얘기는 **안 담는다**(형 결정). 멤버는 git 을 모르므로 "따로 저장해뒀어요"
    는 안심이 아니라 물음표를 남긴다 — 보관 사실은 wip/ 브랜치와 감사 로그에서 드러난다."""
    from marina_lifecycle import remove_worktree, stash_before_delete, undo_delete_stash
    from marina_worktree_gc import _unchanged_since_archive, room_fingerprint

    from marina_registry import is_source_checkout, project_for

    root = safe_root(str(body.get("root") or ""))
    # **원본(main) 검사를 보관보다 먼저** 한다. 예전엔 보관을 먼저 하고 remove_worktree 가
    # 뒤늦게 거절해서, 형의 미커밋 작업이 wip 브랜치로 커밋되고 워킹트리가 깨끗해진 채
    # "지우기 실패" 만 떴다 — 형 눈엔 하던 작업이 통째로 증발한 것으로 보인다.
    project = project_for(root)
    if (project and project["root"].resolve() == root.resolve()) or is_source_checkout(root):
        raise ValueError("원본은 지울 수 없어요")
    name = str(body.get("name") or "")
    try:
        보관 = stash_before_delete(root, name)
    except Exception as exc:
        # 보관에 실패하면 **지우지 않는다.** 여기서 밀고 나가면 작업이 사라진다.
        raise ValueError(f"보관하지 못해 지우지 않았어요 · {exc}")
    지우는중 = 달라짐 = False

    def 확인(last: bool = True) -> None:   # 스택을 내리는 사이 방에서 더 쓴 것은 보관에 없다 — 삭제 직전에 다시 본다
        nonlocal 지우는중, 달라짐
        달라짐 = True
        _unchanged_since_archive(root, 보관["fp"], room_fingerprint)
        달라짐, 지우는중 = False, last

    try:
        오류 = str(((remove_worktree(root, force=True, root_guard=확인) or {}).get("root") or {}).get("error") or "")
    except Exception as exc:
        오류 = str(exc) or type(exc).__name__
    if 오류 and not 지우는중:             # 아직 아무것도 안 지웠다 — 보관을 풀어 하던 작업을 제자리로
        raise ValueError(f"지우지 않았어요 · {오류}{undo_delete_stash(root, 보관, keep_archived=달라짐)}")
    if 오류:                             # 일부가 지워졌을 수 있다 — 보관본이 유일한 사본이니 남긴다
        자리 = [이름 for 이름 in [보관["branch"], *보관["subrepos"].values(), *보관["archived"]] if 이름]
        raise ValueError(f"다 지우지 못했어요 · {오류}" + (f" · 하던 작업은 여기 있어요: {', '.join(자리)}" if 자리 else ""))
    return {"ok": True, "root": str(root), "stashed": 보관.get("branch") or "",
            "archived": 보관.get("archived") or []}      # .workspace 작업 파일을 묶어 둔 폴더(cleanup-archive)


def mobile_close_chat(body: dict[str, Any]) -> dict[str, Any]:
    """돌고 있는 대화 프로세스를 끈다 — 폰에서 띄웠으면 폰에서 끌 수 있어야 한다.

    정지(interrupt)는 Esc 한 번이라 붙잡힌 CLI 에는 안 먹는다. 이건 PTY 자체를 닫는다.
    대화 기록은 그대로다 — 다시 열면 이어서 할 수 있다."""
    root = safe_root(str(body.get("root") or ""))
    source = str(body.get("source") or "")
    sid = str(body.get("sid") or "")
    tid = _live_agent_tid(root, source, sid)
    if not tid:
        return {"ok": True, "closed": False}     # 이미 안 돈다 — 오류로 만들면 형이 헷갈린다
    term_kill(tid)
    return {"ok": True, "closed": True}


def mobile_forget_chat(body: dict[str, Any]) -> dict[str, Any]:
    """대화를 마리나에서 치운다. **되돌릴 수 있다**(forget=false) — 원본이 남아 있으므로
    실수로 지웠을 때 되살릴 길이 있어야 한다."""
    source = str(body.get("source") or "")
    sid = str(body.get("sid") or "")
    if source not in ("claude", "codex") or not sid:
        raise ValueError("source/sid 필요")
    key = f"{source}:{sid}"
    forget = body.get("forget")
    keys = [item for item in forgotten_chats() if item != key]
    if forget is None or bool(forget):
        keys.insert(0, key)
    _settings_file_update(FORGOTTEN_FILE, "keys", keys[:1000])
    return {"ok": True, "keys": keys[:1000]}


HIDDEN_FILE = MARINA_HOME / "hidden-sessions.json"


def mobile_hidden() -> list[str]:
    """숨긴 세션 키 목록("source:sid"). 핀과 같은 이유로 **서버 저장** — 기기마다 다르면 정리가 안 된다."""
    try:
        data = json.loads(HIDDEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list):
        return []
    return [str(item) for item in keys if isinstance(item, str) and item.strip()]


def mobile_set_hidden(body: dict[str, Any]) -> dict[str, Any]:
    source = str(body.get("source") or "")
    sid = str(body.get("sid") or "")
    if source not in ("claude", "codex") or not sid:
        raise ValueError("source/sid 필요")
    key = f"{source}:{sid}"
    hidden = bool(body.get("hidden"))
    keys = [item for item in mobile_hidden() if item != key]
    if hidden:
        keys.insert(0, key)
    HIDDEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = HIDDEN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"keys": keys[:500]}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, HIDDEN_FILE)
    return {"ok": True, "keys": keys[:500]}


def _decorate_room_chain(room: dict[str, Any], open_chains: list[dict[str, Any]], reviewer_on: bool,
                         role_sid: Callable[[dict[str, Any]], str]) -> None:
    """역할 방 탭은 딸린 줄로(roleOf), 구현 방에 열린 묶음이 있으면 방 배지로(스펙 7.2).

    역할 방 sid 는 결과가 오기 전엔 장부에 없다 — role_sid 가 term 기록으로 찾아 준다. 못 찾으면
    리뷰 도는 내내 리뷰어가 보통 대화로 그려지고 "대화 N개"에 섞인다."""
    room["chain"] = None
    role_of = {}
    for c in open_chains:
        sid = role_sid(c)
        if sid:
            role_of[sid] = {"chainId": c["id"], "role": c.get("role")}
    for tab in room.get("tabs") or []:
        tab["chainEnabled"] = reviewer_on and tab.get("sid") not in role_of
        if tab.get("sid") in role_of:
            tab["roleOf"] = role_of[tab["sid"]]
        for c in open_chains:
            if (c.get("implementer") or {}).get("sid") == tab.get("sid") and room["chain"] is None:
                room["chain"] = {"state": c["state"], "round": c["round"],
                                 "maxRounds": c["maxRounds"], "unlimited": bool(c.get("unlimited"))}


def _session_chain_summary(source: str, sid: str, now: float | None = None) -> dict[str, Any] | None:
    """폰에 보일 묶음 요약 — 열린 묶음, 없으면 끝난 지 10분 안의 것(요약 카드용)."""
    try:
        from marina_chains import TERMINAL, last_chain_for, open_chain_for
        chain = open_chain_for(source, sid, "reviewer")
        if chain is None:
            last = last_chain_for(source, sid, "reviewer")
            now = time.time() if now is None else now
            if last and last.get("state") in TERMINAL and now - float(last.get("endedAt") or 0) <= 600:
                chain = last
        if chain is None:
            return None
        return {"id": chain["id"], "role": chain.get("role"), "state": chain.get("state"),
                "round": chain.get("round"), "maxRounds": chain.get("maxRounds"),
                "unlimited": bool(chain.get("unlimited")), "heldCount": len(chain.get("held") or []),
                "roleModel": str((chain.get("roleRoom") or {}).get("model") or ""),
                "endedReason": chain.get("endedReason")}
    except Exception:
        return None


def mobile_watch_state(refresh: bool = False) -> dict[str, Any]:
    """변화 감지 전용 상태 — **git 을 부르지 않는다.**

    감지 루프는 0.3초마다 돈다. 화면용 mobile_state 를 그대로 쓰면 worktree_info 가 딸려오고,
    그 캐시는 15초 TTL 이라 매번 백그라운드 갱신이 걸린다. 실측: 워크트리 28개 기준
    **초당 git 40회**가 쉬지 않고 돌았다(배포 전에 재서 잡았다).

    감지에 필요한 건 세션의 상태·질문·마지막 활동뿐이다. 워크트리 별칭·브랜치·ahead 배지는
    화면이 그릴 때만 있으면 된다."""
    sessions: list[dict[str, Any]] = []
    # 지운 대화는 감지에서도 뺀다 — 화면엔 없는 대화의 상태 변화·질문이 폰을 깨우면
    # 형은 새로고침이 왜 걸렸는지 알 수 없다.
    gone = set(forgotten_chats())
    for root in discover_all_roots(refresh):
        try:
            for agent in agents_payload(root, refresh, False):
                source = str(agent.get("source") or "")
                sid = str(agent.get("sid") or "")
                if f"{source}:{sid}" in gone:
                    continue
                question = mobile_pending_question(source, sid)
                sessions.append({
                    "kind": "agent",
                    "key": f"agent:{source}:{sid}:{root}",
                    "root": str(root), "source": source, "sid": sid,
                    "title": agent.get("title") or sid or source,
                    "status": "blocked" if question else (agent.get("status") or "idle"),
                    "ts": agent.get("ts") or 0,
                    "pendingQuestion": question,
                })
        except Exception:
            continue          # 워크트리 하나가 망가져도 나머지 감지는 계속된다
    return {"sessions": sessions}


def mobile_state(refresh: bool = False, include_all: bool = False) -> dict[str, Any]:
    worktrees: list[dict[str, Any]] = []
    sessions: list[dict[str, Any]] = []
    rooms: list[dict[str, Any]] = []
    terms = term_list().get("sessions", [])
    live_cwds = _live_agent_cwds(refresh)   # S1 — root 별 externalActive 판정(ps command= 파싱 없음)
    # 숨긴 세션은 **방에서도** 빠진다. 안 그러면 목록에서 지운 세션이 방 상태를 계속 지배한다
    # (숨긴 failed 세션 하나 때문에 방이 영원히 "문제"로 남고, 방 화면에선 뺄 방법이 없다).
    hidden = mobile_hidden()
    hide = set(hidden)
    # 지운 대화는 **전체보기에서도** 안 나온다 — 숨김("잠깐 접어둠")과 뜻이 다르다.
    # 전체보기에서 되살아나면 지운 의미가 없다.
    gone = set(forgotten_chats())
    # 질문 상태는 한 폴 안에서 **한 번만** 읽는다. 방 조립과 세션 목록이 따로 읽으면 워크트리
    # 28개 × 에이전트 수만큼 파일 열기가 두 배가 된다 — git 은 아끼면서 이걸 늘릴 이유가 없다.
    question_cache: dict[tuple[str, str], Any] = {}

    def pending_question(source: str, sid: str) -> Any:
        key = (source, sid)
        if key not in question_cache:
            question_cache[key] = mobile_pending_question(source, sid)
        return question_cache[key]

    for root in discover_all_roots(refresh):
        try:
            # 이름표만 있으면 된다 — git 배지(브랜치·dirty·ahead)는 '깃' 탭이 따로 가져간다.
            # 예전엔 worktree_info() 를 불러 6개 필드만 꺼내 썼는데, 그 함수는 워크트리마다
            # git 을 ~24번 돌린다(형: "깃을 안보고있는데 깃을 부를 필요가 있나?").
            info = worktree_labels(root)
            root_terms = [t for t in terms if str(t.get("root") or "") == str(root)]
            agent_terms = {
                (str(t["agent"].get("source") or ""), str(t["agent"].get("sid") or "")): t
                for t in root_terms if isinstance(t.get("agent"), dict) and bool(t.get("alive", True))
            }
            # **한 번만** 부른다. 방은 전부 필요하고(탭을 안 자른다) 카드는 상위 3개만 쓰므로,
            # 상한 없이 한 번 받아 잘라 쓴다. 두 번 부르면 세션 JSONL tail 파싱이 통째로 두 배다.
            # 지운 대화는 여기서 통째로 뺀다 — 방 탭에도, 세션 목록에도, 전체보기에도 안 나온다.
            raw_agents = agents_payload(root, refresh, include_all, limit=0)
            # 지운 대화는 기본 화면에서 빠지고, **전체보기에서만** 되살리라고 보인다.
            # 아예 안 보여주면 실수로 지웠을 때 폰에서 되돌릴 길이 없다.
            all_agents = [item for item in raw_agents
                          if include_all
                          or f"{item.get('source')}:{item.get('sid')}" not in gone]
            agents = all_agents[:AGENTS_MAX_PER_ROOT]   # status/reachable/승격 다 resolve_session_liveness 경유
            title = info.get("sessionTitle") or info.get("headSubject") or ""
            label = " · ".join(str(x) for x in (info.get("alias"), title, info.get("projectLabel"), info.get("id")) if x)
            # **방**(스펙 §1) — 워크트리 하나 + 그 안의 세션들이 탭. 같은 자료에서 조립하므로
            # 상태 판정이 두 벌로 갈라지지 않는다. 여기서 터져도 세션 목록은 살아야 한다 —
            # 방은 아직 부가정보고, 목록이 안 뜨면 형은 아무것도 못 한다.
            try:
                # 방은 탭을 **안 자른다**. 카드는 좁아 3개로 끊지만, 방에서 자르면 4번째
                # 대화에 도달할 방법이 없고 잘린 탭의 failed/blocked 가 방 상태에서 사라진다.
                #
                # 상태·지문은 **기준 방**(전체보기 아님 + 숨김 제외)으로만 정한다 —
                # canonical_room_agents 가 그 정의고, 접을 때 기록하는 쪽도 같은 함수를 쓴다.
                # 보는 화면에 따라 달라지면 기록은 한 벌인데 잣대가 두 벌이 되어, 전체보기에서
                # 접은 방이 다음 폴에 바로 펴진다.
                room_agents = (canonical_room_agents(root, refresh, hide) if include_all else
                               [item for item in all_agents
                                if f"{item.get('source')}:{item.get('sid')}" not in hide
                                and f"{item.get('source')}:{item.get('sid')}" not in gone])
                # git 은 completed 가 하나라도 있을 때만 부른다. 완료/대기를 가르는 데만
                # 쓰이는 값이라, 나머지 워크트리에서 git 을 돌리는 건 순수한 낭비다.
                # 완료/대기는 **그 대화가 바꾼 것**으로 가른다(room_own_changes) — 폴더에 원래 있던
                # 변경분으로 가르면 진단만 한 대화도 "끝났어요"가 된다.
                changed = False
                own_done = None
                if (any(str(a.get("status") or "") == "completed" for a in room_agents)
                        and room_has_changes(root)):
                    changed, own_done = room_own_changes(root, room_agents)
                room = build_room(root, info, room_agents, has_changes=changed,
                                  questions=pending_question)
                # 손대야 낫는 사유(로그인 만료·한도)는 방까지 올린다 — 방 목록이 첫 화면이라
                # 여기서 안 보이면 형은 대화를 열어보기 전엔 이유를 모른다.
                막힌사유 = ""
                for agent in room_agents:
                    사유 = str(agent.get("statusReason") or "")
                    if 사유 in ("needs_login", "needs_credit"):
                        막힌사유 = 사유
                        break
                room["blockedReason"] = 막힌사유
                # 원본(main)은 지울 수 없다 — 버튼을 아예 안 그린다. 누를 수 있게 두면
                # 눌러보고 나서야 거절당하고, 그 사이 보관이 형 작업을 커밋해 버린다.
                room["removable"] = not is_source_root(root)
                # 완료 카드 재료 — **끝난 방에만** 싣는다. 아직 도는 방에 "끝났어요"가 붙으면
                # 카드 자체를 못 믿게 된다(스펙 §4 가 completed 오탐을 막으려던 것과 같은 이유).
                # git 은 새로 안 부른다: 완료 판정이 방금 부른 출력에서 뽑아둔 요약을 쓴다.
                if room.get("status") == "완료" and own_done is not None:
                    room["done"] = own_done
                if include_all:
                    # 전체보기에서는 나머지도 **보여만 준다**(꺼내서 정리하라고). hidden 표시가
                    # 붙으므로 finalize_room 이 상태·지문·시각 계산에서 알아서 뺀다.
                    shown = {(t["source"], t["sid"]) for t in room["tabs"]}
                    rest = [a for a in all_agents
                            if (str(a.get("source") or ""), str(a.get("sid") or "")) not in shown]
                    if rest:
                        extra = build_room(root, info, rest, has_changes=changed,
                                           questions=pending_question)["tabs"]
                        for tab in extra:
                            # 왜 밖에 있었는지를 **구별해서** 적는다. 형이 숨긴 것은 해제할 수
                            # 있지만, 오래돼서 기준 밖인 것은 해제할 대상이 아니다 — 뭉쳐 놓으면
                            # 숨긴 적 없는 대화에 "숨김" 배지가 붙고 눌러도 안 없어진다.
                            key = f"{tab.get('source')}:{tab.get('sid')}"
                            # 지운 것 · 숨긴 것 · 오래된 것은 **다 다르다** — 되살리는 버튼이
                            # 다르고, 라벨도 달라야 한다. 예전엔 지운 대화가 "오래됨"으로 떠서
                            # 되살리기 분기가 아예 안 잡혔다(테스트는 템플릿 글자만 봐서 통과).
                            tab["deleted"] = key in gone
                            tab["hidden"] = key in hide and key not in gone
                            tab["stale"] = key not in hide and key not in gone
                            tab["primary"] = False
                        room["tabs"] = room["tabs"] + extra
                        finalize_room(room)     # 탭을 건드렸으면 부른다(값 셋이 같이 움직인다)
                # 역할 방 묶음(스펙 7.2) — 역할 방 탭은 딸린 줄로, 방에 열린 묶음이 있으면 배지로.
                try:
                    from marina_chain_runtime import role_room_sid
                    from marina_chains import TERMINAL, list_chains
                    from marina_registry import project_for
                    열린 = [c for c in list_chains() if c.get("state") not in TERMINAL]
                    역할켬 = isinstance(((project_for(Path(room["root"])) or {}).get("roles") or {}).get("reviewer"), dict)
                    _decorate_room_chain(room, 열린, 역할켬, role_room_sid)
                except Exception:
                    pass
                rooms.append(room)
            except Exception as exc:
                # 조용히 넘기면 방이 **영원히 안 보이는데 이유를 알 수 없다**(오타 하나로 전
                # 워크트리가 실패해도 화면은 멀쩡해 보인다). 같은 오류는 한 번만 남긴다 —
                # 폴마다 찍으면 로그가 못 쓰게 된다.
                _room_log_once(f"{type(exc).__name__}: {exc}")
            worktrees.append({
                "id": info.get("id"),
                "alias": info.get("alias") or "",
                "root": str(root),
                "projectId": info.get("projectId"),
                "projectLabel": info.get("projectLabel"),
                "source": info.get("source"),
                "sessionTitle": title,
                "agents": agents,
            })
            # **all_agents** 를 쓴다(카드용 상위 3개가 아니라). 방의 4번째 탭을 눌렀을 때
            # chooseSession 이 이 목록에서 세션을 못 찾으면 아무 일도 안 일어난다 —
            # 탭은 안 잘랐는데 갈 방법이 없었다. 카드 목록은 worktrees[].agents(상위 3개)를 쓴다.
            for agent in all_agents:
                source = str(agent.get("source") or "")
                sid = str(agent.get("sid") or "")
                preview = str(agent.get("preview") or "")
                question = pending_question(source, sid)
                # pending 질문 = 에이전트가 '작업 실행 중'이 아니라 '답을 기다리는 중' → blocked(응답 필요)로 표시(형 지적).
                status = "blocked" if question else (agent.get("status") or "idle")
                agent_term = agent_terms.get((source, sid)) or {}
                # detached(재시작 후 디스크에서 복원된) PTY 는 tid 는 있어도 fd 가 없어 term_input 이 400 —
                # 버튼이 눌리는 것처럼 보이면 안 되니 controllable 은 "살아있는 non-detached tid" 만 True.
                agent_tid = str(agent_term.get("tid") or "")
                controllable = bool(agent_tid) and not bool(agent_term.get("detached"))
                # CLI 가 선택창을 띄운 채 멈췄나. 멈춘 세션은 메시지를 못 받는데 화면엔
                # "대기 중"으로만 보였다(실측 2026-09-09, 47분). fail-open — 못 읽으면 없는 것.
                갇힘 = (cli_dialog_state(agent_term.get("pid") or 0,
                                        str(agent_term.get("pidStart") or ""))
                        if controllable else {})
                sessions.append({
                    "key": f"agent:{source}:{sid}:{root}",
                    "kind": "agent",
                    "root": str(root),
                    "title": agent.get("title") or sid or source,
                    "subtitle": f"{source} · {label or root.name}",
                    "preview": preview,
                    "source": source,
                    "sid": sid,
                    "target": {"type": "agent", "source": source, "sid": sid},
                    "ts": agent.get("ts") or 0,
                    "status": status,
                    "statusTs": agent.get("statusTs") or agent.get("ts") or 0,
                    "statusReason": "pending_question" if question else (agent.get("statusReason") or ""),
                    "tid": agent_tid,
                    "controllable": controllable,
                    "cliDialog": 갇힘 or None,
                    "externalActive": _root_has_live_agent(root, live_cwds),
                    "settings": {
                        "current": mobile_current_session_settings(root, source, sid),
                        "pending": mobile_pending_session_settings(root, source, sid),
                    },
                    "pendingQuestion": question,
                    "chain": _session_chain_summary(source, sid),
                    # 화면이 "API error · 재시도 중"이라고 말하면 그대로 올린다. 안 올리면
                    # 폰에는 "생각 중"만 보여서, 서버가 밀리는 동안 형은 마리나가 먹통인 줄 안다
                    # (실측 2026-08-24: 529 Overloaded 로 10회 재시도 중이었다).
                    "retry": _agent_retry_state(agent_tid, status),
                })
            for term in root_terms:
                tid = str(term.get("tid") or "")
                agent_target = term.get("agent") if isinstance(term.get("agent"), dict) else None
                # sid 가 있어야만 대응하는 에이전트 카드가 존재한다 — 그때만 중복이라 뺀다.
                # 직접 launch 한 PTY 는 훅이 뜨기 전까지 sid 가 없다(입양 전). 그걸 여기서 빼버리면
                # 어느 카드에도 안 잡혀 방금 띄운 세션을 열 방법이 사라진다.
                if agent_target and str(agent_target.get("sid") or ""):
                    continue
                target = {"type": "term", "tid": tid}
                # 에이전트로 띄웠지만 아직 sid 가 안 붙은 PTY = **승격 대기**. sid 는 시작 시점에
                # 알 수 없고(훅이 {sid,pid} 를 남겨야 입양된다), 그 전까지 마리나엔 그냥 터미널로
                # 보인다. 그래서 "Claude 대화 열기"를 눌렀는데 제목이 tid 해시고 본문이 CLI 부팅
                # 찌꺼기(`●high·/effort`)로 나왔다 — 고장인 줄 알 수밖에 없다(형 지적).
                # 고장이 아니라 시작 중이라는 걸 말해준다. 첫 메시지를 보내면 승격된다.
                pending_agent = str((term.get("agent") or {}).get("source") or "")
                sessions.append({
                    "key": f"term:{tid}",
                    "kind": "term",
                    "root": str(root),
                    "title": ("새 대화 (시작 중…)" if pending_agent
                              else term.get("fg") or term.get("cmd") or tid),
                    "subtitle": (f"{pending_agent} · {label or root.name}" if pending_agent
                                 else f"터미널 · {label or root.name}"),
                    "preview": ("첫 메시지를 보내면 시작돼요." if pending_agent
                                else term.get("preview") or ""),
                    "tid": tid,
                    "target": target,
                    "turns": [],
                    "ts": term.get("created") or 0,
                })
            if not agents and not root_terms:
                # 세션이 하나도 없는 워크트리의 **자리표시자**. 예전엔 title 이 label 이라
                # "alias · 커밋제목 · 프로젝트 · id" 가 통째로 찍혀, 방금 만든 워크트리가 마치 그
                # 커밋 작업을 하던 세션처럼 보였다(형 지적). alias 는 그룹 헤더에, 프로젝트는 탭에
                # 이미 있으니 제목은 이 카드가 실제로 뭔지만 말한다. 커밋 제목은 브랜치 맥락이라
                # 부제로 남긴다 — 있으면 유용하고, 없어도 그만이다.
                sessions.append({
                    "key": f"shell:{root}",
                    "kind": "shell",
                    "root": str(root),
                    "title": "새 셸 열기",
                    "subtitle": title or root.name,
                    "preview": "",
                    "target": {"type": "shell"},
                    "turns": [],
                    "ts": 0,
                })
        except Exception as exc:
            # 워크트리 하나가 깨져도 나머지는 보여준다. 다만 **말은 하고 넘어간다** —
            # 예전엔 조용히 삼켜서, 이름 하나 잘못 쓴 것 때문에 방이 전부 사라졌는데도
            # 화면은 멀쩡해 보였다(테스트가 아니었으면 못 찾았다).
            _room_log_once(f"{root.name} 조립 실패 {type(exc).__name__}: {exc}")
            worktrees.append({"root": str(root), "error": str(exc), "agents": []})
    sessions.sort(key=lambda s: int(float(s.get("ts") or 0)), reverse=True)
    if not include_all:      # 전체보기가 아니면 숨긴 세션은 목록에서 뺀다
        sessions = [s for s in sessions
                    if f"{s.get('source')}:{s.get('sid')}" not in hide or s.get("kind") != "agent"]
    archive = room_archive()
    for room in rooms:
        root_text = str(room["root"])
        entry = _archive_entry(Path(root_text), archive)
        if entry is None:
            room["archived"] = False
            continue
        if not room_unarchives(Path(root_text), archive, str(room.get("status") or ""),
                               str(room.get("mark") or "")):
            room["archived"] = True
            continue
        # **끈적한 복귀** — 기록을 지운다. 상태가 잠깐 형을 부르다 내려가도(질문은 15분 뒤
        # 만료된다) 방이 슬그머니 다시 접히면 형은 그걸 못 본 채로 잃는다.
        room["archived"] = False
        try:
            # 저장된 키를 **둘 다** 지운다(원본/resolve 두 모양이 다 들어 있을 수 있다).
            # 한쪽만 지우면 다음 폴에 나머지가 잡혀 방이 도로 접힌다 — 끈적함이 깨진다.
            for key in {root_text, str(Path(root_text).resolve())} & set(archive):
                _settings_file_update(ARCHIVE_FILE, key, None)
        except Exception as exc:
            # 기록 청소 실패가 **목록 전체를 죽이면 안 된다.** 바로 위 방 조립이 정확히 이
            # 이유로 감싸여 있다 — 디스크가 차거나 권한이 바뀌었다고 화면이 통째로 비면
            # 형은 아무것도 못 한다. 화면상 펴진 것은 이미 정해졌고, 다음 폴에 다시 지운다.
            _room_log_once(f"아카이브 청소 실패 {type(exc).__name__}: {exc}")
    rooms.sort(key=lambda item: float(item.get("lastAt") or 0), reverse=True)
    return {"worktrees": worktrees, "terms": terms, "sessions": sessions, "rooms": rooms,
            "pins": mobile_pins(),
            "hidden": hidden, "includeAll": bool(include_all),
            "agentOptions": mobile_agent_options(), "uploads": upload_usage(),
            "serverInstance": _SERVER_INSTANCE}


def _input_payload(text: str) -> str:
    if not text:
        raise ValueError("text 필요")
    if text.endswith("\r"):
        return text
    if text.endswith("\n"):
        return text[:-1] + "\r"
    return text + "\r"


def _term_root(tid: str) -> Path | None:
    for item in term_list().get("sessions", []):
        if str(item.get("tid") or "") == tid:
            root = str(item.get("root") or "")
            return Path(root).resolve() if root else None
    return None


def _term_agent(tid: str) -> dict[str, Any] | None:
    """이 PTY 가 에이전트 CLI 인가 — {source, sid, prompted} 또는 None(평범한 셸).

    ＋Claude 로 갓 띄운 대화는 sid 가 아직 없다(훅이 입양할 때 붙는다). 그래서 sid 가 비어
    있어도 **에이전트**다 — 여기서 None 을 돌려주면 첫 메시지가 다시 셸 취급을 받는다."""
    for item in term_list().get("sessions", []):
        if str(item.get("tid") or "") != tid:
            continue
        agent = item.get("agent") if isinstance(item.get("agent"), dict) else None
        if not agent:
            return None
        source = str(agent.get("source") or "")
        if not source:
            return None
        return {"source": source, "sid": str(agent.get("sid") or ""),
                "prompted": bool(agent.get("prompted"))}
    return None


def _start_pending_chat(root: Path, tid: str, agent: dict[str, Any], text: str,
                        body: dict[str, Any]) -> dict[str, Any] | None:
    """＋Claude 가 띄운 **자리표시자**의 첫 메시지 — 타이핑이 아니라 CLI 인자로 실어 시작한다.

    자리표시자는 프롬프트 없이 뜬 빈 CLI 다(카드가 "첫 메시지를 보내면 시작돼요"라고 말하는
    바로 그것). 거기에 타이핑하면 부팅 중인 TUI 가 키를 통째로 삼킨다 — 실측(2026-09-03,
    같은 워크트리·같은 문장): launch 0.3초 뒤에 친 문장은 트랜스크립트조차 안 남기고
    사라졌고(12초 뒤에 친 건 정상 도착), 그동안 marina 는 "보냄"이라 답했다.

    "언제 준비됐나"를 화면으로 맞히려 들지 않는다. 실측한 부팅 출력은 t+0 · t+7 · t+10초로
    **중간에 7초를 쉬어서**, 출력이 멎는 걸 준비 신호로 쓰면 한창 부팅 중에 준비됐다고 오판한다.
    대신 marina 가 원래 첫 메시지를 넣는 방식을 그대로 쓴다 — resume·다시 시작과 똑같이
    프롬프트를 argv 로 넘긴다. 그러면 부팅 경쟁 자체가 없다.

    아직 한 턴도 안 돈 PTY 라 접어도 잃을 게 없다. **이미 프롬프트를 싣고 뜬 PTY 는 건드리지
    않는다**(None) — 바로 앞 메시지로 막 시작된 것이라, 접으면 방금 시킨 일이 사라진다."""
    if agent.get("sid") or agent.get("prompted"):
        return None
    # **띄우고 나서 접는다.** 반대로 하면 term_open 이 실패했을 때(프로필 인자 오류·자원 부족)
    # 자리표시자는 이미 죽어 있어서, 형이 [다시 보내기]를 눌러도 겨눌 PTY 가 없다 —
    # 방으로 돌아가 ＋Claude 를 다시 눌러야 한다. 실패는 아무것도 잃지 않아야 한다.
    result = term_open(root, int(body.get("cols") or 80), int(body.get("rows") or 24),
                       agent_source=str(agent.get("source") or ""), agent_sid="",
                       agent_prompt=text,
                       agent_model=str(body.get("model") or ""),
                       agent_effort=str(body.get("effort") or ""))
    term_kill(tid)      # 빈 자리표시자 — 한 턴도 안 돌았으니 잃을 게 없다
    return {"ok": True, "tid": str(result.get("tid") or ""), "opened": True, "started": True}


def _live_agent_tid(root: Path, source: str, sid: str) -> str:
    """조작 가능한 PTY 의 tid. detached(marina 재시작으로 master fd 를 잃은) term 은 제외한다 —
    tid 를 돌려줘 봐야 term_input 이 거부하므로, 호출자가 인수인계 경로로 내려가게 둔다.

    한 세션에 term 이 **여럿** 붙어 있으면 가장 최근 것을 쓴다. 예전엔 먼저 걸리는 걸 그냥
    돌려줬는데, 그러다 이런 일이 났다: 조회가 잠깐 빈손이면 호출자가 인수인계 경로로 내려가
    같은 세션을 한 번 더 resume 하고, 그 결과 claude 프로세스가 둘이 된다. 그 뒤 조회가 **옛
    프로세스**를 집으면 형이 보낸 메시지가 이미 버려진 대화로 타이핑돼 영영 안 온다
    (형: "왜 너만 모바일로 메세지를 안먹냐" — 실측: 15:59 것과 16:06 것이 동시에 살아 있었고
    실제 대화는 16:06 쪽이었다). 새 resume 이 곧 현재 대화이므로 최신이 이긴다.
    """
    resolved = root.resolve()
    matches = [
        item for item in term_list().get("sessions", [])
        if bool(item.get("alive", True))
        and not bool(item.get("detached"))
        and str(item.get("root") or "") == str(resolved)
        and str((item.get("agent") or {}).get("source") or "") == source
        and str((item.get("agent") or {}).get("sid") or "") == sid
    ]
    if not matches:
        return ""
    matches.sort(key=lambda item: float(item.get("created") or 0.0), reverse=True)
    return str(matches[0].get("tid") or "")


def _detached_agent_pid(root: Path, source: str, sid: str) -> int:
    """detached term 이 쥐고 있는 에이전트 프로세스 pid — 인수인계 대상."""
    resolved = str(root.resolve())
    for item in term_list().get("sessions", []):
        agent = item.get("agent") if isinstance(item.get("agent"), dict) else {}
        if (
            bool(item.get("alive", True))
            and bool(item.get("detached"))
            and str(item.get("root") or "") == resolved
            and str(agent.get("source") or "") == source
            and str(agent.get("sid") or "") == sid
        ):
            try:
                return int(item.get("pid") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _agent_holder_pid(root: Path, source: str, sid: str) -> int:
    """이 세션을 붙들고 있지만 marina 가 입력을 넣을 수 없는 프로세스의 pid (없으면 0).

    두 출처 모두 sid 단위로 정확하다 — 훅 등록부(손으로 띄운 세션)와 detached term(marina 가
    띄웠지만 재시작으로 fd 를 잃은 세션). 데스크톱 앱처럼 둘 다 없는 경우는 0 이고, 그때는
    종전대로 차단한다(정확히 누구를 끊어야 할지 모르는 채로 죽이지 않는다)."""
    try:
        import marina_agent_procs

        record = marina_agent_procs.lookup(source, sid)
        if record:
            return int(record.get("pid") or 0)
    except Exception:
        pass
    return _detached_agent_pid(root, source, sid)


OUTBOX_DIR = MARINA_HOME / "mobile-outbox"
# 보류 메시지 수명 — 이보다 오래된 건 버린다(며칠 뒤 유령 전달 방지).
OUTBOX_MAX_AGE_S = float(os.environ.get("MARINA_OUTBOX_MAX_AGE_S", str(24 * 3600)))
_OUTBOX_LOCK = threading.Lock()


def _outbox_path(source: str, sid: str) -> Path:
    return OUTBOX_DIR / f"{source}-{sid}.json"


# 슬래시 명령은 **보류·재시도 대상이 아니다.**
#
# 실측 사고(2026-09-09): `/resume` 이 Claude Code 의 세션 선택 다이얼로그를 열어 CLI 가 그 자리에
# 멈췄고(`waitingFor: "dialog open"`), 멈춘 세션이 클라우드 브리지까지 붙들어 데스크탑 앱이
# 47분간 스피너였다. 그동안 마리나는 그 `/resume` 을 보류함에 넣고 **14번 재시도**했다 —
# 풀어줄 때마다 다시 갇히는 재감염 고리다.
#
# 일반 메시지를 되풀이하는 건 "한 번 더 말한 것"이지만, 명령은 화면 상태를 바꾸는 물건이고
# 마리나는 그 결과를 확인할 수단이 없다. **결과를 모르는 것을 되풀이하지 않는다.**
#
# 경로는 명령이 아니다 — 형은 절대경로(`/Users/…`)를 자주 붙여넣는다. 슬래시 뒤가 곧바로
# 영문/숫자로 이어지는 한 낱말일 때만 명령으로 본다.
_SLASH_COMMAND_RE = re.compile(r"^/[A-Za-z][A-Za-z0-9:_-]*$")


def _is_slash_command(text: str) -> bool:
    첫줄 = str(text or "").strip().split("\n", 1)[0].strip()
    첫낱말 = 첫줄.split(" ", 1)[0]
    return bool(첫줄) and 첫줄 == 첫낱말 and bool(_SLASH_COMMAND_RE.fullmatch(첫낱말))


def mobile_outbox_put(root: Path, source: str, sid: str, text: str,
                      model: str = "", effort: str = "",
                      extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """세션으로 못 간 메시지를 보류함에 넣는다 — 작업 중(끼어들지 않는다)이거나,
    전달 확인 실패(입력을 삼키는 세션)일 때. 유휴·회복되는 순간 드레이너가 전달한다.

    extra: 전달 실패 경로의 상태(compactingSince·compactOffset 등). 기존 항목의 그 상태는
    새 메시지를 얹어도 유지된다 — 안 그러면 압축 대기 중 재전송이 대기 표식을 지워버린다.

    **명령은 받지 않는다**(_is_slash_command 주석 참조). 여기가 보류함으로 들어가는 유일한
    문이라, 막을 자리도 여기 하나다."""
    if _is_slash_command(text):
        raise ValueError(
            f"{str(text).strip().splitlines()[0]} 같은 명령은 대기열에 못 넣어요 — "
            "선택창을 열면 세션이 갇히는데 마리나가 그걸 풀 수 없어요. "
            "대화가 쉬는 중일 때 직접 보내주세요")
    with _OUTBOX_LOCK:
        OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(OUTBOX_DIR, 0o700)
        except OSError:
            pass
        path = _outbox_path(source, sid)
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
            previous = previous if isinstance(previous, dict) else {}
        except (OSError, ValueError):
            previous = {}
        messages = list(previous.get("messages") or [])
        messages.append(text)
        carried = {key: previous[key]
                   for key in ("attempts", "lastAttempt", "compactingSince", "compactOffset")
                   if key in previous}
        record = {
            "source": source, "sid": sid, "root": str(root.resolve()),
            "messages": messages, "model": model, "effort": effort, "ts": time.time(),
            **carried, **(extra or {}),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return {"queued": len(messages)}


# CLI 가 **선택창을 띄운 채 멈춘 것**을 알아본다.
#
# Claude Code 는 `~/.claude/sessions/<pid>.json` 에 자기 상태를 적는다(`status`, `waitingFor`,
# `bridgeSessionId`). 실측 사고(2026-09-09): `/resume` 이 세션 선택 다이얼로그를 열어 CLI 가
# 멈췄는데, 마리나 화면은 "대기 중"이라고만 했고 폰에는 Esc 를 보낼 수단이 없어 맥 앞에 갈
# 때까지 못 풀었다(47분). 그 파일에 답이 적혀 있었는데 아무도 안 읽고 있었다.
#
# **이건 CLI 내부 계약이다** — 포맷이 바뀌면 조용히 없는 것으로 떨어진다(fail-open). 표시가
# 안 뜰 뿐 기존 동작은 그대로여야 한다. 없는 것과 틀린 것은 다르므로, 지문을 모를 땐 막지 않는다.
def cli_dialog_state(pid: int, pid_start: str = "") -> dict[str, Any]:
    """그 pid 의 CLI 가 무엇을 기다리는가. 선택창에 갇혔을 때만 값이 있고, 그 외엔 {}."""
    try:
        raw = (CLAUDE_HOME / "sessions" / f"{int(pid)}.json").read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    # pid 재사용 방어 — 시작시각 지문이 어긋나면 그 pid 는 이미 무관한 프로세스다.
    적힌지문 = str(data.get("procStart") or "")
    if pid_start and 적힌지문 and 적힌지문 != pid_start:
        return {}
    if str(data.get("status") or "") != "waiting":
        return {}
    기다림 = str(data.get("waitingFor") or "").strip()
    return {"waitingFor": 기다림} if 기다림 else {}


def mobile_escape(body: dict[str, Any]) -> dict[str, Any]:
    """선택창에 갇힌 CLI 에 Esc 를 보낸다 — 폰에서 푸는 유일한 수단.

    성공을 지어내지 않는다: 조작 가능한 PTY 가 없으면 사실대로 실패한다. 눌렀는데 아무 일도
    안 나면 형은 앱이 고장난 줄 안다."""
    root = safe_root(str(body.get("root") or ""))
    source = str(body.get("source") or "")
    sid = str(body.get("sid") or "")
    if source not in ("claude", "codex"):
        raise ValueError("source 는 claude 또는 codex")
    tid = _live_agent_tid(root, source, sid)
    if not tid:
        raise ValueError("조작할 수 있는 화면이 없어요 — 맥에서 직접 Esc 를 눌러주세요")
    term_input(tid, "\x1b")
    return {"ok": True, "tid": tid}


def mobile_outbox_pending(root: Path, source: str, sid: str) -> list[str]:
    try:
        record = json.loads(_outbox_path(source, sid).read_text(encoding="utf-8"))
        if str(record.get("root") or "") != str(root.resolve()):
            return []
        return [str(m) for m in (record.get("messages") or [])]
    except (OSError, ValueError, TypeError):
        return []


def _outbox_record(source: str, sid: str) -> dict[str, Any]:
    try:
        record = json.loads(_outbox_path(source, sid).read_text(encoding="utf-8"))
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def _outbox_note_failure(source: str, sid: str) -> None:
    """전달 실패를 항목에 새긴다 — 드레이너가 백오프한다(안 받는 세션에 3초마다 타이핑 금지)."""
    with _OUTBOX_LOCK:
        path = _outbox_path(source, sid)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(record, dict):
            return
        record["attempts"] = int(record.get("attempts") or 0) + 1
        record["lastAttempt"] = time.time()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)


_SETTINGS_RETRY_MAX = 5


def _recover_pending_settings(root: Path, source: str, sid: str, tid: str) -> str:
    """예약된 모델·강도를 살아있는 PTY 에 회수 시도한다.

    반환: applied(먹였고 확인됨) · busy(작업 중 — 기다린다) · failed(쳤는데 확인 안 됨,
    attempts+1) · capped(재시도 상한 도달 — 다음 resume 인자로만 남긴다) · none(예약 없음).
    실패를 세는 이유: 확인 안 되는 적용을 무한 반복하면 3초마다 남의 입력창에 슬래시를
    치는 꼴이 된다. 상한 뒤엔 접고, 예약 자체는 남아 다음 실행 인자로는 확실히 먹는다."""
    key = _session_settings_key(root, source, sid)
    record = _read_json(PENDING_SETTINGS_FILE).get(key)
    if not isinstance(record, dict):
        return "none"
    model, effort = str(record.get("model") or ""), str(record.get("effort") or "")
    if not (model or effort):
        _settings_file_update(PENDING_SETTINGS_FILE, key, None)
        return "none"
    # 예약해 둔 사이 트랜스크립트가 따라잡았을 수 있다(CLI 에서 직접 바꿨거나 이미 그 값) —
    # 수렴한 항목은 다시 치지 않는다. 전부 수렴했으면 예약은 끝난 것이다.
    wanted = _diff_against_current(root, source, sid, {"model": model, "effort": effort})
    model, effort = wanted["model"], wanted["effort"]
    if not (model or effort):
        _settings_file_update(PENDING_SETTINGS_FILE, key, None)
        return "applied"
    attempts = int(record.get("attempts") or 0)
    if attempts >= _SETTINGS_RETRY_MAX:
        return "capped"
    if not tid:
        return "none"
    if _native_agent_active(root, source, sid):
        return "busy"
    if _apply_live_agent_settings(root, source, sid, tid, model, effort):
        _settings_file_update(PENDING_SETTINGS_FILE, key, None)
        return "applied"
    _settings_file_update(PENDING_SETTINGS_FILE, key,
                          {"model": model, "effort": effort, "attempts": attempts + 1})
    return "failed"


def mobile_settings_drain() -> int:
    """작업 중이라 미뤄둔 모델·강도 예약을 세션이 유휴가 되는 순간 적용한다(보류 메시지와 같은 장치).

    이게 없으면 예약은 **다음 메시지를 보낼 때까지** 회수되지 않아 "→ 다음 X" 배지가 하염없이
    남는다(형이 본 그 화면). PTY 가 없는 예약(detached)은 그대로 둔다 — 다음 실행 인자로 먹는다."""
    applied = 0
    for key, record in list(_read_json(PENDING_SETTINGS_FILE).items()):
        parts = key.split("\n")
        if len(parts) != 3 or not isinstance(record, dict):
            continue
        root = Path(parts[0])
        if not root.is_dir():
            _settings_file_update(PENDING_SETTINGS_FILE, key, None)
            continue
        with _AGENT_SEND_LOCK:
            try:
                tid = _live_agent_tid(root, parts[1], parts[2])
                if tid and _recover_pending_settings(root, parts[1], parts[2], tid) == "applied":
                    applied += 1
            except (OSError, ValueError):
                continue                      # 한 건이 실패해도 나머지는 계속
    return applied


def mobile_outbox_drain() -> int:
    """유휴가 된 세션에 보류 메시지를 전달한다. 전달한 세션 수를 돌려준다(fail-open)."""
    delivered = 0
    try:
        entries = sorted(OUTBOX_DIR.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if entry.suffix != ".json":
            continue
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
            source, sid = str(record.get("source") or ""), str(record.get("sid") or "")
            messages = [str(m) for m in (record.get("messages") or []) if str(m)]
            root = Path(str(record.get("root") or ""))
            if not source or not sid or not messages or not root.is_dir():
                entry.unlink(missing_ok=True)
                continue
            if any(_is_slash_command(m) for m in messages):
                entry.unlink(missing_ok=True)   # 옛 감염분 — 되풀이하지 않고 끊는다
                continue
            if time.time() - float(record.get("ts") or 0) > OUTBOX_MAX_AGE_S:
                entry.unlink(missing_ok=True)
                continue
            if _native_agent_active(root, source, sid):
                continue                      # 아직 작업 중 — 기다린다(끊지 않는다)
            since = float(record.get("compactingSince") or 0)
            if since and time.time() - since < _COMPACT_WAIT_MAX_S:
                # /compact 회복 대기 중 — 끝났는지 트랜스크립트로만 확인하고, 그 전엔 타이핑하지
                # 않는다(압축 중 재타이핑은 같은 메시지를 여러 벌 쌓는다).
                try:
                    transcript = agent_transcript_path(root, source, sid)
                    done = _await_transcript_markers(
                        transcript, int(record.get("compactOffset") or 0),
                        _COMPACT_DONE_MARKERS, timeout=0.0, any_of=True)
                except (OSError, ValueError):
                    done = True
                if not done:
                    continue
            attempts = int(record.get("attempts") or 0)
            if attempts and time.time() - float(record.get("lastAttempt") or 0) < min(900, 30 * attempts):
                continue                      # 백오프 — 실패가 쌓일수록 드물게 재시도
            text = "\n\n".join(messages)
            body = {"root": str(root), "target": {"type": "agent", "source": source, "sid": sid},
                    "text": text, "_from_outbox": True}
            if record.get("model"):
                body["model"] = str(record["model"])
            if record.get("effort"):
                body["effort"] = str(record["effort"])
            try:
                mobile_send(body)
            except ValueError:
                _outbox_note_failure(source, sid)   # 전달 확인 실패 — 보류 유지 + 백오프
                continue
            entry.unlink(missing_ok=True)
            delivered += 1
        except Exception:
            continue                          # 한 건이 실패해도 나머지는 계속
    return delivered


def _pid_gone(pid: int) -> bool:
    """이 프로세스가 정말 사라졌나.

    os.kill(pid, 0) 만으로는 부족하다 — **좀비**(죽었지만 부모가 아직 안 거둔 상태)도 살아
    있다고 답한다. 그걸 "안 죽었다"로 읽으면 멀쩡한 인수인계까지 보류로 떨어진다(테스트가
    이 과함을 잡았다). ps 의 상태가 Z 면 죽은 것으로 센다."""
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                               capture_output=True, text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False         # 확인 불가 — 살아 있다고 본다(둘로 갈라지는 쪽을 피한다)
    return state.startswith("Z") or not state


def _takeover_agent(source: str, sid: str, pid: int) -> bool:
    """붙들고 있는 프로세스를 정중히 끊고(SIGTERM) 세션을 넘겨받는다.

    SIGKILL 로 시작하지 않는 이유: CLI 가 트랜스크립트를 flush 할 틈을 줘야 resume 이 깨끗하다.
    죽지 않으면 마지막에만 SIGKILL."""
    if pid <= 1:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.time() + TAKEOVER_TIMEOUT_S
    while time.time() < deadline:
        time.sleep(0.05)
        try:
            os.kill(pid, 0)
        except OSError:
            break
    else:
        try:
            os.kill(pid, signal.SIGKILL)
            time.sleep(0.1)
        except OSError:
            pass
    # **정말 죽었는지 확인한다.** 예전엔 쏘고 나서 무조건 True 를 냈다 — Claude 데스크톱 앱은
    # 죽은 프로세스를 되살리므로 "끊었다"가 사실이 아니었고, 마리나가 그 말을 믿고 resume 을
    # 띄워 **같은 대화가 둘**이 됐다(실측 2026-08-25: 원격 사이드바에 같은 세션 두 줄,
    # pid 85133[마리나 resume] + pid 9837[데스크톱 앱]). 둘이 같은 세션 파일에 쓰면 답이 엇갈린다.
    if not _pid_gone(pid):
        return False         # 아직 살아 있다. 성공을 지어내지 않는다.
    try:
        import marina_agent_procs

        marina_agent_procs.forget(source, sid)   # 넘겨받았으니 옛 기록으로 다시 입양되면 안 된다
    except Exception:
        pass
    return True


def _native_agent_active(root: Path, source: str, sid: str) -> bool:
    """이 세션 **하나**가 지금 작업 중인가.

    예전엔 agents_payload(refresh=True) 를 불렀다 — claude·codex 전체 세션 재발견 + ps + lsof,
    실측 2.2초. 이 판정을 보내기·설정 변경이 _AGENT_SEND_LOCK 을 쥔 채 기다리고 드레이너가
    3초마다 되풀이해서, 마리나 전체가 굼떠 보였다(형: "적용 자체도 엄청 느리네").
    답에 필요한 건 그 세션의 트랜스크립트·훅·프로세스 신호뿐이다(~10ms). 판정 규칙은
    agents_payload 와 같은 캐논 하나(resolve_session_liveness)라 결과도 달라지지 않는다."""
    try:
        path = agent_transcript_path(root, source, sid)
    except ValueError:
        return False          # 트랜스크립트가 없다 = 아직 시작 전이거나 만료 — 작업 중일 수 없다
    canonical = root.resolve()
    resolved = resolve_session_liveness(
        source, sid, canonical,
        native=_native_agent_status(path, source),
        event=latest_agent_event(source, sid, canonical),
        live_cwds=_live_agent_cwds(False),
        live_tids=_live_agent_tids(False),
    )
    return str(resolved.get("status") or "") == "working"


def _agent_input_pause() -> None:
    # Codex treats Enter inside its 120ms paste window as a newline.
    time.sleep(AGENT_INPUT_SETTLE_S)


def _agent_delivery(source: str, requested: str = "") -> str:
    requested = requested.strip().lower()
    if source == "codex":
        if requested not in ("", "steer", "queue"):
            raise ValueError("Codex delivery는 steer 또는 queue여야 합니다")
        return requested or "steer"
    if source == "claude":
        if requested not in ("", "queue"):
            raise ValueError("Claude 실행 중 메시지는 queue로 전달됩니다")
        return "queue"
    raise ValueError("unknown agent source")


# 갓 띄운 CLI 는 화면을 다 그리기까지 몇 초 걸린다. 그 전에 친 키는 **통째로 사라진다** —
# 실측(2026-08-24): 방을 열자마자 보낸 첫 메시지가 흔적 없이 없어졌고(트랜스크립트 자체가
# 안 생김) 마리나는 "보냈다"고 답했다. 그래서 새 세션에는 화면이 잠잠해질 때까지 기다렸다 친다.
_FRESH_READY_TIMEOUT_S = 25.0


def _await_agent_ready(tid: str) -> bool:
    """CLI 가 입력을 받을 준비가 됐나 — 출력이 멎는 것으로 본다(부팅 중엔 계속 그린다)."""
    mark = term_output_mark(tid)
    if mark < 0:
        return True          # 관찰 불가(분리된 PTY 등) — 막지 않는다
    return bool(term_await_redraw(tid, mark, quiet=0.6, timeout=_FRESH_READY_TIMEOUT_S))


def _agent_retry_state(tid: str, status: str) -> dict[str, Any] | None:
    """작업 중인 세션의 화면을 훑어 '재시도 중'을 읽는다.

    작업 중일 때만 본다 — 놀고 있는 세션의 옛 오류 줄까지 읽으면 지나간 일로 겁을 준다.
    화면을 못 읽으면 None(관찰 불가는 사실이 아니다)."""
    if not tid or status != "working":
        return None
    try:
        return api_retry(term_tail(tid, 1200))
    except Exception:
        return None


def _deliver_agent_input(tid: str, source: str, text: str, requested: str = "",
                         fresh: bool = False) -> str:
    if not text:
        raise ValueError("text 필요")
    delivery = _agent_delivery(source, requested)
    if fresh:
        _await_agent_ready(tid)
    term_input(tid, text)
    _agent_input_pause()
    term_input(tid, "\t" if source == "codex" and delivery == "queue" else "\r")
    return delivery


_SLASH_CONFIRM_TIMEOUT_S = 3.0


def _await_transcript_markers(transcript: Path, offset: int, markers: list[str],
                              timeout: float, any_of: bool = False) -> bool:
    """offset 이후 append 된 바이트에 마커가 나타날 때까지 폴링한다 — 입력이 진짜 도착했는지의
    유일한 물증. 쳤다고 믿지 말 것: 실측에서 유휴 TUI 에 친 입력이 2시간 반 동안 전부(메시지·
    슬래시 모두) 흔적 없이 사라진 적이 있다(컨텍스트 만료 상태의 CLI 가 삼킴, 2026-08-16)."""
    deadline = time.time() + timeout
    while True:
        try:
            with transcript.open("rb") as handle:
                handle.seek(offset)
                appended = handle.read().decode("utf-8", errors="ignore")
        except OSError:
            appended = ""
        found = (any if any_of else all)(marker in appended for marker in markers)
        if found:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.3)


def _confirm_slash_commands(transcript: Path, offset: int, arguments: list[str],
                            timeout: float | None = None) -> bool:
    """슬래시 명령이 진짜 실행됐는지 확인한다 — 실행된 명령은 즉시 `<command-args>…</command-args>`
    행을 남긴다(질문 캡처 훅의 settled 와 같은 패턴)."""
    wanted = [f"<command-args>{argument}</command-args>" for argument in arguments]
    return _await_transcript_markers(
        transcript, offset, wanted, _SLASH_CONFIRM_TIMEOUT_S if timeout is None else timeout)


def _delivery_marker(text: str) -> str:
    """메시지 전달 확인용 마커 — 원문에서 JSON 이스케이프에 안 걸리는(따옴표·역슬래시·제어문자
    없는) 조각을 고른다. 트랜스크립트는 UTF-8 원문 그대로라 이 조각은 바이트로 그대로 나타난다."""
    runs = re.findall(r'[^"\\\x00-\x1f]{6,}', text)
    return max(runs, key=len) if runs else ""


_DELIVERY_CONFIRM_TIMEOUT_S = 4.0


def _confirm_text_delivery(transcript: Path, offset: int, text: str,
                           timeout: float | None = None) -> bool:
    """유휴 세션에 친 메시지가 트랜스크립트에 user 행으로 남았는지 확인한다.

    마커를 못 뽑는 텍스트(전부 특수문자 등)는 확인 불가 — 그때만 성공으로 간주한다."""
    marker = _delivery_marker(text)
    if not marker:
        return True
    return _await_transcript_markers(
        transcript, offset, [marker], _DELIVERY_CONFIRM_TIMEOUT_S if timeout is None else timeout)


# 컨텍스트 만료로 삼킨 세션의 회복. 실측(2026-08-16): 컨텍스트가 꽉 찬 유휴 claude TUI 는
# 메시지도 슬래시 명령도 흔적 없이 버린다. 형이 실제로 뚫은 순서를 그대로 자동화한다 —
# 새 PTY 로 resume → /compact → 압축이 끝나면 전달(압축 중 타이핑은 큐에 남아 안전함이 실측됨).
_CONTEXT_COMPACT_PERCENT = 80.0
_COMPACT_CONFIRM_ROW = "<command-name>/compact</command-name>"
_COMPACT_DONE_MARKERS = ['"isCompactSummary":true', "Compacted (ctrl+o"]
_COMPACT_WAIT_MAX_S = 15 * 60


def _compact_wedged_claude(root: Path, sid: str, tid: str, transcript: Path) -> bool:
    """입력을 삼키는 유휴 claude PTY 에 /compact 를 먹인다. 반환: 압축이 시작됐는지(명령 행 확인).

    ① 그 자리에서 /compact — 명령 행이 남으면 성공. ② 안 남으면 그 TUI 는 명령도 삼키는
    상태(모달 등)다: PTY 를 접고 새 resume 에서 /compact(새 TUI 는 명령을 받는 것이 실측됨).
    유휴일 때만 불린다 — 작업 중인 턴을 죽이는 일은 없다."""

    def compact_into(target_tid: str, timeout: float) -> bool:
        offset = transcript.stat().st_size
        term_input(target_tid, "/compact")
        _agent_input_pause()
        term_input(target_tid, "\r")
        return _await_transcript_markers(transcript, offset, [_COMPACT_CONFIRM_ROW], timeout)

    try:
        if compact_into(tid, 2.0):
            return True
        term_kill(tid)                       # 명령까지 삼킨다 — 유휴이므로 접어도 잃을 턴이 없다
        reopened = term_open(root, agent_source="claude", agent_sid=sid)
        # 새 TUI 부팅 전에 타이핑해도 PTY 가 버퍼링한다 — 확인 타임아웃만 넉넉히 준다.
        return compact_into(str(reopened["tid"]), 8.0)
    except (OSError, ValueError):
        return False


def _confirm_screen_echo(tid: str, text: str, timeout: float = 4.0) -> bool:
    """친 글자가 화면에 남았나 — 갓 띄운 세션의 유일한 도착 증거.

    TUI 는 친 것을 입력줄에 그대로 그린다. 좁은 칸에서 줄바꿈·재그리기가 섞이므로 **앞부분
    한 조각**만 본다(공백 제거 후 비교 — ZLE 가 칸 맞춤으로 공백을 끼워 넣는다)."""
    조각 = "".join(str(text).split())[:12]
    if not 조각:
        return True
    마감 = time.time() + timeout
    보였다 = False
    while time.time() < 마감:
        화면 = "".join(str(term_tail(tid, 4000)).split())
        if 화면:
            보였다 = True
        if 조각 in 화면:
            return True
        time.sleep(0.3)
    # **화면을 한 번도 못 읽었으면 판정하지 않는다**(fail-open). 분리된 PTY·재시작 복원처럼
    # 관찰 자체가 불가능한 경우가 있는데, 그걸 "안 갔다"로 읽으면 멀쩡한 전달에 대고 다시
    # 보내라고 한다. 증거가 없는 것과 못 갔다는 증거는 다르다.
    return not 보였다


def _deliver_to_live_agent(root: Path, source: str, sid: str, tid: str, text: str,
                           requested: str, from_outbox: bool) -> dict[str, Any]:
    """살아있는 PTY 로의 전달. **유휴 claude 는 도착을 트랜스크립트로 확인한다** — 실측에서
    컨텍스트 만료된 CLI 가 형 메시지를 2시간 반 동안 소리 없이 버렸고, marina 는 그동안
    "보냈다"고 보고했다(2026-08-16). 확인 실패면 보류함에 보존하고, 컨텍스트가 가득이면
    /compact 회복을 시작한다. 성공을 지어내지 않는다.

    busy claude(queue 전달)와 codex 는 종전대로 — 확인 행이 응답 종료 전엔 안 나타난다."""
    transcript: Path | None = None
    if source == "claude" and not _native_agent_active(root, source, sid):
        try:
            candidate = agent_transcript_path(root, source, sid)
            transcript = candidate if candidate.is_file() else None
        except (OSError, ValueError):
            transcript = None
    if transcript is None:
        # 트랜스크립트가 없다 = 아직 한 턴도 안 돈 **갓 띄운 세션**이다. 준비를 기다렸다 치고,
        # 도착을 **화면 메아리**로 확인한다(확인할 트랜스크립트가 없으니 화면이 유일한 물증).
        delivery = _deliver_agent_input(tid, source, text, requested, fresh=True)
        if not _confirm_screen_echo(tid, text):
            # 성공을 지어내지 않는다 — 화면에 흔적이 없으면 형이 다시 보낼 수 있게 알린다.
            return {"ok": False, "tid": tid, "opened": False, "delivery": delivery,
                    "error": "아직 준비가 안 됐어요 — 잠시 뒤 다시 보내주세요"}
        return {"ok": True, "tid": tid, "opened": False, "delivery": delivery}
    offset = transcript.stat().st_size
    delivery = _deliver_agent_input(tid, source, text, requested)
    if _confirm_text_delivery(transcript, offset, text):
        # 여기까지 왔다 = 한가한 세션에 넣고 도착까지 확인했다. 그런데 claude 의 전달 방식은
        # 언제나 "queue" 라, 화면이 놀고 있던 세션에도 "작업 끝나면 전달돼요 · 대기열"을 띄웠다
        # (형: "바로바로 접수된거로 표현"). 줄을 선 것과 바로 받은 것은 다른 사실이다.
        return {"ok": True, "tid": tid, "opened": False, "delivery": "accepted"}
    if from_outbox:
        raise ValueError("전달 확인 실패 — 보류 유지")
    since = float(_outbox_record(source, sid).get("compactingSince") or 0)
    compacting = 0 < time.time() - since < _COMPACT_WAIT_MAX_S   # 이미 압축 중 — 또 손대지 않는다
    extra: dict[str, Any] = {}
    if not compacting:
        percent = agent_usage_from_path(transcript, "claude").get("contextPercent")
        if isinstance(percent, (int, float)) and percent >= _CONTEXT_COMPACT_PERCENT:
            compacting = _compact_wedged_claude(root, sid, tid, transcript)
            if compacting:
                extra = {"compactingSince": time.time(),
                         "compactOffset": transcript.stat().st_size}
    queued = mobile_outbox_put(root, source, sid, text, extra=extra)
    return {"ok": True, "tid": tid, "opened": False, "delivery": "held",
            "compacting": compacting, **queued}


def _apply_live_claude_settings(tid: str, model: str, effort: str,
                                transcript: Path | None = None) -> bool:
    """Claude Code 의 슬래시 명령에 **인자를 실어** 보낸다 — `/model <name>`·`/effort <level>`.

    codex 처럼 목록을 열고 화살표를 세어 내려갈 필요가 없다(그 방식은 목록이 하나만 바뀌어도
    엉뚱한 걸 고른다). 값 검증은 CLI 인자를 만들 때와 **같은 규칙**을 재사용한다 — 두 경로가
    서로 다른 걸 허용하면 한쪽에서만 통과하는 값이 생기다. transcript 를 주면 실행 여부를
    행으로 확인하고, 확인 못 하면 False — 성공을 지어내지 않는다."""
    if not (model or effort):
        return False
    _agent_cli("claude", "", model=model, effort=effort)   # 규칙 위반이면 여기서 ValueError
    offset = -1
    if transcript is not None:
        try:
            offset = transcript.stat().st_size
        except OSError:
            offset = -1
    for command, argument in (("/model", model), ("/effort", effort)):
        if not argument:
            continue
        term_input(tid, f"{command} {argument}")
        _agent_input_pause()
        term_input(tid, "\r")
        _agent_input_pause()
    if offset < 0:
        return True
    return _confirm_slash_commands(transcript, offset, [a for a in (model, effort) if a])


def _apply_live_agent_settings(root: Path, source: str, sid: str, tid: str,
                               model: str, effort: str) -> bool:
    """살아있는 marina 소유 PTY 에 모델·추론강도를 **지금** 먹인다.

    **작업 중이면 하지 않는다.** 응답 중에 슬래시를 치면 명령이 아니라 메시지로 큐에 들어간다.
    그땐 예약으로 남고, 다음 유휴 전송 때 회수된다(mobile_send)."""
    if not tid or not (model or effort):
        return False
    if _native_agent_active(root, source, sid):
        return False
    transcript: Path | None = None
    if source == "claude":
        try:
            transcript = agent_transcript_path(root, source, sid)
        except ValueError:
            transcript = None      # 트랜스크립트가 아직 없으면 확인 없이 친다(새 세션 직후)
    applied = (_apply_live_codex_settings(tid, model, effort) if source == "codex"
               else _apply_live_claude_settings(tid, model, effort, transcript) if source == "claude"
               else False)
    if applied:
        # current 는 트랜스크립트에서 읽는데 다음 응답 전엔 새 행이 없다 — 그 공백 동안
        # 화면이 옛 모델로 되돌아가지 않게 적용 사실을 기억해 둔다.
        _record_applied_session_settings(root, source, sid, model, effort)
    return applied


def _apply_live_codex_settings(tid: str, model: str, effort: str) -> bool:
    """Drive Codex's native /model picker in its Marina-owned PTY."""
    models = (mobile_agent_options().get("codex") or {}).get("models") or []
    model_index = next((index for index, item in enumerate(models)
                        if isinstance(item, dict) and item.get("value") == model), None)
    if model_index is None:
        return False
    model_item = models[model_index]
    efforts = [str(value) for value in (model_item.get("efforts") or [])]
    if effort and effort not in efforts:
        return False

    term_input(tid, "/model")
    _agent_input_pause()
    term_input(tid, "\r")
    _agent_input_pause()
    term_input(tid, "\x1b[A" * (len(models) + 2) + "\x1b[B" * model_index + "\r")
    _agent_input_pause()
    if effort:
        effort_index = efforts.index(effort)
        term_input(tid, "\x1b[A" * (len(efforts) + 2) + "\x1b[B" * effort_index + "\r")
    else:
        term_input(tid, "\r")
    _agent_input_pause()
    return True


# MOBILE_UPLOADS_DIR 은 marina_state 에 산다(session-file 서빙도 같은 폴더를 알아야 해서).


def upload_usage() -> dict[str, int]:
    """폰에서 보낸 사진이 얼마나 쌓였나. 숫자 없이 "정리할까요?" 는 무서워서 못 누른다."""
    files = 0
    total = 0
    try:
        for item in MOBILE_UPLOADS_DIR.iterdir():
            if item.is_file():
                files += 1
                total += item.stat().st_size
    except OSError:
        pass
    return {"files": files, "bytes": total}


def mobile_clear_uploads(body: dict[str, Any]) -> dict[str, Any]:
    """폰에서 보낸 사진을 정리한다 — 폰에서 만들 수 있는데 지울 길이 없던 것(형 지적).

    기본은 **오래된 것만**이다. 최근 사진은 대화에 붙어 있어서 지우면 그 메시지의 그림이
    깨진다 — 전부 지우는 건 형이 명시할 때만.

    업로드 폴더 밖은 절대 안 건드린다. 경로가 새면 정리가 무기가 된다."""
    # 기본값은 **보수적으로** 30일이다. 예전엔 값이 없거나 깨지면 0(=전부 삭제)이었다 —
    # 되돌릴 수 없는 동작의 기본이 "전부"면 안 된다.
    raw = body.get("olderThanDays")
    try:
        days = 30 if raw is None else max(0, int(raw))
    except (TypeError, ValueError):
        days = 30
    cutoff = time.time() - days * 24 * 3600 if days else None
    removed = 0
    freed = 0
    try:
        base = MOBILE_UPLOADS_DIR.resolve()
    except OSError:
        return {"ok": True, "removed": 0, "freed": 0}
    for item in list(MOBILE_UPLOADS_DIR.glob("*")) if MOBILE_UPLOADS_DIR.is_dir() else []:
        try:
            if not item.is_file() or item.resolve().parent != base:
                continue        # 심링크로 밖을 가리키는 것도 여기서 걸린다
            stat = item.stat()
            if cutoff is not None and stat.st_mtime > cutoff:
                continue
            item.unlink()
            removed += 1
            freed += stat.st_size
        except OSError:
            continue
    return {"ok": True, "removed": removed, "freed": freed}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".svg"}
_UPLOAD_CONTENT_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp", ".heic": "image/heic", ".svg": "image/svg+xml",
    ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8",
}
_UPLOAD_MAX_BYTES = 20 * 1024 * 1024   # 20MB


def _safe_upload_name(filename: str) -> str:
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base) or "file"
    return base[:120]


def mobile_upload(root: Path, filename: str, data: bytes) -> dict[str, Any]:
    # 모바일 첨부: 파일을 MARINA_HOME/mobile-uploads 에 저장하고, 에이전트가 읽을 절대경로 + 썸네일 서빙 URL 을 돌려준다.
    # PTY 는 텍스트만 전달 가능하므로 send 시 이 절대경로를 프롬프트에 실어 보낸다(에이전트가 경로로 파일을 읽음).
    if not data:
        raise ValueError("빈 파일")
    if len(data) > _UPLOAD_MAX_BYTES:
        raise ValueError("파일이 너무 큽니다(최대 20MB)")
    safe = _safe_upload_name(filename)
    ext = os.path.splitext(safe)[1].lower()
    MOBILE_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        MOBILE_UPLOADS_DIR.chmod(0o700)
    except OSError:
        pass
    stored = f"{secrets.token_hex(8)}-{safe}"
    dest = MOBILE_UPLOADS_DIR / stored
    dest.write_bytes(data)
    try:
        dest.chmod(0o600)
    except OSError:
        pass
    token = mobile_token()
    url = f"/mobile/api/file?name={urllib.parse.quote(stored)}"
    if token:
        url += f"&token={urllib.parse.quote(token)}"
    return {"ok": True, "name": safe, "stored": stored, "path": str(dest), "url": url,
            "isImage": ext in _IMAGE_EXTS}


def mobile_upload_file(name: str) -> tuple[bytes, str]:
    # 서빙: 저장된 첨부 파일을 스트림. 경로탈출 방어 — MOBILE_UPLOADS_DIR 밖은 거부.
    safe = _safe_upload_name(name)
    dest = (MOBILE_UPLOADS_DIR / safe).resolve()
    root = MOBILE_UPLOADS_DIR.resolve()
    if root not in dest.parents or not dest.is_file():
        raise FileNotFoundError(name)
    ext = dest.suffix.lower()
    content_type = _UPLOAD_CONTENT_TYPES.get(ext, "application/octet-stream")
    return dest.read_bytes(), content_type


def mobile_uploads_path_prefix() -> str:
    return str(MOBILE_UPLOADS_DIR.resolve())


def mobile_send(body: dict[str, Any]) -> dict[str, Any]:
    root = safe_root(str(body.get("root", "")))
    target = body.get("target") if isinstance(body.get("target"), dict) else {}
    text = str(body.get("text") or "")
    target_type = str(target.get("type") or "shell")
    opened = False
    prompt_submitted = False
    took_over = False       # 붙들고 있던 프로세스를 끊고 넘겨받았는지 — 응답에 실어 UI 가 알린다
    if target_type == "term":
        tid = str(target.get("tid") or "")
        if not tid:
            raise ValueError("tid 필요")
        term_root = _term_root(tid)
        if term_root is None:
            raise ValueError("터미널 세션이 없어요")
        if term_root != root.resolve():
            raise ValueError("선택한 터미널이 worktree와 맞지 않습니다")
        # ＋Claude 로 갓 띄운 대화는 sid 가 없어 **터미널**로 보인다. 그 대화의 첫 메시지가
        # 이 길로 나가는데, 예전엔 준비도 안 기다리고 도착 확인도 없이 그냥 쳤다 — 부팅 중인
        # TUI 는 그 키를 통째로 삼키고, marina 는 "보냄"이라 답했다(형: "새채팅 보내면 왜
        # 안받냐"). 실측(2026-09-03, 같은 워크트리·같은 문장): launch 0.3초 뒤 타이핑은
        # 트랜스크립트조차 안 생겼고, 12초 뒤는 정상 도착했다.
        #
        # 준비 대기와 도착 확인은 에이전트 타겟 쪽에 이미 있었다(2026-08-24). 같은 규칙을
        # 여기에 **베껴 오지 않는다** — 길이 둘로 갈린 것이 애초에 이 버그의 원인이다.
        # 에이전트에게 보내는 길은 하나다.
        agent = _term_agent(tid)
        if agent:
            started = _start_pending_chat(root, tid, agent, text, body)
            if started is not None:
                return started
            return _deliver_to_live_agent(root, agent["source"], agent["sid"], tid, text,
                                          str(body.get("delivery") or ""),
                                          from_outbox=bool(body.get("_from_outbox")))
    elif target_type == "agent":
        source = str(target.get("source") or "")
        sid = str(target.get("sid") or "")
        with _AGENT_SEND_LOCK:
            tid = _live_agent_tid(root, source, sid)
            if tid:
                # 예약해 둔 설정의 **회수 지점**이다. 예전엔 codex 만 여기서 적용하고 claude 는
                # 읽어놓고 아무것도 안 했다 — 그래서 살아있는 세션에선 바꾼 모델이 영영 안 먹고
                # 예약 배지만 남았다(형: "클로드는 펜딩이 아니라 그냥 안먹는거같은데").
                if (_recover_pending_settings(root, source, sid, tid) == "failed"
                        and source == "codex"):
                    raise ValueError("예약한 모델 설정을 현재 CLI에 적용할 수 없어요. 세션을 다시 열어주세요")
                return _deliver_to_live_agent(root, source, sid, tid, text,
                                              str(body.get("delivery") or ""),
                                              from_outbox=bool(body.get("_from_outbox")))
            # 여기까지 왔다 = 조작 가능한 PTY 가 없다. 이중 실행 판정은 **세션(sid) 단위**다
            # (워크트리 단위로 보면 같은 워크트리의 다른 세션까지 통째로 막힌다 — 워크트리 하나에
            # 터미널·데스크톱·모바일 세션이 공존하므로 "워크트리=세션 1:1" 은 전송 타게팅엔 안 맞는다).
            #
            # **작업 중인 세션은 절대 끊지 않는다** — 몇 시간짜리 진행을 끼어들기로 날릴 수 없다.
            # 보류함에 넣고, 유휴가 되는 순간 드레이너가 인수인계 후 전달한다(그땐 잃을 게 없다).
            if _native_agent_active(root, source, sid):
                if body.get("_from_outbox"):
                    # 드레이너가 유휴를 보고 들어왔는데 그새 작업이 다시 시작됐다 — 보류를 유지한다.
                    raise ValueError("세션이 다시 작업 중입니다 — 보류 유지")
                queued = mobile_outbox_put(root, source, sid, text,
                                           str(body.get("model") or ""), str(body.get("effort") or ""))
                return {"ok": True, "tid": "", "opened": False, "delivery": "queue", **queued}
            # 여기부터는 유휴 세션이다. 붙들고 있는 프로세스를 지목할 수 있으면 끊고 넘겨받는다.
            # 지목 못 해도(데스크톱 앱처럼 pid 를 모르는 경우) resume 으로 이어받는다 — 유휴 상태라
            # 진행 중인 작업이 없고, "다른 앱에서 하던 걸 모바일로 잇는다"가 이 기능의 목적이다.
            holder = _agent_holder_pid(root, source, sid)
            if holder:
                took_over = _takeover_agent(source, sid, holder)
                if not took_over:
                    # 못 끊었다 = 다른 앱(주로 Claude 데스크톱)이 그 대화를 계속 쥐고 있다.
                    # 여기서 resume 을 띄우면 **같은 대화가 둘**이 되어 답이 엇갈린다.
                    # 보류함에 넣고 사실대로 말한다 — 저쪽에서 놓으면 드레이너가 전달한다.
                    if body.get("_from_outbox"):
                        raise ValueError("아직 다른 앱이 그 대화를 쥐고 있어요 — 보류 유지")
                    queued = mobile_outbox_put(root, source, sid, text,
                                               str(body.get("model") or ""), str(body.get("effort") or ""))
                    return {"ok": True, "tid": "", "opened": False, "delivery": "queue",
                            "heldBy": "other-app", **queued}
            saved = mobile_pending_session_settings(root, source, sid)
            model = str(body.get("model") if "model" in body else saved["model"])
            effort = str(body.get("effort") if "effort" in body else saved["effort"])
            options = {
                "agent_source": source,
                "agent_sid": sid,
                "agent_prompt": text,
            }
            if model:
                options["agent_model"] = model
            if effort:
                options["agent_effort"] = effort
            result = term_open(root, int(body.get("cols") or 80), int(body.get("rows") or 24), **options)
            tid = str(result["tid"])
            opened = not bool(result.get("reused"))
            # 새로 띄웠으면 프롬프트가 CLI 인자로 이미 실려 갔다. **재사용**이면 그 PTY 는 이미 돌고
            # 있어서 인자를 다시 줄 수 없다 — 아래에서 타이핑으로 넣어야 한다. 예전엔 무조건
            # 넣은 걸로 쳐서, 재사용 분기에 걸리면 형 메시지가 조용히 사라졌다.
            prompt_submitted = opened
            _clear_pending_session_settings(root, source, sid)
    else:
        result = term_open(root, int(body.get("cols") or 80), int(body.get("rows") or 24))
        tid = str(result["tid"])
        opened = True
    if not prompt_submitted:
        term_input(tid, _input_payload(text))
    result = {"ok": True, "tid": tid, "opened": opened}
    if took_over:
        result["takeover"] = True
    return result


# ── 이 대화가 **어떤 하네스로 떴는지** 보여준다(읽기 전용). ─────────────────────────────
# 마리나는 이미 하네스 노릇을 절반 하고 있다 — SessionStart 훅이 문맥 한 줄을 넣고, PreToolUse
# 훅 넷이 Bash·보호파일·appdata 를 막고, 플러그인이 스킬·커맨드를 싣고, profile/lean 이 CLI
# 플래그를 붙인다. 그런데 그게 **전부 안 보이는 데서** 일어나고 전 프로젝트가 같은 값을 쓴다.
# 프로젝트마다 다르게 주려면 먼저 지금 뭘 주고 있는지 보여야 한다(형 2026-09-10: "안 써봐서
# 확신이 안 서"). 그래서 이 화면이 먼저고, 편집은 여기 없다.
_HARNESS_FLAG_LABEL = {
    "--disallowedTools": "이 도구는 못 쓴다",
    "--tools": "이 도구만 쓴다",
    "--strict-mcp-config": "MCP 는 명시한 것만",
    "--append-system-prompt": "지시문을 덧붙였다",
    "--model": "모델",
    "--effort": "생각 깊이",
    "--resume": "이어붙인 세션",
}


def _plugin_dir() -> Path:
    """플러그인 루트(hooks/·skills/·commands/ 가 있는 곳). scripts/ 의 부모다."""
    return Path(__file__).resolve().parent.parent


def _harness_hooks() -> list[dict[str, Any]]:
    """hooks.json 이 거는 것들 — 이벤트별로 몇 개를 어디에 거는지. 못 읽으면 빈 목록(fail-open):
    이 화면은 진단용이라, 한 칸을 못 채웠다고 나머지까지 감출 이유가 없다."""
    try:
        raw = (_plugin_dir() / "hooks" / "hooks.json").read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return []
    나온것: list[dict[str, Any]] = []
    for event, groups in (data.get("hooks") or {}).items():
        for group in groups if isinstance(groups, list) else []:
            훅들 = group.get("hooks") if isinstance(group, dict) else None
            for hook in 훅들 if isinstance(훅들, list) else []:
                명령 = str((hook or {}).get("command") or "")
                나온것.append({
                    "event": str(event),
                    "matcher": str((group or {}).get("matcher") or ""),
                    # 경로 전체를 보여줄 이유가 없다 — 폰 화면에서 스크립트 이름이면 충분하다.
                    # 인자가 붙은 명령("…/marina-worktree-hook.sh" create)도 스크립트 이름만
                    "script": next((t.rsplit("/", 1)[-1] for t in re.split(r'[\s"]+', 명령) if t.endswith((".sh", ".py"))),
                                   명령.rstrip('"').rsplit("/", 1)[-1]),
                })
    return 나온것


def _harness_bundled() -> dict[str, list[str]]:
    """플러그인이 세션에 싣는 스킬·커맨드 이름."""
    묶음: dict[str, list[str]] = {"skills": [], "commands": []}
    try:
        묶음["skills"] = sorted(d.name for d in (_plugin_dir() / "skills").iterdir() if d.is_dir())
    except OSError:
        pass
    try:
        묶음["commands"] = sorted(f.stem for f in (_plugin_dir() / "commands").glob("*.md"))
    except OSError:
        pass
    return 묶음


def _harness_flags(launch: list[str]) -> tuple[list[dict[str, str]], str]:
    """띄울 때 쓴 argv 를 (플래그 목록, 덧붙인 지시문) 으로 가른다.

    지시문은 따로 뺀다 — 한 줄이 아니라 문단이라 플래그 목록에 섞으면 나머지가 안 보인다."""
    플래그: list[dict[str, str]] = []
    지시문 = ""
    i = 1 if launch else 0            # [0] 은 엔진 이름
    while i < len(launch):
        낱말 = str(launch[i])
        if not 낱말.startswith("-"):
            i += 1
            continue
        값: list[str] = []
        j = i + 1
        while j < len(launch) and not str(launch[j]).startswith("-"):
            값.append(str(launch[j]))
            j += 1
        if 낱말 == "--append-system-prompt":
            지시문 = " ".join(값)
            플래그.append({"flag": 낱말, "value": "", "label": _HARNESS_FLAG_LABEL.get(낱말, "")})
        else:
            플래그.append({"flag": 낱말, "value": " ".join(값),
                           "label": _HARNESS_FLAG_LABEL.get(낱말, "")})
        i = j
    return 플래그, 지시문


def mobile_harness(body: dict[str, Any]) -> dict[str, Any]:
    """이 대화가 뜰 때의 하네스 + 지금 프로젝트 설정.

    **되계산하지 않는다.** 뜰 때 쓴 argv 를 그대로 읽는다 — 하네스는 뜰 때 정해지고 도는
    세션엔 안 붙으므로, 지금 설정으로 그려주면 화면이 거짓말을 한다. 그리고 그 거짓말이
    하필 "바꿨으면 다시 띄워야 한다"는 사실을 가린다. 둘을 나란히 놓고 다르면 말해준다."""
    root = safe_root(str(body.get("root") or ""))
    source = str(body.get("source") or "")
    if source not in ("claude", "codex"):
        raise ValueError("source 는 claude 또는 codex")
    sid = str(body.get("sid") or "")
    agent: dict[str, Any] = {}
    resolved = root.resolve()
    for item in term_list().get("sessions", []):
        후보 = item.get("agent") or {}
        if (str(후보.get("source") or "") == source and str(후보.get("sid") or "") == sid
                and str(item.get("root") or "") == str(resolved)):
            agent = 후보
            break
    launch = [str(x) for x in (agent.get("launch") or [])]
    플래그, 지시문 = _harness_flags(launch)
    지금 = {"profile": _project_profile(root), "lean": _project_lean(root)}
    떴을때 = {"profile": str(agent.get("profile") or ""), "lean": bool(agent.get("lean"))}
    return {
        # 마리나가 안 띄운 세션(손으로 띄워 입양된 것)은 argv 가 없다. 지어내지 않고 모른다고 한다.
        "launched": bool(launch),
        "engine": source,
        "model": str(agent.get("model") or ""),
        "effort": str(agent.get("effort") or ""),
        "flags": 플래그,
        "systemPrompt": 지시문,
        "atLaunch": 떴을때,
        "now": 지금,
        # 뜰 때와 지금이 다르면 **다시 띄워야** 반영된다 — 화면이 그걸 말하게 한다.
        "stale": bool(launch) and 떴을때 != 지금,
        "hooks": _harness_hooks(),
        "bundled": _harness_bundled(),
    }


def mobile_restart_chat(body: dict[str, Any]) -> dict[str, Any]:
    """이 대화를 끄고 같은 자리에 새로 띄운다 — **한 번 눌러서**.

    왜 필요한가: 방을 띄울 때 정해지는 것들이 있다(모델·프로필 플래그 — 예: 채팅방의
    --disallowedTools Artifact). 이미 도는 세션에는 안 붙으므로 설정을 바꾸면 새로 시작해야
    한다. 그런데 지금까지는 ⋯ 패널에서 [끄기] 누르고 [＋Claude] 를 다시 누르는 두 단계였고,
    그건 개발자한테나 자연스러운 순서다(형: "비개발자한테 하라하면 못할거같은데").

    대화 기록은 그대로 남는다 — 프로세스만 새로 뜬다."""
    root = safe_root(str(body.get("root") or ""))
    source = str(body.get("source") or "")
    if source not in ("claude", "codex"):
        raise ValueError("source 는 claude 또는 codex")
    sid = str(body.get("sid") or "")
    tid = _live_agent_tid(root, source, sid)
    if tid:
        term_kill(tid)
    result = term_open(root, int(body.get("cols") or 80), int(body.get("rows") or 24),
                       agent_source=source, agent_sid="",
                       agent_prompt=str(body.get("prompt") or ""),
                       agent_model=str(body.get("model") or ""),
                       agent_effort=str(body.get("effort") or ""))
    return {"ok": True, "tid": str(result.get("tid") or ""), "source": source,
            "closed": bool(tid)}


def mobile_launch(body: dict[str, Any]) -> dict[str, Any]:
    """이 워크트리에서 에이전트 **새 세션**을 띄운다(resume 아님).

    sid 는 시작 시점에 알 수 없다 — 훅이 남기는 {sid, pid} 를 marina 가 입양(adopt_agent_terms)할 때
    이 PTY 에 붙는다. 그전까지는 터미널 세션으로 보이고, 첫 프롬프트를 보내면 에이전트로 승격된다."""
    root = safe_root(str(body.get("root", "")))
    source = str(body.get("source") or "")
    if source not in ("claude", "codex"):
        raise ValueError("source 는 claude 또는 codex")
    # **첫 메시지를 같이 넘긴다.** 안 넘기면 빈 세션만 뜨고 아무 일도 안 한다 — 새 일감이
    # "무슨 일을 할까요?"를 물어놓고 그 말을 버리는 셈이었다(term_open 은 원래 받는다).
    result = term_open(root, int(body.get("cols") or 80), int(body.get("rows") or 24),
                       agent_source=source, agent_sid="",
                       agent_prompt=str(body.get("prompt") or ""),
                       agent_model=str(body.get("model") or ""),
                       agent_effort=str(body.get("effort") or ""))
    return {"ok": True, "tid": str(result.get("tid") or ""), "source": source}


# PostToolUse 훅이 상태파일을 지울 때까지 기다리는 상한. **질문 수에 비례해야 한다** —
# 질문이 여러 개면 셀렉터를 순서대로 확정하느라 그만큼 오래 걸린다. 고정 3.5초로 두었더니
# 질문 3개짜리 폼이 첫 시도에서 settled=False 로 떨어졌다(실측 2026-08-17 13:52:58, 형이 본
# 그 오류). 두 번째 시도는 같은 답으로 성공했다 — 실패가 아니라 **성급한 판정**이었다.
_ANSWER_CONFIRM_BASE_S = 3.5
_ANSWER_CONFIRM_PER_QUESTION_S = 2.0
_ANSWER_CONFIRM_POLL_S = 0.15
# 질문 사이는 **자지 않고** 화면이 다시 그려지길 기다린다(term_await_redraw).
_ANSWER_REDRAW_TIMEOUT_S = 3.0     # 다음 질문이 그려지길 기다리는 상한


def _answer_confirm_timeout(questions: int) -> float:
    return _ANSWER_CONFIRM_BASE_S + _ANSWER_CONFIRM_PER_QUESTION_S * max(0, int(questions) - 1)
_ANSWER_LOG = MARINA_HOME / "answer-debug.log"


def _answer_log(message: str) -> None:
    """질문 응답 경로 계측(임시). 다중선택 전달 실패의 원인을 좁히면 걷어낸다.

    데몬 로그(dashboard.log)는 접근 로그로 넘쳐서 묻힌다 — 전용 파일로 남긴다."""
    try:
        with _ANSWER_LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except OSError:
        pass


def _await_answer_settled(sid: str, before: str, questions: int = 1) -> bool:
    """답이 실제로 셀렉터에 먹혔는지 확인. before 는 주입 직전의 상태파일 토큰.

    토큰이 사라지거나 바뀌면 그 AskUserQuestion 은 끝난 것(= 먹혔다). 상한까지 그대로면 안 먹힌
    것으로 보고한다 — 호출자(모바일)가 카드를 되살려 형이 다시 누를 수 있게."""
    if not before:
        return True     # 애초에 pending 질문이 없었다 — 확인할 근거가 없으니 판정하지 않는다
    deadline = time.monotonic() + _answer_confirm_timeout(questions)
    while time.monotonic() < deadline:
        time.sleep(_ANSWER_CONFIRM_POLL_S)
        if _question_state_token(sid) != before:
            return True
    return False


def _parse_answers(body: dict[str, Any]) -> list[Any]:
    """질문별 답. 질문 하나당 **여러 개**일 수 있고(multiSelect), **직접 쓴 글**일 수도 있다.

    받는 형태 — 새 것부터:
        answers=[[0,2], {"text": "직접 쓴 답"}, [1]] · optionIndexes=[0,1] · optionIndex=0

    질문별 텍스트가 필요한 이유: 예전엔 자유 입력이 "폼 전체에 텍스트 하나"였다. 질문 3개짜리
    폼에서 2번만 직접 쓰면 나머지 두 질문의 선택이 통째로 버려졌다.
    """
    raw = body.get("answers")
    if raw is None:
        legacy = body.get("optionIndexes")
        if legacy is None:
            legacy = [body.get("optionIndex", 0)]
        raw = [[value] for value in legacy] if isinstance(legacy, list) else None
    if not isinstance(raw, list) or not raw:
        raise ValueError("optionIndex 필요")
    if len(raw) > 20:
        raise ValueError("질문이 너무 많아요")
    answers: list[Any] = []
    for entry in raw:
        # 직접 쓴 답 — {"text": "…"} 또는 그냥 문자열.
        글 = entry.get("text") if isinstance(entry, dict) else (entry if isinstance(entry, str) else None)
        if 글 is not None:
            글 = str(글).strip()
            if not 글:
                # 빈 칸을 답으로 받아주면 셀렉터에서 조용히 1번이 확정된다 — 그게 이 버그였다.
                raise ValueError("답을 쓰거나 하나 골라주세요")
            answers.append({"text": 글[:2000]})
            continue
        values = entry if isinstance(entry, list) else [entry]
        if not values:
            raise ValueError("질문마다 최소 하나는 골라야 해요")
        if len(values) > 50:
            raise ValueError("선택이 너무 많아요")
        picked: list[int] = []
        for value in values:
            try:
                index = int(value)
            except (TypeError, ValueError):
                raise ValueError("optionIndex 필요")
            if index < 0 or index > 50:
                raise ValueError("optionIndex 범위")
            if index not in picked:
                picked.append(index)
        answers.append(sorted(picked))
    return answers


def _drive_selector(tid: str, picks: Any, multi_select: bool, options: int = 0) -> None:
    """셀렉터 한 개를 구동한다. 커서는 첫 옵션에서 시작한다고 가정.

    단일선택: 아래로 N칸 → Enter.

    다중선택: 각 항목으로 이동해 **Enter 로 토글** → 마지막에 **→(오른쪽)** 로 Submit 창으로 옮겨
    Enter 로 제출. 실제 셀렉터를 PTY 로 띄워 확인한 계약이다:

        ←  ☐ 선택   ✔ Submit  →
        ❯ 1. [ ] 가A
          2. [ ] 나B
        Enter to select · ↑/↓ to navigate · Esc to cancel

    예전엔 스페이스로 토글하고 Enter 로 확정한다고 봤는데 둘 다 틀렸다. 스페이스는 아예 무시되고
    Enter 는 '확정'이 아니라 '토글'이라, 마리나가 보낸 Space+Enter 는 **1번 항목만 체크해놓고
    제출은 하지 않았다** — 형이 본 "첫 항목만 선택된 채 안 감"이 정확히 이 상태다(로그에도
    settled=False 로 남았다). 제출은 목록 안이 아니라 **오른쪽 Submit 창**에 있다.
    """
    if isinstance(picks, dict) and picks.get("text"):
        # 자유 입력 줄은 **옵션 다음 줄**이다(실물 관찰):
        #     단일: ❯ 1. 빨강  2. 파랑  3. 초록  4. Type something.
        #     다중: ❯ 1. [ ] 빨강  2. [ ] 파랑  3. [ ] 초록  4. [ ] Type something
        # 그 줄로 내려가면 거기서 입력칸이 열리고, 친 글자가 그 줄에 찍힌다.
        # 커서를 안 옮기고 그냥 치면 글자는 버려지고 Enter 가 1번 옵션을 확정한다(형이 겪은 그 일).
        if options > 0:
            term_input(tid, "\x1b[B" * options)
            _agent_input_pause()
        term_input(tid, str(picks["text"])[:2000])
        _agent_input_pause()
        if multi_select:
            # 다중선택은 친 순간 [✔] 로 체크되지만 **제출이 한 단계 더 있다.** 화면을 키마다
            # 찍어 확인한 순서(2026-08-22):
            #     Tab      → 포커스가 `❯Submit` 으로 (화살표는 입력칸이 먹으므로 Tab 이어야 한다)
            #     Enter    → `Ready to submit your answers?` 확인 화면
            #     Enter    → 제출 (`✓ AskUserQuestion ×1`)
            # 트랜스크립트로 끝까지 확인했다: 쓴 문장이 그대로 답으로 기록된다.
            term_input(tid, "\t")
            _agent_input_pause()
            term_input(tid, "\r")
            _agent_input_pause()
        term_input(tid, "\r")
        return
    if not multi_select:
        target = picks[0] if picks else 0
        if target:
            term_input(tid, "\x1b[B" * target)
            _agent_input_pause()
        term_input(tid, "\r")
        return
    cursor = 0
    for target in picks:
        if target > cursor:
            term_input(tid, "\x1b[B" * (target - cursor))
            _agent_input_pause()
            cursor = target
        term_input(tid, "\r")         # 토글 — 스페이스가 아니다
        _agent_input_pause()
    term_input(tid, "\x1b[C")         # → Submit 창으로
    _agent_input_pause()
    term_input(tid, "\r")             # 제출


def _answer_as_text(questions: list[Any], answers: list[list[int]]) -> str:
    """고른 선택지를 **글**로 옮긴다 — 셀렉터가 죽은 세션에 이어받아 전달할 때 쓴다.

    인덱스가 아니라 라벨을 보낸다. 이어받은 세션엔 원래 tool call 이 없으므로 숫자는 의미가 없다."""
    lines: list[str] = []
    for position, picks in enumerate(answers):
        question = questions[position] if position < len(questions) else {}
        question = question if isinstance(question, dict) else {}
        options = question.get("options") if isinstance(question.get("options"), list) else []
        title = str(question.get("header") or question.get("question") or f"질문 {position + 1}").strip()
        if isinstance(picks, dict):
            # 직접 쓴 답 — 라벨로 옮길 게 없으니 형이 쓴 문장을 그대로 싣는다.
            lines.append(f"{title}: {str(picks.get('text') or '').strip()}")
            continue
        labels: list[str] = []
        for index in picks:
            option = options[index] if index < len(options) else None
            if isinstance(option, dict):
                labels.append(str(option.get("label") or option.get("value") or f"옵션 {index + 1}"))
            else:
                labels.append(f"옵션 {index + 1}")
        lines.append(f"{title}: {', '.join(labels)}" if labels else title)
    return "[모바일에서 선택]\n" + "\n".join(lines)


def _clear_pending_question(sid: str) -> None:
    """이어받아 답을 글로 전달했으면 그 질문은 끝난 것이다 — PostToolUse 가 올 수 없으니 직접 지운다."""
    try:
        (AGENT_QUESTIONS_DIR / f"claude-{sid}.json").unlink()
    except (OSError, FileNotFoundError):
        pass


def mobile_answer(body: dict[str, Any]) -> dict[str, Any]:
    # ① 질문 선택지 응답: AskUserQuestion 셀렉터(Claude Code 인터랙티브 목록)를 PTY 화살표+Enter 로 구동.
    # _apply_live_codex_settings 와 동일한 방식 — 커서가 첫 옵션에서 시작한다고 가정하고 아래로 N칸 이동 후 확정.
    #
    # 질문이 여러 개면 셀렉터도 여러 번 뜬다. 예전엔 첫 질문 하나만 확정하고 200 을 돌려줘서, 폼은
    # 2번째 질문에서 계속 대기 중인데 모바일은 "보냈다"고 카드를 지웠다 — 형이 겪은 "선택하는데 안
    # 가는데"의 재현 경로. 이제 전 질문을 순서대로 확정하고, 상태파일이 사라지는지로 결과를 확인한다.
    root = safe_root(str(body.get("root", "")))
    target = body.get("target") if isinstance(body.get("target"), dict) else {}
    if str(target.get("type") or "") != "agent":
        raise ValueError("에이전트 세션만 응답할 수 있어요")
    source = str(target.get("source") or "")
    sid = str(target.get("sid") or "")
    if source != "claude":
        raise ValueError("이 질문 응답은 Claude 세션만 지원해요")
    answer_text = str(body.get("text") or "")
    dismiss = bool(body.get("dismiss"))
    tid = _live_agent_tid(root, source, sid)
    if not tid:
        # 셀렉터를 쥔 PTY 가 없다 = 그 프로세스는 죽었거나 marina 밖에서 돈다. 예전엔 여기서 막았는데,
        # 전송은 이미 인수인계(--resume)로 뚫으면서 응답만 막는 건 일관성이 없다(형 지적).
        # 원래 tool call 은 프로세스와 함께 죽었으니 **고른 내용을 글로** 실어 세션을 이어받는다.
        # 작업 중이면 mobile_send 가 알아서 보류함에 넣고 유휴가 될 때 전달한다.
        pending = mobile_pending_question(source, sid) or {}
        questions = pending.get("questions") or []
        text = answer_text or _answer_as_text(questions, _parse_answers(body))
        _answer_log("no-tid: 세션을 이어받아 글로 전달 text=%r" % text[:120])
        result = mobile_send({"root": str(root), "target": {"type": "agent", "source": source, "sid": sid},
                              "text": text})
        _clear_pending_question(sid)
        return {**result, "viaResume": True, "settled": True,
                "delivery": result.get("delivery") or "resume"}
    before = _question_state_token(sid)
    if dismiss:
        # **질문 접기.** 셀렉터 맨 끝에 그 길이 있다(실물 확인 2026-08-22):
        #     ❯ 1. 빨강  2. 파랑  3. 초록  4. Type something.  5. Chat about this
        # 마지막 줄을 고르면 질문이 닫히고 에이전트는 "이 질문 말고 얘기하고 싶어한다"로 받는다.
        # 예전엔 접을 길이 아예 없어서, 답하기 싫은 질문이 뜨면 방치하는 수밖에 없었고
        # 그동안 에이전트는 계속 기다렸다(형 지적).
        pending = mobile_pending_question(source, sid) or {}
        questions = pending.get("questions") or []
        first = questions[0] if questions and isinstance(questions[0], dict) else {}
        options = first.get("options") if isinstance(first.get("options"), list) else None
        if not options:
            # 몇 칸 내려가야 할지 모르면 누르지 않는다 — 엉뚱한 줄에서 Enter 는 오답이 된다.
            raise ValueError("이 질문은 여기서 접을 수 없어요 — 골라서 답해주세요")
        _answer_log("dismiss: 옵션 %d개 → ↓%d(Chat about this)" % (len(options), len(options) + 1))
        term_input(tid, "\x1b[B" * (len(options) + 1))
        _agent_input_pause()
        term_input(tid, "\r")
        settled = _await_answer_settled(sid, before)
        return {"ok": True, "tid": tid, "dismissed": True, "settled": settled}
    if answer_text:
        # **직접 쓴 답은 목록 맨 끝의 자유 입력 줄에서 친다.**
        #
        # 실물 셀렉터(2026-08-22 PTY 관찰):
        #     ❯ 1. 빨강   2. 파랑   3. 초록   4. Type something.   5. Chat about this
        #        Enter to select · ↑/↓ to navigate · Esc to cancel
        # 그 줄로 **내려가면 거기서 입력칸이 열린다**(하단 힌트가 "ctrl+g to edit in Vim" 으로
        # 바뀌고, 친 글자가 그 줄에 찍힌다). 그러니 ↓×(옵션 수) → 타이핑 → Enter 다.
        #
        # 예전엔 커서를 안 옮기고 그냥 타이핑하고 Enter 를 쳤다. 목록 위에서 글자는 버려지고
        # Enter 는 커서에 있던 **1번 옵션**을 확정한다 — 형이 쓴 문장 대신 1번 답이 갔다.
        # 실증: ""부동산mcp"로 만들고 싶은 게 정확히 뭔가요?"="부동산 데이터 MCP 서버"(1번).
        pending = mobile_pending_question(source, sid) or {}
        questions = pending.get("questions") or []
        first = questions[0] if questions and isinstance(questions[0], dict) else {}
        options = first.get("options") if isinstance(first.get("options"), list) else None
        if not options:
            # 옵션 수를 모르면 **몇 칸 내려가야 하는지 모른다.** 찍어서 내려가면 엉뚱한 옵션
            # 위에서 Enter 를 치게 된다 — 그 오답이 바로 이 버그였다. 그럴 땐 셀렉터를 건드리지
            # 않고 글로 보낸다(작업 중이면 mobile_send 가 보류함에 넣는다).
            _answer_log("free-text: 옵션 수 모름 → 글로 전달 text=%r" % answer_text[:80])
            result = mobile_send({"root": str(root), "target": {"type": "agent", "source": source, "sid": sid},
                                  "text": answer_text[:2000]})
            _clear_pending_question(sid)
            return {**result, "ok": True, "text": True, "settled": True, "viaMessage": True,
                    "delivery": result.get("delivery") or "sent"}
        _answer_log("free-text: 옵션 %d개 → ↓%d 후 타이핑" % (len(options), len(options)))
        term_input(tid, "\x1b[B" * len(options))     # 마지막 옵션 다음 줄 = 자유 입력
        _agent_input_pause()
        term_input(tid, answer_text[:2000])
        _agent_input_pause()
        term_input(tid, "\r")
        settled = _await_answer_settled(sid, before)
        return {"ok": True, "tid": tid, "text": True, "settled": settled}

    answers = _parse_answers(body)
    # multiSelect 는 **훅이 잡아둔 질문 원본**에서 읽는다 — 클라이언트 주장을 믿지 않는다.
    pending = mobile_pending_question(source, sid) or {}
    questions = pending.get("questions") or []
    # 계측: 다중선택이 "답이 아예 안 감" 으로 실패하는데 키·간격·정렬·훅데이터가 전부 정상으로 확인됐다.
    # 남은 미지는 구동 직전/직후의 실제 상태뿐이라, 어느 분기를 어떤 입력으로 탔는지 남긴다.
    mark = term_output_mark(tid)      # -1 이면 관찰 불가 — 기다림 없이 진행한다(fail-open)
    _answer_log("drive: tid=%s answers=%r multi=%r before=%r" % (
        tid, answers, [bool(q.get("multiSelect")) if isinstance(q, dict) else None for q in questions], before))
    for position, picks in enumerate(answers):
        if position:
            # **시계가 아니라 화면을 본다.** 답을 하나 확정하면 CLI 가 다음 질문을 새로 그린다 —
            # 그 출력이 오고 잠잠해지는 것이 "그렸다"는 증거다. 고정 시간으로 자면 느린 순간엔
            # 그리기 전에 키가 들어가 어긋나고(형이 본 그 오류), 빠른 순간엔 쓸데없이 기다린다.
            # 못 기다려도 진행은 한다 — 여기서 멈추면 남은 질문에 아예 답을 못 한다.
            term_await_redraw(tid, mark, timeout=_ANSWER_REDRAW_TIMEOUT_S)
        mark = term_output_mark(tid)
        question = questions[position] if position < len(questions) else {}
        multi_select = bool(isinstance(question, dict) and question.get("multiSelect"))
        옵션수 = len(question.get("options") or []) if isinstance(question, dict) else 0
        _drive_selector(tid, picks, multi_select, 옵션수)
    # **여러 질문 폼은 마지막에 제출 화면이 따로 뜬다.** 실측으로 확인한 화면(2026-08-17):
    #
    #     ← ☒방향  ☒범위  ✔ Submit →
    #     Review your answers
    #     ● 어떤 방향으로 진행할까요? → 옵션 A
    #     ● 작업 범위는 어떻게 잡을까요? → 최소 범위
    #     Ready to submit your answers?
    #     ❯ 1. Submit answers
    #
    # 질문은 위쪽 **탭**이고 맨 끝에 Submit 탭이 있다. 질문마다 답만 넣고 끝내면 폼이 제출되지
    # 않아 영영 안 먹는다 — 그게 "질문 2~3개짜리만 실패"의 정체였다(단일 질문은 Enter 하나로
    # 선택과 제출이 같이 되므로 이 단계가 없어 8/8 성공했다).
    #
    # 마지막 질문을 확정하면 포커스가 "Submit answers" 에 가 있으므로 Enter 한 번이면 된다
    # (재시도가 1초 만에 성공하던 것도 이것 때문이다 — 그 Enter 가 Submit 을 눌렀다).
    if len(answers) > 1:
        term_await_redraw(tid, mark, timeout=_ANSWER_REDRAW_TIMEOUT_S)
        mark = term_output_mark(tid)
        term_input(tid, "\r")

    settled = _await_answer_settled(sid, before, len(answers) or 1)
    _answer_log("drive done: settled=%r after=%r" % (settled, _question_state_token(sid)))
    if not settled:
        # **화면을 남긴다.** 질문 여러 개짜리 폼이 계속 실패하는데(단일 질문은 8/8 성공) 셀렉터가
        # 어떻게 생겼는지 본 적이 없어 고치려면 추측이 된다. 실패했을 때만 남긴다 — 성공 경로에
        # 큰 로그를 쌓을 이유가 없다.
        _answer_log("실패 시점 화면 ↓↓↓\n%s\n↑↑↑ 화면 끝" % term_tail(tid))
    return {"ok": True, "tid": tid, "answers": answers,
            "optionIndex": answers[0][0], "settled": settled}


def mobile_interrupt(body: dict[str, Any]) -> dict[str, Any]:
    root = safe_root(str(body.get("root", "")))
    target = body.get("target") if isinstance(body.get("target"), dict) else {}
    if str(target.get("type") or "") != "agent":
        raise ValueError("에이전트 세션만 중단할 수 있어요")
    tid = _live_agent_tid(root, str(target.get("source") or ""), str(target.get("sid") or ""))
    if not tid:
        raise ValueError("실행 중인 에이전트가 없어요")
    term_input(tid, "\x03")
    return {"ok": True, "tid": tid, "interrupted": True}
