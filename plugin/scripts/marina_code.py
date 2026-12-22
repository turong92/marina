"""marina_code.py — 모도리 카드에서 코드 보기(읽기만). 약속: docs/handoff/2026-12-23-modori-code-view-contract.md.

방이 쓴 설명(story)도 여기 — `marina code story <파일|->` 가 방 상태 폴더의 code-story.json 에 레포별로 남기고 changes 답에 싣는다.
`marina code` 가 stdin 으로 {"op","query","root","main","refs","head","since"} 를 받아 {"status","body"} 를 낸다.
폴더(root·main)는 부르는 쪽(marina_code_server)이 방 기록에서 찾아 주고, query 에서는 repo·path·commit 만 고른다.

안 새게 하는 규칙은 여기 한 곳에 있다:
- 경로: 상대 경로만, '..'·.git·중첩 레포·폴더 밖 심링크는 거절. 디스크 이름과 글자 그대로 맞아야 한다(맥은 대소문자 무시).
- 깃 무시 파일은 목록에서 빼고 열면 404. 비밀값 이름은 이름만 — 이름 바꿈은 옛 이름까지 본다.
- 깃은 읽기 명령만, index 는 사본으로(`git diff` 는 GIT_OPTIONAL_LOCKS=0 이어도 index 를 다시 쓴다).
  사본은 마리나 홈의 cache/code-index 에 레포별로 남는다 — 낡은 stat 을 요청마다 파일째 다시 읽지 않게.
"""
from __future__ import annotations

import datetime
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from marina_git import _HASH_RE, _checkout_of, repo_names_for
from marina_registry import load_projects
from marina_slices import NotRoom, room_from_env

GIT_TIMEOUT = 10.0
TOTAL_TIMEOUT = 12.0             # 허브는 15초에 끊는다
MAX_GIT_OUT = 30 * 1024 * 1024
MAX_FILE = 5 * 1024 * 1024
BODY_BUDGET = 900_000            # 허브 상한 1 MiB 아래
PAGE_LINES = 400
LINE_CHARS = 2000
MAX_FILES = 500
MAX_ENTRIES = 3000
LOG_PAGE = 50
COUNT_TIMEOUT = 5.0              # 커밋 크기 — 늦으면 null 로 두고 목록은 낸다
STORY_FILE = "code-story.json"
STORY_GROUPS = 8
STORY_TEXT = 400
STORY_BYTES = 32 * 1024          # 설명 하나
STORY_FILE_BYTES = 2 * 1024 * 1024   # 레포 수만큼 쌓인 파일 전체
WARM_TIMEOUT = 600.0             # 뒤에서 도는 index 갱신
CACHE_DAYS = 7

_SECRET_GLOBS = (".env*", "*.pem", "*.key", "*.p12", "*.jks", "id_rsa*", "id_ed25519*", "credentials*",
                 "*secret*.json", "*secret*.yml", "*secret*.yaml", "*secret*.toml", ".npmrc", ".netrc")
_ENV_OK = (".env.example", ".env.sample", ".env.template")

_deadline = 0.0


