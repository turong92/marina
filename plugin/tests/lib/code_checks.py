"""marina_code 읽기 함수 — 약속: 2026-12-23-modori-code-view-contract.md."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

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
                self.assertEqual(status, 200, (scope, f, d))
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


if __name__ == "__main__":
    unittest.main()
