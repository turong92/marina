#!/usr/bin/env python3
"""marina_transcript_gc.py — 클로드 대화 기록 보관·삭제 GC (+ CLI `marina transcripts gc`).

배경(2026-12-05 실측): ~/.claude/projects 가 12GB(방 하나 4.7GB). 대화 기록(<sid>.jsonl)과 같은 이름의 폴더
(<sid>/ — 서브에이전트 기록·도구 결과)는 아무도 지우지 않고 쌓인다. 세 단계: 보관(gzip) → 더 지나면 삭제.

**대상**: $CLAUDE_CONFIG_DIR(없으면 ~/.claude)/projects/*/ 안의 이름이 UUID 인 것만 —
  `<sid>.jsonl` 과 `<sid>/`, 보관본 `<sid>.jsonl.gz` · `<sid>.tar.gz`. memory/ 같은 UUID 아닌 이름은 절대 안 건드린다.
  codex 기록(~/.codex)은 대상이 아니다.
**보호**: ① 마리나 방 기록(MARINA_HOME/sessions.json)의 sessionId·forkedFrom ② sid 단위 마지막 수정이 ARCHIVE_DAYS 이내
  (jsonl 과 폴더 안 가장 새 파일 중 최신 — 이어 쓰는 중이면 최근) ③ 쓰는 중인 파일: lsof 대신 mtime 로 갈음한다
  (살아 있는 세션은 턴마다 jsonl 에 쓰므로 30일 이상 조용한 파일은 열려 있어도 쓰이지 않는다) + 압축 전후 크기·mtime
  비교(압축하는 동안 이어 쓰였으면 원본을 남기고 .gz 를 버린다).
**정책**(환경변수): MARINA_TRANSCRIPT_ARCHIVE_DAYS(30) · MARINA_TRANSCRIPT_DELETE_DAYS(90, 보관본 mtime 기준 = 압축한 날부터)
  · MARINA_TRANSCRIPT_MAX_ITEMS(50) · MARINA_TRANSCRIPT_MAX_BYTES(5GB, 한 번에 다루는 원본 합).
**회수량**은 실제로 줄어든 바이트(원본 − 압축본, 삭제는 보관본 크기). dry-run 은 reclaimedBytes 0 + 상한 wouldFreeBytes.
데몬은 도커 GC 와 같은 '기록된 데몬만' 규칙이고, 첫 주기는 예고만(armedAt) 한다."""
from __future__ import annotations

import contextlib
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any

from marina_state import MARINA_HOME

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DAY = 86400.0
LOG_FILE = MARINA_HOME / "transcript-gc.log"
STATE_FILE = MARINA_HOME / "transcript-gc-state.json"
LOCK_FILE = MARINA_HOME / "transcript-gc.lock"
MIN_ARCHIVE_DAYS = 7           # 이보다 짧게 두면 이틀 전 대화까지 묶인다 — 하한 미만이면 기본값
TMP_STALE_S = DAY              # 압축 중 죽어 남은 임시 파일은 하루 지나면 지운다
GZ_LEVEL = 6                   # 기본(9)은 수 GB 에서 CPU 를 오래 쓴다


class Skipped(Exception):
    """이 항목만 건너뜀(원본·기존 보관본은 그대로) — failed 에 사유를 적는다."""


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get("MARINA_TRANSCRIPT_" + name, ""))
    except ValueError:
        return default


def policy() -> dict[str, int]:
    archive = _int_env("ARCHIVE_DAYS", 30)
    if archive < MIN_ARCHIVE_DAYS:
        archive = 30
    delete = _int_env("DELETE_DAYS", 90)
    if delete < archive:
        delete = max(90, archive)
    return {"archiveDays": archive, "deleteDays": delete,
            "maxItems": _int_env("MAX_ITEMS", 50), "maxBytes": _int_env("MAX_BYTES", 5 * 1024 ** 3)}


def projects_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")) / "projects"


def fmt_bytes(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


def protected_sids() -> set[str]:
    """방 기록이 가리키는 세션. 못 읽으면 예외 — 보호 목록을 모른 채 지우느니 이번 주기를 건너뛴다(파일이 없으면 빈 집합)."""
    path = MARINA_HOME / "sessions.json"
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("sessions.json 모양이 예상과 다르다(dict 의 sessions 리스트가 아님)")
    out: set[str] = set()
    for rec in items:
        if not isinstance(rec, dict):
            continue
        for key in ("sessionId", "forkedFrom"):
            if isinstance(rec.get(key), str):
                out.add(rec[key])
        root = rec.get("root")
        if isinstance(root, str) and root:
            # sessionId 없이 `--continue` 로 폴더 최신 대화를 잇는 개발 방 — 그 방 기록 폴더의 최신 jsonl 도 보호
            out |= _latest_sid(projects_dir() / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(root)))
    return out