class Refused(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def _bad(message: str = "잘못된 요청이야") -> Refused:
    return Refused(400, "bad_request", message)


def _missing(message: str = "없어") -> Refused:
    return Refused(404, "not_found", message)


def _gone() -> Refused:
    return Refused(404, "gone", "작업 폴더가 지워졌어")


def is_secret(path: str) -> bool:
    name = unicodedata.normalize("NFC", path.rsplit("/", 1)[-1]).lower()
    return name not in _ENV_OK and any(fnmatch.fnmatchcase(name, g) for g in _SECRET_GLOBS)


# ── git ──
def _run(args: "list[str]", env: "dict[str, str]", stdin: bytes = b"", ok: "tuple[int, ...]" = (0,),
         limit: float = GIT_TIMEOUT) -> "tuple[int, bytes]":
    left = min(limit, _deadline - time.monotonic())
    if left <= 0:
        raise Refused(504, "timeout", "시간이 너무 오래 걸려")
    with tempfile.TemporaryFile() as out:        # 큰 diff 가 메모리를 먹지 않게
        try:
            proc = subprocess.run(args, input=stdin, stdout=out, stderr=subprocess.DEVNULL, env=env, timeout=left)
        except subprocess.TimeoutExpired:
            raise Refused(504, "timeout", "시간이 너무 오래 걸려")
        if proc.returncode not in ok:
            raise Refused(500, "git_failed", "깃을 읽지 못했어")
        out.seek(0)
        return proc.returncode, out.read(MAX_GIT_OUT)


# ── index 사본 ──
def _cache_root() -> Path:
    return Path(os.environ.get("MARINA_HOME") or "~/.marina").expanduser() / "cache" / "code-index"


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(str(path), 0o700)


def _stamp(src: Path) -> str:
    st = src.stat()
    return f"{st.st_mtime_ns} {st.st_size} {st.st_ino}"


def _cached(cache: Path, stamp: str) -> bool:
    try:
        return (cache / "source").read_text() == stamp and (cache / "index").is_file()
    except OSError:
        return False


def _lock(cache: Path) -> "int | None":
    fd = os.open(str(cache / "lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _warm(co: str, src: Path, cache: Path) -> None:
    """분리된 프로세스 — 물려받은 잠금을 쥔 채(레포당 하나) 새 사본의 stat 을 맞춰 바꿔 끼운다. 요청이 끊겨도 끝까지."""
    stamp = _stamp(src)
    tmp = cache / "warming"
    try:
        os.unlink(str(tmp) + ".lock")        # 잠금을 쥔 건 우리뿐 — 남아 있으면 죽은 것
    except FileNotFoundError:
        pass
    shutil.copy2(str(src), str(tmp))         # mtime 을 지켜야 racy-git 판정이 같다
    subprocess.run(["git", "-C", co, "-c", "core.fsmonitor=false", "update-index", "-q", "--unmerged",
                    "--ignore-submodules", "--refresh"], env={**os.environ, "GIT_INDEX_FILE": str(tmp)},
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=WARM_TIMEOUT)
    os.replace(str(tmp), str(cache / "index"))
    (cache / "source.new").write_text(stamp)
    os.replace(str(cache / "source.new"), str(cache / "source"))
    now = time.time()
    for old, age in [(d, CACHE_DAYS * 86400) for d in cache.parent.iterdir()] + [(d, 3600) for d in cache.glob("req-*")]:
        try:
            if now - old.stat().st_mtime > age:
                shutil.rmtree(str(old), ignore_errors=True)
        except OSError:
            pass


class Repo:
    """레포 하나를 읽는 동안 — 폴더가 살아 있으면 방의 체크아웃, 지워졌으면 main 체크아웃의 남은 브랜치."""

    def __init__(self, name: str, co: Path, tip: str, live: bool, branch: str = ""):
        self.name, self.co, self.tip, self.live, self.branch = name, co, tip, live, branch
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C", GIT_PAGER="cat")
        self._tmp: "tempfile.TemporaryDirectory | None" = None
        self._cache: "Path | None" = None
        self._fresh, self._stamp, self._copied = False, "", 0

    def git(self, *args: str, ok: "tuple[int, ...]" = (0,), stdin: bytes = b"", limit: float = GIT_TIMEOUT) -> str:
        return self.run(*args, ok=ok, stdin=stdin, limit=limit)[1].decode("utf-8", "replace")

    def run(self, *args: str, ok: "tuple[int, ...]" = (0,), stdin: bytes = b"",
            literal: bool = True, limit: float = GIT_TIMEOUT) -> "tuple[int, bytes]":
        return _run(["git", "-C", str(self.co), *(["--literal-pathspecs"] if literal else []), "-c", "core.quotepath=off",
                     "-c", "core.fsmonitor=false", "-c", "log.showSignature=false",
                     "-c", "diff.suppressBlankEmpty=false", *args], self.env, stdin, ok, limit)

    def verify(self, ref: str) -> str:
        code, out = self.run("rev-parse", "--verify", "-q", "--end-of-options", ref + "^{commit}", ok=(0, 1, 128))
        return out.decode().strip() if code == 0 else ""

    def private_index(self, fresh: bool = False) -> None:
        """이 요청 몫의 index 사본. fresh(폴더와 비교할 때)면 stat 까지 맞춘 레포별 사본에서 뜬다."""
        if self._tmp is not None and (self._fresh or not fresh):
            return
        self.close()
        path = Path(self.git("rev-parse", "--git-path", "index").strip())
        src = path if path.is_absolute() else self.co / path
        if not src.is_file():
            self._tmp = tempfile.TemporaryDirectory(prefix="marina-code-")
            self.env["GIT_INDEX_FILE"] = str(Path(self._tmp.name) / "index")
            return
        cache = _cache_root() / hashlib.sha1(os.fsencode(os.path.realpath(str(self.co)))).hexdigest()[:16]
        _private_dir(cache.parent)
        _private_dir(cache)
        os.utime(str(cache))
        stamp = _stamp(src)
        if fresh and not _cached(cache, stamp):
            self._wait_warm(src, cache, stamp)
        self._tmp = tempfile.TemporaryDirectory(prefix="req-", dir=str(cache))
        dst = Path(self._tmp.name) / "index"
        shutil.copy2(str(cache / "index" if _cached(cache, stamp) else src), str(dst))
        self.env["GIT_INDEX_FILE"] = str(dst)
        self._cache, self._fresh, self._stamp, self._copied = cache, fresh, stamp, dst.stat().st_mtime_ns

    def _wait_warm(self, src: Path, cache: Path, stamp: str) -> None:
        spawned = False
        while not _cached(cache, stamp):
            fd = _lock(cache)
            if fd is not None:
                try:
                    if spawned or _cached(cache, stamp):
                        return
                    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--warm", str(self.co), str(src),
                                      str(cache)], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, pass_fds=(fd,), start_new_session=True)
                    spawned = True
                finally:
                    os.close(fd)                  # 자식이 물려받은 쪽이 잠금을 계속 쥔다
            if time.monotonic() >= _deadline:
                raise Refused(504, "timeout", "시간이 너무 오래 걸려")
            time.sleep(0.02)

    def close(self) -> None:
        if self._tmp is None:
            return
        if self._cache is not None:
            self._keep(self._cache, Path(self.env["GIT_INDEX_FILE"]))
        self._tmp.cleanup()
        self._tmp = self._cache = None
        self.env.pop("GIT_INDEX_FILE", None)

    def _keep(self, cache: Path, mine: Path) -> None:
        """깃이 사본의 stat 을 고쳐 썼으면 다음 요청도 쓰게 남긴다."""
        try:
            if mine.stat().st_mtime_ns == self._copied:
                return
            fd = _lock(cache)
            if fd is None:
                return
            try:
                if _cached(cache, self._stamp):
                    os.replace(str(mine), str(cache / "index"))
            finally:
                os.close(fd)
        except OSError:
            pass

    def empty_tree(self) -> str:
        return self.git("hash-object", "-t", "tree", "--stdin").strip()

    def ignored(self, paths: "list[str]") -> "set[str]":
        # 심링크 아래가 된 (지워진) 경로를 물으면 깃이 128 로 죽는다 — 추적하던 것이라 무시 파일도 아니다
        paths = [p for p in paths if not _beyond_link(self.co, p)]
        if not paths:
            return set()
        self.private_index()
        # check-ignore 는 경로를 pathspec 으로 읽고 --literal-pathspecs 도 모른다 — './' 를 붙여야 ':' 가 글자다
        raw = b"".join(b"./" + p.encode("utf-8", "replace") + b"\0" for p in paths)
        args = ["git", "-C", str(self.co), "-c", "core.quotepath=off", "-c", "core.fsmonitor=false",
                "check-ignore", "-z", "--stdin"]
        out = _run(args, self.env, raw, (0, 1))[1]
        return {p[2:] for p in out.decode("utf-8", "replace").split("\0") if p}

    def base(self) -> "tuple[str, str]":
        """(갈라져 나온 브랜치 이름, 갈라진 커밋). 못 찾으면 ("", tip)."""
        code, out = self.run("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD", ok=(0, 1, 128))
        names = [out.decode().strip()[len("origin/"):]] if code == 0 else []
        name = next((n for n in names + ["main", "master"]
                     if n and (self.verify("refs/heads/" + n) or self.verify("refs/remotes/origin/" + n))), "")
        best = ""
        for ref in ([f"refs/heads/{name}", f"refs/remotes/origin/{name}"] if name else []):
            if not self.verify(ref):
                continue
            code, out = self.run("merge-base", "--fork-point", ref, self.tip, ok=(0, 1, 128))
            if code != 0 or not out.strip():
                code, out = self.run("merge-base", ref, self.tip, ok=(0, 1, 128))
            found = out.decode().strip() if code == 0 else ""
            # 둘 중 HEAD 에 가까운 쪽 — 로컬 main 이 origin 보다 뒤면 남의 커밋이 '내 것'이 된다
            if found and (not best or self.run("merge-base", "--is-ancestor", best, found, ok=(0, 1))[0] == 0):
                best = found
        return name, best or self.verify(self.tip) or self.empty_tree()


# ── 경로 ──
def _beyond_link(top: Path, path: str) -> bool:
    """위쪽 폴더가 심링크이거나 다른 레포(서브모듈)로 바뀌었나 — 깃이 그 안을 물으면 죽는다."""
    cur = str(top)
    for part in path.rstrip("/").split("/")[:-1]:
        cur = os.path.join(cur, part)
        if os.path.islink(cur) or os.path.lexists(os.path.join(cur, ".git")):
            return True
    return False


def _parts(path: str) -> "list[str]":
    parts = path.split("/")
    if (not path or "\0" in path or path.startswith("/")
            or any(p in ("", ".", "..") or p.lower() == ".git" for p in parts)):
        raise _bad("볼 수 없는 경로야")
    return parts


def _resolve(repo: Repo, path: str) -> "tuple[Path, bool]":
    """살아 있는 폴더 안의 (실제 경로, 비밀값 이름인가). 무시 파일·폴더 밖·중첩 레포는 거절."""
    top = Path(os.path.realpath(str(repo.co)))
    cur, seen, secret = top, [], is_secret(path)
    for part in _parts(path):
        want = unicodedata.normalize("NFC", part)
        try:
            names = os.listdir(str(cur))
        except OSError:
            raise _missing()
        name = next((n for n in names if unicodedata.normalize("NFC", n) == want), None)
        if name is None:
            raise _missing()
        cur = cur / name
        seen.append(cur.relative_to(top).as_posix())
        if cur.is_symlink():
            cur = Path(os.path.realpath(str(cur)))
            try:
                rel = cur.relative_to(top)
            except ValueError:
                raise _bad("폴더 밖을 가리켜")
            if any(p.lower() == ".git" for p in rel.parts):
                raise _bad("볼 수 없는 경로야")
            if rel.parts:
                seen.append(rel.as_posix())
                secret = secret or is_secret(rel.as_posix())
        if cur != top and (cur / ".git").exists():
            raise _missing("다른 레포는 레포 고르기로 봐")
        at = top
        for p in cur.relative_to(top).parts[:-1]:
            at = at / p
            if (at / ".git").exists():
                raise _missing("다른 레포는 레포 고르기로 봐")
    if repo.ignored(seen):
        raise _missing()
    return cur, secret


def _read(top: Path, path: Path) -> "tuple[int, bytes]":
    """top 아래 보통 파일만 — 한 겹씩 O_NOFOLLOW 로 열어, 확인 뒤 바뀐 심링크(중간 폴더 포함)를 따라가지 않게.
    O_NONBLOCK 은 FIFO 에서 멈추지 않게."""
    *dirs, name = path.relative_to(top).parts
    try:
        at = os.open(str(top), os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in dirs:
                below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=at)
                os.close(at)
                at = below
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=at)
        finally:
            os.close(at)
    except OSError:
        raise _missing()
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise _missing()
    with os.fdopen(fd, "rb") as f:
        return st.st_size, f.read(MAX_FILE + 1)


