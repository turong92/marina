# 젬마 미디어 작업 지원 범위 v3

2026-12-23 23:41 소유자 지시 「어 반영 해 봐. 우리 파이프라인 다 가능 해야 돼. 등록 편집도 가능 해야 하고.」로 정식 반영이 승인된 뒤, 조회 중심의 초기 계획에서 등록·편집을 포함한 v3 전체 작업 범위로 넓혔다. v1·실연결 v2 문서는 보존한다. 이 문서는 코드가 제공하는 범위이며, 이 버전의 실제 생성·학습을 실행했다는 뜻은 아니다.

## 실제 기능 범위

- 등록·편집: 캐릭터, 시트, 얼굴 로라 적용/복구, 컨셉, 틀과 입력 칸·단계, 자세, 로라 가족·판·파일·메타·예시, 기본모델 메모·예시.
- 판 관리: 캐릭터·컨셉·틀의 과거 판 조회, 이름 수정, 과거 판 복구. 캐릭터·컨셉 숨김/복구, 틀 핀 고정, 자세 삭제, 로라 가족 숨김/복구.
- 생성·그림 편집: 미리보기·실행, 말로 입력 해석·프롬프트 작성/번역, 기존 그림에서 후속 틀 실행, branch의 말로 고치기/영상/화풍 덧칠/얼굴 다시 그리기/가림, 비슷하게 더, 결과 선택, 다시 실행·재개·다시 뽑기·취소·숨김/복구·메모.
- 학습: 초안 등록·편집, 샌드박스 사진/기존 그림 추가, 캡션 편집, 초안 사진 제거, 캐릭터에서 학습 만들기, 시작·상태·취소.
- 조회: 재료와 기본모델·태그, 대기열, 실행·묶음·시도·학습, 이력 비교·쪽 넘김, 작업 이력, 소요시간, 시트 옵션과 그림의 후속 작업.

**공유 라이브러리와 자기 작업의 경계:** 캐릭터·컨셉·틀·자세·로라는 서버가 library 권한으로 제공하는 공유 작업공간이다. 자기 소유 자료만이라는 보장은 하지 않는다. 실행·그림·학습 변경은 서버의 서비스 키 소유권 검사로 자기 작업만 허용한다. 도구는 그 검사를 우회하지 않는다. 공유 자료 숨김·삭제·실행 취소는 사용자가 명시한 일에만 사용하도록 안내한다.

## 사용 방식

`media_pipeline`의 `action`은 아래 표의 고정 작업 이름이다. 모르는 작업은 금고나 HTTP를 부르지 않는 도움말부터 읽는다.

```json
{"action":"help"}
{"action":"help","operation":"run_branch"}
```

미리보기의 쓰기 키는 payload 밖이다. id는 실제 목록에서 고른다.

```json
{"action":"generation_preview","request_key":"preview-job-001","payload":{"recipe_id":"RECIPE_ID","picks":{},"count":1,"audience":"all"}}
```

그림 편집·영상·덧칠은 같은 고정 branch 경로에서 서버가 받는 단계 하나를 보낸다.

```json
{"action":"run_branch","request_key":"edit-job-001","payload":{"items":["ITEM_ID"],"step":{"kind":"edit","prompt":"재킷 색만 남색으로 바꿔 줘"}}}
{"action":"run_branch","request_key":"video-job-001","payload":{"items":["ITEM_ID"],"step":{"kind":"video","prompt":"Gentle camera movement","length":81,"size":816}}}
{"action":"run_branch","request_key":"restyle-job-001","payload":{"items":["ITEM_ID"],"step":{"kind":"restyle","base_model":"MODEL_ID","denoise":0.35,"prompt":"portrait"}}}
```

`item_actions`의 응답에 있는 method/path를 임의로 실행하지 않는다. `continue`가 가리키는 POST /api/runs는 `run_continue`의 payload로 보내며, 외부 export는 이 도구에 없다. 기존 객체 수정은 먼저 개별 조회하고 이름·본문·칸·단계를 보존하여 원하는 칸만 바꾼다. 본문에 없는 칸을 보내면 값은 노출하지 않고 잘못된 이름과 허용 이름을 돌려준다.

목록의 추가 조회 조건은 `filters` 객체로 받으며 작업별 정해진 칸만 URL 인코딩한다. 임의 URL·메서드·헤더·토큰·쿼리는 받지 않는다. `models/loras/poses`는 최상위 audience=all(기본)/adult만 받는다. 새로운 생성/프롬프트 요청의 audience는 생략 시 all을 명시하며 null·다른 값은 거절한다. 후속 작업은 서버가 원본 갈래를 유지한다.

