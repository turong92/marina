#!/usr/bin/env python3
"""시험 파일 개수가 budget.json 상한을 넘으면 실패한다 (python3.9 호환, 표준 라이브러리만).

  check.py                    작업 트리 파일 기준으로 넘었는지만 본다(넘으면 종료 코드 1) — CI
  check.py --index            git 인덱스(추적·스테이징된 파일) 기준 — pre-commit 훅
  check.py --ratchet          넘지 않았고 줄었으면 상한을 지금 개수로 내려 budget.json 에 쓴다
  check.py --staged-has-tests 이번 커밋에 시험 파일이 들었는지만 묻는다(들었으면 0, 아니면 1)

세는 대상(TEST_RE): plugin*/tests/test-*.sh — lib/·run-affected.sh·*-harness.js 같은 보조 파일은 시험이 아니다.
대상 정의는 여기 한 곳뿐이다(훅도 이 스크립트에 묻는다). 상한을 올리는 자동 경로는 없다 — 올리려면 사람이 budget.json 을 직접 고친다(형 승인).
테스트용: --root <레포루트> --budget <budget.json>
"""
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CATEGORY = "plugin-shell"
TEST_RE = re.compile(r"^plugin[^/]*/tests/test-[^/]*\.sh$")


def arg(name, default):
    argv = sys.argv[1:]
    return Path(argv[argv.index(name) + 1]) if name in argv else default


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.split("\n")


def test_files(root, index):
    if index:
        names = git(root, "ls-files")
    else:
        names = [p.relative_to(root).as_posix() for p in root.glob("plugin*/tests/*")]
    return [n for n in names if TEST_RE.match(n)]


def staged_has_tests(root):
    names = git(root, "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=ACMDR")
    return any(TEST_RE.match(n) for n in names)


def main():
    root = arg("--root", HERE.parent.parent)
    flags = sys.argv[1:]
    if "--staged-has-tests" in flags:
        return 0 if staged_has_tests(root) else 1

    budget_path = arg("--budget", HERE / "budget.json")
    budget = json.loads(budget_path.read_text(encoding="utf-8"))
    now, cap = len(test_files(root, "--index" in flags)), budget[CATEGORY]

    if now > cap:
        print(f"시험 개수가 상한을 넘었다: {CATEGORY} {now} 개 (상한 {cap}, {now - cap} 개 초과) — plugin*/tests/test-*.sh", file=sys.stderr)
        print(
            "새 시험을 넣으려면 기존 시험 파일에 합치거나, 같은 수만큼 덜 중요한 시험 파일을 지워라.\n"
            "상한 올리기는 형 승인(scripts/test-budget/budget.json 은 형이 시킬 때만 손으로 올린다).",
            file=sys.stderr,
        )
        return 1

    if "--ratchet" in flags:
        if now < cap:
            print(f"상한 내림: {CATEGORY} {cap} -> {now}")
            budget[CATEGORY] = now
            budget_path.write_text(json.dumps(budget, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        print(f"시험 개수 상한 안: {CATEGORY} {now}/{cap}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