def _lines(data: bytes) -> "list[str]":
    lines = data.decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def _page(items: "list[Any]", start: int) -> "tuple[list[Any], int | None]":
    out, size, i = [], 0, start
    while i < len(items) and len(out) < PAGE_LINES:
        size += len(json.dumps(items[i], ensure_ascii=False).encode("utf-8", "replace")) + 2
        if out and size > BODY_BUDGET:
            break
        out.append(items[i])
        i += 1
    return out, i if i < len(items) else None


# ── 바뀐 파일 ──
_DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--ignore-submodules=dirty", "-M", "-l20000",
         "--src-prefix=a/", "--dst-prefix=b/")


def _changes(repo: Repo, start: str, end: str, counts: bool = True) -> "list[dict[str, Any]]":
    """start → end 의 파일들. end 가 "" 면 지금 폴더(커밋 전·새 파일 포함). counts=False 면 줄 수를 안 센다(큰 브랜치에서 몇 초 차이)."""
    repo.private_index(fresh=not end)
    ends = [start, end] if end else [start]
    tokens = repo.git(*_DIFF, "-z", "--raw", *(["--numstat"] if counts else []), "--end-of-options", *ends, "--").split("\0")
    rows: "dict[str, dict[str, Any]]" = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if tok.startswith(":"):
            code = tok.split()[-1][0]
            old = tokens[i] if code in "RC" else ""
            if code in "RC":
                i += 1
            path = tokens[i]
            i += 1
            row = {"path": path, "status": {"A": "A", "D": "D", "R": "R", "C": "A"}.get(code, "M"), "add": 0, "del": 0}
            if code == "R":
                row["oldPath"] = old
            rows[path] = row
        elif tok:
            add, dele, path = tok.split("\t", 2)
            if not path:                          # 이름 바꿈 — 옛 이름, 새 이름이 따로 온다
                path = tokens[i + 1]
                i += 2
            row = rows.get(path)
            if row is None:
                continue
            if add == "-":
                row.update(add=None, binary=True)
                row["del"] = None
            else:
                row.update(add=int(add))
                row["del"] = int(dele)
    if not end:
        for path in repo.git("ls-files", "-z", "--others", "--exclude-standard").split("\0"):
            if path and not path.endswith("/") and path not in rows:     # '/' 로 끝나면 중첩 레포
                rows[path] = {"path": path, "status": "U", "add": None, "del": None}
    # 커밋 사이(end) 파일은 깃에 있는 것이라 무시 파일이 아니다. 지금 index 로 물으면 `/*` 뒤 add -f 한 파일이 빠진다
    # index 에 있는 파일은 무시 파일일 수 없고 새 파일은 위에서 걸렀다 — 지워진 줄만 묻는다(2만 개를 다 물으면 5초)
    for path in ([] if end else repo.ignored([p for p, r in rows.items() if r["status"] == "D"])):
        rows.pop(path, None)
    for path, row in rows.items():
        if is_secret(path) or is_secret(row.get("oldPath") or ""):
            row.update(hidden=True, add=None)
            row["del"] = None
    return [rows[p] for p in sorted(rows, key=lambda p: (rows[p]["status"] == "U", p))]   # 새 파일은 뒤에


