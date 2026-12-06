# 형 지시·결정 (marina, codex-rooms 방)

| 날짜 | 원문 | 상태 |
|---|---|---|
| 2026-12-04 | "제미나이가 에이전트 대신하고 채팅방 관제 할 수 있는 구조도 만들자" | 설계 중 |
| 2026-12-04 | (범위 답) "원래 클로드로만 있던 모든 마리나와 에이전트들을 겸용으로 사용 할 수 있게 해달라는거야" | 설계 중 — 조사 |
| 2026-12-04 | (방식 선택) "엔진 어댑터 (Recommended)" — 모든 방에 engine=claude\|gemini, 제미나이 방도 tmux 안 agy 대화형 | 스펙 완료(docs/superpowers/specs/2026-12-04-gemini-engine-adapter-design.md) |
| 2026-12-04 | (스펙에 대해) "ㄱㄱ" | 1차(제미나이 대화형 방) 구현·리뷰 끝(3084704..f0b0731, 433/440, 실패 7 은 원래부터) |
| 2026-12-04 | (배포 질문) "배포하고 e2e (Recommended)" — push 는 e2e 뒤 다시 묻기 | 완료(67ce441, e2e 통과) |
| 2026-12-04 | (ovation 방 경유) 작은 수정 사슬 막기 「전부 적용」 — 훅·lead.md·team 스킬은 내가 | 완료: role-hook guard(+테스트 44 OK)·ovation a2-1 settings.local.json·team SKILL 표·lead.md, shared 미커밋 |
| 2026-12-04 | (push 질문) "지금 push 하고 e2e (Recommended)" | 완료: main 67ce441, e2e(받기·답·대기열·쉬기/깨우기·압축·재시작) 통과, 버그 2개 고쳐 배포 |
| 2026-12-04 | "니가 해;;" (e2e 글을 형 대신 넣기) | 완료(room-send 로) |
| 2026-12-05 | "하네스는 해주고. 어 공용메모리 까지 해보자." (제미나이가 공용 규칙·역할·스킬을 읽게 연결 + 클로드·제미나이 공용 메모리) | 완료: 전역 GEMINI.md·스킬 링크·메모리 훅 실측 통과, pixel-game 두 방에 알림 |
| 2026-12-05 | "ㅇㅋ 뽑아보자" (클로드가 당연히 하던 절차 중 제미나이가 모를 것 목록 → 스킬화 후보; 제미나이 방 Discord 규칙 SSOT 화 포함) | 완료: 목록(docs/handoff/gemini-skill-survey.md)→상위 7개 반영(4948c0b) |
| 2026-12-05 | "다른 방들 물어봐도되고" / "하는김에 우리 에이전트들 디벨롭 시킬 수 있으면 하자. 근데 에이전트라는 개념이 요새 중구난방으로 쓰이는듯" | 완료: 설문(pixel·ovation 답, mdc·story-chat·homeserver 는 깰 때), 용어 제안, 역할 겸용(agents-sync) |
| 2026-12-05 | (스킬화 범위) "상위 7개+훅 (Recommended)" — 마리나 코드 배포는 따로 묻기 | 완료(배포 4948c0b) |
| 2026-12-05 | "헤르메스나 오픈클로같은 애들 하는거 차용해도 되고. 걔들이 우리 보다 더 고민 했을 거잖아?" | 완료: memory flush·기록 보관→삭제 차용(2ae571c) |
| 2026-12-05 | (win-wsl 포트) "지금 규칙+영구 설정 (Recommended)" — nft raw 앞에 loopback0 허용 + 도커 DOCKER_INSECURE_NO_IPTABLES_RAW=1 | 완료: 56913 200·56916 401·local.ovation.fans 200, drop-in wsl-mirrored-loopback.conf |
| 2026-12-05 | (배포) "커밋·배포 (Recommended)" | 완료: main 4948c0b, 캐시 4948c0bedab2, 데몬 재시작·Traceback 0 |
| 2026-12-05 | "ㄱㄱ" (다음 후보 3개: 압축 직전 메모리 저장 · 오래된 대화 기록 보관→삭제 · 역할 파일 클로드·제미나이 겸용) | 완료(배포 2ae571c, 역할은 형 맥 agents-sync) |
| 2026-12-05 | (배포 2) "커밋·배포 (Recommended)" — 압축 직전 메모리 저장 + 대화 기록 GC | 완료: main·캐시 2ae571c5cf2c, discord·runtimed 재시작, Traceback 0 |
| 2026-12-05 | "ㄱ" (shared 미커밋 커밋) | 완료: shared b7044a6·b548bbc·d1960a8 (bin/cloud·emu-reaper 는 남의 것이라 뺌) |
| 2026-12-06 | (원격 compose watch 업로드 멈춤) "감지+자동 끊기 (Recommended)" — 코드·테스트까지, 배포는 따로 묻기 | 완료(배포 6060792) |
| 2026-12-06 | (watch 감시 배포) "커밋·배포 (Recommended)" | 완료: main 6060792(기능 117417a), 캐시 60607926d5e3, 데몬 재시작 불필요(watch 기동 때 적용) |
| 2026-12-06 | "읽기전용이 뭔소리야;; 봐줘 너가" (pixel-game 채널 @제미나이 가 읽기 전용 code-reviewer 로 붙었다는 주장) | 원인=훅이 하위 에이전트 대화 id 로 방 기록 덮음. 방 기록 a995bac4 로 복구·재시작 완료, 훅 수정 배포 360389d |
| 2026-12-06 | "agy 사용량 왜 초기화 된 거야? … agy 사용량은 어서 보지?" | 답함 |
| 2026-12-06 | (제미나이 훅 배포) "커밋·배포 (Recommended)" | 완료: 기능 360389d, main 에 push·캐시 갱신 |