def _latest_sid(folder: Path) -> set[str]:
    best: tuple[float, str] | None = None
    try:
        for e in os.scandir(folder):
            sid = e.name[:-6] if e.name.endswith(".jsonl") else ""
            if UUID_RE.match(sid) and e.is_file(follow_symlinks=False):
                m = e.stat(follow_symlinks=False).st_mtime
                if best is None or m > best[0]:
                    best = (m, sid)
    except OSError:
        pass
    return {best[1]} if best else set()


def _tree(path: Path) -> tuple[int, float, int]:
    """(파일 바이트 합, 가장 새 mtime, 파일 수) — 심볼릭 링크는 따라가지 않는다."""
    total, newest, count = 0, os.lstat(path).st_mtime, 0
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            st = os.lstat(os.path.join(root, name))
            newest = max(newest, st.st_mtime)
            if name in files:
                total += st.st_size
                count += 1
    return total, newest, count


def _gzip_file(src: Path, dst: Path) -> None:
    with open(src, "rb") as fin, open(dst, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=GZ_LEVEL) as gz:
            shutil.copyfileobj(fin, gz, 1024 * 1024)


def _sha(stream: Any) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(chunk)
    return h.hexdigest()


def _archive_jsonl(src: Path) -> int | None:
    """src → src.gz. 검증(풀어서 같은 내용·그 사이 원본 불변)까지 통과하면 원본을 지우고 줄어든 바이트, 아니면 None."""
    dst = src.with_name(src.name + ".gz")
    tmp = src.with_name(f".{src.name}.gz.tmp-{os.getpid()}")
    if os.path.lexists(dst):
        raise Skipped("같은 이름 보관본이 이미 있어 덮지 않음")
    try:
        st0 = os.lstat(src)
        _gzip_file(src, tmp)
        with open(src, "rb") as a, gzip.open(tmp, "rb") as b:
            same = _sha(a) == _sha(b)
        st1 = os.lstat(src)
        if not same or (st0.st_size, st0.st_mtime_ns) != (st1.st_size, st1.st_mtime_ns):
            return None
        after = os.lstat(tmp).st_size
        os.link(tmp, dst)                  # 덮어쓰지 않는다(이미 있으면 FileExistsError)
        src.unlink()
        return st0.st_size - after
    finally:
        tmp.unlink(missing_ok=True)


def _archive_dir(src: Path) -> int | None:
    dst = src.with_name(src.name + ".tar.gz")
    tmp = src.with_name(f".{src.name}.tar.gz.tmp-{os.getpid()}")
    if os.path.lexists(dst):
        raise Skipped("같은 이름 보관본이 이미 있어 덮지 않음")
    try:
        before = _tree(src)
        with tarfile.open(tmp, "w:gz", compresslevel=GZ_LEVEL) as tar:
            tar.add(str(src), arcname=src.name)
        with tarfile.open(tmp, "r:gz") as tar:
            members = sum(1 for m in tar.getmembers() if m.isfile())
        if members != before[2] or _tree(src) != before:
            return None
        after = os.lstat(tmp).st_size
        os.link(tmp, dst)
        shutil.rmtree(src)
        return before[0] - after
    finally:
        tmp.unlink(missing_ok=True)