def _count_new(repo: Repo, row: "dict[str, Any]") -> None:
    """새 파일은 깃이 세 주지 않는다 — 1MB 아래 글 파일만 센다."""
    if row["status"] != "U" or row.get("hidden"):
        return
    top = Path(os.path.realpath(str(repo.co)))
    full = top / row["path"]
    try:
        if full.is_symlink():
            row.update(add=1)
            row["del"] = 0
            return
        if not full.is_file() or full.stat().st_size > 1024 * 1024:
            return
        data = _read(top, full)[1]  # 이름은 ls-files 가 준 것(무시·비밀값은 이미 걸렀다) — 파일마다 git 을 안 띄운다
    except (OSError, Refused):
        return
    if b"\0" in data[:8000]:
        row["binary"] = True
    else:
        row.update(add=len(_lines(data)))
        row["del"] = 0


def _file_list(repo: Repo, rows: "list[dict[str, Any]]") -> "dict[str, Any]":
    shown = rows[:MAX_FILES]
    for row in shown:
        _count_new(repo, row)
    return {"files": shown, "add": sum(r["add"] or 0 for r in rows), "del": sum(r["del"] or 0 for r in rows),
            "more": len(rows) > MAX_FILES}


def _card_start(repo: Repo, since: float) -> str:
    """첫 부모 줄에서 since 보다 먼저인 마지막 커밋."""
    out = repo.git("log", "--first-parent", "-n", "2000", "--format=%H %ct %P", "--end-of-options", repo.tip, "--")
    rows = [ln.split() for ln in out.splitlines()]
    for row in rows:
        if int(row[1]) < int(since):
            return row[0]
    if not rows or len(rows[-1]) < 3:
        return repo.empty_tree()
    return rows[-1][2]


def _range(repo: Repo, scope: str, since: "float | None") -> "tuple[str, str]":
    if scope == "wip":
        if not repo.live:
            raise _gone()
        return repo.verify("HEAD") or repo.empty_tree(), ""
    if scope == "branch":
        return repo.base()[1], "" if repo.live else repo.tip
    if scope == "card":
        if since is None:
            raise _missing("이 작업이 언제 시작했는지 몰라")
        if not repo.verify(repo.tip):
            return repo.empty_tree(), repo.empty_tree()
        return _card_start(repo, since), repo.tip
    raise _bad()


def _hunks(patch: str) -> "tuple[list[dict[str, Any]], bool]":
    out: "list[dict[str, Any]]" = []
    a = b = 0
    inside = binary = False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            inside = False
        elif line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            if not m:
                continue
            a, b, inside = int(m.group(1)), int(m.group(2)), True
            out.append({"t": "@", "s": line[:LINE_CHARS]})
        elif not inside:
            binary = binary or line.startswith("Binary files ")
        elif line[:1] in ("+", "-", " "):
            text = line[1:-1] if line.endswith("\r") else line[1:]
            row: "dict[str, Any]" = {"t": line[0]}
            if line[0] != "+":
                row["a"] = a
                a += 1
            if line[0] != "-":
                row["b"] = b
                b += 1
            row["s"] = text[:LINE_CHARS]
            out.append(row)
    return out, binary


def _patch(repo: Repo, ends: "list[str]", paths: "list[str]") -> str:
    """그 파일들만의 patch. pathspec 'a' 는 폴더 a/ 아래까지 잡는다(파일↔폴더가 바뀐 경우) — 그것들은 뺀다."""
    names = repo.git(*_DIFF, "--no-renames", "--name-only", "-z", "--end-of-options", *ends, "--").split("\0")
    below = [n for n in names if n not in paths and any(n.startswith(p + "/") for p in paths)]
    specs = [":(top,literal)" + p for p in paths] + [":(top,exclude,literal)" + n for n in below]
    return repo.run(*_DIFF, "--end-of-options", *ends, "--", *specs, literal=False)[1].decode("utf-8", "replace")


