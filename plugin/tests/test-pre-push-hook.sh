#!/usr/bin/env bash
# .githooks/pre-push — 파이썬 스크립트가 바뀐 push 만 3.9 검사를 돌리고, 실패하면 push 를 막는다.
# 실제 검사(test-py39-compat.sh)는 가짜로 바꿔 끼운 임시 레포에서 본다(빠르고 실 레포를 안 건드린다).
set -euo pipefail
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
