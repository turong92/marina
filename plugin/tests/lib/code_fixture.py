"""test-git-graph 의 코드 보기 부분이 쓰는 임시 프로젝트 — 루트 레포 + 서브레포(api) + 방 워크트리(브랜치 feat)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

HOME = Path(os.environ["MARINA_HOME"]).resolve()
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "형", "GIT_AUTHOR_EMAIL": "a@example.com",
       "GIT_COMMITTER_NAME": "형", "GIT_COMMITTER_EMAIL": "a@example.com"}


def git(cwd: Path, *args: str, at: str = "") -> str:
    env = {**ENV, "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at} if at else ENV
    return subprocess.run(["git", "-C", str(cwd), *args], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def put(base: Path, rel: str, text: str = "x\n") -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))
    return p


def commit(cwd: Path, msg: str, at: str = "") -> str:
    git(cwd, "add", "-A")
    git(cwd, "commit", "-qm", msg, at=at)
    return git(cwd, "rev-parse", "HEAD")


def project(name: str) -> "tuple[Path, Path]":
    """(main, 방 워크트리). main 에는 첫 커밋, 방은 브랜치 feat."""
    main = HOME / name
    main.mkdir(parents=True)
    git(main, "init", "-q", "-b", "main")
    put(main, ".gitignore", ".claude/\napi/\nignored.txt\nbuild/\n.env\n")
    put(main, "a.txt", "one\ntwo\nthree\n")
    put(main, "src/app.py", "print(1)\n")
    put(main, "old name.txt", "".join(f"line {i}\n" for i in range(20)))
    commit(main, "처음", at="2026-01-01T00:00:00+09:00")
    api = main / "api"
    api.mkdir()
    git(api, "init", "-q", "-b", "main")
    put(api, "server.py", "s = 1\n")
    commit(api, "api 처음", at="2026-01-01T00:00:00+09:00")
    wt = main / ".claude" / "worktrees" / "room"
    git(main, "worktree", "add", "-q", "-b", "feat", str(wt))
    git(api, "worktree", "add", "-q", "-b", "feat", str(wt / "api"))
    registry = HOME / "projects.json"
    data = json.loads(registry.read_text()) if registry.exists() else {"projects": []}
    data["projects"].append({"id": name, "root": str(main), "subrepos": ["api"],
                             "worktreeGlobs": [".claude/worktrees/*"]})
    registry.write_text(json.dumps(data))
    return main, wt