def _file_diff(repo: Repo, start: str, end: str, path: str, offset: int) -> "dict[str, Any]":
    _parts(path)
    rows = _changes(repo, start, end)
    want = unicodedata.normalize("NFC", path)
    row = next((r for r in rows if unicodedata.normalize("NFC", r["path"]) == want), None)
    if row is None:
        raise _missing("바뀐 게 없어")
    empty = {"path": path, "lines": [], "next": None}
    if row.get("hidden"):
        return {**empty, "hidden": True}
    if row["status"] == "U":
        top = Path(os.path.realpath(str(repo.co)))
        full = top / row["path"]
        if full.is_symlink():
            real = Path(os.path.realpath(str(full)))
            if top not in real.parents and real != top:
                raise _bad("폴더 밖을 가리켜")
            data = os.readlink(str(full)).encode("utf-8", "replace")
        else:
            real, secret = _resolve(repo, row["path"])
            if secret:
                return {**empty, "hidden": True}
            size, data = _read(top, real)
            if size > MAX_FILE:
                raise Refused(413, "too_large", "파일이 너무 커")
        if b"\0" in data[:8000]:
            return {**empty, "binary": True}
        new = _lines(data)
        lines = [{"t": "@", "s": f"@@ -0,0 +1,{len(new)} @@"}] if new else []
        lines += [{"t": "+", "b": n, "s": s[:LINE_CHARS]} for n, s in enumerate(new, 1)]
    else:
        ends = [start, end] if end else [start]
        paths = [p for p in (row.get("oldPath"), row["path"]) if p]
        lines, binary = _hunks(_patch(repo, ends, paths))
        if binary:
            return {**empty, "binary": True}
    page, nxt = _page(lines, offset)
    return {"path": path, "lines": page, "next": nxt}


# ── 커밋 ──
def _commit_of(repo: Repo, text: str) -> str:
    if not _HASH_RE.fullmatch(text):
        raise _bad("커밋 값이 이상해")
    full = repo.verify(text)
    if not full:
        raise _missing("그 커밋은 이 레포에 없어")
    return full


def _parent(repo: Repo, commit: str) -> str:
    row = repo.git("rev-list", "--parents", "-n", "1", commit).split()
    return row[1] if len(row) > 1 else repo.empty_tree()


def _sizes(repo: Repo, hashes: "list[str]") -> "dict[str, dict[str, int]]":
    """커밋별 {add,del,files} — git 한 번. commit op 과 같은 셈(머지는 첫 부모, 비밀값 파일은 줄 수 제외). 늦으면 빈 dict."""
    try:
        out = repo.git("log", "--no-walk=unsorted", "-z", "--root", "--diff-merges=first-parent", "--numstat",
                       "--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty", "-M", "-l20000",
                       "--format=%x01%H", *hashes, "--", limit=COUNT_TIMEOUT)
        sizes: "dict[str, dict[str, int]]" = {}
        tokens = iter(out.split("\0"))
        for tok in tokens:
            tok = tok.lstrip("\n")
            if tok.startswith("\x01"):
                row = sizes[tok[1:].strip()] = {"add": 0, "del": 0, "files": 0}
            elif tok:
                add, dele, path = tok.split("\t", 2)
                names = [path] if path else [next(tokens), next(tokens)]      # 이름 바꿈 — 옛 이름, 새 이름
                row["files"] += 1
                if add != "-" and not any(is_secret(n) for n in names):
                    row["add"] += int(add)
                    row["del"] += int(dele)
    except (Refused, ValueError, StopIteration, NameError):     # 늦거나 잘린 출력
        return {}
    return sizes


def _log_op(repo: Repo, before: str) -> "dict[str, Any]":
    before = _commit_of(repo, before) if before else ""
    if not repo.verify(repo.tip):
        return {"commits": [], "next": None}
    revs = repo.git("rev-list", "--end-of-options", repo.tip, "--").split()
    start = 0
    if before:
        if before not in revs:
            raise _missing("그 커밋은 이 브랜치에 없어")
        start = revs.index(before) + 1
    page = revs[start:start + LOG_PAGE]
    base, fork = repo.base()
    mine = set(repo.git("rev-list", "--end-of-options", f"{fork}..{repo.tip}", "--").split()) \
        if repo.verify(fork) else set(revs)
    commits = []
    if page:
        fields = repo.git("log", "--no-walk=unsorted", "-z", "--decorate=short",
                          "--format=%H%x00%s%x00%an%x00%aI%x00%D", *page, "--").split("\0")
        sizes = _sizes(repo, page)
        for i in range(0, len(page) * 5, 5):
            h, subject, author, at, deco = fields[i:i + 5]
            refs = [r.replace("HEAD -> ", "").replace("tag: ", "") for r in deco.split(", ") if r and r != "HEAD"]
            commits.append({"hash": h, "subject": subject[:LINE_CHARS], "author": author, "at": at, "refs": refs,
                            "mine": h in mine, **({"base": True} if base and h == fork else {}),
                            **sizes.get(h, {"add": None, "del": None, "files": None})})
    return {"commits": commits, "next": page[-1] if start + LOG_PAGE < len(revs) else None}


def _commit_op(repo: Repo, commit: str) -> "dict[str, Any]":
    full = _commit_of(repo, commit)
    meta = repo.git("show", "-s", "--format=%H%x00%s%x00%an%x00%aI%x00%b", full, "--").split("\0", 4)
    h, subject, author, at, body = meta
    files = _file_list(repo, _changes(repo, _parent(repo, full), full))
    return {"hash": h, "subject": subject[:LINE_CHARS], "body": body.strip()[:20000], "author": author, "at": at,
            "files": files["files"], "more": files["more"]}