def plan(now: float, pol: dict[str, int], skip: set[str]) -> list[dict[str, Any]]:
    """할 일 목록(오래된 것부터). 항목: {action: archive|delete, kind: jsonl|dir|gz, sid, path, bytes, mtime}."""
    items: list[dict[str, Any]] = []
    root = projects_dir()
    if not root.is_dir():
        return items
    a_cut, d_cut = now - pol["archiveDays"] * DAY, now - pol["deleteDays"] * DAY
    for proj in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
        found: dict[str, dict[str, Any]] = {}
        gz_items: list[dict[str, Any]] = []
        for entry in proj.iterdir():
            name = entry.name
            sid = name.split(".", 1)[0]
            if not UUID_RE.match(sid) or sid in skip:
                continue
            try:
                st = os.lstat(entry)
                if entry.is_symlink():
                    continue
                if entry.is_file() and name in (sid + ".jsonl.gz", sid + ".tar.gz"):
                    if st.st_mtime < d_cut:
                        gz_items.append({"action": "delete", "kind": "gz", "sid": sid, "path": str(entry),
                                         "bytes": st.st_size, "mtime": st.st_mtime})
                elif entry.is_file() and name == sid + ".jsonl":
                    found.setdefault(sid, {"mtime": 0.0, "parts": []})["parts"].append(("jsonl", entry, st.st_size, st.st_mtime))
                elif entry.is_dir() and name == sid:
                    size, newest, _ = _tree(entry)
                    found.setdefault(sid, {"mtime": 0.0, "parts": []})["parts"].append(("dir", entry, size, newest))
            except OSError:
                continue
        items.extend(i for i in gz_items if i["sid"] not in found)    # 같은 sid 원본이 남았으면 그 보관본은 유일한 앞부분일 수 있다
        for sid, info in found.items():
            newest = max(p[3] for p in info["parts"])        # sid 단위: 하나라도 최근이면 둘 다 보호
            if newest >= a_cut:
                continue
            for kind, entry, size, mtime in info["parts"]:
                items.append({"action": "archive", "kind": kind, "sid": sid, "path": str(entry), "bytes": size, "mtime": mtime})
    items.sort(key=lambda i: i["mtime"])
    return items


@contextlib.contextmanager
def _file_lock():
    """데몬 틱 ↔ CLI 가 같은 폴더를 동시에 묶지 않게 프로세스 간 직렬화(도커 GC 와 같은 방식). 잠금 파일을 못 만들면 잠그지 않고 진행."""
    try:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _clean_stale_tmp(now: float) -> None:
    """압축 중 죽어 남은 `.<이름>.tmp-<pid>` 잔재 — 하루 넘은 것만(돌고 있는 다른 프로세스 것을 안 건드린다)."""
    root = projects_dir()
    if not root.is_dir():
        return
    for proj in root.iterdir():
        if not proj.is_dir() or proj.is_symlink():
            continue
        try:
            for e in os.scandir(proj):
                if e.name.startswith(".") and re.search(r"\.tmp-\d+$", e.name) and e.is_file(follow_symlinks=False) \
                        and now - e.stat(follow_symlinks=False).st_mtime > TMP_STALE_S:
                    os.unlink(e.path)
        except OSError:
            continue


def _delete_gz(path: Path, planned_mtime: float) -> None:
    st = os.lstat(path)                    # 계획 뒤 다른 일이 이 보관본을 바꿨거나 바꿔치웠으면 지우지 않는다
    if not stat.S_ISREG(st.st_mode) or st.st_mtime != planned_mtime:
        raise Skipped("계획 뒤 보관본이 바뀌어 지우지 않음")
    path.unlink()


def run(dry_run: bool = False, now: float | None = None, source: str = "cli") -> dict[str, Any]:
    if dry_run:
        return _run(dry_run, now, source)
    with _file_lock():
        return _run(dry_run, now, source)


def _run(dry_run: bool, now: float | None, source: str) -> dict[str, Any]:
    now = time.time() if now is None else now
    pol = policy()
    report: dict[str, Any] = {"dryRun": dry_run, "source": source, "startedAt": now, "policy": pol, "archive": [], "delete": [],
                              "reclaimedBytes": 0, "wouldFreeBytes": 0, "capped": False, "failed": [], "error": None}
    try:
        todo = plan(now, pol, protected_sids())
    except Exception as exc:               # 보호 목록을 못 읽으면 아무것도 안 한다
        report["error"] = f"{type(exc).__name__}: {exc}"
        _finish(report, now)
        return report
    if not dry_run:
        _clean_stale_tmp(now)
    taken, size_sum = 0, 0
    for it in todo:
        if taken >= pol["maxItems"] or size_sum >= pol["maxBytes"]:
            report["capped"] = True
            break
        taken += 1
        size_sum += it["bytes"]
        path = Path(it["path"])
        entry = {"sid": it["sid"], "kind": it["kind"], "path": it["path"], "bytes": it["bytes"]}
        if dry_run:
            report["wouldFreeBytes"] += it["bytes"]
            report["delete" if it["action"] == "delete" else "archive"].append(entry)
            continue
        try:
            if it["action"] == "delete":
                _delete_gz(path, it["mtime"])
                freed = it["bytes"]
            else:
                freed = (_archive_dir if it["kind"] == "dir" else _archive_jsonl)(path)
        except (OSError, Skipped, tarfile.TarError, zlib.error, EOFError) as exc:     # 이 항목만 건너뛰고 계속
            report["failed"].append({"path": it["path"], "error": str(exc) or type(exc).__name__})
            continue
        if freed is None:                  # 압축하는 동안 바뀌었거나 검증 실패 — 원본 그대로
            report["failed"].append({"path": it["path"], "error": "원본이 바뀌어 보관하지 않음"})
            continue
        entry["freedBytes"] = freed
        report["reclaimedBytes"] += freed
        report["delete" if it["action"] == "delete" else "archive"].append(entry)
    _finish(report, now)
    return report


