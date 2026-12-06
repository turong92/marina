#!/usr/bin/env bash
# .githooks 두 장치를 함께 본다(시험 수 상한을 아끼려고 한 파일).
#  1) 시험 개수 상한(scripts/test-budget/check.py + pre-commit) — 넘으면 실패, --ratchet 은 줄었을 때만 내림, 훅은 인덱스 기준·줄었을 때만 budget.json add
#  2) pre-push — 파이썬 스크립트가 바뀐 push 만 3.9 검사를 돌리고 실패하면 막는다
# 임시 루트·임시 git 레포에서만 돈다(실 레포 개수·인덱스는 건드리지 않는다).
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
. "$HERE/lib/harness.sh"
REPO="$HERE/../.."
CHECK="$REPO/scripts/test-budget/check.py"

fake="$MARINA_HOME/fake-repo"
mkdir -p "$fake/plugin/tests"
touch "$fake/plugin/tests/test-a.sh" "$fake/plugin/tests/test-b.sh"
printf '{\n  "plugin-shell": 2\n}\n' > "$fake/budget.json"
run() { python3 "$CHECK" --root "$fake" --budget "$fake/budget.json" "$@"; }

# 1) 상한 안이면 통과
run >/dev/null || { echo "FAIL: 개수=상한인데 실패"; exit 1; }

# 2) 하나 늘면 실패 + 안내 문구, 상한 파일은 그대로
touch "$fake/plugin/tests/test-c.sh"
if out="$(run --ratchet 2>&1)"; then echo "FAIL: 상한을 넘었는데 통과"; exit 1; fi
echo "$out" | grep -q '1 개 초과' || { echo "FAIL: 초과 안내 없음: $out"; exit 1; }
grep -q '"plugin-shell": 2$' "$fake/budget.json" || { echo "FAIL: 넘었는데 상한이 바뀜"; exit 1; }

# 3) 하나로 줄면 --ratchet 이 상한을 내리고, 검사만 할 땐 안 내린다
rm "$fake/plugin/tests/test-b.sh" "$fake/plugin/tests/test-c.sh"
run >/dev/null
grep -q '"plugin-shell": 2$' "$fake/budget.json" || { echo "FAIL: --ratchet 없이 상한이 바뀜"; exit 1; }
run --ratchet >/dev/null
grep -q '"plugin-shell": 1$' "$fake/budget.json" || { echo "FAIL: --ratchet 이 상한을 못 내림"; exit 1; }

# 4) pre-commit 훅 — 임시 git 레포(check.py·훅은 실물 복사)
g="$MARINA_HOME/hook-repo"
mkdir -p "$g/scripts/test-budget" "$g/.githooks" "$g/plugin/tests"
cp "$CHECK" "$g/scripts/test-budget/check.py"
cp "$REPO/.githooks/pre-commit" "$g/.githooks/pre-commit"
printf '{\n  "plugin-shell": 2\n}\n' > "$g/scripts/test-budget/budget.json"
touch "$g/plugin/tests/test-a.sh" "$g/plugin/tests/test-b.sh"
G() { git -C "$g" "$@"; }
G init -q; G config user.email t@t; G config user.name t
G add -A; G commit -q --no-verify -m init
G config core.hooksPath .githooks
last_files() { G show --name-only --format= HEAD; }

# 4a) 시험 아닌 커밋은 건너뛴다 — 상한이 내려갈 상황이어도 budget.json 을 안 건드린다
rm "$g/plugin/tests/test-b.sh"; echo x > "$g/README"
G add README; G commit -q -m docs   # test-b 삭제는 스테이징하지 않았다
last_files | grep -qx 'scripts/test-budget/budget.json' && { echo "FAIL: 시험 없는 커밋에 budget.json"; exit 1; }
grep -q '"plugin-shell": 2$' "$g/scripts/test-budget/budget.json" || { echo "FAIL: 시험 없는 커밋에 상한이 바뀜"; exit 1; }

# 4b) 추적 안 된 시험 파일은 세지 않고, 안 줄었으면 budget.json 을 add 하지 않는다
touch "$g/plugin/tests/test-u.sh"      # untracked
echo y >> "$g/plugin/tests/test-a.sh"
G add plugin/tests/test-a.sh; G commit -q -m "edit a"
last_files | grep -qx 'scripts/test-budget/budget.json' && { echo "FAIL: 안 줄었는데 budget.json add"; exit 1; }

# 4c) 인덱스 기준 — test-b 삭제를 스테이징하면 (작업 트리엔 untracked u 가 있어도) 1개로 세어 상한을 내리고 같이 커밋
G rm -q --cached plugin/tests/test-b.sh
G commit -q -m "drop b"
grep -q '"plugin-shell": 1$' "$g/scripts/test-budget/budget.json" || { echo "FAIL: 훅이 상한을 못 내림"; exit 1; }
last_files | grep -qx 'scripts/test-budget/budget.json' || { echo "FAIL: 내린 budget.json 이 커밋에 없음"; exit 1; }

# 4d) 상한(1)을 넘기는 시험 추가는 커밋이 막힌다
G add plugin/tests/test-u.sh
if G commit -q -m "add u" 2>/dev/null; then echo "FAIL: 상한 초과 커밋이 통과"; exit 1; fi

echo "PASS: test-budget"

# ── 2) pre-push ──
(
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
HOOK="$HERE/../../.githooks/pre-push"
T="$(mktemp -d)"; trap 'rm -rf "${T:?}"' EXIT
fail() { echo "FAIL: $*"; exit 1; }
zero=0000000000000000000000000000000000000000

cd "$T"
git init -q -b main r && cd r
git config user.email t@t; git config user.name t
mkdir -p plugin/scripts plugin/tests docs
printf 'x = 1\n' > plugin/scripts/a.py
# 가짜 검사: ran 표시를 남기고, fail 표시가 있으면 실패
printf '#!/usr/bin/env bash\ntouch "%s/ran"\n[ -e "%s/fail" ] && { echo boom; exit 1; }\necho "PASS fake"\n' "$T" "$T" > plugin/tests/test-py39-compat.sh
git add -A && git commit -qm base
base="$(git rev-parse HEAD)"

push() { printf 'refs/heads/main %s refs/heads/main %s\n' "$1" "$2" | bash "$HOOK" >/dev/null 2>&1; }

# 1) 문서만 바뀜 → 검사 안 돌고 통과
echo hi > docs/x.md; git add -A; git commit -qm doc
rm -f "$T/ran"; push "$(git rev-parse HEAD)" "$base" || fail "문서만 바뀐 push 가 막혔다"
[ ! -e "$T/ran" ] || fail "문서만 바뀌었는데 검사를 돌렸다"

# 2) 스크립트 바뀜 + 검사 통과 → 통과
doc="$(git rev-parse HEAD)"
printf 'x = 2\n' > plugin/scripts/a.py; git add -A; git commit -qm py
rm -f "$T/ran"; push "$(git rev-parse HEAD)" "$doc" || fail "검사 통과인데 막혔다"
[ -e "$T/ran" ] || fail "스크립트가 바뀌었는데 검사를 안 돌렸다"

# 3) 스크립트 바뀜 + 검사 실패 → 막음
touch "$T/fail"
if push "$(git rev-parse HEAD)" "$doc"; then fail "검사 실패인데 push 를 통과시켰다"; fi
rm -f "$T/fail"

# 4) 지우는 push 는 그냥 통과
push "$zero" "$base" || fail "브랜치 삭제 push 가 막혔다"

echo "PASS test-pre-push-hook"
)
