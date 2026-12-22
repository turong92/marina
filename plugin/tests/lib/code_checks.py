"""marina_code 읽기 함수 — 약속: 2026-12-23-modori-code-view-contract.md."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.environ["SCRIPTS"])
sys.path.insert(0, str(Path(__file__).resolve().parent))
import marina_code as mc                      # noqa: E402
from code_fixture import HOME, commit, git, project, put   # noqa: E402

SECRET = "TOPSECRET-9137"


def call(op: str, ctx: dict, **query: str) -> "tuple[int, dict]":
    return mc.handle(op, query, ctx)


def ctx(main: Path, root: Path, **extra) -> dict:
    return {"main": str(main), "root": str(root), "refs": [], "head": None, "since": None, **extra}


def by_path(body: dict) -> dict:
    return {f["path"]: f for f in body["files"]}


class Reads(unittest.TestCase):
    """방 하나를 만들어 두고 읽기만 한다."""

    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("reads")
        wt = cls.wt
        put(wt, "a.txt", "one\nTWO\nthree\n")
        cls.c1 = commit(wt, "첫 작업\n\n본문 줄", at="2026-02-01T00:00:00+09:00")
        git(wt, "mv", "old name.txt", "새 이름 \"큰\".txt")
        put(wt, "-dash.txt", "d\n")
        cls.c2 = commit(wt, "이름 바꿈", at="2026-03-01T00:00:00+09:00")
        put(wt, "src/app.py", "print(2)\n")               # 커밋 전
        put(wt, "한글 새파일.txt", "가\n나\n")               # untracked
        put(wt, "ignored.txt", "무시\n")
        put(wt, "build/out.txt", "무시\n")
        cls.c = ctx(cls.main, wt, since="2026-02-15T00:00:00+09:00")

    def test_info(self):
        status, b = call("info", self.c)
        self.assertEqual(status, 200)
        self.assertTrue(b["exists"])
        repos = {r["name"]: r for r in b["repos"]}
        self.assertEqual(sorted(repos), [".", "api"])
        root = repos["."]
        self.assertEqual((root["branch"], root["base"], root["exists"], root["ahead"], root["dirty"]),
                         ("feat", "main", True, 2, 2))
        self.assertEqual(repos["api"]["ahead"], 0)
        self.assertEqual(b["since"], "2026-02-15T00:00:00+09:00")

    def test_changes_wip(self):
        status, b = call("changes", self.c, repo=".", scope="wip")
        self.assertEqual(status, 200)
        files = by_path(b)
        self.assertEqual(sorted(files), ["src/app.py", "한글 새파일.txt"])
        self.assertEqual((files["src/app.py"]["status"], files["src/app.py"]["add"], files["src/app.py"]["del"]), ("M", 1, 1))
        self.assertEqual((files["한글 새파일.txt"]["status"], files["한글 새파일.txt"]["add"]), ("U", 2))
        self.assertEqual((b["add"], b["del"], b["more"]), (3, 1, False))

    def test_changes_branch_has_commits_and_wip(self):
        files = by_path(call("changes", self.c, repo=".", scope="branch")[1])
        self.assertEqual(sorted(files), sorted(["-dash.txt", "a.txt", "src/app.py", "새 이름 \"큰\".txt", "한글 새파일.txt"]))
        renamed = files["새 이름 \"큰\".txt"]
        self.assertEqual((renamed["status"], renamed["oldPath"]), ("R", "old name.txt"))

    def test_changes_card_is_commits_after_since_only(self):
        files = by_path(call("changes", self.c, repo=".", scope="card")[1])
        self.assertEqual(sorted(files), sorted(["-dash.txt", "새 이름 \"큰\".txt"]))

    def test_card_without_since_is_404(self):
        self.assertEqual(call("changes", ctx(self.main, self.wt), repo=".", scope="card")[0], 404)

    def test_changes_match_git(self):
        direct = git(self.wt, "diff", "--numstat", "main", "--", "a.txt").split("\t")
        row = by_path(call("changes", self.c, repo=".", scope="branch")[1])["a.txt"]
        self.assertEqual([str(row["add"]), str(row["del"])], direct[:2])

    def test_diff_lines(self):
        status, b = call("diff", self.c, repo=".", scope="branch", path="a.txt")
        self.assertEqual(status, 200)
        self.assertEqual(b["lines"][0]["t"], "@")
        self.assertIn({"t": "-", "a": 2, "s": "two"}, b["lines"])
        self.assertIn({"t": "+", "b": 2, "s": "TWO"}, b["lines"])
        self.assertIn({"t": " ", "a": 1, "b": 1, "s": "one"}, b["lines"])
        self.assertIsNone(b["next"])

    def test_diff_untracked_dash_and_rename(self):
        lines = call("diff", self.c, repo=".", scope="wip", path="한글 새파일.txt")[1]["lines"]
        self.assertEqual([(x["t"], x["s"]) for x in lines[1:]], [("+", "가"), ("+", "나")])
        status, b = call("diff", self.c, repo=".", scope="branch", path="-dash.txt")
        self.assertEqual((status, b["lines"][-1]["s"]), (200, "d"))
        status, b = call("diff", self.c, repo=".", scope="branch", path="새 이름 \"큰\".txt")
        self.assertEqual((status, b["lines"]), (200, []))      # 이름만 바뀜

    def test_diff_of_unchanged_or_ignored_is_404(self):
        for p in ("src/nope.py", "ignored.txt", "build/out.txt"):
            self.assertEqual(call("diff", self.c, repo=".", scope="wip", path=p)[0], 404, p)

    def test_tree(self):
        status, b = call("tree", self.c, repo=".")
        self.assertEqual(status, 200)
        names = [e["name"] for e in b["entries"]]
        for gone in (".git", "ignored.txt", "build", "api", ".claude"):
            self.assertNotIn(gone, names)
        self.assertEqual(names[0], "src")                       # 폴더 먼저
        entries = {e["name"]: e for e in b["entries"]}
        self.assertTrue(entries["src"]["changed"])
        self.assertEqual(entries["a.txt"]["status"], "M")
        self.assertEqual(entries["한글 새파일.txt"]["status"], "U")
        self.assertEqual(entries["old name.txt"]["status"] if "old name.txt" in entries else "-", "-")
        self.assertEqual(entries["새 이름 \"큰\".txt"]["status"], "R")
        sub = call("tree", self.c, repo=".", path="src")[1]
        self.assertEqual([(e["name"], e["status"], e["size"]) for e in sub["entries"]], [("app.py", "M", 9)])

    def test_file(self):
        status, b = call("file", self.c, repo=".", path="a.txt")
        self.assertEqual((status, b["lines"], b["next"], b["size"]), (200, ["one", "TWO", "three"], None, 14))

    def test_sub_repo(self):
        status, b = call("file", self.c, repo="api", path="server.py")
        self.assertEqual((status, b["lines"]), (200, ["s = 1"]))

    def test_log_and_commit(self):
        status, b = call("log", self.c, repo=".")
        self.assertEqual(status, 200)
        rows = b["commits"]
        self.assertEqual([r["subject"] for r in rows], ["이름 바꿈", "첫 작업", "처음"])
        self.assertEqual([r["mine"] for r in rows], [True, True, False])
        self.assertTrue(rows[2]["base"])
        self.assertIn("feat", rows[0]["refs"])
        self.assertIsNone(b["next"])
        older = call("log", self.c, repo=".", before=self.c2)[1]["commits"]
        self.assertEqual([r["hash"] for r in older][0], self.c1)
        status, c = call("commit", self.c, repo=".", commit=self.c1)
        self.assertEqual((status, c["subject"], c["body"], c["author"]), (200, "첫 작업", "본문 줄", "형"))
        self.assertEqual([(f["path"], f["status"]) for f in c["files"]], [("a.txt", "M")])
        d = call("diff", self.c, repo=".", commit=self.c1, path="a.txt")[1]
        self.assertIn({"t": "+", "b": 2, "s": "TWO"}, d["lines"])

    def test_bad_requests(self):
        bad_paths = ["../a.txt", "/etc/passwd", "src/../a.txt", ".git/config", ".GIT/config", "src//../x", "a\0b", ""]
        for p in bad_paths:
            self.assertEqual(call("file", self.c, repo=".", path=p)[0], 400, repr(p))
        for p in bad_paths[:-1]:
            self.assertEqual(call("diff", self.c, repo=".", scope="wip", path=p)[0], 400, repr(p))
            self.assertEqual(call("tree", self.c, repo=".", path=p)[0], 400, repr(p))
        for r in ("web", "..", "/etc", "api/.."):
            self.assertEqual(call("log", self.c, repo=r)[0], 400, r)
        for c in ("-1", "--all", "HEAD", "main", "zzzzzzzz"):
            self.assertEqual(call("commit", self.c, repo=".", commit=c)[0], 400, c)
            self.assertEqual(call("log", self.c, repo=".", before=c)[0], 400, c)
            self.assertEqual(call("diff", self.c, repo=".", commit=c, path="a.txt")[0], 400, c)
        self.assertEqual(call("commit", self.c, repo=".", commit="0" * 40)[0], 404)
        self.assertEqual(call("changes", self.c, repo=".", scope="all")[0], 400)
        for n in ("-1", "x"):
            self.assertEqual(call("file", self.c, repo=".", path="a.txt", **{"from": n})[0], 400)

    def test_option_like_and_magic_paths_are_plain_names(self):
        for p in ("--output=x", ":(top)a.txt", "*.txt"):
            self.assertEqual(call("diff", self.c, repo=".", scope="branch", path=p)[0], 404, p)
            self.assertEqual(call("file", self.c, repo=".", path=p)[0], 404, p)
        self.assertFalse((self.wt / "x").exists())

    def test_index_is_not_touched(self):
        index = Path(git(self.wt, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        os.utime(self.wt / "a.txt")                      # stat 이 낡으면 git diff 가 index 를 다시 쓴다
        lock = index.with_name("index.lock")
        lock.write_bytes(b"")                            # 방이 잠금을 쥔 동안에도 읽힌다
        try:
            before = (hashlib.sha1(index.read_bytes()).hexdigest(), index.stat().st_mtime_ns)
            for scope in ("wip", "branch"):
                self.assertEqual(call("changes", self.c, repo=".", scope=scope)[0], 200)
                self.assertEqual(call("diff", self.c, repo=".", scope=scope, path="src/app.py")[0], 200)
            call("info", self.c)
            call("tree", self.c, repo=".")
            after = (hashlib.sha1(index.read_bytes()).hexdigest(), index.stat().st_mtime_ns)
            self.assertEqual(before, after)
        finally:
            lock.unlink()

    def test_cli_round_trip(self):
        req = {"op": "file", "query": {"repo": ".", "path": "a.txt"}, **self.c}
        out = subprocess.run([os.environ["MARINA_BIN"], "code"], input=json.dumps(req), capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        self.assertEqual((got["status"], got["body"]["lines"][1]), (200, "TWO"))


class Secrets(unittest.TestCase):
    """비밀값 이름·깃 무시·심링크가 어느 op 로도 안 새는지."""

    NAMES = [".env.local", "conf/prod.pem", "a.key", "c.p12", "d.jks", "id_rsa", "id_ed25519.pub", "credentials.txt",
             "my-secret-x.json", "Secret.YML", "app.secrets.toml", ".npmrc", ".netrc", "UPPER.PEM", ".env.example.local"]

    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("secrets")
        wt = cls.wt
        # 갈라지기 전부터 있던 비밀 파일 — 지우고 옮기면 branch·card 에도 옛 이름이 나온다
        put(cls.main, "gone.key", f"{SECRET}\nb\nc\nd\n")
        put(cls.main, "moved.pem", "".join(f"{SECRET} {i}\n" for i in range(30)))
        commit(cls.main, "예전 비밀", at="2026-01-10T00:00:00+09:00")
        git(wt, "reset", "-q", "--hard", "main")
        for n in cls.NAMES:
            put(wt, n, f"{SECRET} v1\n")
        put(wt, ".env.example", "KEY=\n")
        cls.c1 = commit(wt, "비밀 넣음", at="2026-02-01T00:00:00+09:00")
        git(wt, "mv", "moved.pem", "plain.txt")
        put(wt, "plain.txt", "".join(f"{SECRET} {i}\n" for i in range(29)) + "tail\n")
        cls.c2 = commit(wt, "이름 바꿈", at="2026-03-01T00:00:00+09:00")
        for n in cls.NAMES:
            put(wt, n, f"{SECRET} v2\n")                     # 커밋 전 변경
        (wt / "gone.key").unlink()
        put(wt, "new/.env.prod", f"{SECRET}\n")              # untracked
        put(wt, "ignored.txt", f"{SECRET}\n")
        put(wt, ".env", f"{SECRET}\n")
        outside = HOME / "outside"
        put(outside, "o.txt", f"{SECRET}\n")
        (wt / "out-link").symlink_to(outside / "o.txt")
        (wt / "out-dir").symlink_to(outside)
        (wt / "to-ignored").symlink_to("ignored.txt")
        (wt / "to-secret").symlink_to("a.key")
        (wt / "to-git").symlink_to(main_gitdir := str(cls.main / ".git"))
        (wt / "sub-link").symlink_to("src")
        assert main_gitdir
        cls.c = ctx(cls.main, wt, since="2026-01-15T00:00:00+09:00")

    def assertClean(self, body, where):
        self.assertNotIn(SECRET, json.dumps(body, ensure_ascii=False), where)

    def test_file_shows_name_only(self):
        for n in self.NAMES + ["new/.env.prod", "to-secret"]:
            status, b = call("file", self.c, repo=".", path=n)
            self.assertEqual((status, b.get("hidden"), b["lines"]), (200, True, []), n)
            self.assertClean(b, n)

    def test_example_env_is_shown(self):
        b = call("file", self.c, repo=".", path=".env.example")[1]
        self.assertEqual((b["lines"], b.get("hidden")), (["KEY="], None))

    def test_case_variant_does_not_open(self):
        for p in ("A.KEY", ".ENV.LOCAL", "IGNORED.TXT", "conf/PROD.PEM"):
            status, b = call("file", self.c, repo=".", path=p)
            self.assertEqual(status, 404, p)

    def test_ignored_and_symlinks(self):
        for p, want in (("ignored.txt", 404), (".env", 404), ("to-ignored", 404), ("out-link", 400),
                        ("out-dir/o.txt", 400), ("to-git/config", 400), ("to-git", 400)):
            for op in ("file", "tree"):
                status, b = call(op, self.c, repo=".", path=p)
                self.assertEqual(status, want, (op, p, b))
                self.assertClean(b, p)
        self.assertEqual(call("file", self.c, repo=".", path="sub-link/app.py")[1]["lines"], ["print(1)"])

    def test_tree_lists_names_hidden(self):
        b = call("tree", self.c, repo=".")[1]
        entries = {e["name"]: e for e in b["entries"]}
        self.assertNotIn("ignored.txt", entries)
        self.assertNotIn(".env", entries)
        for n in ("a.key", ".npmrc", "gone.key", "out-link", "out-dir", "to-git", "to-secret"):
            self.assertTrue(entries[n].get("hidden"), n)
        self.assertClean(b, "tree")

    def test_no_diff_leaks_in_any_scope(self):
        for scope in ("wip", "branch", "card"):
            status, b = call("changes", self.c, repo=".", scope=scope)
            self.assertEqual(status, 200, scope)
            self.assertClean(b, scope)
            self.assertNotIn("ignored.txt", by_path(b))
            for f in b["files"]:
                status, d = call("diff", self.c, repo=".", scope=scope, path=f["path"])
                # 폴더 밖을 가리키는 새 심링크는 글자도 안 준다
                self.assertEqual(status, 400 if f["path"] in ("out-link", "out-dir", "to-git") and f["status"] == "U" else 200,
                                 (scope, f, d))
                self.assertClean(d, (scope, f["path"]))
        wip = by_path(call("changes", self.c, repo=".", scope="wip")[1])
        self.assertEqual((wip["a.key"]["hidden"], wip["a.key"]["add"], wip["new/.env.prod"]["hidden"]), (True, None, True))

    def test_commit_and_renamed_secret(self):
        for c in (self.c1, self.c2):
            status, b = call("commit", self.c, repo=".", commit=c)
            self.assertEqual(status, 200)
            self.assertClean(b, c)
            for f in b["files"]:
                self.assertClean(call("diff", self.c, repo=".", commit=c, path=f["path"])[1], (c, f["path"]))
        row = by_path(call("commit", self.c, repo=".", commit=self.c2)[1])["plain.txt"]
        self.assertEqual((row["status"], row["oldPath"], row["hidden"]), ("R", "moved.pem", True))
        d = call("diff", self.c, repo=".", commit=self.c2, path="plain.txt")[1]
        self.assertEqual((d["hidden"], d["lines"]), (True, []))
        # 옛 이름으로 물어도
        self.assertClean(call("diff", self.c, repo=".", commit=self.c2, path="moved.pem")[1], "old")


class FileFolderSwap(unittest.TestCase):
    """파일이 폴더가 되거나 그 반대 — 경로 하나를 물었는데 그 아래 비밀 파일이 딸려 오면 안 된다."""

    def test_diff_does_not_pull_in_files_below_the_path(self):
        main, wt = project("swap")
        put(main, "was-file", "plain\n")
        put(main, "was-dir/.env.prod", f"{SECRET}\n")
        commit(main, "준비")
        git(wt, "reset", "-q", "--hard", "main")
        (wt / "was-file").unlink()
        put(wt, "was-file/.env.prod", f"{SECRET} new\n")
        shutil.rmtree(wt / "was-dir")
        put(wt, "was-dir", "plain now\n")
        c = commit(wt, "바꿈")
        for path in ("was-file", "was-dir"):
            for q in ({"scope": "branch"}, {"commit": c}):
                status, b = call("diff", ctx(main, wt), repo=".", path=path, **q)
                self.assertEqual(status, 200, (path, q))
                self.assertNotIn(SECRET, json.dumps(b), (path, q))
                self.assertTrue(b["lines"], (path, q))

    def test_secret_named_folder_is_a_folder_and_ignored_folder_is_closed(self):
        main, wt = project("folders")
        put(wt, "credentials/readme.md", "hi\n")
        put(wt, "build/out.txt", "x\n")
        entries = {e["name"]: e for e in call("tree", ctx(main, wt), repo=".")[1]["entries"]}
        self.assertNotIn("hidden", entries["credentials"])
        self.assertEqual(call("tree", ctx(main, wt), repo=".", path="build")[0], 404)


class ForceAdded(unittest.TestCase):
    """무시 규칙에 걸리지만 깃에 넣은 파일(`/*` 뒤 add -f 같은) — 깃에는 보통 파일이다."""

    def test_tracked_files_under_ignore_rules_are_shown(self):
        main, wt = project("forced")
        put(wt, "build/kept.txt", "kept\n")
        put(wt, "build/out.txt", "junk\n")
        git(wt, "add", "-f", "build/kept.txt")
        git(wt, "commit", "-qm", "강제로 넣음")
        c = git(wt, "rev-parse", "HEAD")
        live = ctx(main, wt, refs=["feat"])
        self.assertIn("build", [e["name"] for e in call("tree", live, repo=".")[1]["entries"]])
        self.assertEqual([e["name"] for e in call("tree", live, repo=".", path="build")[1]["entries"]], ["kept.txt"])
        self.assertEqual(call("file", live, repo=".", path="build/kept.txt")[1]["lines"], ["kept"])
        self.assertEqual(call("file", live, repo=".", path="build/out.txt")[0], 404)
        shutil.rmtree(wt)                               # main 의 index 에는 없는 파일이다
        for op, q in (("changes", {"scope": "branch"}), ("commit", {"commit": c})):
            self.assertEqual(sorted(by_path(call(op, live, repo=".", **q)[1])), ["build/kept.txt"], op)
        self.assertEqual(call("diff", live, repo=".", commit=c, path="build/kept.txt")[0], 200)


class Limits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("limits")
        put(cls.wt, "long.txt", "".join(f"{i}\n" for i in range(1000)))
        put(cls.wt, "wide.txt", "가" * 5000 + "\n")
        put(cls.wt, "heavy.txt", ("한" * 2000 + "\n") * 400)
        put(cls.wt, "bin.dat", "a\0b\n")
        put(cls.wt, "big.txt", "x" * (5 * 1024 * 1024 + 1))
        cls.c = ctx(cls.main, cls.wt)

    def test_paging(self):
        for op, extra in (("file", {}), ("diff", {"scope": "wip"})):
            first = call(op, self.c, repo=".", path="long.txt", **extra)[1]
            self.assertEqual((len(first["lines"]), first["next"]), (400, 400), op)
            last = call(op, self.c, repo=".", path="long.txt", **{"from": "800"}, **extra)[1]
            self.assertIsNone(last["next"])

    def test_cut_binary_big(self):
        self.assertEqual(len(call("file", self.c, repo=".", path="wide.txt")[1]["lines"][0]), 2000)
        self.assertEqual(len(call("diff", self.c, repo=".", scope="wip", path="wide.txt")[1]["lines"][1]["s"]), 2000)
        for op, extra in (("file", {}), ("diff", {"scope": "wip"})):
            b = call(op, self.c, repo=".", path="bin.dat", **extra)[1]
            self.assertEqual((b["binary"], b["lines"]), (True, []), op)
        self.assertEqual(call("file", self.c, repo=".", path="big.txt")[0], 413)
        self.assertTrue(by_path(call("changes", self.c, repo=".", scope="wip")[1])["bin.dat"]["binary"])

    def test_body_stays_under_one_megabyte(self):
        for op, extra in (("file", {}), ("diff", {"scope": "wip"})):
            b = call(op, self.c, repo=".", path="heavy.txt", **extra)[1]
            self.assertLess(len(json.dumps(b, ensure_ascii=False).encode()), 1_000_000, op)
            self.assertEqual(b["next"], len(b["lines"]), op)

    def test_more_than_500_files(self):
        main, wt = project("many")
        for i in range(501):
            put(wt, f"f/{i:04}.txt")
        b = call("changes", ctx(main, wt), repo=".", scope="wip")[1]
        self.assertEqual((len(b["files"]), b["more"]), (500, True))

    def test_log_pages(self):
        main, wt = project("pages")
        for i in range(55):
            git(wt, "commit", "-qm", f"c{i}", "--allow-empty")
        first = call("log", ctx(main, wt), repo=".")[1]
        self.assertEqual((len(first["commits"]), first["next"]), (50, first["commits"][-1]["hash"]))
        rest = call("log", ctx(main, wt), repo=".", before=first["next"])[1]
        self.assertEqual((len(rest["commits"]), rest["next"]), (6, None))

    def test_timeout_is_504(self):
        old = mc.TOTAL_TIMEOUT
        mc.TOTAL_TIMEOUT = 0.0
        try:
            self.assertEqual(call("log", self.c, repo=".")[0], 504)
        finally:
            mc.TOTAL_TIMEOUT = old


class Gone(unittest.TestCase):
    """작업 폴더가 지워진 방 — main 체크아웃의 남은 브랜치로."""

    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("gone")
        put(cls.wt, "a.txt", "changed\n")
        cls.c1 = commit(cls.wt, "남은 일", at="2026-02-01T00:00:00+09:00")
        put(cls.wt / "api", "server.py", "s = 2\n")
        commit(cls.wt / "api", "api 일", at="2026-02-01T00:00:00+09:00")
        shutil.rmtree(cls.wt)
        cls.c = ctx(cls.main, cls.wt, refs=["feat"], since="2026-01-15T00:00:00+09:00")

    def test_info(self):
        b = call("info", self.c)[1]
        self.assertFalse(b["exists"])
        self.assertEqual([(r["name"], r["branch"], r["exists"], r["ahead"], r["dirty"]) for r in b["repos"]],
                         [(".", "feat", False, 1, 0), ("api", "feat", False, 1, 0)])

    def test_reads_from_branch(self):
        for scope in ("branch", "card"):
            self.assertEqual(sorted(by_path(call("changes", self.c, repo=".", scope=scope)[1])), ["a.txt"], scope)
        self.assertEqual(sorted(by_path(call("changes", self.c, repo="api", scope="branch")[1])), ["server.py"])
        self.assertEqual(call("diff", self.c, repo=".", scope="branch", path="a.txt")[0], 200)
        self.assertEqual(call("log", self.c, repo=".")[1]["commits"][0]["hash"], self.c1)
        self.assertEqual(call("commit", self.c, repo=".", commit=self.c1)[0], 200)

    def test_live_only_ops_are_gone(self):
        for op, q in (("changes", {"scope": "wip"}), ("tree", {}), ("file", {"path": "a.txt"}),
                      ("diff", {"scope": "wip", "path": "a.txt"})):
            status, b = call(op, self.c, repo=".", **q)
            self.assertEqual((status, b["error"]), (404, "gone"), op)

    def test_no_branch_left(self):
        c = ctx(self.main, self.wt, refs=["nope", "-x", None])
        self.assertEqual(call("info", c)[1]["repos"], [])
        self.assertEqual(call("log", c, repo=".")[0], 404)


class Chat(unittest.TestCase):
    def test_folder_that_is_not_a_repo_does_not_climb_up(self):
        main, wt = project("chat")
        room = wt / "notes"
        room.mkdir()
        c = ctx(main, room)
        self.assertEqual(call("info", c)[1]["repos"], [])
        self.assertEqual(call("tree", c, repo=".")[0], 404)


@contextmanager
def fake_git(body: str):
    """PATH 앞에 끼우는 git — body(sh)를 거친 뒤 진짜 git. 부른 인자는 log 에 남는다."""
    box = Path(tempfile.mkdtemp(dir=str(HOME)))
    log = box / "log"
    log.write_text("")
    script = box / "git"
    script.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n{body}\nexec "{shutil.which("git")}" "$@"\n')
    script.chmod(0o755)
    old = os.environ["PATH"]
    os.environ["PATH"] = f"{box}{os.pathsep}{old}"
    try:
        yield log
    finally:
        os.environ["PATH"] = old


def refreshes(log: Path) -> int:
    return sum("update-index" in ln for ln in log.read_text().splitlines())


class IndexCache(unittest.TestCase):
    """index 사본을 레포별로 남긴다 — 낡은 stat 을 요청마다 다시 읽지 않게. 원본은 그대로."""

    def test_copy_is_kept_until_the_original_changes(self):
        main, wt = project("cached")
        c = ctx(main, wt)
        index = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        before = index.read_bytes()
        with fake_git("") as log:
            for _ in range(3):
                self.assertEqual(call("changes", c, repo=".", scope="wip")[0], 200)
            self.assertEqual(refreshes(log), 1)
            self.assertEqual(index.read_bytes(), before)
            put(wt, "added.txt", "n\n")
            git(wt, "add", "added.txt")
            self.assertIn("added.txt", by_path(call("changes", c, repo=".", scope="wip")[1]))
            self.assertEqual(refreshes(log), 2)
        root = HOME / "cache" / "code-index"
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        for d in root.iterdir():
            self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)

    def test_slow_refresh_finishes_behind_one_per_repo(self):
        main, wt = project("slow")
        c = ctx(main, wt)
        with fake_git('case "$*" in *update-index*) sleep 2;; esac') as log, patch.object(mc, "TOTAL_TIMEOUT", 0.8):
            for _ in range(2):
                self.assertEqual(call("changes", c, repo=".", scope="wip")[0], 504)
            time.sleep(2.5)
            self.assertEqual(call("changes", c, repo=".", scope="wip")[0], 200)
            self.assertEqual(refreshes(log), 1)

    def test_info_answers_other_repos_when_one_is_late(self):
        main, wt = project("late")
        put(wt, "a.txt", "x\n")
        with fake_git('case "$*" in */api*" diff "*) sleep 5;; esac'), patch.object(mc, "TOTAL_TIMEOUT", 3.0):
            status, b = call("info", ctx(main, wt))
        self.assertEqual(status, 200, b)
        self.assertEqual({r["name"]: r["dirty"] for r in b["repos"]}, {".": 1, "api": None})


class OddNames(unittest.TestCase):
    """check-ignore 가 경로를 pathspec 으로 읽는 것."""

    def test_folder_replaced_by_symlink(self):
        main, wt = project("linked")
        put(wt, "other/keep.txt")
        commit(wt, "넣음")
        shutil.rmtree(wt / "src")
        (wt / "src").symlink_to("other")
        c = ctx(main, wt)
        for op, q in (("info", {}), ("changes", {"repo": ".", "scope": "wip"}), ("tree", {"repo": "."})):
            status, b = call(op, c, **q)
            self.assertEqual(status, 200, (op, b))
        self.assertEqual(by_path(call("changes", c, repo=".", scope="wip")[1])["src/app.py"]["status"], "D")

    def test_folder_replaced_by_another_repo(self):
        main, wt = project("nested")
        shutil.rmtree(wt / "src")
        commit(wt, "지움")
        (wt / "src").mkdir()
        subprocess.run(["git", "init", "-q", str(wt / "src")], check=True)
        put(wt / "src", "in.txt", "x")
        subprocess.run(["git", "-C", str(wt / "src"), "add", "in.txt"], check=True)
        subprocess.run(["git", "-C", str(wt / "src"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"], check=True)
        subprocess.run(["git", "-C", str(wt), "-c", "advice.addEmbeddedRepo=false", "add", "src"], check=True)   # gitlink
        c = ctx(main, wt)
        for op, q in (("info", {}), ("changes", {"repo": ".", "scope": "branch"}), ("tree", {"repo": "."})):
            status, b = call(op, c, **q)
            self.assertEqual(status, 200, (op, b))

    def test_magic_looking_file_names(self):
        main, wt = project("magic")
        for n in (":(x", ":!y"):
            put(wt, n, "hi\n")
        c = ctx(main, wt)
        for op, q in (("info", {}), ("changes", {"repo": ".", "scope": "wip"}), ("tree", {"repo": "."})):
            self.assertEqual(call(op, c, **q)[0], 200, op)
        for n in (":(x", ":!y"):
            self.assertEqual(call("file", c, repo=".", path=n)[1].get("lines"), ["hi"], n)

    def test_ignore_rule_starting_with_colon(self):
        main, wt = project("colon")
        put(wt, ".gitignore", "/:private.txt\n")
        put(wt, ":private.txt", SECRET)
        c = ctx(main, wt)
        status, b = call("file", c, repo=".", path=":private.txt")
        self.assertEqual(status, 404, b)
        self.assertNotIn(":private.txt", by_path(call("changes", c, repo=".", scope="wip")[1]))


class ReviewMinor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("minor")
        cls.c = ctx(cls.main, cls.wt)

    def test_file_on_folder_and_odd_from_are_400(self):
        self.assertEqual(call("file", self.c, repo=".", path="src")[0], 400)
        self.assertEqual(call("file", self.c, repo=".", path="a.txt", **{"from": "²"})[0], 400)

    def test_new_file_diff_keeps_the_secret_mark(self):
        put(self.wt, "n.txt", SECRET)
        real = mc._resolve
        with patch.object(mc, "_resolve", lambda repo, path: (real(repo, path)[0], True)):
            b = call("diff", self.c, repo=".", scope="wip", path="n.txt")[1]
        self.assertEqual((b.get("hidden"), b["lines"]), (True, []))

    def test_swapped_middle_folder_is_not_followed(self):
        top = Path(os.path.realpath(str(self.wt)))
        outside = HOME / "swap-outside"
        put(outside, "f", SECRET)
        (top / "mid").symlink_to(outside)
        with self.assertRaises(mc.Refused):
            mc._read(top, top / "mid" / "f")
        (top / "mid").unlink()

    def test_symlinks_to_ignored_or_outside(self):
        put(self.wt, "ignored.txt", "x\n")
        put(self.wt, "build/out.txt")
        (self.wt / "to-ign").symlink_to("ignored.txt")
        (self.wt / "to-build").symlink_to("build")
        (self.wt / "to-out").symlink_to("/etc/hosts")
        names = [e["name"] for e in call("tree", self.c, repo=".")[1]["entries"]]
        self.assertNotIn("to-ign", names)
        self.assertNotIn("to-build", names)
        status, b = call("diff", self.c, repo=".", scope="wip", path="to-out")
        self.assertEqual(status, 400, b)
        self.assertNotIn("/etc", json.dumps(b))

    def test_no_default_branch_no_base_mark(self):
        main, wt = project("nobase")
        git(main, "branch", "-m", "trunk")
        rows = call("log", ctx(main, wt), repo=".")[1]["commits"]
        self.assertEqual([r for r in rows if r.get("base")], [])

    def test_more_on_commit_and_tree_and_known_files_first(self):
        main, wt = project("more")
        for i in range(501):
            put(wt, f"f/{i:04}.txt")
        h = commit(wt, "많음")
        c = ctx(main, wt)
        b = call("commit", c, repo=".", commit=h)[1]
        self.assertEqual((len(b["files"]), b["more"]), (500, True))
        self.assertFalse(call("tree", c, repo=".")[1]["more"])
        with patch.object(mc, "MAX_ENTRIES", 10):
            t = call("tree", c, repo=".", path="f")[1]
        self.assertEqual((len(t["entries"]), t["more"]), (10, True))
        for i in range(501):
            put(wt, f"0new/{i:04}.txt")
        put(wt, "src/app.py", "print(3)\n")
        files = call("changes", c, repo=".", scope="wip")[1]["files"]
        self.assertEqual((files[0]["path"], files[1]["status"]), ("src/app.py", "U"))

    def test_blank_context_line_survives_suppress_setting(self):
        main, wt = project("blank")
        put(wt, "b.txt", "a\n\nb\n")
        commit(wt, "b")
        put(wt, "b.txt", "a\n\nc\n")
        git(wt, "config", "diff.suppressBlankEmpty", "true")
        lines = call("diff", ctx(main, wt), repo=".", scope="wip", path="b.txt")[1]["lines"]
        self.assertIn({"t": " ", "a": 2, "b": 2, "s": ""}, lines)


def story_input(**over) -> dict:
    return {"repo": ".", "summary": "요약 한 줄", "groups": [
        {"title": "꼭 볼 것", "text": "글", "must": True, "watch": "여기", "files": ["a.txt", ".env"],
         "changes": [{"before": "two", "after": "TWO"}, {"after": "새것"}]}], **over}


class Story(unittest.TestCase):
    """방이 쓴 설명 — `marina code story` 로 남기고 changes 답에 싣는다."""

    @classmethod
    def setUpClass(cls):
        cls.main, cls.wt = project("story")
        put(cls.wt, "a.txt", "one\nTWO\n")
        cls.c1 = commit(cls.wt, "작업", at="2026-02-01T00:00:00+09:00")
        cls.sd = HOME / "st-story"
        cls.sd.mkdir()
        cls.rooms(("story", cls.wt, cls.sd))
        cls.c = ctx(cls.main, cls.wt, state=str(cls.sd), since="2026-01-15T00:00:00+09:00")
        cls.file = cls.sd / "code-story.json"

    @staticmethod
    def rooms(*rows) -> None:
        (HOME / "sessions.json").write_text(json.dumps({"sessions": [
            {"project": p, "task": "room", "root": str(root), "stateDir": str(sd)} for p, root, sd in rows]}))

    def setUp(self):
        self.file.unlink(missing_ok=True)

    def write(self, data, arg: str = "-", sdir=None) -> "subprocess.CompletedProcess[str]":
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        if arg != "-":
            Path(arg).write_text(text, encoding="utf-8")
            text = ""
        return subprocess.run([os.environ["MARINA_BIN"], "code", "story", arg], input=text, capture_output=True,
                              encoding="utf-8", timeout=60, env={**os.environ, "DISCORD_STATE_DIR": str(sdir or self.sd)})

    def story(self, scope: str = "branch", c: "dict | None" = None, repo: str = "."):
        status, body = call("changes", c or self.c, repo=repo, scope=scope)
        self.assertEqual(status, 200)
        return body["story"]

    def test_saved_story_comes_with_changes(self):
        out = self.write(story_input())
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        got = self.story()
        self.assertEqual({k: got[k] for k in ("repo", "summary", "groups")}, story_input())
        self.assertEqual((got["head"], got["behind"]), (self.c1, 0))
        self.assertNotIn("dirty", got)
        self.assertRegex(got["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual(self.story("card")["head"], self.c1)
        self.assertIsNone(self.story("wip"))
        self.assertEqual(sorted(p.name for p in self.sd.iterdir() if p.name.startswith("code-story")),
                         ["code-story.json", "code-story.lock"])
        self.assertEqual(git(self.wt, "status", "--porcelain"), "")

    def test_one_per_repo_and_a_new_one_replaces(self):
        path = str(HOME / "s.json")
        self.assertEqual(self.write(story_input(), path).returncode, 0)
        put(self.wt / "api", "server.py", "s = 2\n")
        try:
            api = story_input(repo="api", summary="api 쪽",
                              groups=[{"title": "t", "text": "x", "must": False, "files": ["server.py"]}])
            self.assertEqual(self.write(api).returncode, 0)
            self.assertEqual(self.write(story_input(summary="새 요약"), path).returncode, 0)
            self.assertEqual(self.story()["summary"], "새 요약")
            self.assertEqual(self.story(repo="api")["summary"], "api 쪽")
        finally:
            git(self.wt / "api", "checkout", "-q", "server.py")

    def test_behind_and_not_an_ancestor(self):
        main, wt = project("story-behind")
        sd = HOME / "st-behind"
        sd.mkdir()
        self.rooms(("story", self.wt, self.sd), ("story-behind", wt, sd))
        put(wt, "a.txt", "1\n")
        commit(wt, "하나")
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)
        c = ctx(main, wt, state=str(sd))
        for n in "23":
            put(wt, "a.txt", n + "\n")
            commit(wt, n)
        self.assertEqual(self.story(c=c)["behind"], 2)
        git(wt, "reset", "-q", "--hard", "HEAD~3")
        put(wt, "a.txt", "other\n")
        commit(wt, "다른 줄기")
        self.assertIsNone(self.story(c=c))

    def room(self, name: str) -> "tuple[Path, Path, Path]":
        """방 하나 더 — (main, 방 폴더, 상태 폴더)."""
        main, wt = project(name)
        sd = HOME / ("st-" + name)
        sd.mkdir()
        self.rooms(("story", self.wt, self.sd), (name, wt, sd))
        return main, wt, sd

    def test_told_files_stay_when_the_list_is_cut(self):
        main, wt, sd = self.room("story-many")
        for i in range(501):
            put(wt, f"a/{i:03}.txt", "x\n")
        put(wt, "zz.txt", "끝\n")
        data = story_input(groups=[{"title": "t", "text": "x", "must": True, "files": ["zz.txt"]}])
        self.assertEqual(self.write(data, sdir=sd).returncode, 0)
        body = call("changes", ctx(main, wt, state=str(sd)), repo=".", scope="wip")[1]
        self.assertEqual((len(body["files"]), body["more"]), (500, True))
        self.assertEqual((body["files"][0]["path"], body["files"][0]["add"]), ("zz.txt", 1))

    def test_story_of_an_earlier_session_is_not_this_one(self):
        main, wt, sd = self.room("story-session")
        put(wt, "a.txt", "1\n")
        commit(wt, "지난 일", at="2026-02-01T00:00:00+09:00")
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)
        later = datetime.datetime.now().astimezone() + datetime.timedelta(hours=1)
        put(wt, "a.txt", "2\n")
        commit(wt, "새 일", at=(later + datetime.timedelta(hours=1)).isoformat(timespec="seconds"))
        c = ctx(main, wt, state=str(sd), since=later.isoformat(timespec="seconds"))
        self.assertIsNone(self.story("card", c=c))
        self.assertIsNotNone(self.story("branch", c=c))

    def test_story_of_merged_work_is_gone(self):
        main, wt, sd = self.room("story-merged")
        put(wt, "a.txt", "1\n")
        commit(wt, "하나")
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)
        put(wt, "a.txt", "2\n")
        commit(wt, "둘")
        git(main, "merge", "-q", "--no-ff", "-m", "합침", "feat")
        put(wt, "a.txt", "3\n")
        commit(wt, "새 일")
        self.assertIsNone(self.story("branch", c=ctx(main, wt, state=str(sd))))

    def test_story_of_the_very_commit_that_was_merged_is_gone(self):
        main, wt, sd = self.room("story-merged-tip")
        c = ctx(main, wt, state=str(sd))
        put(wt, "a.txt", "1\n")
        commit(wt, "하나")
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)
        self.assertIsNotNone(self.story("branch", c=c))
        put(wt, "memo.txt", "상관없는 새 파일\n")               # 있어도 설명은 커밋한 일의 것이다
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)
        git(main, "merge", "-q", "--no-ff", "-m", "합침", "feat")
        put(wt, "a.txt", "2\n")
        self.assertIsNone(self.story("branch", c=c))
        self.assertIsNone(self.story("wip", c=c))

    def test_story_written_without_a_commit(self):
        main, wt, sd = self.room("story-dirty")
        put(wt, "a.txt", "1\n")
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)
        c = ctx(main, wt, state=str(sd), since="2026-01-15T00:00:00+09:00")
        self.assertEqual(self.story("wip", c=c)["behind"], 0)
        self.assertIsNotNone(self.story("branch", c=c))
        self.assertIsNone(self.story("card", c=c))             # 커밋이 없으면 이번 일의 변경도 없다
        commit(wt, "시켜서 커밋")
        self.assertIsNone(self.story("wip", c=c))
        self.assertIsNotNone(self.story("card", c=c))
        put(wt, "a.txt", "2\n")                               # 다음 일의 저장 전 — 설명은 그 앞 것
        self.assertIsNone(self.story("wip", c=c))

    def test_no_story_when_none_of_its_files_changed_or_it_was_saved_clean(self):
        main, wt, sd = self.room("story-files")
        c = ctx(main, wt, state=str(sd))
        put(wt, "src/app.py", "print(2)\n")
        commit(wt, "다른 파일")
        self.assertEqual(self.write(story_input(), sdir=sd).returncode, 0)     # a.txt·.env 만 적힌 설명
        self.assertIsNone(self.story("branch", c=c))
        put(wt, "a.txt", "1\n")
        self.assertIsNone(self.story("wip", c=c))              # 남길 때 저장 전 변경이 없었다
        self.assertIsNotNone(self.story("branch", c=c))

    def test_oversized_file_on_disk_is_null(self):
        self.assertEqual(self.write(story_input()).returncode, 0)
        good = json.loads(self.file.read_text())["."]
        big = {**good, "groups": [{"title": "t", "text": "x", "must": False,
                                   "files": ["a.txt"] + ["f" * 300 + str(i) for i in range(120)]}]}
        self.file.write_text(json.dumps({".": big}))
        self.assertIsNone(self.story())
        self.file.write_text(json.dumps({".": good, "pad": "x" * (3 * 1024 * 1024)}))
        self.assertIsNone(self.story())

    def test_wrong_input_says_what_and_saves_nothing(self):
        def group(**over):
            return {"title": "t", "text": "x", "must": False, "files": [], **over}
        cases = {
            "하나는": story_input(groups=[]),
            "JSON": "{", "객체": [1], "summary": story_input(summary=3), "400": story_input(summary="가" * 401),
            "제어": story_input(summary="a\u001b[31m"), "8개": story_input(groups=[group()] * 9),
            "must": story_input(groups=[group(must="yes")]), "files": story_input(groups=[group(files=["/etc/passwd"])]),
            "text": story_input(groups=[{"title": "t", "must": True, "files": []}]),
            "after": story_input(groups=[group(changes=[{"before": "b"}])]),
            "wach": story_input(groups=[group(wach="오타")]), "레포": story_input(repo="nope"),
            "32KB": story_input(groups=[group(files=["f" * 300 + str(i) for i in range(120)])]),
        }
        for word, data in cases.items():
            out = self.write(data)
            self.assertEqual(out.returncode, 1, word)
            self.assertIn(word, out.stderr)
            self.assertEqual(len(out.stderr.strip().splitlines()), 1, out.stderr)
            self.assertFalse(self.file.exists(), word)
        out = self.write(story_input(), sdir=HOME / "no-room")
        self.assertEqual((out.returncode, "방" in out.stderr), (1, True), out.stderr)

    def test_path_outside_the_change_only_warns(self):
        out = self.write(story_input(groups=[{"title": "t", "text": "x", "must": False, "files": ["a.txt", "a.tx"]}]))
        self.assertEqual(out.returncode, 0, out.stderr)
        warn = [ln for ln in out.stderr.splitlines() if "a.tx" in ln]
        self.assertEqual(len(warn), 1, out.stderr)
        self.assertNotIn("a.txt", warn[0])
        self.assertTrue(self.file.exists())

    def test_missing_or_broken_file_is_null_and_changes_still_answer(self):
        self.assertIsNone(self.story())
        other = HOME / "other-story.json"
        self.assertEqual(self.write(story_input()).returncode, 0)
        good = json.loads(self.file.read_text())
        bad_head = {".": {**good["."], "head": "--all"}}
        ctrl = {".": {**good["."], "summary": "\u0007"}}
        for text in ("{", "[]", '{".": 1}', json.dumps(bad_head), json.dumps(ctrl)):
            self.file.write_text(text)
            self.assertIsNone(self.story(), text)
        self.file.unlink()
        other.write_text(json.dumps(good))
        self.file.symlink_to(other)
        self.assertIsNone(self.story())
        self.file.unlink()
        self.assertIsNone(self.story(c=ctx(self.main, self.wt)))       # 상태 폴더를 모르는 요청


class LogCounts(unittest.TestCase):
    """log 의 커밋 크기."""

    def test_sizes_match_the_commit_view(self):
        main, wt = project("sizes")
        put(wt, "a.txt", "one\nTWO\nthree\nfour\n")
        put(wt, "bin", "\0\1")
        put(wt, ".env", "A=1\n")
        git(wt, "add", "-f", ".env")
        git(wt, "mv", "old name.txt", "moved.txt")
        commit(wt, "섞은 것")
        git(wt, "commit", "-qm", "빈 것", "--allow-empty")
        git(wt, "checkout", "-q", "-b", "side", "HEAD~1")
        put(wt, "side.txt", "s\n")
        commit(wt, "옆")
        git(wt, "checkout", "-q", "feat")
        git(wt, "merge", "-q", "--no-ff", "-m", "합침", "side")
        c = ctx(main, wt)
        rows = call("log", c, repo=".")[1]["commits"]
        got = {r["subject"]: (r["add"], r["del"], r["files"]) for r in rows}
        self.assertEqual(got["섞은 것"], (2, 1, 4))
        self.assertEqual(got["빈 것"], (0, 0, 0))
        self.assertEqual(got["합침"], (1, 0, 1))
        self.assertEqual(got["처음"][2], 4)
        for r in rows:
            seen = call("commit", c, repo=".", commit=r["hash"])[1]["files"]
            self.assertEqual((r["add"], r["del"], r["files"]),
                             (sum(f["add"] or 0 for f in seen), sum(f["del"] or 0 for f in seen), len(seen)), r["subject"])

    def test_slow_count_still_lists_commits(self):
        main, wt = project("slowcount")
        put(wt, "a.txt", "x\n")
        commit(wt, "일")
        with fake_git('case "$*" in *numstat*) sleep 3;; esac'), patch.object(mc, "TOTAL_TIMEOUT", 1.5):
            status, b = call("log", ctx(main, wt), repo=".")
        self.assertEqual(status, 200, b)
        for cut in ("1\\t", "\\0011234567\\0001\\t1\\t\\000"):        # 잘린 출력
            with fake_git(f'case "$*" in *numstat*) printf "{cut}"; exit 0;; esac'):
                got = call("log", ctx(main, wt), repo=".")
            self.assertEqual((got[0], got[1]["commits"][0]["add"]), (200, None), cut)
        self.assertEqual([(r["subject"], r["add"], r["del"], r["files"]) for r in b["commits"]],
                         [("일", None, None, None), ("처음", None, None, None)])


if __name__ == "__main__":
    unittest.main()