## 중복 실행·불명 결과

모든 POST/PUT/PATCH/DELETE에 8~128자 `request_key`를 요구한다. 일반 실행·학습·캐릭터·컨셉·틀의 서버 멱등성을 그대로 사용한다. 읽기 전용 POST인 미리보기·프롬프트도 같은 인자 형태를 유지한다.

서버의 기존 기본모델·로라·자세 쓰기 14개 경로와 결과 메모는 Idempotency-Key를 처리하지 않는다. 이 작업들은 방의 호스트 상태 폴더에 다음을 기록한다.

- 첫 전송 전에 키의 해시·요청/업로드 파일 내용의 해시와 pending을 기록한다. 레거시 업로드는 비공개 임시 사본을 스트리밍으로 만들며 해시하고 열린 fd 하나만 고정 자식에 전달하여, 원본이 바뀌어도 기록과 실제 전송이 같은 바이트를 사용한다. 임시 사본은 성공·실패·예외 뒤 닫으며 삭제한다. 비밀값이나 요청 본문은 기록하지 않는다.
- 확정된 성공 또는 HTTP4xx 응답은 같은 키·같은 내용에 재사용한다. 같은 키에 다른 내용은 IDEMPOTENCY_CONFLICT다. 선행 조회 실패·미등록 목록 거절처럼 실제 쓰기가 전송되지 않았음이 확실한 경우에는 원래 오류와 키를 보존하고 pending을 제거하여 같은 키로 다시 확인할 수 있다.
- 전송 도중 끊김·서버 오류·프로세스 종료 등 결과 불명 상태는 OUTCOME_UNKNOWN이며 자동/새 키 재전송을 하지 않는다. 목록·이력에서 결과를 확인하고 사람에게 알린다. 성공 확인 뒤 호스트가 기록을 직접 정리하기 전까지 같은 키의 전송을 막는다.
- pending/done은 0600 임시파일을 동기화한 뒤 원자 교체한다. 기록 갱신 중 저장 공간 부족이나 종료가 생겨도 이전 pending을 깨뜨리지 않는다.
- 이 기록은 해당 호스트·방의 중복 방지다. 다른 클라이언트나 방에서 별도 키로 보낸 요청까지 합치지 않는다. 파일당 읽기/응답 크기는 제한하며 비밀 토큰은 자식에서 제거한다.

## 파일·인증 경계와 한계

작업 폴더는 `~/.marina/local-files/discord-homeserver-gemma`다. 업로드·다운로드의 모든 경로 요소를 nofollow로 열어 심링크·상위 폴더·숨김 파일을 거절한다. 다운로드는 기존 파일을 덮지 않고, 저장 실패 시 열어 둔 부모 디렉터리와 만든 파일의 inode를 확인하여 그 파일만 정리한다. 출력 상위 폴더는 먼저 방 안에 만든다.

그림 업로드는 20MiB, 로라 파일 업로드는 서버와 같은 4GiB까지다. 로라는 multipart를 최대64KiB 청크로 스트리밍하며 통째로 메모리에 올리지 않는다. 다운로드는 50MiB, JSON 응답은 1MiB다. HTTP 소켓 대기는40초, 금고 포함 자식은150초이므로 큰 로라 업로드가 시간 상한에 걸릴 수 있다. 이때 결과 불명 재전송 규칙을 따른다. 큰 파일은 이미 서버에 있는 미등록 파일 등록 또는 제한된 Civitai 가져오기를 사용한다.

`lora_register`는 basename 하나만 받고, 자식이 현재 loras의 unregistered 목록에 있는지 다시 확인한다. 서버가 관리하는 로라 폴더와 파일 내용 검사는 서버 계약을 따른다. 서버가 그 폴더에 둔 심링크의 실경로까지 클라이언트가 검증할 수는 없다. Civitai 가져오기의 입력 URL은 HTTPS civitai.com/www.civitai.com 모델·판 경로로 제한하고, 서버의 다운로드·정책 검사를 그대로 사용한다.

미디어 API 토큰은 고정 vault-run 자식만 받는다. 모델 환경·도구 인자·설정·로그에 넣지 않는다. 고정 API 주소, 프록시/리다이렉트 차단, 토큰 제거, Bash/일반 인터넷 미허용, 실제 DISCORD_STATE_DIR의 방 기록과 호스트 설정 재검사는 v1 경계 그대로다. HTTP204는 성공, 깨진 JSON/잘린 전송은 실패로 구분하고 연결 중단에는 같은 요청 식별자를 보존한다.