# ── 폴더 ──
def _tree_op(repo: Repo, path: str) -> "dict[str, Any]":
    top = Path(os.path.realpath(str(repo.co)))
    if path:
        _parts(path)
    changes = _changes(repo, repo.base()[1], "", counts=False)  # 표시 기준은 '브랜치 전체'
    prefix = path + "/" if path else ""
    status = {r["path"]: r["status"] for r in changes}
    under = [p[len(prefix):] for p in status if p.startswith(prefix)]
    folder: "Path | None" = top
    if path:
        try:
            folder, _ = _resolve(repo, path)
        except Refused as exc:
            if exc.status != 404 or not under or os.path.lexists(str(top / path)):
                raise
            folder = None                                 # 통째로 지워진 폴더 — 지운 파일만 보인다
    if folder is not None and not folder.is_dir():
        raise _bad("폴더가 아니야")
    found: "dict[str, dict[str, Any]]" = {}
    links: "dict[str, str]" = {}                    # 이름 → 가리키는 곳(폴더 안)
    if folder is not None:
        with os.scandir(str(folder)) as it:
            for e in it:
                if e.name.lower() == ".git":
                    continue
                entry: "dict[str, Any]" = {"name": e.name, "dir": False}
                hidden = is_secret(e.name)
                try:
                    if e.is_symlink():
                        links[e.name] = ""
                        real = Path(os.path.realpath(e.path))
                        inside = real == top or top in real.parents
                        if not inside or ".git" in [p.lower() for p in real.parts[len(top.parts):]]:
                            hidden = True
                        elif real != top:
                            if any((a / ".git").exists() for a in [real, *real.parents] if top in a.parents):
                                continue
                            links[e.name] = real.relative_to(top).as_posix() + ("/" if real.is_dir() else "")
                            entry["dir"] = real.is_dir()
                            hidden = not entry["dir"] and (hidden or is_secret(real.name))
                    elif e.is_dir():
                        if os.path.lexists(os.path.join(e.path, ".git")):
                            continue
                        entry["dir"] = True
                        hidden = False              # 비밀값 이름 규칙은 파일 것
                    else:
                        entry["size"] = e.stat().st_size
                except OSError:
                    continue
                if hidden:
                    entry["hidden"] = True
                found[unicodedata.normalize("NFC", e.name)] = entry
        rel = folder.relative_to(top).as_posix()
        rel = "" if rel == "." else rel + "/"
        # 진짜 폴더는 '/' 를 붙여야 `build/` 꼴 규칙에 걸린다. 심링크는 깃이 파일로 본다.
        asked: "dict[str, list[str]]" = {}
        for key, e in found.items():
            own = rel + e["name"] + ("/" if e["dir"] and e["name"] not in links else "")
            for p in filter(None, (own, links.get(e["name"]))):
                asked.setdefault(p, []).append(key)
        for p in repo.ignored(list(asked)):          # 무시 대상을 가리키는 심링크도 뺀다
            for key in asked.get(p, []):
                found.pop(key, None)
    for r in under:
        name, _, rest = r.partition("/")
        key = unicodedata.normalize("NFC", name)
        code = status[prefix + r]
        if key not in found and code == "D":
            found[key] = {"name": name, "dir": bool(rest), **({"hidden": True} if not rest and is_secret(name) else {})}
        if key in found:
            if rest:
                found[key]["changed"] = True
            else:
                found[key]["status"] = code
    entries = sorted(found.values(), key=lambda e: (not e["dir"], unicodedata.normalize("NFC", e["name"])))
    size, keep = 0, []
    for e in entries[:MAX_ENTRIES]:
        size += len(json.dumps(e, ensure_ascii=False).encode("utf-8", "replace")) + 2
        if size > BODY_BUDGET:
            break
        keep.append(e)
    return {"path": path, "entries": keep, "more": len(keep) < len(entries)}


def _file_op(repo: Repo, path: str, offset: int) -> "dict[str, Any]":
    real, secret = _resolve(repo, path)
    if real.is_dir():
        raise _bad("폴더야")
    size, data = _read(Path(os.path.realpath(str(repo.co))), real)
    out: "dict[str, Any]" = {"path": path, "lines": [], "next": None, "size": size}
    if secret:
        return {**out, "hidden": True}
    if size > MAX_FILE:
        raise Refused(413, "too_large", "파일이 너무 커")
    if b"\0" in data[:8000]:
        return {**out, "binary": True}
    lines, out["next"] = _page([ln[:LINE_CHARS] for ln in _lines(data)], offset)
    out["lines"] = lines
    return out


# ── 방이 쓴 설명 ──
# 형 앱에 그대로 보이는 글이다 — 남길 때와 읽을 때 같은 검사를 거친다.
def _text(value: Any, name: str, lines: bool = False) -> None:
    if not isinstance(value, str) or not value.strip():
        raise _bad(f"{name} 칸은 빈칸이 아닌 글이어야 해")
    if len(value) > STORY_TEXT:
        raise _bad(f"{name} 칸이 {STORY_TEXT}자를 넘어")
    if any(unicodedata.category(c) in ("Cc", "Cs") and not (lines and c in "\n\t") for c in value):
        raise _bad(f"{name} 칸에 제어문자가 있어")


def _keys(value: Any, name: str, required: "tuple[str, ...]", optional: "tuple[str, ...]" = ()) -> None:
    if not isinstance(value, dict):
        raise _bad(f"{name}: 객체({{…}})여야 해")
    for key in value:
        if key not in required + optional:
            raise _bad(f"{name}: 모르는 칸 {key[:40]!r}")
    for key in required:
        if key not in value:
            raise _bad(f"{name}: {key} 칸이 없어")


def _items(value: Any, name: str) -> "list[Any]":
    if not isinstance(value, list):
        raise _bad(f"{name} 칸은 목록([…])이어야 해")
    return value


def _story_check(data: Any) -> "dict[str, Any]":
    _keys(data, "설명", ("summary", "groups"), ("repo",))
    story = {"repo": ".", **data}
    _text(story["repo"], "repo")
    _text(story["summary"], "summary", lines=True)
    if len(_items(story["groups"], "groups")) > STORY_GROUPS:
        raise _bad(f"groups 묶음은 {STORY_GROUPS}개까지야")
    for group in story["groups"]:
        _keys(group, "묶음", ("title", "text", "must", "files"), ("watch", "changes"))
        _text(group["title"], "title")
        _text(group["text"], "text", lines=True)
        if not isinstance(group["must"], bool):
            raise _bad("must 칸은 true 나 false 여야 해")
        if "watch" in group:
            _text(group["watch"], "watch")
        for path in _items(group["files"], "files"):
            _text(path, "files")
            try:
                _parts(path)
            except Refused:
                raise _bad(f"files 에 레포 기준 상대 경로가 아닌 것이 있어: {path!r}")
        for change in _items(group.get("changes", []), "changes"):
            _keys(change, "changes", ("after",), ("before",))
            for key, value in change.items():
                _text(value, key, lines=True)
    # repo 를 뺀 빽빽한 꼴로 잰다 — 입력 크기 안이던 것이 저장하며 붙은 것 때문에 넘지 않게
    body = {k: v for k, v in story.items() if k != "repo"}
    if len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > STORY_BYTES:
        raise _bad("설명이 32KB 를 넘어")
    return story


