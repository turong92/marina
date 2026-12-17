"""방 ↔ Plane 일감 동기화 — 방 상태 판정(스펙 docs/handoff/2026-12-18-plane-integration-spec.md 6.1~6.3).

runtime 모듈이다 — Discord 모듈을 import 하지 않는다. 방 정보는 파일 계약으로 읽는다:
  rec(= ~/.marina/sessions.json 한 줄): project, task, kind, root, stateDir, createdAt, title, archived{branch,head}
  방 상태 폴더(rec["stateDir"]): turn-at·stopped-at(초 단위 숫자), question.json, perm-*.json/perm-*.answer
  별칭: <root>/.workspace/marina(없고 dev-sessions 가 있으면 그쪽)/<세션 id>/meta.json 의 alias
python3.9 호환·표준 라이브러리만.
"""
import contextlib
import fcntl
import html
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import marina_plane as mp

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


TURN_STALE = 600.0       # turn-at 이 이보다 오래됐으면 진행 중으로 안 본다(Esc·오류로 끝난 턴은 Stop 훅이 안 온다 — #상태와 같은 10분)


def room_state(rec: dict, merged: bool, now: Optional[float] = None) -> str:
    """6.3 표 — done > needsOwner > working > review > todo. cancelled(방이 사라짐)는 호출 쪽이 정한다.
    tmux 가 꺼진 방은 working·needsOwner 를 내지 않고(#상태처럼 살아 있을 때만), working 은 turn-at 이 10분 안일 때만."""
    if merged:
        return "done"
    raw = rec.get("stateDir")
    if not raw:
        return "todo"
    sd = Path(str(raw))
    turn, stopped = _num(sd, "turn-at"), _num(sd, "stopped-at")
    if _tmux_alive(rec):
        if _needs_owner(sd):
            return "needsOwner"
        if turn > stopped and (time.time() if now is None else now) - turn < TURN_STALE:
            return "working"
    return "review" if max(turn, stopped) > 0 else "todo"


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


def _own_commits(rec: dict, repo: Path) -> bool:
    """이 방이 직접 커밋한 적이 있나 — reflog 에 'commit' 동작이 있을 때만 참. 쉬는 방이 origin/main 에 자동 rebase 되면
    tip 이 main tip 과 같아지므로 tip 만으로는 합침을 못 가른다. 보관 방은 남은 브랜치(archived.branch)의 reflog 를 본다. 못 알면 거짓."""
    arch = rec.get("archived")
    if isinstance(arch, dict) and arch.get("head"):
        branch = str(arch.get("branch") or "")
        out = _git(repo, "reflog", "show", "--format=%gs", "refs/heads/" + branch) if branch else ""
    else:
        root = rec.get("root")
        out = _git(Path(str(root)), "reflog", "show", "--format=%gs", "HEAD") if root and Path(str(root)).is_dir() else ""
    return any(l.startswith("commit") for l in out.splitlines())


def is_merged(rec: dict, repo: Path) -> bool:
    """방이 직접 커밋했고, 방 끝 커밋이 기본 브랜치(origin/HEAD, 없으면 main)의 조상이며 그 커밋 시각이 방 createdAt 이후면 참.
    커밋 시각 조건은 오래된 브랜치를, 직접 커밋 조건은 main 과 같은 tip 이 된 무커밋 방(자동 rebase)을 합친 것으로 보지 않게 한다."""
    tip = _tip(rec, repo)
    if not tip or not _own_commits(rec, repo):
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


# --- 등록·상태 밀기·형이 닫음(스펙 6.2·6.3·6.5) ---
MAX_CALLS = 40            # 한 판의 Plane 호출 상한(한도 60/분의 여유분)
LINE_CALLS = 3            # room-events 한 줄이 쓰는 최대 호출(받는 방 댓글·보낸 방 댓글·연결)
POLL_EVERY = 300         # 형이 Plane 에서 닫았는지 프로젝트별로 읽는 간격(초)
STATE_NAMES = {"todo": "할 일", "working": "진행 중", "needsOwner": "형 필요", "review": "리뷰", "done": "끝", "cancelled": "취소"}
_RENAMES = (("Todo", "unstarted", "할 일"), ("In Progress", "started", "진행 중"),
            ("Done", "completed", "끝"), ("Cancelled", "cancelled", "취소"))
