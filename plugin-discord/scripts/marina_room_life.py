"""방 수명 — 워크트리 잠금·사라진 방 정리·보관 표식·잠든 방 도커·방 보관함·되살리기·시작·정리·공유 주소(view)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_engine_claude as mec

import marina_hooks_turn as mht
import hashlib
import json
import marina_engine
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import marina_room_rules as mru
import marina_room_store as mst


LOCK_OWNER = "marina-session"


GONE_GRACE_S = 120          # 워크트리가 이만큼 넘게 계속 없을 때만 채널을 정리(잠깐 옮기거나 디스크가 안 보일 때 오탐 방지)


def _dev(s: dict[str, Any]) -> bool:
    import marina_session as ms
    return s.get("kind") not in mru.CHAT_KINDS and bool(s.get("root"))


def _git_lock_info(root: Path) -> "dict[str, Any] | None":
    """git 표준 잠금 정보 — runtime 의 판정과 같은 규칙(사본, 스펙 R3): 이유 첫 낱말 = 주인, `(pid N` 이 있고
    그 프로세스가 죽었으면 낡은 잠금."""
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, timeout=10)
        reason = (Path(r.stdout.strip()) / "locked").read_text(encoding="utf-8").strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        reason = None
    if reason is None:
        return None
    m = re.search(r"\(pid (\d+)", reason)
    pid = int(m.group(1)) if m else None
    stale = False
    if pid:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            stale = True
        except OSError:
            pass
    return {"reason": reason, "owner": (reason.split() or [""])[0], "pid": pid, "stale": stale}


def lock_root(s: dict[str, Any]) -> str:
    """개발 세션 워크트리를 git 표준 잠금으로 '쓰는 중' 표시(스펙 3장) — runtime 삭제·7일 정리가 건너뛴다.
    메인 체크아웃(잠글 수 없음)·남이 잠근 것은 조용히 넘긴다. 반환: 실패 이유(성공이면 "")."""
    if not _dev(s):
        return ""
    try:
        root = Path(str(s["root"]))
        cur = _git_lock_info(root)
        if cur and cur["owner"] == LOCK_OWNER:
            return ""
        if cur and cur["owner"] == "claude":
            # 데스크톱 claude --worktree 대화를 adopt — Claude 자기 잠금은 /exit 때 스스로 무시하고 지우므로(실측) 지켜 주지
            # 못한다. marina-session 잠금으로 바꿔 건다(리뷰 I4).
            subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
        if cur and cur["owner"] not in (LOCK_OWNER, "claude") and not cur["stale"]:
            return f"이미 잠김: {cur['reason']}"
        if cur and cur["owner"] != "claude":     # 낡은 잠금
            subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
        r = subprocess.run(["git", "-C", str(root), "worktree", "lock", "--reason",
                            f"{LOCK_OWNER} {s.get('project')}/{s.get('task')}", str(root)],
                           capture_output=True, text=True, timeout=10)
        return "" if r.returncode == 0 else (r.stderr or r.stdout).strip()
    except Exception as exc:
        return str(exc)


def unlock_root(s: dict[str, Any]) -> None:
    if not _dev(s):
        return
    try:
        root = Path(str(s["root"]))
        cur = _git_lock_info(root)
        if cur and cur["owner"] == LOCK_OWNER:
            subprocess.run(["git", "-C", str(root), "worktree", "unlock", str(root)], capture_output=True, timeout=10)
    except Exception:
        pass


ARCHIVE_MARKS_STALE_S = 7 * 86400     # 방 기록과 안 맞는 표식(채팅 방·방 없는 워크트리)은 이만큼 지나면 청소


TOPIC_ARCHIVED = "📦 보관됨 · "


_TOPIC_ARCHIVED = re.compile(r"^📦 보관됨 ·(?: |$)")


TOPIC_ACCOUNT = re.compile(r"^🔑 \S+ ·(?: |$)")     # Discord 가 끝 공백을 잘라 "🔑 B ·" 로 저장한다 — 그것도 잡는다


def compose_topic(topic: str, archived: "bool | None" = None, account: "str | None" = None) -> str:
    """채널 주제의 접두를 한 순서로 맞춘다: `📦 보관됨 · ` → `🔑 <계정> · ` → 본문. None = 지금 것 그대로,
    archived True/False = 붙임/뗌, account "" = 뗌·글자 = 그 계정으로. 보관 쪽·계정 쪽 어느 쪽이 다시 써도 같은 결과."""
    m = _TOPIC_ARCHIVED.match(topic)
    was_archived, rest = bool(m), topic[m.end():] if m else topic
    m = TOPIC_ACCOUNT.match(rest)
    prev_account, rest = (m.group(0) if m else ""), (rest[m.end():] if m else rest)
    arch = was_archived if archived is None else archived
    acc = prev_account if account is None else (f"🔑 {account} · " if account else "")
    return ((TOPIC_ARCHIVED if arch else "") + acc + rest)[:1024]


def set_archived_topic(dc: "Discord", channel_id: str, on: bool) -> bool:
    """채널 주제 앞의 📦 를 붙이거나(on) 뗀다(되살릴 때). 이름은 안 바꾼다(레이트리밋). 실패는 경고만 — 성공 여부를 돌려준다."""
    try:
        cur = str((dc._req("GET", f"/channels/{channel_id}") or {}).get("topic") or "")
        new = compose_topic(cur, archived=on)
        if new != cur:
            dc._req("PATCH", f"/channels/{channel_id}", {"topic": new})
        return True
    except Exception as exc:
        print(f"marina session: 보관 표시(주제) 실패 {channel_id}: {exc}", file=sys.stderr)
        return False


def archive_marks_dir() -> Path:
    """자동 GC 가 폴더를 지우기 직전에 root 마다 파일 하나로 남기는 표식 — <sha1(realpath(root))>.json =
    {root, branch, head, backup, at, reason}. 파일 하나씩이라 GC 와 데몬이 서로 덮어쓸 일이 없다."""
    import marina_session as ms
    return mst.marina_home() / "worktree-archive"


def archive_mark_file(root: "str | Path") -> Path:
    return archive_marks_dir() / (hashlib.sha1(os.path.realpath(str(root)).encode()).hexdigest() + ".json")


def _read_mark(f: Path) -> "dict[str, Any] | None":
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None          # 깨진 파일은 무시 — 지우지 않는다
    return d if isinstance(d, dict) else None


def _purge_stale_marks(keep: "set[Path]", now: float) -> None:
    """방 기록과 안 맞는 낡은 표식(채팅 방·방 없는 워크트리) 파일을 지운다 — 파일 단위."""
    try:
        files = list(archive_marks_dir().glob("*.json"))
    except OSError:
        return
    for f in files:
        d = _read_mark(f)
        if f in keep or d is None or now - _mark_at(d, now) < ARCHIVE_MARKS_STALE_S:
            continue
        try:
            f.unlink()
        except OSError:
            pass


def reconcile_gone(now: float | None = None) -> list[str]:
    """밖에서(대시보드 force·git) 지워진 워크트리의 세션을 정리한다 — runtime 은 Discord 를 모르므로(스펙 R1)
    discord 가 스스로 본다. 두 번 관찰(≥ GONE_GRACE_S 간격)해야 정리. 절대 예외를 올리지 않는다.
    자동 GC 가 표식을 남기고 지운 폴더(worktree-archive.json)의 방, 그리고 이미 보관된 방(archived)은 채널을 지우지 않는다 —
    보관 처리(채널·상태 폴더·기록·sessionId 는 남김, tmux 만 내림). 돌려주는 것은 teardown 한 방뿐."""
    import marina_session as ms
    now = time.time() if now is None else now
    done: list[str] = []
    try:
        items = ms.load_sessions()
    except Exception:
        return done
    used: set[Path] = set()
    archived_now: list[dict[str, Any]] = []
    changed = False
    for s in items:
        if not _dev(s):
            continue
        if Path(str(s["root"])).is_dir():
            if s.pop("goneSince", None) is not None:
                changed = True
            lock_root(s)      # 배포 전부터 돌던 세션도 알아서 잠근다(멱등, 리뷰 I5)
            continue
        mf = archive_mark_file(s["root"])
        mark = None if s.get("archived") else _read_mark(mf)
        if s.get("archived") or mark is not None:      # 보관 방은 폴더가 없어도 지우지 않는다(이게 빠지면 2분 뒤 채널이 지워진다)
            if mark is not None:
                ms.tmux_stop(str(s.get("tmux") or ""))      # 폴더가 없으니 잠금은 풀 것도 없다
                s["archived"] = {"at": int(mark.get("at") or now), "branch": mark.get("branch"),
                                 "head": mark.get("head"), "backup": mark.get("backup"),
                                 **({"cleanupArchive": mark["cleanupArchive"]} if "cleanupArchive" in mark else {})}
                archived_now.append(s)
                used.add(mf)
                changed = True
            if s.pop("goneSince", None) is not None:
                changed = True
            continue
        since = s.get("goneSince")
        if since is None:
            s["goneSince"] = now
            changed = True
        elif now - float(since) >= GONE_GRACE_S:
            done.append(f"{s.get('project')}/{s.get('task')}")
    if changed:
        # 훑는 동안 새 방이 적혔을 수 있다 — 다시 읽어 이 함수가 정한 두 칸만 옮긴다
        seen = {(s.get("project"), s.get("task"), s.get("root")): s for s in items if _dev(s)}
        fresh = {id(s) for s in archived_now}
        try:
            with mst.sessions_lock():
                latest = ms.load_sessions()
                for x in latest:
                    s = seen.get((x.get("project"), x.get("task"), x.get("root")))
                    if s is None:
                        continue
                    x.pop("goneSince", None)
                    if "goneSince" in s:
                        x["goneSince"] = s["goneSince"]
                    if id(s) in fresh:
                        x["archived"] = s["archived"]
                ms.save_sessions(latest)
        except Exception:
            return []
    if archived_now:
        try:
            dc = ms.Discord(mst.read_token(ms.load_config()))
            for s in archived_now:
                if s.get("channelId"):
                    set_archived_topic(dc, str(s["channelId"]), True)
        except Exception as exc:
            print(f"marina session: 보관 표시(주제) 실패: {exc}", file=sys.stderr)
    for f in used:
        try:
            f.unlink()
        except OSError:
            pass
    _purge_stale_marks(used, now)
    for ref in done:
        try:
            teardown(ms.find_session(ref))
        except Exception:
            pass
    return done


def _mark_at(mark: dict[str, Any], default: float) -> float:
    try:
        return float(mark.get("at"))
    except (TypeError, ValueError):
        return default


IDLE_DOCKER_FILE = "idle-docker.json"     # 쉰 방을 내리며 멈춘 이 방의 compose 프로젝트 — 방이 다시 뜰 때 켠다


def _docker_exe() -> str:
    """launchd 데몬은 PATH 가 짧다 — 흔한 자리도 본다."""
    for p in (shutil.which("docker"), "/usr/local/bin/docker", "/opt/homebrew/bin/docker",
              str(Path.home() / ".docker" / "bin" / "docker"), "/Applications/Docker.app/Contents/Resources/bin/docker",
              str(Path.home() / ".orbstack" / "bin" / "docker")):
        if p and Path(p).exists():
            return p
    return ""


def _try_lock(path: Path, timeout: float) -> Any:
    """잡으면 파일, 못 잡으면 None(_wait_lock 과 달리 못 잡고 진행하지 않는다)."""
    import fcntl
    try:
        f = open(path, "w")
    except OSError:
        return None
    end = time.time() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() > end:
                f.close()
                return None
            time.sleep(0.2)


def _room_projects(exe: str, root: str) -> list[str]:
    """이 워크트리(compose working_dir 라벨, realpath 비교)에서 떠 있는 compose 프로젝트들."""
    r = subprocess.run([exe, "ps", "--format", '{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}'],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return []
    want = os.path.realpath(root)
    out: list[str] = []
    for line in (r.stdout or "").splitlines():
        proj, _, wd = line.partition("\t")
        if proj and wd and os.path.realpath(wd) == want and proj not in out:
            out.append(proj)
    return out


def _idle_projects(sd: Path) -> list[str]:
    try:
        return [str(p) for p in json.loads((sd / IDLE_DOCKER_FILE).read_text(encoding="utf-8")).get("projects") or []]
    except (OSError, ValueError, AttributeError):
        return []


def stop_room_docker(rec: dict[str, Any], sd: Path) -> list[str]:
    """(형 2026-10-23) 쉰 방을 내려도 그 방 도커는 떠 있었다(skeleton 10일). 그 워크트리의 compose 프로젝트를 멈추고 적어 둔다.
    채팅방(공용 폴더)·같은 폴더를 쓰는 다른 방이 떠 있으면·그새 방이 다시 떴으면 건드리지 않는다.
    한계: sessions.json 에 없는 claude(형이 터미널에서 직접 띄운 것)는 모른다. 원격 런타임 컨테이너는 이 맥 도커에 없어 빠진다."""
    import marina_session as ms
    root, exe = str(rec.get("root") or ""), _docker_exe()
    if not root or not exe or rec.get("kind") in mru.CHAT_KINDS:
        return []
    lockf = ms._try_lock(sd / "docker.lock", 30.0)
    if not lockf:
        return []                            # 방이 뜨는 중 — 멈추지 않는다
    try:
        me = (rec.get("project"), rec.get("task"))
        if any(ms.tmux_alive(str(o.get("tmux") or "")) for o in ms.load_sessions()
               if os.path.realpath(str(o.get("root") or "")) == os.path.realpath(root)
               and ((o.get("project"), o.get("task")) == me or o.get("kind") not in mru.CHAT_KINDS)):
            return []                        # 이 방이 그새 떴거나 같은 폴더 방이 떠 있다
        projs = _room_projects(exe, root)
        if not projs:
            return []
        keep = _idle_projects(sd)
        mst._write_json(sd / IDLE_DOCKER_FILE, {"projects": keep + [p for p in projs if p not in keep], "at": time.time()})   # 먼저 적는다(합집합)
        for p in projs:
            subprocess.run([exe, "compose", "-p", p, "stop", "-t", "10"], capture_output=True, timeout=90)
        return projs
    except (OSError, subprocess.SubprocessError):
        return []
    finally:
        lockf.close()


def idle_docker_note(sd: Path) -> str:
    """깨울 때 알려 줄 한 줄 — 도커는 자동으로 안 켠다(형 2026-10-23: 진짜 필요할 때만, 자원 아깝다). 한 번 알리면 기록을 지운다."""
    projs = _idle_projects(sd)
    if not projs:
        return ""
    try:
        (sd / IDLE_DOCKER_FILE).unlink()
    except OSError:
        pass
    names = ", ".join(projs)
    return (f"[마리나] 쉬는 동안 이 방 도커(compose 프로젝트 {names})를 멈춰 뒀어. 자동으로 안 켠다 — "
            f"DB·서버가 진짜 필요할 때만 켜(마리나가 관리하는 서비스는 `marina start <서비스>`, "
            f"그 밖엔 `docker compose -p <프로젝트> start`). 필요 없으면 그대로 둬.")


ROOM_INBOX_FILE = "room-inbox.jsonl"     # 잠든 방에 room-send 로 온 글 보관함 — 한 줄에 {"ts","text"}. 방이 뜰 때(cmd_start) 첫 지시에 붙여 비운다


ROOM_INBOX_MAX_AGE_S = 7 * 86400.0        # 이보다 오래된 글은 버린다


ROOM_INBOX_KEEP = 30                      # 한 번에 전하는 최대 — 넘치면 최근 것만


def room_inbox_add(sd: Path, text: str, now: "float | None" = None) -> None:
    """보관함에 한 줄 덧붙인다(O_APPEND 한 번의 짧은 쓰기라 동시에 와도 줄이 섞이지 않는다)."""
    line = json.dumps({"ts": time.time() if now is None else now, "text": text}, ensure_ascii=False) + "\n"
    fd = os.open(str(sd / ROOM_INBOX_FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def room_inbox_take(sd: Path) -> "tuple[str, Path | None]":
    """보관함을 통째로 떼어 와 (첫 지시에 붙일 글, 떼어 낸 파일)을 돌려준다. 없거나 다 만료면 ("", None).
    전달이 끝나면 room_inbox_done, 못 띄웠으면 room_inbox_restore."""
    src, taken = sd / ROOM_INBOX_FILE, sd / f"{ROOM_INBOX_FILE}.taking.{os.getpid()}"
    try:
        os.replace(src, taken)
    except OSError:
        return "", None
    now, msgs = time.time(), []
    try:
        for ln in taken.read_text(encoding="utf-8").splitlines():
            try:
                o = json.loads(ln)
                if now - float(o["ts"]) < ROOM_INBOX_MAX_AGE_S and str(o["text"]).strip():
                    msgs.append(str(o["text"]))
            except (ValueError, KeyError, TypeError):
                continue
    except OSError:
        pass
    if not msgs:
        room_inbox_done(taken)
        return "", None
    skipped = max(0, len(msgs) - ROOM_INBOX_KEEP)
    msgs = msgs[-ROOM_INBOX_KEEP:]
    head = f"[마리나] 이 방이 잠든 동안 다른 방이 남긴 글 {len(msgs)}개야(오래된 순" + (f", 더 오래된 {skipped}개는 뺐어" if skipped else "") + ") — 일을 시킨 게 아니면 알아만 두고, 질문·요청만 처리해:"
    return head + "\n" + "\n".join(f"- {m}" for m in msgs), taken


def room_inbox_done(taken: "Path | None") -> None:
    if taken:
        try:
            taken.unlink()
        except OSError:
            pass


def room_inbox_restore(sd: Path, taken: "Path | None") -> None:
    """방을 못 띄웠다 — 떼어 낸 글을 보관함에 도로 붙인다."""
    if not taken:
        return
    try:
        fd = os.open(str(sd / ROOM_INBOX_FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, taken.read_bytes())
        finally:
            os.close(fd)
    except OSError:
        return
    room_inbox_done(taken)


def _promote_headless(s: dict[str, Any]) -> None:
    """옛 헤드리스 제미나이 방 기록(tmux·상태 폴더 없음)을 tmux 방으로 — 엔진이 맡는다(제미나이만 한다, marina_gemini.promote_headless)."""
    marina_engine.engine_of(s).promote_headless(s)


def _git_ok(repo: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=30).returncode == 0


def _project_subrepos(project: str) -> list[str]:
    import marina_session as ms
    try:
        data = json.loads((mst.marina_home() / "projects.json").read_text(encoding="utf-8"))
        for item in data.get("projects", []):
            if str(item.get("id")) == project:
                return [str(x) for x in item.get("subrepos") or []]
    except (OSError, ValueError, AttributeError):
        pass
    return []


def _restore_archived_files(root: Path, cdir: str, project: str = "") -> str:
    """자동 정리가 지우기 전 cleanup-archive 에 묶어 둔 안 올린 파일을 되돌린다 — diff.patch(HEAD 대비 전체)를 working 에, staged.patch 는
    index 에만(diff.patch 가 이미 working 에 담고 있어 --index 로 다시 적용하면 충돌한다), untracked.tgz 는 기존 파일을 덮지 않고 푼다.
    프로젝트 서브레포 경로 아래 항목은 풀지 않는다(나중에 서브레포를 붙일 때 폴더가 겹쳐 충돌) — 안내에 남긴다.
    돌려주는 것: 채널에 알릴 한 줄(문제 없으면 빈 문자열)."""
    d = Path(cdir)
    if not d.is_dir():
        return f"보관본 폴더가 없어졌다: {cdir} — 직접 되돌려야 함"
    bad: list[str] = []
    for name, flags in (("diff.patch", ["--whitespace=nowarn"]), ("staged.patch", ["--cached", "--whitespace=nowarn"])):
        f = d / name
        if f.is_file() and f.stat().st_size:
            r = subprocess.run(["git", "-C", str(root), "apply", *flags, str(f)], capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                bad.append(f"{name}: {(r.stderr or r.stdout).strip()[-120:]}")
    tgz = d / "untracked.tgz"
    if tgz.is_file():
        subs = [s.strip("/") for s in _project_subrepos(project) if s.strip("/")] if project else []
        skipped, held = 0, 0
        try:
            base = os.path.realpath(root)
            with tarfile.open(tgz, "r:gz") as tf:
                for m in tf.getmembers():
                    dest = os.path.realpath(os.path.join(base, m.name))
                    if not (m.isfile() or m.isdir()) or not dest.startswith(base + os.sep) or os.path.lexists(dest):
                        skipped += 1                              # 기존 파일은 덮지 않는다 · 경로 탈출·링크는 풀지 않는다
                        continue
                    rel = os.path.relpath(dest, base)
                    if any(rel == x or rel.startswith(x + os.sep) for x in subs):
                        held += 1
                        continue
                    try:
                        tf.extract(m, base)
                    except (OSError, tarfile.TarError):
                        skipped += 1                              # 한 항목이 깨져도 나머지는 푼다
        except (OSError, tarfile.TarError) as exc:
            bad.append(f"untracked.tgz: {exc}")
        if skipped:
            bad.append(f"이미 있거나 링크·경로 밖이라 {skipped}개 건너뜀")
        if held:
            bad.append(f"서브레포({', '.join(subs)}) 경로 항목 {held}개는 안 풀었다")
    return f"일부만 되돌렸다({'; '.join(bad)})" + f" — 보관본: {cdir}, 직접 되돌려야 함" if bad else ""


def _find_cleanup_archive(root: Path, head: str = "") -> str:
    """표식·레코드에 cleanupArchive 키가 아예 없을 때(옛 표식) MARINA_HOME/cleanup-archive/<날짜>/<프로젝트>/<이름>/meta.json 중
    root 가 같고 head 가 방 기록의 head 와 같은 가장 최근(날짜 폴더·mtime) 보관본을 찾는다. 없으면 빈 문자열."""
    import marina_session as ms
    best, best_key = "", ("", 0.0)
    want = os.path.realpath(str(root))
    if not head:
        return ""
    for mj in (mst.marina_home() / "cleanup-archive").glob("*/*/*/meta.json"):
        day = mj.parent.parent.parent.name
        if not re.fullmatch(r"\d{8}", day):
            continue
        try:
            meta = json.loads(mj.read_text(encoding="utf-8"))
            if os.path.realpath(str(meta.get("root") or "")) != want or str(meta.get("head") or "") != head:
                continue
            key = (day, mj.stat().st_mtime)
        except (OSError, ValueError, AttributeError):
            continue
        if key >= best_key:
            best, best_key = str(mj.parent), key
    return best


def _restore_workspace_meta(s: dict[str, Any], cdir: str) -> None:
    """보관본의 workspace-meta/(방 별칭 meta.json·overrides.env)를 방의 세션 폴더로 돌려놓는다. 이미 있으면 덮지 않는다."""
    import marina_session as ms
    src = Path(cdir) / "workspace-meta"
    dest = mst._room_meta_file(s)
    if not dest or not src.is_dir():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file() and not (dest.parent / f.name).exists():
            shutil.copy2(f, dest.parent / f.name)


def restore_archived_worktree(s: dict[str, Any]) -> None:
    """보관된 방(자동 GC 가 폴더만 지움)의 작업 폴더를 **같은 경로**에 되살린다 — 대화 기록 폴더 키가 같아야 이어진다.
    브랜치 → backup 브랜치 → head sha(방 이름으로 새 브랜치) 순. 설치(pnpm install 등)는 안 한다(에이전트가 필요할 때).
    성공하면 채널에 한 줄·📦 해제·레코드의 archived 제거. 실패는 SessionError(archived 는 그대로 — 방은 안 지운다)."""
    import marina_session as ms
    arch = s.get("archived") or {}
    root, repo = Path(str(s["root"])), mst.project_root(str(s.get("project") or ""))
    if os.path.lexists(root):
        raise mst.SessionError(f"되살릴 경로에 이미 다른 것이 있어: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    ref = next((r for r in (arch.get("branch"), arch.get("backup")) if r and _git_ok(repo, "rev-parse", "--verify", "-q", f"refs/heads/{r}")), None)
    if ref:
        cmd = ["worktree", "add", str(root), str(ref)]
    elif arch.get("head") and _git_ok(repo, "rev-parse", "--verify", "-q", f"{arch['head']}^{{commit}}"):
        name = str(s.get("task") or "restore")
        if _git_ok(repo, "rev-parse", "--verify", "-q", f"refs/heads/{name}"):
            name = f"backup/restore-{name}"
        cmd = ["worktree", "add", "-b", name, str(root), str(arch["head"])]
    else:
        raise mst.SessionError("브랜치도 head 커밋도 없어 작업 폴더를 못 되살려 — 보관 상태로 둠")
    r = subprocess.run(["git", "-C", str(repo), *cmd], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise mst.SessionError(f"git worktree add 실패: {(r.stderr or r.stdout).strip()}")
    subs = _project_subrepos(str(s.get("project") or ""))
    s["_restoreNote"] = (f"루트만 되살렸다 — 서브레포({', '.join(subs)})는 안 붙었어. 대시보드의 서브레포 붙이기(attach)나 "
                         f"attach-detached-subrepos.sh 로 붙여야 해") if subs else ""
    cdir = str(arch.get("cleanupArchive") or "") if "cleanupArchive" in arch else _find_cleanup_archive(root, str(arch.get("head") or ""))    # None = 보관할 것 없음 확정
    if cdir:                                             # 실패해도 방은 계속 띄운다 — 안내 한 줄만
        try:
            lost = _restore_archived_files(root, cdir, str(s.get("project") or ""))
            _restore_workspace_meta(s, cdir)
        except Exception as exc:
            lost = f"보관 파일 되돌리기 실패({exc!r}) — 보관본: {cdir}, 직접 되돌려야 함"
        if lost:
            s["_restoreNote"] = (s["_restoreNote"] + "\n" if s["_restoreNote"] else "") + lost
    if s.get("channelId"):
        try:
            dc = ms.Discord(mst.read_token(ms.load_config()))
            try:
                dc.send_message(str(s["channelId"]), "📦 작업 폴더 되살리는 중 — 설치가 필요하면 시간이 걸릴 수 있어" + (f"\n{s['_restoreNote']}" if s["_restoreNote"] else ""))
            except Exception:
                pass
            set_archived_topic(dc, str(s["channelId"]), False)
        except Exception as exc:
            print(f"marina session: 보관 해제 표시 실패: {exc}", file=sys.stderr)
    s.pop("archived", None)
    with mst.sessions_lock():
        items = ms.load_sessions()
        for x in items:
            if x.get("project") == s.get("project") and x.get("task") == s.get("task"):
                x.pop("archived", None)
        ms.save_sessions(items)


def cmd_start(ref: str = "", all_: bool = False, first: str = "", adopt: bool = True) -> tuple[list[str], list[str]]:
    import marina_session as ms
    targets = [x for x in ms.load_sessions() if not x.get("archived")] if all_ else [ms.find_session(ref)]      # 보관 방은 --all 이 되살리지 않는다(말을 걸 때만)
    import marina_engine
    started: list[str] = []
    failed: list[str] = []
    for s in targets:
        try:
            _promote_headless(s)        # tmux 이름이 없으면 tmux_alive("") 가 늘 거짓 — 승격하지 않으면 claude 를 띄운다(리뷰 치명)
        except mst.SessionError as exc:
            failed.append(f"{s.get('project')}/{s.get('task')}: {exc}")
            continue
        label = f"{s.get('project')}/{s.get('task')}"
        name = str(s.get("tmux") or "")
        chat = s.get("kind") in mru.CHAT_KINDS
        if ms.tmux_alive(name):
            continue
        root = Path(str(s.get("root") or ""))
        mark_used: "Path | None" = None
        if not s.get("archived") and s.get("root") and not root.is_dir() and _dev(s):
            mark = _read_mark(archive_mark_file(s["root"]))      # reconcile_gone 이 표식을 옮기기 전에 말이 오면 — 표식을 먼저 반영
            if mark is not None:
                s["archived"] = {"at": int(mark.get("at") or time.time()), "branch": mark.get("branch"), "head": mark.get("head"),
                                 "backup": mark.get("backup"), **({"cleanupArchive": mark["cleanupArchive"]} if "cleanupArchive" in mark else {})}
                mark_used = archive_mark_file(s["root"])
        if s.get("archived") and s.get("root") and not root.is_dir():
            try:
                ms.restore_archived_worktree(s)
                if mark_used:                              # 표식만 보고 되살렸으면 표식도 지운다 — 남으면 다음 쉼 때 옛 표식이 되살아난다
                    mark_used.unlink(missing_ok=True)
                note = s.pop("_restoreNote", "")
                if note:
                    first = f"[마리나] {note}\n\n{first}" if first else f"[마리나] {note}"
            except (mst.SessionError, OSError, subprocess.SubprocessError) as exc:
                failed.append(f"{label}: 보관된 방 — {exc}")
                continue
        if not s.get("root") or not root.is_dir():
            failed.append(f"{label}: {'폴더' if chat else '워크트리'}가 없어 건너뜀")
            continue
        try:
            sdir = Path(str(s.get("stateDir") or ""))
            eng = marina_engine.engine_of(s)
            if s.get("stateDir") and sdir.is_dir():
                # 업데이트로 바뀐 스크립트 경로를 다시 적는다 — 코덱스·제미나이 방은 설정 파일이 없고(훅·MCP 는 띄울 때 인자·전역 플러그인) 건너뛴다
                eng.install(s, sdir)       # 클로드만 settings.json 을 다시 쓴다(코덱스·제미나이는 빈 install)
                mht._drop_ack_reaction(sdir / "access.json")
                try:                              # 설정에서 바꾼 봇이 재시작으로 따라온다 — 실패해도 재시작은 막지 않는다
                    cfg_now, proj = ms.load_config(), str(s.get("project") or "")
                    mst.relink_token(sdir, cfg_now, proj, eng.room_token_file(cfg_now, proj))
                except Exception:
                    pass
            if chat:
                mec.ensure_trusted(root)
            elif adopt:
                eng.adopt_live_session(s)      # 클로드만 — /clear 로 갈아탄 대화면 지금 것으로(지운 대화를 되살리지 않게)
            inbox, taken = room_inbox_take(sdir) if s.get("stateDir") and sdir.is_dir() else ("", None)     # 잠든 동안 온 room-send 글 — 뜰 때 첫 지시에 같이
            try:
                cwd, argv = mst.session_launch(s, resume=True, first=(first + "\n\n" + inbox) if first and inbox else (first or inbox))
                t_launch = time.time()
                ms.tmux_start(name, cwd, argv, eng.env(s), notify_ref=label, account=eng.tmux_account(s))
            except BaseException:
                room_inbox_restore(sdir, taken)
                raise
            room_inbox_done(taken)
            lock_root(s)
            started.append(label)
            try:                  # 코덱스: 훅(SessionStart)이 놓쳤을 때를 위해 띄운 뒤 rollout 에서 sid 를 찾는다
                eng.after_start(s, t_launch)
            except Exception:
                pass
            if not first:           # 첫 지시가 있으면 그것이 이어받기까지 맡는다(턴 하나)
                try:
                    ms.resume_unanswered(s)      # 재시작 전에 받고 못 답한 메시지가 있으면 이어서 답하게
                except Exception:
                    pass
        except mst.SessionError as exc:
            failed.append(f"{label}: {exc}")
    return started, failed


def _remove_room_dir(s: dict[str, Any]) -> None:
    """채팅 방을 지울 때 작업 폴더의 rooms/<channelId>/ 를 지운다. 숫자 id 이고, 링크가 아니며, realpath 가 s["root"]/rooms/<id> 일 때만."""
    import marina_session as ms
    if s.get("kind") not in mru.CHAT_KINDS:
        return
    cid = str(s.get("channelId") or "")
    if not re.fullmatch(r"\d{1,25}", cid):
        return
    base = Path(os.path.realpath(str(Path(str(s.get("root") or "/nonexistent")) / "rooms")))
    d = base / cid
    if d.is_symlink() or not d.is_dir() or os.path.realpath(str(d)) != str(d):
        return
    shutil.rmtree(d, ignore_errors=True)


def teardown(s: dict[str, Any]) -> list[str]:
    """tmux · 채널 · 상태 폴더 · 기록을 지운다(워크트리는 안 건드림). 채널 404 는 이미 지워진 것."""
    import marina_session as ms
    warnings: list[str] = []
    ms.tmux_stop(str(s.get("tmux") or ""))
    unlock_root(s)
    if s.get("channelId"):
        try:
            cfg = ms.load_config()
            ms.Discord(mst.read_token(cfg)).delete_channel(str(s["channelId"]))
        except mst.DiscordError as exc:
            if exc.code != 404:
                warnings.append(f"채널 삭제 실패: {exc}")
        except Exception as exc:          # 무슨 실패든 나머지 정리는 끝까지 한다
            warnings.append(f"채널 삭제 실패: {exc}")
    try:       # 결과물 보기 링크 — 그 방에서 만든 것(채팅 폴더는 방끼리 공유라 channel 로), 개발 세션은 워크트리 전체
        import marina_view
        if s.get("channelId"):
            marina_view.revoke(channel=str(s["channelId"]))
        if s.get("root") and s.get("kind") not in mru.CHAT_KINDS:
            marina_view.revoke(all_in=str(s["root"]))
    except Exception as exc:
        warnings.append(f"보기 링크 정리 실패: {exc}")
    try:       # 그 방에서 넘긴 터미널(tmux 세션째)도 끊는다
        import marina_termbridge
        if s.get("channelId"):
            marina_termbridge.revoke_channel(str(s["channelId"]))
    except Exception as exc:
        warnings.append(f"터미널 정리 실패: {exc}")
    try:       # 이 방이 받은 사진·결과물(rooms/<channelId>/)
        _remove_room_dir(s)
    except Exception as exc:
        warnings.append(f"방 폴더 정리 실패: {exc}")
    if s.get("stateDir"):
        mst.remove_state_dir(Path(str(s["stateDir"])))
    with mst.sessions_lock():
        ms.save_sessions([x for x in ms.load_sessions()
                          if not (x.get("project") == s.get("project") and x.get("task") == s.get("task"))])
    ref = f"{s.get('project')}/{s.get('task')}"
    try:          # 지운 방 이름은 modoriRooms 에서도 뺀다(키가 없는 맥에 새로 만들지 않게 있을 때만)
        if ref in (json.loads(mst.config_path().read_text(encoding="utf-8")).get("modoriRooms") or []):
            mst.set_modori_room(ref, False)
    except (OSError, ValueError, AttributeError, mst.SessionError) as exc:
        if not isinstance(exc, FileNotFoundError):
            warnings.append(f"모도리 설정 정리 실패: {exc}")
    return warnings


def _same_root(s: dict[str, Any], target: Path) -> bool:
    return bool(s.get("root")) and Path(str(s["root"])).resolve() == target


def teardown_for_root(root: Path) -> list[str]:
    """remove_worktree 가 부른다. 절대 예외를 올리지 않는다 — 워크트리 삭제를 막으면 안 된다."""
    import marina_session as ms
    warnings: list[str] = []
    try:
        target = Path(root).resolve()
        for s in ms.load_sessions():
            if _same_root(s, target):
                warnings += teardown(s)
    except Exception as exc:
        warnings.append(f"세션 정리 실패: {exc}")
    return warnings


def has_live_session(root: Path) -> bool:
    """idle_verdict(데몬)가 부른다. 절대 예외를 올리지 않는다."""
    import marina_session as ms
    try:
        target = Path(root).resolve()
        return any(_same_root(s, target) and ms.tmux_alive(str(s.get("tmux") or "")) for s in ms.load_sessions())
    except Exception:
        return False


# ── 명령줄(marina session start·stop·attach·rm·lock-all) — marina_session.main 이 부른다 ──

def cli_start(a: Any) -> int:
    import marina_daemon as mdm
    import marina_session as ms
    mdm._off_notice()
    if not a.all and not a.ref:
        raise mst.SessionError("start <작업> 또는 start --all")
    started, failed = ms.cmd_start(a.ref, a.all)
    for x in started:
        print(f"✓ 시작: {x}")
    for x in failed:
        print(f"✗ {x}", file=sys.stderr)
    return 1 if failed else 0


def cli_stop(a: Any) -> None:
    import marina_session as ms
    s = ms.find_session(a.ref)
    if not s.get("tmux"):
        raise mst.SessionError("이 방은 tmux 세션이 없어(옛 제미나이 방) — 지우려면 marina session rm")
    ms.tmux_stop(str(s["tmux"]))
    # (의도) 턴 도중 stop → start 하면 이어받기(resume_unanswered)가 안 걸린다 — 형이 끈 방은 '끊긴 방'이 아니다
    try:         # 끈 방은 '끊긴 방'(turn-at > stopped-at)이 아니다 — 재부팅 뒤 첫 훑기가 형이 끈 방을 살리지 않게
        (Path(str(s["stateDir"])) / "stopped-at").write_text(f"{time.time()}\n")
    except (OSError, KeyError):
        pass
    print(f"✓ 정지: {s['project']}/{s['task']}")


def cli_attach(a: Any) -> None:
    import marina_session as ms
    s = ms.find_session(a.ref)
    if not s.get("tmux"):
        raise mst.SessionError("이 방은 아직 tmux 세션이 없어 — marina session start 로 먼저 띄워")
    os.execvp("tmux", ms._tmux_base() + ["attach", "-t", f"={s['tmux']}"])


def cli_lock_all(a: Any) -> None:
    import marina_session as ms
    for x in ms.load_sessions():
        why = lock_root(x)
        if why and _dev(x):
            print(f"· {x.get('project')}/{x.get('task')}: 안 잠금({why.splitlines()[0][:120]})")
    print("✓ 개발 세션 워크트리 잠금")


def cli_rm(a: Any) -> None:
    import marina_session as ms
    s = ms.find_session(a.ref)
    for x in teardown(s):
        print("⚠ " + x, file=sys.stderr)
    kept = f"폴더는 그대로: {s['root']}" if s.get("kind") in mru.CHAT_KINDS else "워크트리는 그대로"
    print(f"✓ 정리: {s['project']}/{s['task']} ({kept})")