## 지원하지 않는 기능

| 제외 | 이유 |
|---|---|
| people/invites/service-keys/agent-keys, 로그인·가입·계정 화면 | 사람·계정·인증 관리이며 파이프라인 작업 범위가 아님 |
| POST /api/base-models/reload | 관리자 전용 모델 등록/재적재 |
| PUT /api/poses/{id}/all-ages, PUT /api/loras/versions/{id}/all-ages | 관리자 전연령 승인 |
| POST /api/run-items/{id}/review, /api/refs/{id}/review, /api/trainings/{id}/photos/{number}/review | 사람 검토 승인 |
| POST /api/run-items/{id}/confirm | 사람이 실제로 보고 가림을 푸는 되돌릴 수 없는 확인 |
| GET /api/ppojji/targets, POST /api/run-items/{id}/export/ppojji | 외부 서비스 대상 조회·실제 발행은 별도 공개 경계 |
| NovelAI 관리자 제한 우회, 다른 소유자의 실행/학습 변경 | 서버 권한/소유권/모델 정책을 우회하지 않음 |
| 임의 URL·메서드·헤더·토큰·셸·외부 폴더 | 고정 작업/샌드박스 경계 |

## 지원 라우트 전체 표

표의 {id}는 목록에서 받은 id, {number}는 사진/판 번호다. 모든 쓰기에는 request_key가 필요하다. 정확한 본문 칸·예시는 해당 작업의 help를 읽는다.

