"""marina_code.py — 모도리 카드에서 코드 보기(읽기만). 약속: docs/handoff/2026-12-23-modori-code-view-contract.md.

`marina code` 가 stdin 으로 {"op","query","root","main","refs","head","since"} 를 받아 {"status","body"} 를 낸다.
폴더(root·main)는 부르는 쪽(marina_code_server)이 방 기록에서 찾아 주고, query 에서는 repo·path·commit 만 고른다.

안 새게 하는 규칙은 여기 한 곳에 있다:
- 경로: 상대 경로만, '..'·.git·중첩 레포·폴더 밖 심링크는 거절. 디스크 이름과 글자 그대로 맞아야 한다(맥은 대소문자 무시).
- 깃 무시 파일은 목록에서 빼고 열면 404. 비밀값 이름은 이름만 — 이름 바꿈은 옛 이름까지 본다.
- 깃은 읽기 명령만, index 는 사본으로(`git diff` 는 GIT_OPTIONAL_LOCKS=0 이어도 index 를 다시 쓴다).
"""
from __future__ import annotations

import datetime
import fnmatch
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
from pathlib import Path
from typing import Any

from marina_git import _HASH_RE, _checkout_of, repo_names_for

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
def _run(args: "list[str]", env: "dict[str, str]", stdin: bytes = b"", ok: "tuple[int, ...]" = (0,)) -> "tuple[int, bytes]":
    left = min(GIT_TIMEOUT, _deadline - time.monotonic())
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