_EXTRA_STATES = (("형 필요", "started", "#F59E0B"), ("리뷰", "started", "#8B5CF6"))
_CLOSED_GROUPS = ("completed", "cancelled")
OWNER_DONE = "ownerDone"  # link.pushed 가 이 값이면 형이 Plane 에서 닫은 것 — 마리나가 민 done·cancelled 와 구분


def _log(msg: str) -> None:
    print("plane: " + msg, file=sys.stderr)


def _fresh_state(home=None) -> dict:
    """새 state. home 이 있으면 eventsOffset 을 지금 room-events.jsonl 끝으로 — 지난 줄이 한꺼번에 댓글로 쏟아지지 않게."""
    off = 0
    if home is not None:
        try:
            off = (Path(home) / "room-events.jsonl").stat().st_size
        except OSError:
            pass
        if off:
            _log("state.json 을 새로 만듦 — room-events 는 현재 끝(%d바이트)부터" % off)
    return {"projects": {}, "links": {}, "eventsOffset": off, "relations": []}


@contextlib.contextmanager
def _open_state(home, now):
    """state.json 을 flock 아래서 읽고, 나갈 때(예외여도) tmp→rename 으로 쓴다. 깨졌으면 사본을 남기고 새로 시작."""
    d = mp.plane_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    path = d / "state.json"
    with open(str(d / "state.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(st, dict):
                raise ValueError("dict 아님")
        except FileNotFoundError:
            st = _fresh_state(home)
        except (OSError, ValueError):
            shutil.copy2(str(path), str(d / ("state.json.broken-%d" % int(now))))
            _log("state.json 이 깨져 사본을 남기고 새로 시작")
            st = _fresh_state(home)
        for k, v in _fresh_state().items():
            st.setdefault(k, v)
        try:
            yield st
        finally:
            tmp = d / ("state.json.%d.tmp" % os.getpid())
            with open(str(tmp), "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(str(tmp), str(path))


def _project_entry(pid, states, old) -> dict:
    by_name = {}
    for s in states:
        by_name.setdefault(s["name"], s["id"])
    return {"id": pid, "pollAt": old.get("pollAt", 0),
            "states": {k: by_name[n] for k, n in STATE_NAMES.items() if n in by_name},
            "groups": {s["id"]: s.get("group") for s in states}}


def setup(home, client) -> dict:
    """프로젝트마다 상태를 맞춘다 — 기본 Todo·In Progress·Done·Cancelled 는 이름만 바꾸고 형 필요·리뷰(started)를 더한다.
    Backlog 는 안 건드린다. 이미 맞으면 쓰기 0. 맞춘 상태 id 는 state.json 에 캐시한다."""
    out = {"projects": 0, "renamed": 0, "created": 0}
    cfg = mp.load_config(home)
    if not cfg:
        return out
    with _open_state(home, time.time()) as st:
        by_ident = {p["identifier"]: p for p in client.projects()}
        for ident in sorted(set((cfg.get("projects") or {}).values())):
            p = by_ident.get(ident)
            if not p:
                _log("Plane 에 프로젝트 %s 없음" % ident)
                continue
            pid = p["id"]
            states = client.states(pid)
            names = {s["name"] for s in states}
            changed = False
            for old, group, new in _RENAMES:
                s = next((s for s in states if s["name"] == old and s.get("group") == group), None)
                if new not in names and s:
                    client.update_state(pid, s["id"], new)
                    names.add(new)
                    out["renamed"] += 1
                    changed = True
            for new, group, color in _EXTRA_STATES:
                if new not in names:
                    client.create_state(pid, new, group, color)
                    names.add(new)
                    out["created"] += 1
                    changed = True
            if changed:
                states = client.states(pid)
            st["projects"][ident] = _project_entry(pid, states, st["projects"].get(ident, {}))
            out["projects"] += 1
    return out


def _read_sessions(home):
    """sessions.json 의 방 목록. 없거나 못 읽으면 None(모르는 채로 방을 취소하지 않는다)."""
    try:
        data = json.loads((Path(home) / "sessions.json").read_text(encoding="utf-8"))
        recs = data["sessions"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return [r for r in recs if isinstance(r, dict)] if isinstance(recs, list) else None


def _repo_of(rec: dict):
    """합침 판정에 쓸 레포 — 작업 폴더(.claude/worktrees/…)면 그 위의 원본 클론. 원본 클론에서 직접 도는 방은 합칠 브랜치가 없어 None."""
    root = str(rec.get("root") or "")
    i = root.find("/.claude/worktrees/")
    if i > 0:
        return Path(root[:i])
    p = Path(root) if root else None
    return p if p and (p / ".git").is_file() else None


def _body(rec: dict) -> str:
    lines = ["방: %s/%s" % (rec.get("project"), rec.get("task"))]
    arch = rec.get("archived")
    branch = arch.get("branch") if isinstance(arch, dict) else ""
    if not branch and rec.get("root") and Path(str(rec["root"])).is_dir():
        branch = _git(Path(str(rec["root"])), "rev-parse", "--abbrev-ref", "HEAD")
    if branch:
        lines.append("브랜치: %s" % branch)
    try:
        lines.append("만든 시각: " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(rec.get("createdAt") or 0))))
    except (ValueError, OverflowError, OSError):
        pass
    return "".join("<p>%s</p>" % html.escape(x) for x in lines)


def _ensure_project(client, st, ident, memo):
    """상태 id 캐시. 없으면 Plane 에서 읽는다(2호출). 상태 이름이 안 맞으면(setup 전) None."""
    pr = st["projects"].get(ident)
    if pr:
        return pr
    if "projs" not in memo:
        memo["projs"] = {p["identifier"]: p for p in client.projects()}
    p = memo["projs"].get(ident)
    if not p:
        _log("Plane 에 프로젝트 %s 없음" % ident)
        return None
    pr = _project_entry(p["id"], client.states(p["id"]), {})
    if len(pr["states"]) < len(STATE_NAMES):
        _log("프로젝트 %s 상태가 안 맞음 — marina plane setup 필요" % ident)
        return None
    st["projects"][ident] = pr
    return pr


def _poll_owner_close(client, st, now) -> None:
    """프로젝트별로 5분마다 일감 목록을 읽어, 마리나가 안 민 끝·취소 그룹이 된 일감에 ownerDone 을 켠다."""
    for pr in st["projects"].values():
        if now - pr.get("pollAt", 0) < POLL_EVERY:
            continue
        open_links = [l for l in st["links"].values()
                      if l["projectId"] == pr["id"] and not l.get("ownerDone") and l["pushed"] not in ("done", "cancelled")]
        if not open_links:
            continue
        try:
            issues = {i["id"]: i for i in client.list_issues(pr["id"])}
            if any(i.get("state") not in pr["groups"] for i in issues.values()):    # 형이 만든 새 상태 — 그룹을 다시 읽는다
                pr["groups"] = {s["id"]: s.get("group") for s in client.states(pr["id"])}
        except mp.PlaneError as e:                      # 403·404·비JSON — 이 프로젝트만 건너뛰고 다음 폴링에 다시
            _log("프로젝트 %s 닫음 확인 건너뜀: %s" % (pr["id"], e))
            pr["pollAt"] = now
            continue
        for l in open_links:
            i = issues.get(l["issueId"])
            if i and pr["groups"].get(i.get("state")) in _CLOSED_GROUPS:
                l["ownerDone"], l["pushed"] = now, OWNER_DONE
        pr["pollAt"] = now


def _push(client, link, pr, state, res) -> None:
    sid = pr["states"].get(state)
    if not sid:
        res["skipped"] += 1
        _log("상태 %s 를 Plane 에서 못 찾음" % state)
        return
    client.update_issue(link["projectId"], link["issueId"], state=sid)
    link["pushed"] = state
    res["updated"] += 1


def _create(client, st, cfg, rec, state, now, memo, res):
    pr = _ensure_project(client, st, cfg["projects"][str(rec.get("project"))], memo)
    if not pr or state not in pr["states"]:
        res["skipped"] += 1
        return None
    sid = pr["states"][state]
    iss = client.create_issue(pr["id"], issue_title(rec), _body(rec), sid, external_id(rec))
    link = {"ref": "%s/%s" % (rec.get("project"), rec.get("task")), "projectId": pr["id"], "issueId": iss["id"],
            "seq": iss.get("sequence_id"), "pushed": state, "ownerDone": 0}
    if not iss.get("duplicate"):
        res["created"] += 1
    elif iss.get("state") != sid:        # state.json 을 잃고 다시 찾은 일감 — Plane 쪽 상태가 다르면 아래에서 맞춘다
        link["pushed"] = ""
        if pr["groups"].get(iss.get("state")) in _CLOSED_GROUPS and state not in ("done", "cancelled"):
            link["ownerDone"], link["pushed"] = now, OWNER_DONE      # 형이 닫아 둔 일감을 다시 열지 않는다
    return link


def _state_of(rec: dict, now: Optional[float] = None):
    """방 하나의 계산 상태. 보관 방은 합쳤을 때만 done — 아니면 None(그대로 둔다)."""
    repo = _repo_of(rec)
    merged = bool(repo) and is_merged(rec, repo)
    if rec.get("archived"):
        return "done" if merged else None
    return room_state(rec, merged, now)


def _pass(client, cfg, recs, st, now, res, retire) -> None:
    _poll_owner_close(client, st, now)
    memo = {}
    by_ext = {external_id(r): r for r in recs}
    for rec in recs:
        ext = external_id(rec)
        link = st["links"].get(ext)
        if link is None and not eligible(rec, cfg):
            continue
        state = _state_of(rec, now)
        if state is None:
            continue
        try:
            if link is None:
                link = _create(client, st, cfg, rec, state, now, memo, res)
                if link is None:
                    continue
                st["links"][ext] = link
            done = state == "done"
            if link.get("ownerDone"):
                if _num(Path(str(rec.get("stateDir") or "/nonexistent")), "turn-at") <= link["ownerDone"]:
                    done = True                        # 형이 닫음 — 상태는 밀지 않고 폴더 내리기만 본다
                else:
                    link["ownerDone"] = 0              # 닫은 뒤 새 턴 — 다시 연다
            if not link.get("ownerDone") and state != link["pushed"]:
                pr = next((p for p in st["projects"].values() if p["id"] == link["projectId"]), None)
                if pr:
                    _push(client, link, pr, state, res)
            if done and not link.get("retired") and not rec.get("archived"):
                _retire(rec, link, retire, res)
        except mp.PlaneError as e:
            res["skipped"] += 1
            _log("%s 건너뜀: %s" % (ext, e))
    for ext, link in st["links"].items():              # 방이 사라진 일감 → 취소
        if ext in by_ext or link["pushed"] in ("cancelled", OWNER_DONE) or link.get("ownerDone"):
            continue
        pr = next((p for p in st["projects"].values() if p["id"] == link["projectId"]), None)
        try:
            if pr:
                _push(client, link, pr, "cancelled", res)
        except mp.PlaneError as e:
            res["skipped"] += 1
            _log("%s 취소 건너뜀: %s" % (ext, e))


def _tmux_alive(rec: dict) -> bool:
    """방 tmux 세션이 살아 있나. 모르면(tmux 실행 실패) 살아 있다고 본다 — 폴더를 안 지우는 쪽."""
    name = rec.get("tmux")
    if not name:
        return False
    try:
        return subprocess.run(["tmux", "has-session", "-t", "=" + str(name)], capture_output=True, timeout=5).returncode != 1
    except (OSError, subprocess.SubprocessError):
        return True


def _retire(rec, link, retire, res) -> None:
    """끝난 방이 꺼져 있고 폴더가 있으면 한 번만 폴더를 내린다. 결과가 removed False 여도 다시 안 부른다(가드는 retire 쪽 몫)."""
    root = rec.get("root")
    if not root or not Path(str(root)).is_dir() or _tmux_alive(rec):
        return
    link["retired"] = True
    try:
        if retire is None:
            from marina_worktree_gc import retire_room as retire
        out = retire(Path(str(root)))
    except Exception as e:                             # retire 실패가 동기화를 멈추면 안 된다
        _log("폴더 내리기 실패 %s: %s" % (root, str(e)[-200:]))
        return
    if isinstance(out, dict) and out.get("removed"):
        res["retired"] += 1


def comment_html(prefix: str, body: str) -> str:
    return "<p>%s: %s</p>" % (html.escape(prefix), html.escape(body))


def _link_by_ref(st) -> dict:
    """방 ref(project/task) → link. 같은 ref 를 다시 만든 방이면 가장 늦게 만든 것."""
    out = {}
    for ext, link in st["links"].items():
        cur = out.get(link["ref"])
        if cur is None or ext.rpartition("@")[2] > cur[0].rpartition("@")[2]:
            out[link["ref"]] = (ext, link)
    return {ref: v[1] for ref, v in out.items()}


def _tag(st, link) -> str:
    """'MAR-3' 꼴 일감 번호. 프로젝트를 못 찾으면 번호만."""
    ident = next((k for k, p in st["projects"].items() if p["id"] == link["projectId"]), "")
    return ("%s-%s" % (ident, link["seq"]) if ident else str(link["seq"])) if link.get("seq") else ""


def _consume_events(client, cfg, st, home, res) -> None:
    """room-events.jsonl 을 eventsOffset 부터 한 줄씩 — 받는 방에 📨, 보낸 방에 📤 댓글, relationRooms 쌍이면 연결 한 번.
    한 줄을 다 처리한 뒤에 오프셋을 옮긴다(PlaneDown 이면 그 줄부터 다시). 파일이 오프셋보다 짧으면 0부터."""
    path = Path(home) / "room-events.jsonl"
    try:
        size = path.stat().st_size
        if st["eventsOffset"] > size:
            st["eventsOffset"] = 0
        with open(str(path), "rb") as f:
            f.seek(st["eventsOffset"])
            data = f.read()
    except OSError:
        return
    links = _link_by_ref(st)
    rel_rooms = set(cfg.get("relationRooms") or [])
    pos = 0
    while True:
        nl = data.find(b"\n", pos)
        if nl < 0:
            break                                       # 아직 덜 쓴 마지막 줄
        raw, pos = data[pos:nl], nl + 1
        try:
            ev = json.loads(raw.decode("utf-8"))
        except ValueError:
            ev = None
        if isinstance(ev, dict) and ev.get("type") == "room-send":
            if client.budget is not None and client.budget < LINE_CALLS:
                break                                   # 줄 중간에서 한도가 끊기면 같은 댓글이 겹친다 — 줄은 통째로 다음 판에
            _event_to_plane(client, st, links, rel_rooms, ev, res)
        st["eventsOffset"] += len(raw) + 1


def _event_to_plane(client, st, links, rel_rooms, ev, res) -> None:
    frm, to, body = str(ev.get("from") or ""), str(ev.get("to") or ""), str(ev.get("body") or "")
    lf, lt = links.get(frm), links.get(to)
    for link, prefix in ((lt, "📨 %s%s → 이 방" % (frm, _paren(st, lf))), (lf, "📤 → %s%s" % (to, _paren(st, lt)))):
        if link is None:
            continue
        try:
            client.add_comment(link["projectId"], link["issueId"], comment_html(prefix, body))
            res["comments"] += 1
        except mp.PlaneError as e:
            res["skipped"] += 1
            _log("댓글 건너뜀 %s: %s" % (link["ref"], e))
    if lf and lt and (frm in rel_rooms or to in rel_rooms):
        key = "|".join(sorted((frm, to)))
        if key not in st["relations"]:
            try:
                client.add_relation(lf["projectId"], lf["issueId"], [lt["issueId"]])
                st["relations"].append(key)
                res["relations"] += 1
            except mp.PlaneError as e:
                res["skipped"] += 1
                _log("연결 건너뜀 %s: %s" % (key, e))


def _paren(st, link) -> str:
    t = _tag(st, link) if link else ""
    return "(%s)" % t if t else ""


def sync_once(home, client, now, retire=None) -> dict:
    """한 판 — 형이 닫은 일감 읽기 → 방마다 등록·상태 밀기 → 사라진 방 취소. 호출은 MAX_CALLS 번까지.
    PlaneDown 은 그 판을 멈추고(down=True), 한도가 닿으면 남은 방은 다음 판에 한다. 예외는 밖으로 안 나간다.
    retire(root)->dict 는 끝난 잠든 방의 폴더 내리기(기본 marina_worktree_gc.retire_room)."""
    res = {"created": 0, "updated": 0, "comments": 0, "relations": 0, "retired": 0, "skipped": 0, "down": False}
    cfg = mp.load_config(home)
    recs = _read_sessions(home) if cfg else None
    if recs is None:
        return res
    client.budget = MAX_CALLS
    with _open_state(home, now) as st:
        try:
            _pass(client, cfg, recs, st, now, res, retire)
            _consume_events(client, cfg, st, home, res)
        except mp.BudgetExhausted:
            pass
        except mp.PlaneDown as e:
            res["down"] = True
            res["downWhy"] = str(e)         # 로그는 tick 이 꺼짐·되살아남 때만 남긴다
        except Exception as e:              # 예상 밖 — 판 하나를 버리고 tick 이 백오프하게 res 에 담는다(데몬 스레드를 죽이지 않는다)
            res["error"] = "%s: %s" % (type(e).__name__, str(e)[-200:])
    return res


# --- 주기 실행(runtimed 60초 스레드가 부른다)·CLI(스펙 6.1·6.5·6.7) ---
BACKOFF_MAX = 600.0       # 연속 실패 시 판 사이 간격 상한(초). 60·2^n 으로 늘다가 여기서 멈춘다
_TICK = {}                # str(home) → {fails, next, down, nokey} — 프로세스 안에서만 산다(데몬 수명)


def tick(home, now) -> str:
    """한 번의 주기 실행 → off(설정 없음·꺼짐·키 없음) · skipped(실패 뒤 간격 안) · down(Plane 불통) · ok.
    로그는 키 없음·꺼짐·되살아남 전이 때만 한 줄."""
    t = _TICK.setdefault(str(home), {"fails": 0, "next": 0.0, "down": False, "nokey": False})
    cfg = mp.load_config(home)
    if not cfg:
        return "off"
    key = mp.read_key(home)
    if not key:
        if not t["nokey"]:
            t["nokey"] = True
            _log("API 키 없음 — marina plane key-save 필요")
        return "off"
    t["nokey"] = False
    if now < t["next"]:
        return "skipped"
    res = sync_once(home, mp.Client(str(cfg.get("baseUrl") or ""), str(cfg.get("workspace") or ""), key), now)
    if res["down"] or res.get("error"):
        t["fails"] = min(t["fails"] + 1, 16)            # 2**fails 가 터지지 않게 — 10분 상한은 fails 4 에서 이미 닿는다
        t["next"] = now + min(BACKOFF_MAX, 60.0 * (2 ** t["fails"]))
        if not t["down"]:
            t["down"] = True
            _log("Plane 응답 없음: %s" % (res.get("downWhy") or res.get("error", "")))
        return "down"
    if t["down"]:
        _log("Plane 되살아남")
    t.update(fails=0, next=0.0, down=False)
    return "ok"


class _DryClient(mp.Client):
    """읽기는 그대로, 쓰기(POST·PATCH)는 보내지 않고 센다 — sync --dry-run."""
    def __init__(self, real):
        super().__init__(real.base, real.ws, real._key, real.timeout)
        self.unsent = 0

    def _request(self, method, path, body=None, query=None):
        if method == "GET":
            return super()._request(method, path, body, query)
        self.unsent += 1
        return {"id": "dry-%d" % self.unsent, "sequence_id": 0}


def sync_dry(home, client, now) -> dict:
    """실제 홈은 건드리지 않고 사본 위에서 한 판을 돌려 무엇을 보낼지 센다(state.json 도 사본)."""
    import tempfile
    dry = _DryClient(client)
    with tempfile.TemporaryDirectory(prefix="plane-dry-") as tmp:
        for name in ("plane.json", "sessions.json", "room-events.jsonl", "plane/state.json"):
            src = Path(home) / name
            if src.is_file():
                (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(Path(tmp) / name))
        res = sync_once(tmp, dry, now, retire=lambda root: {})
    res["unsent"] = dry.unsent
    return res


def status(home, client) -> "tuple[list, int]":
    """방마다 (ref, 계산 상태, Plane 상태 이름|None) 와 불일치 수. 읽기만 한다."""
    cfg = mp.load_config(home) or {}
    recs = _read_sessions(home) or []
    try:
        st = json.loads((mp.plane_dir(home) / "state.json").read_text(encoding="utf-8"))
        links, projects = st.get("links") or {}, st.get("projects") or {}
    except (OSError, ValueError):
        links, projects = {}, {}
    plane = {}                                   # issueId → 상태 이름
    for pr in projects.values():
        names = {s["id"]: s["name"] for s in client.states(pr["id"])}
        for i in client.list_issues(pr["id"]):
            plane[i["id"]] = names.get(i.get("state"))
    rows, bad = [], 0
    for rec in recs:
        link = links.get(external_id(rec))
        if link is None and not eligible(rec, cfg):
            continue
        state = _state_of(rec)
        if state is None:
            continue
        shown = plane.get(link["issueId"]) if link else None
        ok = bool(link) and (bool(link.get("ownerDone")) or shown == STATE_NAMES[state])
        bad += 0 if ok else 1
        rows.append(("%s/%s" % (rec.get("project"), rec.get("task")), state, shown, ok))
    return rows, bad


def _home() -> Path:
    return Path(os.environ.get("MARINA_HOME") or str(Path.home() / ".marina"))


def _client(home):
    cfg = mp.load_config(home)
    if not cfg:
        raise SystemExit("plane.json 이 없거나 enabled 가 아님")
    key = mp.read_key(home)
    if not key:
        raise SystemExit("API 키 없음 — PLANE_API_KEY 를 환경에 넣고 marina plane key-save")
    return mp.Client(str(cfg.get("baseUrl") or ""), str(cfg.get("workspace") or ""), key)


def main(argv) -> int:
    home, cmd = _home(), (argv[0] if argv else "")
    if cmd == "key-save":
        key = os.environ.get("PLANE_API_KEY", "").strip()
        if not key:
            print("PLANE_API_KEY 환경 변수가 비었다", file=sys.stderr)
            return 2
        mp.save_key(home, key)
        print("저장함: %s (키는 출력하지 않는다)" % (mp.plane_dir(home) / "api-key"))
        return 0
    if cmd not in ("setup", "sync", "status"):
        print("usage: marina plane setup | sync [--dry-run] | status | key-save", file=sys.stderr)
        return 2
    try:
        client = _client(home)
        if cmd == "setup":
            print(json.dumps(setup(home, client), ensure_ascii=False))
        elif cmd == "sync":
            dry = "--dry-run" in argv[1:]
            res = sync_dry(home, client, time.time()) if dry else sync_once(home, client, time.time())
            print(("dry-run " if dry else "") + json.dumps(res, ensure_ascii=False))
            return 1 if res["down"] or res.get("error") else 0
        else:
            rows, bad = status(home, client)
            for ref, state, shown, ok in rows:
                print("%s  계산=%s(%s)  Plane=%s  %s" % (ref, state, STATE_NAMES[state], shown or "-", "일치" if ok else "불일치"))
            print("불일치 %d / 방 %d" % (bad, len(rows)))
    except (mp.PlaneDown, mp.PlaneError) as e:
        print("Plane 오류: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