| action | method | 고정 경로 | 본문 최상위 칸 / 조회 조건 | 재시도 |
|---|---|---|---|---|
| api | GET | `/api` | filters: — | 조회 |
| batch | GET | `/api/batches/{id}` | filters: — | 조회 |
| batch_wait | GET | `/api/batches/{id}/wait?timeout=25` | filters: — | 조회 |
| character | GET | `/api/characters/{id}` | filters: — | 조회 |
| character_revision | GET | `/api/characters/{id}/revisions/{number}` | filters: — | 조회 |
| character_revisions | GET | `/api/characters/{id}/revisions` | filters: — | 조회 |
| character_sheet_options | GET | `/api/characters/{id}/sheet-options` | filters: — | 조회 |
| characters | GET | `/api/characters` | filters: hidden | 조회 |
| concept | GET | `/api/concepts/{id}` | filters: — | 조회 |
| concept_revision | GET | `/api/concepts/{id}/revisions/{number}` | filters: — | 조회 |
| concept_revisions | GET | `/api/concepts/{id}/revisions` | filters: — | 조회 |
| concepts | GET | `/api/concepts` | filters: hidden | 조회 |
| events | GET | `/api/events` | filters: actor_key_id, after, limit, request_id, resource_id, workflow_id | 조회 |
| history | GET | `/api/history` | filters: character_id, cursor, hidden, limit, mine, owner_type, paused, pictures, pinned, recipe_id | 조회 |
| history_compare | GET | `/api/history/compare` | filters: a, b | 조회 |
| item_actions | GET | `/api/run-items/{id}/actions` | filters: — | 조회 |
| loras | GET | `/api/loras` | filters: — | 조회 |
| model_pace | GET | `/api/base-models/{id}/pace` | filters: refs | 조회 |
| models | GET | `/api/base-models` | filters: — | 조회 |
| poses | GET | `/api/poses` | filters: — | 조회 |
| queue | GET | `/api/queue` | filters: — | 조회 |
| recipe | GET | `/api/recipes/{id}` | filters: — | 조회 |
| recipe_pace | GET | `/api/recipes/{id}/pace` | filters: refs | 조회 |
| recipe_revision | GET | `/api/recipes/{id}/revisions/{number}` | filters: — | 조회 |
| recipe_revisions | GET | `/api/recipes/{id}/revisions` | filters: — | 조회 |
| recipes | GET | `/api/recipes` | filters: pinned | 조회 |
| ref | GET | `/api/refs/{id}` | filters: — | 조회 |
| run | GET | `/api/runs/{id}` | filters: — | 조회 |
| run_attempts | GET | `/api/runs/{id}/attempts` | filters: — | 조회 |
| run_draft | GET | `/api/runs/{id}/draft` | filters: — | 조회 |
| run_wait | GET | `/api/runs/{id}/wait?timeout=25` | filters: — | 조회 |
| runs | GET | `/api/runs` | filters: hidden | 조회 |
| schema | GET | `/openapi.json` | filters: — | 조회 |
| status | GET | `/api/status` | filters: — | 조회 |
| tags | GET | `/api/tags` | filters: — | 조회 |
| training_status | GET | `/api/trainings/{id}` | filters: — | 조회 |
| trainings | GET | `/api/trainings` | filters: — | 조회 |
| usage | GET | `/api/usage` | filters: — | 조회 |
| character_create | POST | `/api/characters` | body, name | 서버 키/읽기 전용 |
| character_face | POST | `/api/characters/{id}/face` | restore, version_id | 서버 키/읽기 전용 |
| character_hide | POST | `/api/characters/{id}/hide` | 없음 | 서버 키/읽기 전용 |
| character_revision_label | PATCH | `/api/characters/{id}/revisions/{number}` | label | 서버 키/읽기 전용 |
| character_revision_restore | POST | `/api/characters/{id}/revisions/{number}/restore` | 없음 | 서버 키/읽기 전용 |
| character_sheet | POST | `/api/characters/{id}/sheet` | items | 서버 키/읽기 전용 |
| character_train | POST | `/api/characters/{id}/train` | items | 서버 키/읽기 전용 |
| character_unhide | POST | `/api/characters/{id}/unhide` | 없음 | 서버 키/읽기 전용 |
| character_update | PUT | `/api/characters/{id}` | body, name | 서버 키/읽기 전용 |
| concept_create | POST | `/api/concepts` | body, name | 서버 키/읽기 전용 |
| concept_hide | POST | `/api/concepts/{id}/hide` | 없음 | 서버 키/읽기 전용 |
| concept_revision_label | PATCH | `/api/concepts/{id}/revisions/{number}` | label | 서버 키/읽기 전용 |
| concept_revision_restore | POST | `/api/concepts/{id}/revisions/{number}/restore` | 없음 | 서버 키/읽기 전용 |
| concept_unhide | POST | `/api/concepts/{id}/unhide` | 없음 | 서버 키/읽기 전용 |
| concept_update | PUT | `/api/concepts/{id}` | body, name | 서버 키/읽기 전용 |
| generation_preview | POST | `/api/productions/preview` | audience, concept, count, draft, picks, recipe_id, trial | 서버 키/읽기 전용 |
| generation_start | POST | `/api/productions` | audience, concept, count, draft, dry, picks, recipe_id, trial | 서버 키/읽기 전용 |
| history_again | POST | `/api/history/{id}/again` | count, dry, same_seed | 서버 키/읽기 전용 |
| item_memo | PATCH | `/api/run-items/{id}` | memo | 호스트 중복 방지 |
| lora_backfill_examples | POST | `/api/loras/backfill-examples` | 없음 | 호스트 중복 방지 |
| lora_example_item | POST | `/api/loras/versions/{id}/examples` | item_id | 호스트 중복 방지 |
| lora_example_upload | POST | `/api/loras/versions/{id}/examples` | 없음; sandbox path 파일 | 호스트 중복 방지 |
| lora_family_create | POST | `/api/loras/families` | kind, name | 호스트 중복 방지 |
| lora_family_hide | DELETE | `/api/loras/families/{id}` | 없음 | 호스트 중복 방지 |
| lora_family_update | PATCH | `/api/loras/families/{id}` | cover_version_id, hidden, kind, name | 호스트 중복 방지 |
| lora_file_upload | POST | `/api/loras/versions/{id}/file` | 없음; sandbox path 파일 | 호스트 중복 방지 |
| lora_import | POST | `/api/loras/civitai` | url | 호스트 중복 방지 |
| lora_register | POST | `/api/loras/versions` | family_id, file_name, label, meta | 호스트 중복 방지 |
| lora_update | PATCH | `/api/loras/versions/{id}` | base_model, civitai_url, default_weight, kind, note, step_count, trigger | 호스트 중복 방지 |
| lora_upload | POST | `/api/loras/versions` | family_id, label, meta; sandbox path 파일 | 호스트 중복 방지 |
| model_example_item | POST | `/api/base-models/{id}/example` | item_id | 호스트 중복 방지 |
| model_example_upload | POST | `/api/base-models/{id}/example` | 없음; sandbox path 파일 | 호스트 중복 방지 |
| model_note | PATCH | `/api/base-models/{id}` | note | 호스트 중복 방지 |
| pose_create | POST | `/api/poses` | category, name; sandbox path 파일 | 호스트 중복 방지 |
| pose_delete | DELETE | `/api/poses/{id}` | 없음 | 호스트 중복 방지 |
| pose_update | PATCH | `/api/poses/{id}` | category, name | 호스트 중복 방지 |
| production_parse | POST | `/api/productions/parse` | audience, context, text | 서버 키/읽기 전용 |
| prompt_translate | POST | `/api/prompt/translate` | audience, prompt | 서버 키/읽기 전용 |
| prompt_write | POST | `/api/prompt/write` | audience, base_model, field, text | 서버 키/읽기 전용 |
| recipe_create | POST | `/api/recipes` | base_model, from_card, memo, name, pinned, slots, steps | 서버 키/읽기 전용 |
| recipe_pin | PATCH | `/api/recipes/{id}` | pinned | 서버 키/읽기 전용 |
| recipe_revision_label | PATCH | `/api/recipes/{id}/revisions/{number}` | label | 서버 키/읽기 전용 |
| recipe_revision_restore | POST | `/api/recipes/{id}/revisions/{number}/restore` | 없음 | 서버 키/읽기 전용 |
| recipe_update | PUT | `/api/recipes/{id}` | base_model, from_card, memo, name, pinned, slots, steps | 서버 키/읽기 전용 |
| ref_from_item | POST | `/api/refs` | item_id | 서버 키/읽기 전용 |
| ref_upload | POST | `/api/refs` | 없음; sandbox path 파일 | 서버 키/읽기 전용 |
| run_branch | POST | `/api/runs/branch` | items, step | 서버 키/읽기 전용 |
| run_cancel | POST | `/api/runs/{id}/cancel` | 없음 | 서버 키/읽기 전용 |
| run_continue | POST | `/api/runs` | item_id, recipe_id | 서버 키/읽기 전용 |
| run_hide | DELETE | `/api/runs/{id}` | 없음 | 서버 키/읽기 전용 |
| run_more_like | POST | `/api/runs/more-like` | count, frame, item_id | 서버 키/읽기 전용 |
| run_reroll | POST | `/api/runs/{id}/reroll` | patches | 서버 키/읽기 전용 |
| run_resume | POST | `/api/runs/{id}/resume` | patches, selected | 서버 키/읽기 전용 |
| run_selection | POST | `/api/runs/{id}/selection` | selected | 서버 키/읽기 전용 |
| run_start | POST | `/api/runs` | audience, count, item_id, overrides, recipe_id | 서버 키/읽기 전용 |
| run_unhide | PATCH | `/api/runs/{id}` | hidden | 서버 키/읽기 전용 |
| training_cancel | POST | `/api/trainings/{id}/cancel` | 없음 | 서버 키/읽기 전용 |
| training_caption | PATCH | `/api/trainings/{id}/photos/{number}` | caption | 서버 키/읽기 전용 |
| training_create | POST | `/api/trainings` | base, family_id, family_kind, lora_rank, lr, new_family_name, steps, trigger | 서버 키/읽기 전용 |
| training_photo_add | POST | `/api/trainings/{id}/photos` | item_id | 서버 키/읽기 전용 |
| training_photo_remove | DELETE | `/api/trainings/{id}/photos/{number}` | 없음 | 서버 키/읽기 전용 |
| training_photo_upload | POST | `/api/trainings/{id}/photos` | 없음; sandbox path 파일 | 서버 키/읽기 전용 |
| training_start | POST | `/api/trainings/{id}/start` | 없음 | 서버 키/읽기 전용 |
| training_update | PATCH | `/api/trainings/{id}` | base, family_id, family_kind, lora_rank, lr, new_family_name, steps, trigger | 서버 키/읽기 전용 |

`download`는 응답에서 받은 `/files/runs|refs|examples|trainings|poses/...`만 읽는다. `help`는 로컬 설명만 반환한다.

## 확인 범위

API 계약은 현재 `media-pipeline-admin` 작업 트리의 AGENT-API.md와 mpipe의 app/library/train_routes/production/jobs/access/loras/civitai/prompt_llm/events 구현을 대조했다. 모의 검사에서는 고정 라우트·쓰기 키·게이트·샌드박스·토큰·204/오류·스트리밍·호스트 중복 방지를 확인한다. 실제 생성·학습·외부 발행은 이 코드 작업에서 실행하지 않는다. 방 적용과 최종 검증·정식 배포 결과는 별도 실연결 문서에 남긴다.
