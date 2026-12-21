"""방 ↔ Plane 일감 동기화 — 방 상태 판정(스펙 docs/handoff/2026-12-18-plane-integration-spec.md 6.1~6.3, 12-18 레퍼런스 최소판).

runtime 모듈이다 — Discord 모듈을 import 하지 않는다. 방 정보는 파일 계약으로 읽는다:
  rec(= ~/.marina/sessions.json 한 줄): project, task, kind, root, stateDir, createdAt, title, archived{branch,head}
  방 상태 폴더(rec["stateDir"]): turn-at·stopped-at(초 단위 숫자)
  별칭: <root>/.workspace/marina(없고 dev-sessions 가 있으면 그쪽)/<세션 id>/meta.json 의 alias
python3.9 호환·표준 라이브러리만.
"""
import contextlib
import fcntl
import hashlib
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


TURN_STALE = 600.0       # turn-at 이 이보다 오래됐으면 진행 중으로 안 본다(Esc·오류로 끝난 턴은 Stop 훅이 안 온다 — #상태와 같은 10분)


def room_state(rec: dict, now: Optional[float] = None) -> str:
    """6.3 표 — working > review > todo. cancelled(방이 사라짐)는 호출 쪽이 정한다.
    tmux 가 꺼진 방은 working 을 내지 않고(#상태처럼 살아 있을 때만), working 은 turn-at 이 10분 안일 때만."""
    raw = rec.get("stateDir")
    if not raw:
        return "todo"
    sd = Path(str(raw))
    turn, stopped = _num(sd, "turn-at"), _num(sd, "stopped-at")
    if turn > stopped and (time.time() if now is None else now) - turn < TURN_STALE and _tmux_alive(rec):
        return "working"
    return "review" if max(turn, stopped) > 0 else "todo"


def _git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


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


# --- 등록·상태 밀기·댓글(스펙 6.2·6.3·6.4) ---
MAX_CALLS = 40            # 한 판의 Plane 호출 상한(한도 60/분의 여유분)
DEFER_MAX = 600           # 방 카드가 없어 미룬 new-session 줄을 기다리는 상한(초) — 넘기면 버리고 오프셋을 옮긴다(한 방이 전역을 막지 않게)
LINE_CALLS = 1            # room-events 한 줄이 쓰는 최대 호출(보낸 방 댓글 하나)
SLICE_LINE_CALLS = 5      # slice 줄 최악: 상태 다시 읽기·만들기·409 뒤 조회·상태 PATCH·인계 댓글
BODY_MAX = 300            # room-send 댓글에 싣는 본문 길이
TURN_END = "✅ 턴 끝"
STATE_NAMES = {"todo": "할 일", "working": "진행 중", "review": "리뷰", "done": "끝", "cancelled": "취소"}
_RENAMES = (("Todo", "unstarted", "할 일"), ("In Progress", "started", "진행 중"),
            ("Done", "completed", "끝"), ("Cancelled", "cancelled", "취소"))
_EXTRA_STATES = (("리뷰", "started", "#8B5CF6"),)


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
    return {"projects": {}, "links": {}, "eventsOffset": off}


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


def _project_entry(pid, states) -> dict:
    by_name = {}
    for s in states:
        by_name.setdefault(s["name"], s["id"])
    return {"id": pid, "states": {k: by_name[n] for k, n in STATE_NAMES.items() if n in by_name}}


