# 젬마 파이프라인 실제 연결 확인 v2 (2026-12-23)

- 형 원문: 「병렬로 젬마 방에 너처럼 파이프라인 작업 할 수 있게 해 줄래?」
- 대상: homeserver/gemma, Discord 1585266665720119438, 기존 localSessionId c9bd820d-1eeb-4bca-8f21-e084a4561bd9 유지.
- 활성: ~/.marina/discord.json localMediaPipelineRooms에 대상 채널만 enabled=true/rcName 일치. 다른 방 활성 없음. 전용 키는 금고에만 있음.
- 적용: 이 작업트리 CLI로 해당 방만 안전 재시작, local-mcp.json이 이 작업트리 CLI를 가리키고 local-settings.json에 media_pipeline 허용 확인. 공유 모델·설치 캐시 수정 없음.

## 실제 모델 호출 증거

로컬 대화 기록의 실제 model=gemma-4-26b-a4b-it-abliterated를 확인했다.

1. 23:30:56 KST 지시: usage/characters/recipes HTTP200, 캐릭터13·설정30, 같은 숫자 채널 reply 성공. 미리보기는 모델이 request_key를 payload 안에 넣어 입력 검사에서 거절. 모델의 슬롯 불일치라는 설명은 근거 없는 추정이었다.
2. 오류 안내·전체 예시와 추가 독립 검토의 경계 수정을 반영하고 방만 다시 띄웠다.
3. 23:34:38 KST 지시: recipe 조회 HTTP200. 모델이 request_key를 안팎 모두 넣은 첫 입력은 필드 이름 안내로 거절. 이어서 모델 스스로 payload에서 request_key를 빼고 재호출했다.
4. generation_preview 실제 응답: HTTP200, ok=true, valid=true, reasons=[], issues=[], runs=1, images=1. 같은 방 답장 성공(1585304682874798131).
5. 소재는 ‘햇빛 드는 카페 나무 탁자 위 도자기 잔’ 한 장 계획. generation_start·학습·등록·업로드·수정은 이 확인에서 실행하지 않았다.

## 검증·한계

- 엔진 계약·미디어 모의 경계13·실제 Python3.9.6 import·시험 예산·공백 검사 통과. Gemini+Codex 독립 검토의 최종 Critical/Important 없음.
- 새 등록·실제 생성·학습 동작은 모의 계약과 실제 키 권한 확인까지이며, Gemma로 실작업을 실행한 검증은 아직 아니다.
- 모델은 text-only이며 이미지 자체 시각 평가는 지원하지 않는다.
- 현 방은 이 작업트리 코드에 직결돼 있다. 설치판 데몬이 다시 띄우면 기존 버전으로 돌아갈 수 있다. 작업트리 보존 필요.
- 정식 설치본 반영은 명시 승인 대기. 커밋·push·전체 반영 없음.
- 코드 설명 CLI는 호출한 Story 방의 프로젝트에 묶여 이 Marina 작업트리를 등록하지 못했다. 현재 대화방에 저장한 첫 설명은 파일 불일치 경고로 실제 변경 화면에 표시되지 않고, 절대 경로 시도는 거절됐다. 보호 범위 변경이나 우회는 하지 않았다. 변경 설명은 사용자에게 공유한 결과 문서와 전체 patch로 제공했다.

사용자 공유 결과: https://view.ovation.fans/v/A9jW487E8n1VILfJLL7I01b3Lodd7tTA/
