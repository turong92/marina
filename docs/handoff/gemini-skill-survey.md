# 제미나이가 모를 절차 — 방 설문 답 (2026-12-05)

## pixel-game/slot-board-reference
1. 회사 GPU 점유 전후 확인 — `BWSSH_PROJECT=crabs ssh office-alpha` 로 nvidia-smi 메모리·`curl localhost:8191`(200)·:8190 응답·ps 로 :8197 프로세스 0 을 작업 전·후 비교(llama-server·8191·8190 은 안 건드림)
2. 형 지시 원문 기록 — `<레포>/docs/handoff/owner-decisions.md` 에 '날짜 · 원문 · 상태', 압축·재시작 뒤 먼저 읽고 끝 보고 전 대조
3. 영상 구간 뜯어 보기 — `yt-dlp --download-sections '*1:43-2:02'` → ffmpeg crop+tile 시트, 픽셀 차이로 바뀐 장만, 유지 시간(ms)
4. 결과물 직접 보고 보내기 — 서브에이전트 보고만 믿지 않고 PNG 직접 열어 흠까지 적고 GIF(loop=0)+시트 첨부
5. 폰 임시 링크 — `python3 -m http.server <포트> --bind 127.0.0.1` + `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:<포트>` → trycloudflare 주소

## ovation/a2-1-plan-execution
1. 웹 반영 확인 — `marina stop web && marina start web` 후 `curl -s <주소>/src/<파일> | grep <새코드>` 로 vite 가 새 소스 내는지
2. Aside 캡처 — `aside repl --account u2 "…console.log('IMG:이름:'+buf.toString('base64'))"` → IMG 줄 `base64 -d` + `sips -Z 1400` → 직접 열어 봄
3. 원격 박스 DB 조회 — `DOCKER_HOST=ssh://win-wsl docker exec <트리>-postgres-1 psql -U ovation -d ovation -Atc "…"`
4. 서버 재기동 대기 — `marina stop server; marina start server` 후 `until curl …/api/v1/occasions` 200 루프
5. 작업 브랜치 → main — main 체크아웃에서 `git merge --ff-only <브랜치>`(남의 미커밋 파일 안 건드림)

---

# 정리안 (2026-12-05, 조사자 + 방 설문)

## 우선순위 상 — 스킬로 만들 것
| # | 스킬 | 담을 절차 | 지금 상태 |
|---|---|---|---|
| 1 | `marina-room` | reply·progress·share_file·ask_terminal·open_thread 쓰는 때, 선택지 질문 대체(번호 목록), owner-decisions 기록, 결과물 직접 열어 보고 보내기, 공유 링크 폰 폭 확인 | 제미나이 규칙은 축소판(빠진 7항목). **클로드·제미나이 규칙을 이 스킬 하나를 정본으로** |
| 2 | `room-comm` (1에 합쳐도 됨) | room-send·session read·--wake·깨어 있는 방만·루프 방지 | 사고 이력이 메모리에만 |
| 3 | `heavy-build` | 빌드·테스트 3개 줄, 바뀐 범위만, 종료코드 75, heavy-remote·윈도우 박스 | **agy 는 heavy 훅이 없어 줄을 안 탄다 → agy 훅에도 연결** |
| 4 | `cloud-wrapper` | cloud·cloud-secret·--admin, 우회 금지, 환경별 함정 | 규칙만 있고 사용법 없음 |
| 5 | `dev-server` 노출 | marina start/stop/logs, 게이트웨이 도메인 | 마리나 플러그인 스킬이라 agy 가 못 봄 |
| 6 | `long-run-discipline` | 조용히 기다리지 않기, 진행 확인, restart --all 주의 | 메모리에만 |
| 7 | `aside-browser` 보강 | shotbrowser·구글 크롬 띄우지 않기, 폰 임시 링크(cloudflared) | CLAUDE.md 한 줄 |

## 중·하 (나중)
image-gen(gemini-image·참조 기준·시험 한 장), emu-qa(에뮬·emu-reaper), gui-safety(login-vault 에 합침), git 흐름(트레일러·prod force push), DB 읽기·운영 절차, 영상 구간 뜯어 보기(pixel), 회사 GPU 점유 확인(pixel), ovation 로그인 레시피.

## 스킬 말고 다른 손이 필요한 것
- 훅: Claude 쪽 heavy-hook·skill-hook·role-hook·dev-server 차단이 agy 엔 없음 → `~/.gemini/config/hooks.json` 에 같은 스크립트 연결(입출력 형식 맞춰야 함).
- AskUserQuestion 이 agy 엔 없음 → 번호 선택지 reply 규칙 또는 marina MCP 에 ask 도구 추가.
- 역할(shared/agents): agy `agents` 기능으로 같은 정본을 부르게.