def setup(home, client) -> dict:
    """프로젝트마다 상태를 맞춘다 — 기본 Todo·In Progress·Done·Cancelled 는 이름만 바꾸고 리뷰(started) 하나만 더한다.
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
            st["projects"][ident] = _project_entry(pid, states)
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
    if pr and len(pr["states"]) >= len(STATE_NAMES):
        return pr
    if pr:                              # 옛 캐시(done 이 없던 때) — 상태만 다시 읽어 채운다
        pr = _project_entry(pr["id"], client.states(pr["id"]))
        if len(pr["states"]) >= len(STATE_NAMES):
            st["projects"][ident] = pr
            return pr
    if "projs" not in memo:
        memo["projs"] = {p["identifier"]: p for p in client.projects()}
    p = memo["projs"].get(ident)
    if not p:
        _log("Plane 에 프로젝트 %s 없음" % ident)
        return None
    pr = _project_entry(p["id"], client.states(p["id"]))
    if len(pr["states"]) < len(STATE_NAMES):
        _log("프로젝트 %s 상태가 안 맞음 — marina plane setup 필요" % ident)
        return None
    st["projects"][ident] = pr
    return pr


def _comment(client, link, text_html, res) -> None:
    client.add_comment(link["projectId"], link["issueId"], text_html)
    res["comments"] += 1


def _push(client, link, pr, state, res) -> bool:
    sid = pr["states"].get(state)
    if not sid:
        res["skipped"] += 1
        _log("상태 %s 를 Plane 에서 못 찾음" % state)
        return False
    client.update_issue(link["projectId"], link["issueId"], state=sid)
    link["pushed"] = state
    res["updated"] += 1
    return True


def _create(client, st, cfg, rec, state, memo, res):
    pr = _ensure_project(client, st, cfg["projects"][str(rec.get("project"))], memo)
    if not pr or state not in pr["states"]:
        res["skipped"] += 1
        return None
    sid = pr["states"][state]
    iss = client.create_issue(pr["id"], issue_title(rec), _body(rec), sid, external_id(rec))
    link = {"ref": "%s/%s" % (rec.get("project"), rec.get("task")), "projectId": pr["id"], "issueId": iss["id"],
            "seq": iss.get("sequence_id"), "pushed": state, "lastStop": _stop_at(rec)}
    if not iss.get("duplicate"):
        res["created"] += 1
    elif iss.get("state") != sid:        # state.json 을 잃고 다시 찾은 일감 — Plane 쪽 상태가 다르면 아래에서 맞춘다
        link["pushed"] = ""
    return link


def _stop_at(rec: dict) -> float:
    raw = rec.get("stateDir")
    return _num(Path(str(raw)), "stopped-at") if raw else 0.0


def _state_of(rec: dict, now: Optional[float] = None):
    """방 하나의 계산 상태. 보관 방은 None(그대로 둔다 — 취소도 아니다)."""
    return None if rec.get("archived") else room_state(rec, now)


def _target(link) -> dict:
    """댓글·상태를 받는 일감 — 지시 카드가 있으면 current 카드, 없으면 방 카드(link 자신)."""
    cur = (link.get("cards") or {}).get(link.get("current"))
    return cur if cur else link


def _pr_of(st, link):
    return next((p for p in st["projects"].values() if p["id"] == link["projectId"]), None)


def _turn_end(client, rec, link, res) -> None:
    """턴 끝 댓글 — 상태 전이와 따로, stopped-at 이 지난번(lastStop)보다 늦고 turn-at 이상일 때(턴이 끝난 상태) 한 번.
    옛 state 의 link 는 lastStop 이 없어 현재 값으로 채우고 댓글은 안 단다. 댓글이 실패하면 lastStop 을 안 옮겨 다음 판에 다시."""
    stop = _stop_at(rec)
    if "lastStop" not in link:
        link["lastStop"] = stop
    elif stop > link["lastStop"] and stop >= _num(Path(str(rec.get("stateDir"))), "turn-at"):
        _comment(client, _target(link), "<p>%s</p>" % html.escape(TURN_END), res)
        link["lastStop"] = stop


def _pass(client, cfg, recs, st, now, res) -> None:
    """1단계 — 아직 없는 방 카드를 만든다(상태 밀기·턴 끝은 _follow). 지시 카드(room-events)가 current 를 옮긴 뒤에 _follow 가 돌아야 한다."""
    memo = {}
    for rec in recs:
        ext = external_id(rec)
        if ext in st["links"] or not eligible(rec, cfg):
            continue
        state = _state_of(rec, now)
        if state is None:
            continue
        try:
            link = _create(client, st, cfg, rec, state, memo, res)
            if link is not None:
                st["links"][ext] = link
        except mp.PlaneError as e:
            res["skipped"] += 1
            _log("%s 건너뜀: %s" % (ext, e))


def _follow(client, recs, st, now, res) -> None:
    """3단계 — current 카드까지 방 상태를 따라 밀고, 턴 끝 댓글, 사라진 방 취소."""
    by_ext = {external_id(r): r for r in recs}
    for rec in recs:
        ext = external_id(rec)
        link = st["links"].get(ext)
        state = _state_of(rec, now)
        if link is None or state is None:
            continue
        try:
            pr = _pr_of(st, link)
            if state != link["pushed"] and pr:
                _push(client, link, pr, state, res)
            card = _target(link)                           # 지시 카드가 있으면 current 카드도 방 상태를 따른다(옛 카드는 안 민다)
            if card is not link and state != card.get("pushed") and pr:
                _push(client, card, pr, state, res)
            _turn_end(client, rec, link, res)
        except mp.PlaneError as e:
            res["skipped"] += 1
            _log("%s 건너뜀: %s" % (ext, e))
    for ext, link in st["links"].items():              # 방이 사라진 일감 → 방 카드와 current 카드 취소
        pr = _pr_of(st, link)
        if ext in by_ext or not pr:
            continue
        for target in (link, _target(link)):
            if target.get("pushed") == "cancelled":
                continue
            try:
                _push(client, target, pr, "cancelled", res)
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


def comment_html(prefix: str, body: str) -> str:
    return "<p>%s: %s</p>" % (html.escape(prefix), html.escape(body))


def _link_by_ref(st) -> dict:
    """방 ref(project/task) → (ext, link). 같은 ref 를 다시 만든 방이면 가장 늦게 만든 것."""
    out = {}
    for ext, link in st["links"].items():
        cur = out.get(link["ref"])
        if cur is None or ext.rpartition("@")[2] > cur[0].rpartition("@")[2]:
            out[link["ref"]] = (ext, link)
    return out


def _consume_events(client, st, home, res, cfg, recs, now) -> None:
    """room-events.jsonl 을 eventsOffset 부터 한 줄씩 — room-send 마다 보낸 방 일감에 📤 댓글 하나(받는 방엔 안 씀),
    new-session 마다 지시 카드 하나(_new_session). 한 줄을 다 처리한 뒤에 오프셋을 옮긴다(PlaneDown·미룸이면 그 줄부터 다시).
    파일이 오프셋보다 짧으면 0부터."""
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
        kind = ev.get("type") if isinstance(ev, dict) else None
        if kind in ("room-send", "new-session", "slice"):
            need = SLICE_LINE_CALLS if kind == "slice" else LINE_CALLS
            if client.budget is not None and client.budget < need:
                break                                   # 한도가 없으면 줄을 시작하지 않는다 — 다음 판에
            if kind == "room-send":
                _send_to_plane(client, links, ev, res)
            elif kind == "slice":
                if not _slice_line(client, st, cfg, recs, links, ev, res):
                    if now - float(ev.get("ts") or 0) <= DEFER_MAX:
                        break                           # 방 카드가 아직 없다 — 이 줄부터 다음 판에
                    _log("조각 카드 포기 %s: 방 카드가 %d초 넘게 없음" % (ev.get("from"), DEFER_MAX))
            elif not _new_session(client, st, cfg, recs, links, ev, res):
                if now - float(ev.get("ts") or 0) <= DEFER_MAX:
                    break                               # 방 카드가 아직 없다 — 이 줄부터 다음 판에
                _log("지시 카드 포기 %s: 방 카드가 %d초 넘게 없음" % (ev.get("from"), DEFER_MAX))
        st["eventsOffset"] += len(raw) + 1


def _card_body(ev: dict, guild: str) -> str:
    parts = ["<p>%s</p>" % html.escape(x) for x in str(ev.get("text") or "").splitlines() if x.strip()]
    if guild and ev.get("ch") and ev.get("mid"):
        url = "https://discord.com/channels/%s/%s/%s" % (guild, ev["ch"], ev["mid"])
        parts.append('<p><a href="%s">Discord 에서 보기</a></p>' % html.escape(url, quote=True))
    return "".join(parts)


def _card_title(ev: dict) -> str:
    for line in str(ev.get("text") or "").splitlines():
        if line.strip():
            return line.strip()[:TITLE_MAX]
    try:
        return "지시 " + time.strftime("%m-%d %H:%M", time.gmtime(float(ev.get("ts") or 0)))
    except (ValueError, OverflowError, OSError):
        return "지시"


def _new_session(client, st, cfg, recs, links, ev, res) -> bool:
    """new-session 줄 하나 → 그 방의 지시 카드(방 카드의 하위 일감). 처리했거나 건너뛰면 True, 방 카드가 아직 없어 미루면 False.
    이미 카드가 있는 sid(옛 진행 글로 돌아감)는 호출 없이 current 만 바꾼다."""
    ref, sid = str(ev.get("from") or ""), str(ev.get("new") or "")
    hit = links.get(ref)
    if hit is None:                                     # 등록 전인 대상 방이면 미룬다, 매핑 밖·채팅·보관 방이면 건너뛴다
        rec = next((r for r in recs if "%s/%s" % (r.get("project"), r.get("task")) == ref), None)
        return not (rec and eligible(rec, cfg) and not rec.get("archived"))
    ext, link = hit
    cards = link.setdefault("cards", {})
    pr = _pr_of(st, link)
    if sid and sid not in cards:
        if not pr or "working" not in pr["states"]:
            res["skipped"] += 1
            return True
        try:
            iss = client.create_issue(pr["id"], _card_title(ev), _card_body(ev, str(cfg.get("discordGuildId") or "")),
                                      pr["states"]["working"], "%s#%s" % (ext, sid), parent=link["issueId"])
        except mp.PlaneError as e:
            res["skipped"] += 1
            _log("지시 카드 건너뜀 %s: %s" % (ref, e))
            return True
        card = {"issueId": iss["id"], "projectId": pr["id"], "pushed": "working"}
        if not iss.get("duplicate"):
            res["created"] += 1
        elif iss.get("state") != pr["states"]["working"]:     # state.json 을 잃고 다시 찾은 카드 — 다음 판에 방 상태로 맞춘다
            card["pushed"] = ""
        cards[sid] = card
    if sid in cards:
        link["current"] = sid
    return True


def _slice_line(client, st, cfg, recs, links, ev, res) -> bool:
    """slice 줄 하나 → 조각 카드(parent=그 지시 카드, 없으면 방 카드). 처음 보는 키면 만들고, 상태가 달라졌으면 PATCH, 새 note 면 📝 댓글.
    link["slices"][키] 는 호출마다 바로 갱신해 PlaneDown 으로 줄을 다시 읽어도 카드·댓글이 겹치지 않는다. 방 카드가 아직 없어 미루면 False."""
    ref, key, state = str(ev.get("from") or ""), str(ev.get("key") or ""), str(ev.get("state") or "")
    hit = links.get(ref)
    if hit is None:
        rec = next((r for r in recs if "%s/%s" % (r.get("project"), r.get("task")) == ref), None)
        return not (rec and eligible(rec, cfg) and not rec.get("archived"))
    ext, link = hit
    pr = _pr_of(st, link)
    ents = link.setdefault("slices", {})
    ent = ents.get(key)
    try:
        if pr and len(pr["states"]) < len(STATE_NAMES):         # 옛 캐시(done 이 없던 때) — 상태만 다시 읽어 채운다
            pr["states"].update(_project_entry(pr["id"], client.states(pr["id"]))["states"])
        if not key or not pr or state not in pr["states"]:
            res["skipped"] += 1
            return True
        if ent is None:
            parent = (link.get("cards") or {}).get(str(ev.get("sid") or "")) or link
            title = ("%s %s" % (key, ev.get("title") or ""))[:TITLE_MAX]
            iss = client.create_issue(pr["id"], title, "<p>%s</p>" % html.escape(title), pr["states"][state],
                                      "%s#slice:%s" % (ext, key), parent=parent["issueId"])
            ent = ents[key] = {"issueId": iss["id"], "projectId": pr["id"], "pushed": state, "noted": ""}
            if not iss.get("duplicate"):
                res["created"] += 1
            elif iss.get("state") != pr["states"][state]:
                ent["pushed"] = ""
        if ent["pushed"] != state:
            _push(client, ent, pr, state, res)
        note = str(ev.get("note") or "")
        digest = hashlib.md5(note.encode("utf-8")).hexdigest()
        if note.strip() and digest != ent["noted"]:
            body = "".join("<p>%s</p>" % html.escape(x) for x in note.splitlines() if x.strip())
            _comment(client, ent, "<p>📝 %s 인계</p>%s" % (html.escape(key), body), res)
            ent["noted"] = digest
    except mp.PlaneError as e:
        res["skipped"] += 1
        _log("조각 카드 건너뜀 %s %s: %s" % (ref, key, e))
    return True


def _send_to_plane(client, links, ev, res) -> None:
    hit = links.get(str(ev.get("from") or ""))          # 보낸 쪽이 터미널이거나 일감이 없으면 건너뜀
    if hit is None:
        return
    link = hit[1]
    body = str(ev.get("body") or "")
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX] + "…"
    try:
        _comment(client, _target(link), comment_html("📤 → %s" % str(ev.get("to") or ""), body), res)
    except mp.PlaneError as e:
        res["skipped"] += 1
        _log("댓글 건너뜀 %s: %s" % (link["ref"], e))


def sync_once(home, client, now) -> dict:
    """한 판 — 방마다 등록·상태 밀기(턴 끝 댓글) → 사라진 방 취소 → room-send 댓글. 호출은 MAX_CALLS 번까지.
    PlaneDown 은 그 판을 멈추고(down=True), 한도가 닿으면 남은 방은 다음 판에 한다. 예외는 밖으로 안 나간다."""
    res = {"created": 0, "updated": 0, "comments": 0, "skipped": 0, "down": False}
    cfg = mp.load_config(home)
    recs = _read_sessions(home) if cfg else None
    if recs is None:
        return res
    client.budget = MAX_CALLS
    with _open_state(home, now) as st:
        try:
            _pass(client, cfg, recs, st, now, res)
            _consume_events(client, st, home, res, cfg, recs, now)
            _follow(client, recs, st, now, res)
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
        res = sync_once(tmp, dry, now)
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
        ok = bool(link) and shown == STATE_NAMES[state]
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
