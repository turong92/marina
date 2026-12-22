"""방 기록 저장소 — 설정·토큰·세션 장부·별명·find_session·상태 폴더"""
from __future__ import annotations

from typing import Any, Iterator
from pathlib import Path
import marina_room_rules as mru
import contextlib
import fcntl
import json
import threading
import marina_engine
import os
import re
import shutil
import sys
import time
import uuid


class SessionError(Exception):
    """사용자에게 그대로 보여줄 실패."""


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
    if not mru._TASK_RE.fullmatch(task or "") or ".." in task:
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
    if isinstance(cfg, dict) and "guildId" not in cfg and "tokenFile" not in cfg and isinstance(cfg.get("modoriRooms"), list):
        cfg.update(guildId="", tokenFile=os.devnull)          # 디코 없이 모도리만 — 디코 부분만 쉰다
    elif not isinstance(cfg, dict) or not cfg.get("guildId") or not cfg.get("tokenFile"):
        raise SessionError(f"{p} 에 guildId · tokenFile 이 필요해")
    if not isinstance(cfg.get("projects"), dict):
        cfg["projects"] = {}
    return cfg


def offline_config() -> dict[str, Any]:
    """디코 설정이 없거나 반쯤이어도 방을 만들 수 있게 — 있는 프로젝트 설정만 가져온다."""
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg = cfg if isinstance(cfg, dict) else {}
    if not isinstance(cfg.get("projects"), dict):
        cfg["projects"] = {}
    return dict(cfg, guildId="", tokenFile=os.devnull)


@contextlib.contextmanager
def _config_lock() -> Iterator[None]:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _write_config(cfg: dict[str, Any]) -> None:
    cfg = {k: x for k, x in cfg.items() if (k, x) not in (("guildId", ""), ("tokenFile", os.devnull))}   # load_config 가 채운 값은 저장 안 한다
    p = config_path()
    tmp = p.with_name(f".{p.name}.{os.getpid()}")      # 여럿이 한 tmp 를 쓰면 반쯤 쓴 파일이 rename 된다
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def save_config(cfg: dict[str, Any]) -> None:
    with _config_lock():
        try:                        # modoriRooms 는 그새 새 방이 켜졌을 수 있다 — 디스크 값을 지킨다
            rooms = json.loads(config_path().read_text(encoding="utf-8")).get("modoriRooms")
        except (OSError, ValueError, AttributeError):
            rooms = None
        if rooms is not None:
            cfg = dict(cfg, modoriRooms=rooms)
        _write_config(cfg)


def set_modori_room(ref: str, on: bool) -> None:
    """방 하나의 모도리를 켜고 끈다. 설정을 못 읽으면 덮어쓰지 않고 SessionError."""
    with _config_lock():
        try:
            cfg = json.loads(config_path().read_text(encoding="utf-8")) if config_path().is_file() else {}
            rooms = [r for r in cfg.get("modoriRooms") or [] if r != ref and not (on and r == "!" + ref)]
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            raise SessionError(f"{config_path()} 를 못 읽어서 모도리를 못 켰어: {exc}")
        import marina_journal as mj
        covered = ref in mj._resolve(rooms, load_sessions())      # 묶음이 이미 덮는 방인가
        if on and not covered:
            rooms.append(ref)
        elif not on and covered:
            rooms.append("!" + ref)
        cfg["modoriRooms"] = rooms
        _write_config(cfg)


def no_channel(channel_id: str) -> bool:
    """디코 채널 없이 만든 방인가 — 그 id 로는 디코를 부르지 않는다."""
    return any(s.get("noChannel") and str(s.get("channelId")) == str(channel_id) for s in load_sessions())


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
    if str(p.resolve()) == os.devnull:         # 디코 없는 설정
        return ""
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
    import marina_session as ms
    tf = token_file(cfg, project)
    tok = read_token_file(tf)
    if tf != token_file(cfg):
        try:
            ms.Discord(tok)._req("GET", "/users/@me")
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


_SESSIONS_LOCK = threading.RLock()


@contextlib.contextmanager
def sessions_lock() -> Any:
    """sessions.json 을 읽고 고쳐 쓰는 동안 — 스레드와 다른 프로세스가 끼지 않게."""
    p = sessions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with _SESSIONS_LOCK, open(p.with_name(p.name + ".lock"), "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def save_sessions(items: list[dict[str, Any]]) -> None:
    p = sessions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}")      # 여럿이 한 tmp 를 쓰면 반쯤 쓴 파일이 rename 된다(_write_json 과 같은 결)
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


# ── 명령줄(marina session rename·main) — marina_session.main 이 부른다 ────────────────

def cli_rename(a: Any) -> None:
    s, alias = set_room_alias(a.ref, a.name)
    ref = f"{s['project']}/{s['task']}"
    print(f"✓ {ref} 별칭: {alias}" if alias else f"✓ {ref} 별칭을 지웠어")


def cli_main(a: Any) -> None:
    if os.environ.get("DISCORD_STATE_DIR"):        # 방이 스스로 메인이 되면 '형이 맡긴 지시' 권위를 아무나 붙인다(리뷰 I1)
        raise SessionError("메인 방은 사람이 정한다 — 방 안에서는 못 바꿔. 형에게 터미널에서 `marina session main <방>` 을 부탁해")
    import marina_session as ms
    mru.set_main_room(a.ref, on=not a.off)
    s = ms.find_session(a.ref)
    print(f"✓ {s['project']} 메인 방: " + (f"{s['project']}/{s['task']}" if not a.off else "없음"))
