"""포럼 글·스레드 종류·진행 줄"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_discord_rest as mdr
import hashlib
import json
import re
import sys
import time
import marina_engine
import marina_journal as mj
import marina_room_store as mst
import marina_room_threads as mth


THREAD_KINDS = ("진행", "조사", "역할", "리드")      # 인덱스 = 순위. 스레드 이름은 '종류 · 내용', 종류는 올라가기만 한다


RENAME_RETRY = 300.0                                 # 이름 바꾸기가 실패(429 등)하면 이만큼 뒤에 다시


def _json_list(path: Path) -> list[Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return d if isinstance(d, list) else []


def _kinds(sd: Path) -> dict[str, Any]:
    """mid → {k: 지금 이름의 종류 순위, retry: 이 시각 전엔 이름 바꾸기를 다시 안 한다}. 깨졌으면 빈 것."""
    try:
        d = json.loads((sd / "threads-kind.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _write_kinds(sd: Path, mid: str, entry: dict[str, Any]) -> None:
    import marina_hooks_activity as mha
    import marina_session as ms
    d = _kinds(sd)
    d.pop(mid, None)
    d[mid] = entry
    mst._write_json(sd / "threads-kind.json", dict(list(d.items())[-50:]))


def _thread_kind(sd: Path, mid: str, text: str) -> tuple[int, str]:
    """그 지시 스레드에 고정된 에이전트(agent-threads.json)로 (종류 순위, 스레드 이름). 에이전트가 없으면 '진행 · 세션 첫 줄'.
    리드 > 역할(researcher 아닌 에이전트, 역할 없는 것 포함) > 조사(researcher 만) > 진행. 내용 = 그 종류를 정한 첫 에이전트의 설명."""
    import marina_hooks_stop as mhs
    import marina_session as ms
    mine = [v for v in mhs._agent_pins(sd).values() if str(v["mid"]) == mid]
    rank, first = 0, None
    for v in mine:
        r = 3 if v.get("role") == "lead" else 1 if v.get("role") == "researcher" else 2
        if r > rank:
            rank, first = r, v
    if first is None:
        return 0, ("진행 · " + re.sub(r"\s+", " ", text))[:90]
    desc = re.sub(r"\s+", " ", str(first.get("desc") or "")).strip()
    return rank, (THREAD_KINDS[rank] + (" · " + desc if desc else ""))[:90]


def _maybe_rename(dc: "Discord", sd: Path, mid: str, tid: str, rank: int, name: str) -> None:
    """종류가 올라갔으면 스레드 이름을 한 번 바꾼다. 실패는 조용히 — 기록해 두고 RENAME_RETRY 뒤에 다시."""
    cur = _kinds(sd).get(mid) or {}
    if rank <= int(cur.get("k") or 0) or time.time() < float(cur.get("retry") or 0):
        return
    try:
        dc._req("PATCH", f"/channels/{tid}", {"name": name})
        _write_kinds(sd, mid, {"k": rank, "retry": 0})
    except Exception:
        _write_kinds(sd, mid, {"k": int(cur.get("k") or 0), "retry": time.time() + RENAME_RETRY})


def _forum_posts() -> dict[str, Any]:
    import marina_session as ms
    try:
        d = json.loads((mst.marina_home() / mdr.FORUM_POSTS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _update_forum_posts(change: Any) -> None:
    """forum-posts.json 은 세션 MCP·훅·봇 데몬이 함께 고친다 — 잠금 안에서 다시 읽고, 고치고, 쓴다.
    `change(posts)` 가 False 를 돌려주면 쓰지 않는다. Discord 를 부르는 동안 옛 사본을 들고 있다가 덮어쓰지 않게 호출 쪽은 부른 뒤에 이걸 쓴다."""
    import marina_hooks_activity as mha
    import marina_hooks_stop as mhs
    import marina_session as ms
    lockf = mhs._wait_lock(mst.marina_home() / "forum-posts.lock")
    try:
        posts = _forum_posts()
        if change(posts) is not False:
            mst._write_json(mst.marina_home() / mdr.FORUM_POSTS, posts)
    finally:
        if lockf:
            lockf.close()


def room_channel(channel: str) -> str:
    """포럼 글 id 면 그 글이 속한 방 채널 id, 아니면 그대로."""
    entry = _forum_posts().get(str(channel))
    return str(entry["channelId"]) if isinstance(entry, dict) and entry.get("channelId") else str(channel)


def remember_forum_post(tid: str, entry: dict[str, Any]) -> None:
    def add(posts: dict[str, Any]) -> None:
        posts.pop(tid, None)
        posts[tid] = entry
        rooms = {k for k, v in posts.items() if isinstance(v, dict) and v.get("kind") == "room"}
        keep = set(list(k for k in posts if k not in rooms)[-mdr.FORUM_POSTS_MAX:]) | rooms     # 방끼리 고정 글은 한도 밖 — 밀려나면 새 글이 생기고 옛 글은 무시된다
        for k in [k for k in posts if k not in keep]:
            del posts[k]
    _update_forum_posts(add)


def forget_forum_post(tid: str) -> None:
    _update_forum_posts(lambda posts: posts.pop(tid, None) is not None and None)


def _find_forum_post(dc: "Discord", cfg: dict[str, Any], fid: str, first: str) -> "dict[str, Any] | None":
    """앞서 만들기를 시도한 지시의 글이 이미 있나 — 첫 글의 원래 메시지 링크로 알아본다."""
    got = dc._req("GET", f"/guilds/{cfg['guildId']}/threads/active") or {}
    mine = [t for t in got.get("threads") or [] if str(t.get("parent_id")) == str(fid)]
    link = first.split("\n", 1)[0]
    for t in sorted(mine, key=lambda t: int(t["id"]), reverse=True)[:10]:
        try:
            msg = dc._req("GET", f"/channels/{t['id']}/messages/{t['id']}") or {}
        except mst.DiscordError:
            continue
        if str(msg.get("content") or "").split("\n", 1)[0] == link:
            return t
    return None


def _create_forum_post(dc: "Discord", cfg: dict[str, Any], rec: dict[str, Any], mid: str, text: str) -> str:
    """지시 하나의 포럼 글을 만든다 — 제목 [task] 지시 첫 줄, 첫 글 = 원래 메시지 링크 + 본문, 태그 진행중.
    형 메시지에는 알림 없는 답으로 글 링크만 남긴다. 포럼이나 글을 못 만들면(권한·커뮤니티 아닌 서버 등) ""
    를 돌려 부르는 쪽이 옛 스레드로 가게 한다 — 진행이 사라지지 않는 게 우선."""
    import marina_session as ms
    room = str(rec.get("channelId") or "")
    quick = mj.enabled(room)
    posting = False
    try:
        fid, tags = mdr.ensure_forum(dc, cfg, rec)
        try:
            body = str((dc._req("GET", f"/channels/{room}/messages/{mid}") or {}).get("content") or "").strip()
        except mst.SessionError:
            body = ""                       # 지워졌거나 스레드에서 온 글 — 진행 줄로 대신한다
        lines = [ln.strip() for ln in (body or text).splitlines() if ln.strip()] or [text]
        title = f"[{rec.get('task')}] {' '.join(lines[0].split())}"[:100]
        first = f"https://discord.com/channels/{cfg['guildId']}/{room}/{mid}\n" + "\n".join(lines[:6])[:1500]
        tried = f"forum:{room}:{mid}"
        made = _find_forum_post(dc, cfg, fid, first) if quick and mj.meta_get(tried) else None
        if quick:
            mj.meta_set(tried, "1")
        posting = True
        made = made or dc._req("POST", f"/channels/{fid}/threads", {
            "name": title, "auto_archive_duration": 60,
            "applied_tags": [tags["진행중"]] if "진행중" in tags else [],
            "message": {"content": first, "flags": 4096, "allowed_mentions": {"parse": []}}})
        tid = str(made["id"])
    except (mst.SessionError, KeyError, TypeError, OSError) as exc:      # 진행이 사라지는 것보다 옛 스레드가 낫다 — 쓰기 실패도 같이
        if quick and posting and isinstance(exc, mst.SessionError) and getattr(exc, "code", 500) >= 500:
            raise                   # 만들어졌는지 모른다 — 옛 스레드로 가지 말고 통이 확인하고 다시
        return ""
    remember_forum_post(tid, {"ref": f"{rec.get('project')}/{rec.get('task')}", "mid": mid, "channelId": room,
                              "sessionId": mth._live_sid(rec)})         # 이 지시를 받은 대화 — 나중에 이 글에 덧붙이면 그 대화로 돌아간다
    try:
        dc._req("POST", f"/channels/{room}/messages", {
            "content": f"📋 진행 → <#{tid}>", "flags": 4096,
            "message_reference": {"message_id": mid, "fail_if_not_exists": False},
            "allowed_mentions": {"parse": [], "replied_user": False}})
    except mst.SessionError:
        pass                                # 링크 답은 있으면 좋은 것 — 글은 이미 만들어졌다
    return tid


ARCHIVE_AFTER = 24 * 3600.0            # 완료로 닫힌 글을 '완료' 보관 포럼으로 옮기기까지


ARCHIVE_BATCH = 5                      # 한 번에 옮기는 글 수


ARCHIVE_PAGES = 10                     # 원본 메시지를 거슬러 읽는 쪽 수(100개씩)


ARCHIVE_TEXT_MAX = 5700               # 3 메시지(1900자씩)에 들어가는 만큼 — 넘으면 가운데를 줄인다


ARCHIVE_DENIED_WAIT = 24 * 3600.0      # 원본 삭제가 403 이면 이만큼 아무것도 안 한다(복사본만 쌓이지 않게)


FORUM_ARCHIVE_TOPIC = "끝난 지시의 글 — 하루 지나면 마리나가 📋작업 포럼에서 이리 옮겨"


def _archive_holder(cfg: dict[str, Any], forum_id: str) -> "dict[str, Any] | None":
    """포럼 id 가 forumChannelId 인 프로젝트(또는 codex) 설정."""
    import marina_codex
    for h in (cfg.get("projects") or {}).values():
        if isinstance(h, dict) and str(h.get("forumChannelId") or "") == forum_id:
            return h
    holder = marina_codex.codex_cfg(cfg)                # 사본 — cfg 에 붙여야 거기에 적은 forumArchiveChannelId 가 저장된다
    if forum_id and str(holder.get("forumChannelId") or "") == forum_id:
        cfg["codex"] = holder
        return holder
    return None


def _archive_forum(dc: "Discord", cfg: dict[str, Any], holder: dict[str, Any], src: dict[str, Any]) -> str:
    """같은 카테고리의 '<포럼 이름>-완료' 포럼 id — 저장된 게 Discord 에 있으면 그대로, 없으면 만들어 holder 에 적는다."""
    import marina_session as ms
    guild = str(cfg["guildId"])
    cid = str(holder.get("forumArchiveChannelId") or "")
    chans = dc.list_channels(guild)
    if cid and any(str(c.get("id")) == cid and c.get("type") == 15 for c in chans):
        return cid
    made = dc.create_forum(guild, f"{src.get('name') or mdr.FORUM_CHANNEL.format('')}-완료",
                           str(src.get("parent_id") or holder.get("categoryId") or ""), FORUM_ARCHIVE_TOPIC, ("완료",))
    holder["forumArchiveChannelId"] = str(made["id"])
    mst.save_config(cfg)
    return str(made["id"])


def _archive_body(dc: "Discord", tid: str) -> str:
    """원본 글의 메시지들(시작 메시지 + 답 + 진행 최종본)을 시간순으로 이은 본문."""
    import marina_session as ms
    rows: list[Any] = []
    before = ""
    for _ in range(ARCHIVE_PAGES):                  # 최근 것부터 before= 로 거슬러 — 100개 넘는 글도 처음까지
        page = dc._req("GET", f"/channels/{tid}/messages?limit=100" + (f"&before={before}" if before else "")) or []
        page = [r for r in page if isinstance(r, dict) and str(r.get("id") or "").isdigit()]
        rows += page
        if len(page) < 100:
            break
        before = str(min(int(r["id"]) for r in page))
    try:                                            # 포럼 글 id == 시작 메시지 id — 쪽수 한도에 걸려도 시작 메시지는 빠지지 않게
        first = dc._req("GET", f"/channels/{tid}/messages/{tid}")
        if isinstance(first, dict) and first.get("content"):
            rows.append(first)
    except mst.SessionError:
        pass
    rows = sorted({str(r["id"]): r for r in rows}.values(), key=lambda r: int(r["id"]))
    text = "\n\n".join(str(r.get("content") or "").strip() for r in rows if str(r.get("content") or "").strip())
    if len(text) > ARCHIVE_TEXT_MAX:
        head = 1500
        text = text[:head] + "\n…\n" + text[-(ARCHIVE_TEXT_MAX - head - 3):]
    return text or "(빈 글)"


def _forget_instruction(entry: dict[str, Any], tid: str) -> None:
    """옮긴 글을 방의 지시→글 연결에서 뺀다 — 늦게 오는 줄이 지운 글로 가지 않게. 못 해도 옮김은 끝난 것."""
    import marina_hooks_activity as mha
    import marina_session as ms
    rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(entry.get("channelId"))), None)
    mid = str(entry.get("mid") or "")
    if not rec or not mid or not rec.get("stateDir"):
        return
    sd = Path(str(rec["stateDir"]))
    try:
        threads = json.loads((sd / "threads.json").read_text(encoding="utf-8"))
        if str(threads.get(mid)) == tid:
            del threads[mid]
            mst._write_json(sd / "threads.json", threads)
        live = _read_live(sd)
        if live.pop(mid, None) is not None:
            mst._write_json(sd / PROGRESS_LIVE, live)
    except (OSError, ValueError, AttributeError):
        pass


def move_done_posts(now: "float | None" = None, limit: int = ARCHIVE_BATCH) -> list[str]:
    """태그 '완료' 로 닫힌 지 하루 지난 포럼 글을 '완료' 보관 포럼으로 옮긴다(복사 → 원본 삭제). 옮긴 글 id 들.
    형(2026-12-03): «삭제 대신 완료 포럼으로 옮기기». 원본 삭제가 403 이면 원본은 두고 하루 동안 아무것도 안 한다."""
    import marina_session as ms
    now = time.time() if now is None else now
    picked: list[str] = []
    blocked = [False]

    def pick(posts: dict[str, Any]) -> "bool | None":
        changed = False
        due = []
        for tid, e in posts.items():
            if not isinstance(e, dict) or e.get("kind") == "room" or e.get("tag") != "완료":
                continue
            if now - float(e.get("deniedAt") or 0) < ARCHIVE_DENIED_WAIT and e.get("deniedAt"):
                blocked[0] = True
            if not e.get("doneAt"):
                e["doneAt"] = now           # 옛 완료 글 — 처음 본 시각부터 하루
                changed = True
            elif now - float(e["doneAt"]) >= ARCHIVE_AFTER:
                due.append((float(e["doneAt"]), tid))
        picked.extend(t for _, t in sorted(due))
        return None if changed else False

    _update_forum_posts(pick)
    if blocked[0]:
        return []
    cfg = ms.load_config()
    dc = ms.Discord(mst.read_token(cfg))
    moved: list[str] = []
    failed = 0

    def is_done(t: str) -> bool:                    # 그 사이 다시 열렸으면(태그가 완료가 아니면) 건드리지 않는다
        cur = _forum_posts().get(t)
        return isinstance(cur, dict) and cur.get("tag") == "완료"

    for tid in picked:
        if len(moved) >= max(0, limit) or failed >= 3:
            break
        entry = _forum_posts().get(tid)
        if not isinstance(entry, dict) or entry.get("tag") != "완료":
            continue
        try:
            copied = str(entry.get("copiedTo") or "")
            if not copied:
                try:
                    src = dc._req("GET", f"/channels/{tid}") or {}
                except mst.DiscordError as exc:
                    if exc.code != 404:
                        raise
                    forget_forum_post(tid)          # 원본이 이미 없다 — 장부만 정리
                    _forget_instruction(entry, tid)
                    continue
                holder = _archive_holder(cfg, str(src.get("parent_id") or ""))
                if holder is None:                  # 어느 프로젝트의 포럼도 아니다 — 영영 못 옮기니 대기열에서 뺀다
                    forget_forum_post(tid)
                    continue
                afid = _archive_forum(dc, cfg, holder, dc._req("GET", f"/channels/{src.get('parent_id')}") or {})
                text = ms._archive_body(dc, tid)
                chunks = [text[i:i + 1900] for i in range(0, len(text), 1900)][:3]
                made = dc._req("POST", f"/channels/{afid}/threads", {
                    "name": str(src.get("name") or "완료")[:100], "auto_archive_duration": 60,
                    "message": {"content": chunks[0], "flags": 4096, "allowed_mentions": {"parse": []}}})
                copied = str(made["id"])
                _update_forum_posts(lambda p, t=tid, c=copied: p[t].__setitem__("copiedTo", c) if t in p else False)   # 이어 쓰다 실패해도 다시 복사하지 않게
                for c in chunks[1:]:
                    dc._req("POST", f"/channels/{copied}/messages", {"content": c, "flags": 4096, "allowed_mentions": {"parse": []}})
            if not is_done(tid):                    # 복사하는 사이 다시 열렸다 — 복사본은 지우고 원본은 둔다
                try:
                    dc._req("DELETE", f"/channels/{copied}")
                    _update_forum_posts(lambda p, t=tid: p[t].pop("copiedTo", None) and None if t in p else False)
                except mst.SessionError:
                    pass
                continue
            try:
                dc._req("DELETE", f"/channels/{tid}")
            except mst.DiscordError as exc:
                if exc.code == 403:         # 스레드 관리 권한이 없다 — 원본은 두고 하루 쉰다
                    _update_forum_posts(lambda p, t=tid: p[t].__setitem__("deniedAt", now) if t in p else False)
                    sys.stderr.write(f"move_done_posts: {tid} 삭제 권한 없음(403) — 복사본 {copied} 은 남는다\n")
                    break
                if exc.code != 404:
                    raise
            forget_forum_post(tid)
            _forget_instruction(entry, tid)
            moved.append(tid)
        except mst.DiscordError as exc:                 # 이 글만 안 된다 — 뒤 글은 계속(세 번 연달아 안 되면 그만)
            failed += 1
            sys.stderr.write(f"move_done_posts: {tid} 실패: {exc!r}\n")
        except (mst.SessionError, KeyError, TypeError, ValueError, OSError) as exc:    # 연결 자체가 안 된다
            sys.stderr.write(f"move_done_posts: {tid} 실패: {exc!r}\n")
            break
    return moved


PROGRESS_LIVE = "progress-live.json"   # 방 상태 폴더 — 지시(mid) → {msg, tid, lines, t0, project, done}


PROGRESS_LIVE_MAX = 50


PROGRESS_PREV = 3                      # 머리 줄 아래에 작게 보이는 앞 줄 수


PROGRESS_LOCK_WAIT = 20.0              # progress.lock 대기 — 못 잡으면 이번 줄은 버린다(첫 POST 가 둘이 되지 않게)


PROGRESS_LINE_MAX = 1400              # 줄 하나 — 머리 + 앞 3줄 + 끝 줄이 1900자 안에 들어가게


def _read_live(sd: Path) -> dict[str, Any]:
    try:
        d = json.loads((sd / PROGRESS_LIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _progress_text(e: dict[str, Any], done: bool = False) -> str:
    """진행 메시지 본문 — `⏳ 지금 줄` / 앞 줄 3개(최근 것 위)를 작게 / `시작 HH:MM · N분째`. 끝났으면 머리가 ✅."""
    lines = [str(x) for x in e.get("lines") or []] or [""]
    t0 = float(e.get("t0") or time.time())
    mins = max(1, int((time.time() - t0) / 60))
    prev = [f"-# · {' '.join(x.split())[:120]}" for x in reversed(lines[-1 - PROGRESS_PREV:-1])]
    foot = f"-# 시작 {time.strftime('%H:%M', time.localtime(t0))} · {mins}분 걸림" if done \
        else f"-# 시작 {time.strftime('%H:%M', time.localtime(t0))} · {mins}분째"
    return "\n".join([("✅ " if done else "⏳ ") + lines[-1][:PROGRESS_LINE_MAX], *prev, foot])[:1900]


def _progress_patch(dc: "Discord", e: dict[str, Any], content: str, strict: bool = False) -> str:
    """진행 메시지를 고친다 → ok · gone(404, 지워짐) · denied(403, 남의 글) · error(일시 오류).
    닫힌 스레드(400 50083)는 스레드를 열고 한 번 더 — 닫힌 스레드의 메시지는 고칠 수 없다."""
    import marina_session as ms
    path = f"/channels/{e['tid']}/messages/{e['msg']}"
    for attempt in (0, 1):
        try:
            dc._req("PATCH", path, {"content": content, "allowed_mentions": {"parse": []}})
            return "ok"
        except mst.DiscordError as exc:
            if exc.code == 404:
                return "gone"
            if exc.code == 403:
                return "denied"
            if exc.code != 400 or attempt:
                if strict:          # 통이 장애인지 이 줄만의 문제인지 가른다
                    raise
                return "error"
            try:
                dc._req("PATCH", f"/channels/{e['tid']}", {"archived": False})
            except mst.SessionError:
                if strict:
                    raise
                return "error"
        except mst.SessionError:
            if strict:
                raise
            return "error"
    return "error"


def _progress_line(dc: "Discord", sd: Path, project: str, tid: str, mid: str, text: str, strict: bool = False) -> None:
    """지시 하나의 진행 메시지에 한 줄을 더한다 — 처음만 POST(알림 없이), 그 뒤는 그 메시지를 PATCH.
    404(지워짐)일 때만 새로 쓴다. 그 밖의 일시 오류는 줄만 기록한다(새 글을 만들어 도배하지 않게).
    MCP(방)·봇 데몬(서브에이전트 줄)·Stop 훅이 겹치니 progress.lock 안에서 읽고-고치고-쓴다.
    잠금을 못 잡으면 이번 줄은 버린다 — 잠금 없이 들어가 첫 POST 가 둘이 되는 것보다 낫다."""
    import marina_hooks_activity as mha
    import marina_session as ms
    lockf = ms._try_lock(sd / "progress.lock", ms.PROGRESS_LOCK_WAIT)
    if lockf is None:
        return
    try:
        live = _read_live(sd)
        e = live.get(mid)
        if isinstance(e, dict) and str(e.get("tid")) == tid and e.get("msg"):
            e["lines"] = (list(e.get("lines") or []) + [text[:PROGRESS_LINE_MAX]])[-(PROGRESS_PREV + 1):]
            e.pop("done", None)                       # 끝난 글에 늦게 온 줄 — ⏳ 로 되살린다(닫을 때 다시 ✅)
            res = _progress_patch(dc, e, _progress_text(e), strict)
            if res == "error" and strict:          # 켜진 방 — 줄을 남기지 않고 통이 다시 보낸다
                raise mst.SessionError("진행 메시지를 못 고쳤어")
        else:
            e = {"msg": "", "tid": tid, "lines": [text[:PROGRESS_LINE_MAX]], "t0": time.time(), "project": project}
            res = "gone"
        if res == "gone":
            body = {"content": _progress_text(e), "flags": 4096, "allowed_mentions": {"parse": []}}   # 4096 = 알림 없이
            if strict:      # 켜진 방 — 응답을 잃고 다시 보내도 디코가 하나로 본다
                body.update(nonce="f" + hashlib.sha1(f"{tid}:{mid}".encode()).hexdigest()[:22], enforce_nonce=True)
            made = dc._req("POST", f"/channels/{tid}/messages", body)
            e["msg"] = str((made or {}).get("id") or "")
        live.pop(mid, None)
        live[mid] = e
        mst._write_json(sd / PROGRESS_LIVE, dict(list(live.items())[-PROGRESS_LIVE_MAX:]))
    finally:
        if lockf:
            lockf.close()


def finish_progress(sd: Path, mid: str) -> None:
    """지시가 끝났다 — 진행 메시지 머리를 ✅ 로. 닫기 **전에** 부른다(닫힌 스레드의 메시지는 고칠 수 없다).
    그 글을 쓴 방의 봇 토큰으로 고친다(다른 봇의 글은 403) — 부르는 쪽이 어떤 토큰을 들고 있든.
    성공·404·403 이면 done, 일시 오류면 done 이 아니라 다음 기회에 다시(잠금을 못 잡은 것도 같다)."""
    import marina_hooks_activity as mha
    import marina_session as ms
    if not mid:
        return
    lockf = ms._try_lock(sd / "progress.lock", ms.PROGRESS_LOCK_WAIT)
    if lockf is None:
        return
    try:
        live = _read_live(sd)
        e = live.get(mid)
        if not isinstance(e, dict) or e.get("done") or not e.get("msg"):
            return
        try:
            dc = ms.Discord(ms.read_token_file(ms.token_file(ms.load_config(), str(e.get("project") or ""))))
        except (mst.SessionError, KeyError, OSError):
            return
        if _progress_patch(dc, e, _progress_text(e, done=True)) != "error":
            e["done"] = True
            mst._write_json(sd / PROGRESS_LIVE, live)
    finally:
        if lockf:
            lockf.close()


def _progress(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """지시 메시지에 스레드를 열고(처음 한 번) 진행 한 줄을 알림 없이 남긴다."""
    import marina_hooks_activity as mha
    import marina_session as ms
    mid, text = str(args.get("message_id") or ""), str(args.get("text") or "").strip()
    if not re.fullmatch(r"\d{1,25}|M\d+", mid):
        raise mst.SessionError("message_id 는 지시 메시지의 숫자 ID 여야 해")
    if not text:
        raise mst.SessionError("text 가 비었어")
    room = str(rec.get("channelId") or "")
    noted = mj.record(room, "progress", key=f"p:{mid}/", text=text, reply_to=mid,     # 기록 먼저 — 꺼진 방은 None
                      sid=str(rec.get("sessionId") or ""), data={"instruction": mid})
    later = "진행은 남겼어(디코에는 지금 못 보냈어) — 그대로 계속해"
    if not mj.claim(noted):
        return later
    try:
        out = _progress_discord(rec, mid, text, strict=noted is not None)
    except mst.SessionError:
        if noted is None:
            raise
        mj.retry(noted)
        return later
    mj.sent(noted)
    return out


def _progress_discord(rec: dict[str, Any], mid: str, text: str, strict: bool = False) -> str:
    import marina_session as ms
    cfg = ms.load_config()
    dc = ms.Discord(ms.read_token_file(ms.token_file(cfg, str(rec.get("project") or ""))))   # 세션 자신이 부르는 도구 — 세션과 같은 봇
    mj.quick(dc, str(rec.get("channelId") or ""))
    tf = Path(str(rec["stateDir"])) / "threads.json"
    try:
        threads = json.loads(tf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        threads = {}
    tid = str(threads.get(mid) or "")
    sd = Path(str(rec["stateDir"]))
    rank, name = _thread_kind(sd, mid, text)
    dmid = mj.real_id(mid) or mid          # 모도리 지시의 id 는 통이 올린 글의 id 로 바꿔 디코를 부른다
    created = not tid
    forum_post = bool(tid) and tid in _forum_posts()
    if created:
        tid = _create_forum_post(dc, cfg, rec, dmid, text)        # 포럼을 못 쓰면 "" — 옛 스레드로
        forum_post = bool(tid)
        if not tid:
            try:
                tid = str(dc._req("POST", f"/channels/{rec['channelId']}/messages/{dmid}/threads",
                                  {"name": name, "auto_archive_duration": 60})["id"])
            except mst.DiscordError as exc:
                if exc.code == 403:
                    return ("스레드를 만들 권한이 없어(봇 역할에 '공개 스레드 만들기' 필요) — "
                            "이번엔 채널에 진행 메시지 하나를 reply 로 보내고 edit_message 로 갱신해")
                if exc.code == 404:
                    return ("그 메시지에는 스레드를 달 수 없어(스레드에서 온 글이거나 지워진 글) — "
                            "진행 상황은 그 글이 온 곳에 reply 로 한 줄 보내면 돼")
                raise
            _write_kinds(sd, mid, {"k": rank, "retry": 0})
        threads[mid] = tid
        tf.write_text(json.dumps(dict(list(threads.items())[-50:]), ensure_ascii=False) + "\n", encoding="utf-8")
    af = tf.with_name("threads-archived.json")
    was_archived = mid in _json_list(af)
    if forum_post and not created and (_forum_posts().get(tid) or {}).get("tag") in ("완료", "끊김"):
        set_post_state(dc, tid, "진행중", archived=False)       # 완료로 닫힌 글·끊겼다 이어진 글은 다시 연다
    _progress_line(dc, sd, str(rec.get("project") or ""), tid, mid, text, strict)       # 글 안 진행 메시지 하나를 고쳐 쓴다
    if not created and not was_archived and not forum_post:      # 포럼 글 제목은 지시를 그대로 둔다
        _maybe_rename(dc, sd, mid, tid, rank, name)           # 종류가 올라갔을 때만 — 접힌 스레드는 건드리지 않는다
    af = tf.with_name("threads-archived.json")                 # 다시 열렸으니 턴이 끝나면 다시 접는다
    try:
        arch = json.loads(af.read_text(encoding="utf-8"))
        if mid in arch:
            mst._write_json(af, [m for m in arch if m != mid])
    except (OSError, ValueError, TypeError):
        pass
    return f"스레드에 남겼어(thread {tid}). 끝나면 결과는 채널에 reply 로."


def set_post_state(dc: "Discord", tid: str, tag: str = "", archived: "bool | None" = None) -> bool:
    """포럼 글(forum-posts.json 에 있는 것)의 태그·보관 상태를 한 번에 바꾼다. 옛 스레드(폴백)거나 태그를 모르거나
    Discord 가 거절하면 False — 태그는 표시일 뿐이라 부르는 쪽 일을 막지 않는다."""
    import marina_session as ms
    posts = _forum_posts()
    entry = posts.get(tid)
    if not isinstance(entry, dict):
        return False
    body: dict[str, Any] = {}
    if tag:
        try:
            cfg = ms.load_config()
            rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(entry.get("channelId"))), None)
            holder = marina_engine.hub_engine(rec).config_holder(cfg, rec or {})
            tag_id = (holder.get("forumTags") or {}).get(tag)
        except (mst.SessionError, KeyError, AttributeError):
            tag_id = None
        if tag_id:
            body["applied_tags"] = [tag_id]
    if archived is not None:
        body["archived"] = archived
    if not body:
        return False
    try:
        dc._req("PATCH", f"/channels/{tid}", body)
    except mst.DiscordError as exc:
        if exc.code != 400 or archived is not None or "applied_tags" not in body:
            return False
        # 이미 닫힌 글은 태그만 고칠 수 없다(50083) — 열면서 달고 도로 닫는다
        try:
            dc._req("PATCH", f"/channels/{tid}", dict(body, archived=False))
            dc._req("PATCH", f"/channels/{tid}", {"archived": True})
        except mst.SessionError:
            return False
    except mst.SessionError:
        return False
    if tag and "applied_tags" in body:
        def mark(posts: dict[str, Any]) -> "bool | None":
            cur = posts.get(tid)
            if not isinstance(cur, dict):
                return False
            if tag == "완료" and cur.get("tag") != "완료":
                cur["doneAt"] = time.time()     # 하루 뒤 '완료' 보관 포럼으로 옮기는 기준(move_done_posts)
            elif tag != "완료":
                cur.pop("doneAt", None)
            cur["tag"] = tag                # 지금 태그 — 끊김에서 일이 이어지면 진행중으로 되돌리는 데 쓴다
        _update_forum_posts(mark)
    return True


def current_post(sd: Path) -> str:
    """지금 하는 지시(activity.json 의 mid)의 포럼 글 id. 글이 없으면(진행 없이 reply 만 한 지시·옛 스레드) ""."""
    import marina_hooks_activity as mha
    import marina_session as ms
    mid = str(mha._activity_state(sd).get("mid") or "")
    try:
        tid = str(json.loads((sd / "threads.json").read_text(encoding="utf-8")).get(mid) or "")
    except (OSError, ValueError, AttributeError):
        return ""
    return tid if mid and tid in _forum_posts() else ""


def complete_post(dc: "Discord", sd: Path, mid: str, text: str) -> bool:
    """그 지시에 답이 나갔다 — 답 본문을 포럼 글에 복사하고 태그 완료·글 닫기. 포럼 글이 아니면 아무것도 안 한다(False).
    닫은 글은 접은 목록에 적어 턴 끝이 다시 접지 않게 하고, 같은 지시로 progress 가 오면 _progress 가 다시 연다."""
    import marina_hooks_activity as mha
    import marina_session as ms
    try:
        tid = str(json.loads((sd / "threads.json").read_text(encoding="utf-8")).get(mid) or "")
    except (OSError, ValueError, AttributeError):
        return False
    if not tid or tid not in _forum_posts():
        return False
    for i in range(0, min(len(text), 3 * 1900), 1900):          # 길면 앞 세 덩이까지 — 원문은 방 채널에 있다
        try:
            dc._req("POST", f"/channels/{tid}/messages",
                    {"content": ("✅ " if i == 0 else "") + text[i:i + 1900], "flags": 4096, "allowed_mentions": {"parse": []}})
        except mst.SessionError:
            break
    finish_progress(sd, mid)                # 닫기 전에 — 닫힌 스레드의 진행 메시지는 못 고친다(50083)
    ok = set_post_state(dc, tid, "완료", archived=True)
    if ok:
        afile = sd / "threads-archived.json"
        mst._write_json(afile, sorted(set(_json_list(afile)) | {mid})[-200:])
    return ok
