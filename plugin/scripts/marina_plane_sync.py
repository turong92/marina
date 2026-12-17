"""방 ↔ Plane 일감 동기화 — 방 상태 판정(스펙 docs/handoff/2026-12-18-plane-integration-spec.md 6.1~6.3).

runtime 모듈이다 — Discord 모듈을 import 하지 않는다. 방 정보는 파일 계약으로 읽는다:
  rec(= ~/.marina/sessions.json 한 줄): project, task, kind, root, stateDir, createdAt, title, archived{branch,head}
  방 상태 폴더(rec["stateDir"]): turn-at·stopped-at(초 단위 숫자), question.json, perm-*.json/perm-*.answer
  별칭: <root>/.workspace/marina(없고 dev-sessions 가 있으면 그쪽)/<세션 id>/meta.json 의 alias
python3.9 호환·표준 라이브러리만.
"""
import json
import subprocess
from pathlib import Path

TITLE_MAX = 255
DEV_KINDS = ("codex", "gemini")      # kind 가 없거나 이 둘이면 개발 방(채팅·로비는 아니다)


def _num(sd: Path, name: str) -> float:
    try:
        return float((sd / name).read_text())
    except (OSError, ValueError):
        return 0.0


def _needs_owner(sd: Path) -> bool:
    """question.json 이 있거나 .answer 짝 없는 perm-*.json 이 있다(#상태의 ❓·🔐 와 같은 파일)."""
    if (sd / "question.json").exists():
        return True
    return any(not f.with_suffix(".answer").exists() for f in sd.glob("perm-*.json"))


def room_state(rec: dict, merged: bool) -> str:
    """6.3 표 — done > needsOwner > working > review > todo. cancelled(방이 사라짐)는 호출 쪽이 정한다."""
    if merged:
        return "done"
    raw = rec.get("stateDir")
    if not raw:
        return "todo"
    sd = Path(str(raw))
    if _needs_owner(sd):
        return "needsOwner"
    turn, stopped = _num(sd, "turn-at"), _num(sd, "stopped-at")
    if turn > stopped:
        return "working"
    return "review" if stopped > 0 else "todo"


def _git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _tip(rec: dict, repo: Path) -> str:
    """방 브랜치 끝 커밋 — 보관 방은 archived.head, 아니면 방 폴더의 HEAD."""
    arch = rec.get("archived")
    if isinstance(arch, dict) and arch.get("head"):
        return str(arch["head"])
    root = rec.get("root")
    if root and Path(str(root)).is_dir():
        return _git(Path(str(root)), "rev-parse", "HEAD")
    return ""


def is_merged(rec: dict, repo: Path) -> bool:
    """방 끝 커밋이 기본 브랜치(origin/HEAD, 없으면 main)의 조상이고 그 커밋 시각이 방 createdAt 이후면 참.
    createdAt 이후 조건이 '만들고 아직 커밋 없는 방(main 과 같은 tip)'을 합친 것으로 보지 않게 한다."""
    tip = _tip(rec, repo)
    if not tip:
        return False
    base = _git(repo, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    if not base or not _git(repo, "rev-parse", "--verify", "-q", base + "^{commit}"):
        base = "main"
    full = _git(repo, "rev-parse", "--verify", "-q", tip + "^{commit}")
    if not full or not _git(repo, "rev-parse", "--verify", "-q", base + "^{commit}"):
        return False
    try:
        subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", full, base],
                       check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    try:
        return int(_git(repo, "show", "-s", "--format=%ct", full)) >= int(rec.get("createdAt") or 0)
    except ValueError:
        return False


def eligible(rec: dict, cfg: dict) -> bool:
    """등록 대상 — 보관 안 된 개발 방(kind 없음·codex·gemini) 중 cfg["projects"] 에 매핑된 프로젝트."""
    if rec.get("archived"):
        return False
    kind = rec.get("kind")
    if kind and kind not in DEV_KINDS:
        return False
    return str(rec.get("project") or "") in (cfg.get("projects") or {})


def _alias(rec: dict) -> str:
    root = rec.get("root")
    if not root:
        return ""
    r = Path(str(root))
    sid = r.name if r.parent.name == "worktrees" else r.parent.name     # 코덱스 <id>/<레포> 면 id
    ws = r / ".workspace"
    base = ws / "marina"
    if not base.is_dir() and (ws / "dev-sessions").is_dir():
        base = ws / "dev-sessions"
    try:
        return str(json.loads((base / sid / "meta.json").read_text(encoding="utf-8")).get("alias") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""


def issue_title(rec: dict) -> str:
    """방 별칭 → title → task 순, 255자까지."""
    for v in (_alias(rec), str(rec.get("title") or "").strip(), str(rec.get("task") or "")):
        if v:
            return v[:TITLE_MAX]
    return ""


def external_id(rec: dict) -> str:
    """'<project>/<task>@<createdAt>' — 같은 작업 이름을 지우고 다시 만들어도 새 일감이 된다."""
    return "%s/%s@%s" % (rec.get("project"), rec.get("task"), rec.get("createdAt"))