def _stories(state: str) -> "dict[str, Any]":
    """상태 폴더의 {레포: 설명}. 없거나 깨졌으면 {}."""
    top = Path(state)
    try:
        size, raw = _read(top, top / STORY_FILE)
        data = json.loads(raw) if size <= STORY_FILE_BYTES else None
    except (Refused, OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _names(rows: "list[dict[str, Any]]") -> "set[str]":
    return {unicodedata.normalize("NFC", r[k]) for r in rows for k in ("path", "oldPath") if k in r}


def _before(repo: Repo, old: str, new: str) -> bool:
    return repo.run("merge-base", "--is-ancestor", old, new, ok=(0, 1))[0] == 0


def _story(repo: Repo, ctx: "dict[str, Any]", scope: str, start: str,
           rows: "list[dict[str, Any]]") -> "dict[str, Any] | None":
    """changes 답에 실을 설명 — 이 범위(start 부터, rows)의 일을 말하는 것만. 지난 일의 것이거나 무엇이든 이상하면 None."""
    state = str(ctx.get("state") or "")
    saved = _stories(state).get(repo.name) if state else None
    if not isinstance(saved, dict):
        return None
    try:
        story = _story_check({k: v for k, v in saved.items() if k not in ("at", "head", "dirty")})
        at = datetime.datetime.fromisoformat(saved["at"])
        head = saved["head"]
        known = _names(rows)
        if not any(unicodedata.normalize("NFC", p) in known for g in story["groups"] for p in g["files"]):
            return None
        if scope == "card" and not at.timestamp() > _since(ctx):
            return None
        if scope == "wip" and saved.get("dirty") is not True:
            return None
        # head 는 지금 브랜치 안에 있고, 범위의 시작보다 앞(진짜 조상)이 아니어야 한다
        if not _HASH_RE.fullmatch(head) or not repo.verify(head) or not _before(repo, head, repo.tip):
            return None
        first = repo.verify(start)                  # 커밋이 없는 시작(빈 나무)은 앞설 것이 없다
        if first and _before(repo, head, first) and (repo.verify(head) != first or saved.get("dirty") is not True):
            return None                             # 시작과 같아도 커밋을 말한 설명이면 그 커밋은 범위 밖이다(그대로 머지한 뒤 새 일)
        behind = int(repo.git("rev-list", "--count", f"{head}..{repo.tip}", "--").strip())
    except (Refused, KeyError, TypeError, ValueError):
        return None
    return {**story, "at": at.isoformat(), "head": head, "behind": behind}


def _save_story(raw: bytes) -> "list[str]":
    """방 안에서 — 설명을 검사해 남기고, 이 브랜치의 변경에 없는 경로를 돌려준다. 레포 안에는 아무것도 안 쓴다."""
    if len(raw) > STORY_BYTES:
        raise _bad("설명이 32KB 를 넘어")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise _bad("JSON(UTF-8)이 아니야")
    story = _story_check(data)
    named = {unicodedata.normalize("NFC", p) for g in story["groups"] for p in g["files"]}
    if not named:
        raise _bad("groups 에 바뀐 파일을 하나는 적어 줘 — 없으면 화면에 안 떠")
    room = room_from_env()
    main = next((p.get("root") for p in load_projects() if str(p.get("id")) == str(room.get("project"))), None)
    if not main or not room.get("root"):
        raise _bad("이 방의 프로젝트 폴더를 몰라")
    repo = _repos({"root": room["root"], "main": str(Path(main).expanduser())})[2].get(story["repo"])
    if repo is None or not repo.live:
        raise _bad(f"이 방에 그런 레포가 없어: {story['repo']!r}")
    try:
        head = repo.verify("HEAD")
        if not head:
            raise _bad("아직 커밋이 없는 레포야")
        try:
            # 커밋 안 하고 남긴 설명은 '저장 전'에도 보인다 — 설명에 적힌 파일만 본다(상관없는 파일은 늘 굴러다닌다)
            dirty = not named.isdisjoint(_names(_changes(repo, head, "", counts=False)))
        except Refused:
            dirty = True                          # 못 셌으면 보이는 쪽 — 파일이 안 맞으면 어차피 안 실린다
        try:
            known = _names(_changes(repo, repo.base()[1], "", counts=False))
            unknown = sorted({p for g in story["groups"] for p in g["files"]
                              if unicodedata.normalize("NFC", p) not in known})
        except Refused:
            unknown = []                          # 경고용이다 — 못 셌어도 남긴다
    finally:
        repo.close()
    state = Path(str(room["stateDir"]))
    state.mkdir(parents=True, exist_ok=True)
    at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    with open(str(state / "code-story.lock"), "w") as lock:        # 하위 에이전트가 나란히 써도 남의 레포 것을 안 지우게
        fcntl.flock(lock, fcntl.LOCK_EX)
        stories = {**_stories(str(state)), story["repo"]: {**story, "at": at, "head": head, "dirty": dirty}}
        fd, tmp = tempfile.mkstemp(prefix=STORY_FILE + ".", dir=str(state))      # 600
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(stories, f, ensure_ascii=False)
        os.replace(tmp, str(state / STORY_FILE))
    return unknown


def _story_cli(args: "list[str]") -> int:
    global _deadline
    _deadline = time.monotonic() + TOTAL_TIMEOUT
    try:
        if len(args) != 1:
            raise _bad("사용: marina code story <파일.json|->")
        if args[0] == "-":
            raw = sys.stdin.buffer.read(STORY_BYTES + 1)
        else:
            with open(args[0], "rb") as f:
                raw = f.read(STORY_BYTES + 1)
        unknown = _save_story(raw)
    except (Refused, NotRoom, OSError) as exc:
        sys.stderr.write(f"설명을 못 남겼어: {exc}\n")
        return 1
    if unknown:
        sys.stderr.write(f"경고: 이 브랜치의 변경에 없는 경로야(오타인지 봐): {', '.join(map(repr, unknown))}\n")
    print("설명을 남겼어")
    return 0


# ── 요청 ──
def _repos(ctx: "dict[str, Any]") -> "tuple[Path, list[str], dict[str, Repo]]":
    """(방 폴더, 등록된 레포 이름, 지금 읽을 수 있는 레포)."""
    root, main = Path(str(ctx["root"])), Path(str(ctx["main"])).resolve()
    names = repo_names_for(main)
    live = root.is_dir()
    found: "dict[str, Repo]" = {}
    for name in names:
        co = _checkout_of(root if live else main, name)
        if not (co / ".git").exists() or (name != "." and co.is_symlink()):
            continue
        if live:
            found[name] = Repo(name, co, "HEAD", True)
            continue
        repo = Repo(name, co, "", False)
        for ref in ctx.get("refs") or []:
            if ref and repo.verify("refs/heads/" + ref):
                repo.tip, repo.branch = repo.verify("refs/heads/" + ref), ref
                break
        else:
            head = str(ctx.get("head") or "")
            if name != "." or not _HASH_RE.fullmatch(head) or not repo.verify(head):
                continue
            repo.tip, repo.branch = repo.verify(head), head[:7]
        found[name] = repo
    return root, names, found


def _since(ctx: "dict[str, Any]") -> "float | None":
    value = ctx.get("since")
    if not value:
        return None
    return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def _info(root: Path, repos: "dict[str, Repo]", ctx: "dict[str, Any]") -> "dict[str, Any]":
    def row(name: str, repo: Repo) -> "dict[str, Any]":
        base, fork = repo.base()
        branch = repo.branch
        if repo.live:
            branch = repo.git("branch", "--show-current").strip() or repo.verify("HEAD")[:7]
        ahead = int(repo.git("rev-list", "--count", f"{fork}..{repo.tip}", "--").strip()) if repo.verify(fork) else 0
        dirty: "int | None" = 0
        if repo.live:
            try:
                dirty = len(_changes(repo, repo.verify("HEAD") or repo.empty_tree(), ""))
            except Refused as exc:
                if exc.status != 504:
                    raise
                dirty = None                       # 늦은 레포만 — 사본 갱신은 뒤에서 마저 돈다
        return {"name": name, "branch": branch, "base": base, "exists": repo.live, "dirty": dirty, "ahead": ahead}

    with ThreadPoolExecutor(max_workers=max(1, len(repos))) as pool:     # 레포별로 나란히
        rows = list(pool.map(row, repos.keys(), repos.values()))
    return {"repos": rows, "exists": root.is_dir(), "since": ctx.get("since") or None}


def _answer(op: str, query: "dict[str, str]", ctx: "dict[str, Any]", repos_out: "list[Repo]") -> "dict[str, Any]":
    root, names, repos = _repos(ctx)
    repos_out.extend(repos.values())
    if op == "info":
        return _info(root, repos, ctx)
    name = query.get("repo") or "."
    if name not in names:
        raise _bad("없는 레포야")
    scope = query.get("scope") or ""
    if not root.is_dir() and (op in ("tree", "file") or (op in ("changes", "diff") and scope == "wip")):
        raise _gone()
    repo = repos.get(name)
    if repo is None:
        raise _missing("이 방에서 볼 레포가 없어") if root.is_dir() else _gone()
    start = query.get("from") or "0"
    if not re.fullmatch(r"[0-9]{1,9}", start):
        raise _bad()
    path = query.get("path") or ""
    if op == "changes":
        start, end = _range(repo, scope, _since(ctx))
        rows = _changes(repo, start, end)
        story = _story(repo, ctx, scope, start, rows)
        if story and len(rows) > MAX_FILES:         # 잘려도 설명에 적힌 파일은 남는다 — 아니면 묶음이 '파일 0개'가 된다
            told = {unicodedata.normalize("NFC", p) for g in story["groups"] for p in g["files"]}
            rows.sort(key=lambda r: unicodedata.normalize("NFC", r["path"]) not in told)
        out = _file_list(repo, rows)
        out["story"] = story
        return out
    if op == "diff":
        if "commit" in query:
            full = _commit_of(repo, query["commit"])
            return _file_diff(repo, _parent(repo, full), full, path, int(start))
        return _file_diff(repo, *_range(repo, scope, _since(ctx)), path, int(start))
    if op == "tree":
        return _tree_op(repo, path)
    if op == "file":
        return _file_op(repo, path, int(start))
    if op == "log":
        return _log_op(repo, query.get("before") or "")
    if op == "commit":
        return _commit_op(repo, query.get("commit") or "")
    raise _missing("없는 요청이야")


def handle(op: str, query: "dict[str, str]", ctx: "dict[str, Any]") -> "tuple[int, dict[str, Any]]":
    global _deadline
    budget = ctx.get("budget")                      # 자리를 기다린 만큼 부르는 쪽이 줄여 준다
    _deadline = time.monotonic() + min(TOTAL_TIMEOUT, float(budget) if budget else TOTAL_TIMEOUT)
    opened: "list[Repo]" = []
    try:
        return 200, _answer(op, query, ctx, opened)
    except Refused as exc:
        return exc.status, {"error": exc.error, "message": exc.message}
    except Exception as exc:
        sys.stderr.write(f"marina code: {op}: {type(exc).__name__}: {exc}\n")
        return 500, {"error": "internal", "message": "읽다가 실패했어"}
    finally:
        for repo in opened:
            repo.close()


def main() -> int:
    if sys.argv[1:2] == ["--warm"]:
        _warm(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        return 0
    if sys.argv[1:2] == ["story"]:
        return _story_cli(sys.argv[2:])
    req = json.load(sys.stdin)
    status, body = handle(str(req.get("op") or ""), dict(req.get("query") or {}), req)
    # 깃의 이름이 UTF-8 이 아니면 대체 글자가 된다 — 출력에서 죽지 않게 ascii 로
    print(json.dumps({"status": status, "body": body}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