class Repo:
    """레포 하나를 읽는 동안 — 폴더가 살아 있으면 방의 체크아웃, 지워졌으면 main 체크아웃의 남은 브랜치."""

    def __init__(self, name: str, co: Path, tip: str, live: bool, branch: str = ""):
        self.name, self.co, self.tip, self.live, self.branch = name, co, tip, live, branch
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C", GIT_PAGER="cat")
        self._tmp: "tempfile.TemporaryDirectory | None" = None

    def git(self, *args: str, ok: "tuple[int, ...]" = (0,), stdin: bytes = b"") -> str:
        return self.run(*args, ok=ok, stdin=stdin)[1].decode("utf-8", "replace")

    def run(self, *args: str, ok: "tuple[int, ...]" = (0,), stdin: bytes = b"",
            literal: bool = True) -> "tuple[int, bytes]":
        return _run(["git", "-C", str(self.co), *(["--literal-pathspecs"] if literal else []), "-c", "core.quotepath=off",
                     "-c", "core.fsmonitor=false", "-c", "log.showSignature=false", *args], self.env, stdin, ok)

    def verify(self, ref: str) -> str:
        code, out = self.run("rev-parse", "--verify", "-q", "--end-of-options", ref + "^{commit}", ok=(0, 1, 128))
        return out.decode().strip() if code == 0 else ""

    def private_index(self) -> None:
        if self._tmp is not None:
            return
        self._tmp = tempfile.TemporaryDirectory(prefix="marina-code-")
        path = Path(self.git("rev-parse", "--git-path", "index").strip())
        src = path if path.is_absolute() else self.co / path
        dst = Path(self._tmp.name) / "index"
        if src.is_file():
            shutil.copy2(str(src), str(dst))      # mtime 을 지켜야 racy-git 판정이 같다
        self.env["GIT_INDEX_FILE"] = str(dst)

    def close(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def empty_tree(self) -> str:
        return self.git("hash-object", "-t", "tree", "--stdin").strip()

    def ignored(self, paths: "list[str]") -> "set[str]":
        if not paths:
            return set()
        self.private_index()
        raw = b"".join(p.encode("utf-8", "replace") + b"\0" for p in paths)
        # check-ignore 는 --literal-pathspecs 를 모른다(경로를 pathspec 이 아니라 이름으로 받는다)
        args = ["git", "-C", str(self.co), "-c", "core.quotepath=off", "-c", "core.fsmonitor=false",
                "check-ignore", "-z", "--stdin"]
        out = _run(args, self.env, raw, (0, 1))[1]
        return {p for p in out.decode("utf-8", "replace").split("\0") if p}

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


def _read(path: Path) -> "tuple[int, bytes]":
    """보통 파일만 — FIFO 에서 멈추거나, 확인 뒤 바뀐 심링크를 따라가지 않게."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise _missing()
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise _missing()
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


def _changes(repo: Repo, start: str, end: str) -> "list[dict[str, Any]]":
    """start → end 의 파일들. end 가 "" 면 지금 폴더(커밋 전·새 파일 포함)."""
    repo.private_index()
    ends = [start, end] if end else [start]
    tokens = repo.git(*_DIFF, "-z", "--raw", "--numstat", "--end-of-options", *ends, "--").split("\0")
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
    for path in ([] if end else repo.ignored(list(rows))):
        rows.pop(path, None)
    for path, row in rows.items():
        if is_secret(path) or is_secret(row.get("oldPath") or ""):
            row.update(hidden=True, add=None)
            row["del"] = None
    return [rows[p] for p in sorted(rows)]


def _count_new(repo: Repo, row: "dict[str, Any]") -> None:
    """새 파일은 깃이 세 주지 않는다 — 1MB 아래 글 파일만 센다."""
    if row["status"] != "U" or row.get("hidden"):
        return
    full = repo.co / row["path"]
    try:
        if full.is_symlink():
            row.update(add=1)
            row["del"] = 0
            return
        if not full.is_file() or full.stat().st_size > 1024 * 1024:
            return
        data = _read(full)[1]       # 이름은 ls-files 가 준 것(무시·비밀값은 이미 걸렀다) — 파일마다 git 을 안 띄운다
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
        full = repo.co / row["path"]
        if full.is_symlink():
            data = os.readlink(str(full)).encode("utf-8", "replace")
        else:
            size, data = _read(_resolve(repo, row["path"])[0])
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
    fork = repo.base()[1]
    mine = set(repo.git("rev-list", "--end-of-options", f"{fork}..{repo.tip}", "--").split()) \
        if repo.verify(fork) else set(revs)
    commits = []
    if page:
        fields = repo.git("log", "--no-walk=unsorted", "-z", "--decorate=short",
                          "--format=%H%x00%s%x00%an%x00%aI%x00%D", *page, "--").split("\0")
        for i in range(0, len(page) * 5, 5):
            h, subject, author, at, deco = fields[i:i + 5]
            refs = [r.replace("HEAD -> ", "").replace("tag: ", "") for r in deco.split(", ") if r and r != "HEAD"]
            commits.append({"hash": h, "subject": subject[:LINE_CHARS], "author": author, "at": at, "refs": refs,
                            "mine": h in mine, **({"base": True} if h == fork else {})})
    return {"commits": commits, "next": page[-1] if start + LOG_PAGE < len(revs) else None}


def _commit_op(repo: Repo, commit: str) -> "dict[str, Any]":
    full = _commit_of(repo, commit)
    meta = repo.git("show", "-s", "--format=%H%x00%s%x00%an%x00%aI%x00%b", full, "--").split("\0", 4)
    h, subject, author, at, body = meta
    files = _file_list(repo, _changes(repo, _parent(repo, full), full))
    return {"hash": h, "subject": subject[:LINE_CHARS], "body": body.strip()[:20000], "author": author, "at": at,
            "files": files["files"]}


# ── 폴더 ──
def _tree_op(repo: Repo, path: str) -> "dict[str, Any]":
    top = Path(os.path.realpath(str(repo.co)))
    if path:
        _parts(path)
    changes = _changes(repo, repo.base()[1], "")          # 표시 기준은 '브랜치 전체'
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
    links: "set[str]" = set()
    if folder is not None:
        with os.scandir(str(folder)) as it:
            for e in it:
                if e.name.lower() == ".git":
                    continue
                entry: "dict[str, Any]" = {"name": e.name, "dir": False}
                hidden = is_secret(e.name)
                try:
                    if e.is_symlink():
                        links.add(e.name)
                        real = Path(os.path.realpath(e.path))
                        inside = real == top or top in real.parents
                        if not inside or ".git" in [p.lower() for p in real.parts[len(top.parts):]]:
                            hidden = True
                        else:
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
        asked = {rel + e["name"] + ("/" if e["dir"] and e["name"] not in links else ""): k for k, e in found.items()}
        for p in repo.ignored(list(asked)):
            found.pop(asked.get(p, ""), None)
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
    return {"path": path, "entries": keep}


def _file_op(repo: Repo, path: str, offset: int) -> "dict[str, Any]":
    real, secret = _resolve(repo, path)
    size, data = _read(real)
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
    rows = []
    for name, repo in repos.items():
        base, fork = repo.base()
        branch = repo.branch
        if repo.live:
            branch = repo.git("branch", "--show-current").strip() or repo.verify("HEAD")[:7]
        ahead = int(repo.git("rev-list", "--count", f"{fork}..{repo.tip}", "--").strip()) if repo.verify(fork) else 0
        dirty = len(_changes(repo, repo.verify("HEAD") or repo.empty_tree(), "")) if repo.live else 0
        rows.append({"name": name, "branch": branch, "base": base, "exists": repo.live, "dirty": dirty, "ahead": ahead})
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
    if not start.isdigit() or len(start) > 9:
        raise _bad()
    path = query.get("path") or ""
    if op == "changes":
        return _file_list(repo, _changes(repo, *_range(repo, scope, _since(ctx))))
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
    _deadline = time.monotonic() + TOTAL_TIMEOUT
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
    req = json.load(sys.stdin)
    status, body = handle(str(req.get("op") or ""), dict(req.get("query") or {}), req)
    # 깃의 이름이 UTF-8 이 아니면 대체 글자가 된다 — 출력에서 죽지 않게 ascii 로
    print(json.dumps({"status": status, "body": body}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