def _finish(report: dict[str, Any], now: float) -> None:
    report["finishedAt"] = time.time()
    when = datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")
    a, d = len(report["archive"]), len(report["delete"])
    if report["error"]:
        line = f"{when} {report['source']:<9} FAILED {report['error']}"
    elif report["dryRun"]:
        line = f"{when} {report['source']:<9} would archive {a} · delete {d}  ≤{fmt_bytes(report['wouldFreeBytes'])}"
    else:
        line = f"{when} {report['source']:<9} archived {a} · deleted {d}  freed {fmt_bytes(report['reclaimedBytes'])}"
    if report["failed"]:
        line += f"  skipped {len(report['failed'])}"
    if report["capped"]:
        line += "  (상한에서 멈춤)"
    try:
        MARINA_HOME.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if not report["dryRun"] and not report["error"]:
        _write_state({"armedAt": report["startedAt"], "finishedAt": report["finishedAt"], "source": report["source"],
                      "reclaimedBytes": report["reclaimedBytes"]})


def _write_state(state: dict[str, Any]) -> None:
    from marina_docker_gc import _atomic_write_json
    try:
        _atomic_write_json(STATE_FILE, state)
    except OSError:
        pass


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def auto_tick(port: int, now: float | None = None, primary: bool | None = None) -> str:
    """데몬 루프 한 틱. 예외를 밖으로 안 낸다. 도커 GC 와 같은 정책 파일(enabled·interval_hours)·같은 '기록된 데몬만' 규칙.
    첫 주기는 예고만 — dry-run 결과를 로그에 남기고 armedAt 을 적는다. 그다음 주기부터 실제."""
    import marina_docker_gc as dgc
    now = time.time() if now is None else now
    try:
        if primary is None:
            recorded = dgc.recorded_daemon_port()
            primary = recorded is not None and recorded == int(port)
        if not primary:
            return "skipped:not-primary"
        pol = dgc.load_policy()
        if not pol.get("enabled", True):
            return "skipped:off"
        state = _load_state()
        last = state.get("finishedAt")
        if isinstance(last, (int, float)) and now < float(last) + float(pol.get("interval_hours") or 24) * 3600:
            return "skipped:not-due"
        if not state.get("armedAt"):
            rep = run(dry_run=True, now=now, source="auto")
            if rep.get("error"):
                return f"failed:{rep['error']}"             # 예고가 실패했으면 armedAt 을 적지 않는다 — 다음 틱도 예고부터
            _write_state({"armedAt": now, "finishedAt": now, "source": "auto", "reclaimedBytes": 0})
            return f"armed:{len(rep['archive'])}+{len(rep['delete'])}"
        rep = run(dry_run=False, now=now, source="auto")
        return "ran" if not rep.get("error") else f"ran:{rep['error']}"
    except Exception as exc:
        return f"failed:{exc}"


USAGE = "usage: marina transcripts gc [--dry-run] [--json]"


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "gc" or any(a not in ("--dry-run", "--json") for a in argv[1:]):
        print(USAGE, file=sys.stderr)
        return 2
    dry, as_json = "--dry-run" in argv, "--json" in argv
    rep = run(dry_run=dry, source="cli")
    if as_json:
        print(json.dumps(rep, ensure_ascii=False))
    else:
        if rep["error"]:
            print(f"실패: {rep['error']}")
        else:
            verb = "예상(상한)" if dry else "회수"
            n = rep["wouldFreeBytes"] if dry else rep["reclaimedBytes"]
            print(f"{verb} {fmt_bytes(n)} — 보관 {len(rep['archive'])}개 · 삭제 {len(rep['delete'])}개"
                  + (" (상한에서 멈춤)" if rep["capped"] else ""))
            for f in rep["failed"][:10]:
                print(f"  건너뜀 {f['path']}: {f['error']}")
        print(f"로그: {LOG_FILE}")
    return 1 if rep["error"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
