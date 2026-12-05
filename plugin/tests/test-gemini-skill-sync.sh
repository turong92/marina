#!/usr/bin/env bash
# agy 플러그인(plugin-gemini)은 바깥을 가리키는 심볼릭 링크를 설치하지 못한다(agy 1.5.22: "symlink … points outside").
# 그래서 클로드 플러그인 스킬을 복사해 싣는다 — 정본은 plugin/skills, 복사본이 어긋나면 여기서 깨진다(형 2026-12-05 SSOT).
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
fail=0
links=$(find "$ROOT/plugin-gemini" -type l)
[ -z "$links" ] || { echo "FAIL: plugin-gemini 안 심볼릭 링크는 agy 가 설치 못 한다: $links"; fail=1; }
shopt -s nullglob
for d in "$ROOT"/plugin-gemini/skills/*/; do
  name=$(basename "$d")
  src="$ROOT/plugin/skills/$name"
  if [ ! -d "$src" ]; then echo "FAIL: plugin-gemini/skills/$name 의 정본 plugin/skills/$name 없음"; fail=1; continue; fi
  if ! diff -r "$src" "$d" >/dev/null; then
    echo "FAIL: plugin-gemini/skills/$name 이 정본과 다르다 — cp -R plugin/skills/$name/. plugin-gemini/skills/$name/"; fail=1
  fi
done
[ -f "$ROOT/plugin-gemini/skills/dev-server/SKILL.md" ] || { echo "FAIL: 제미나이에 dev-server 스킬 없음"; fail=1; }
[ "$fail" = 0 ] || exit 1
echo "PASS test-gemini-skill-sync"
