# 실제 서버 라이브 기록 (2026-12-22, Oracle A1)

공개 키트 v0.3을 실제 always-on 서버에서 처음으로 끝까지 돌려 본 기록입니다. 개인 블로그·계정
아이디·글 주소·비밀값은 싣지 않습니다. 테스트 글은 **비공개**로 발행해 확인한 뒤 삭제했습니다.

## 환경

- 서버: Oracle Cloud Always Free A1 (Ubuntu 24.04, aarch64, 2 OCPU / 12 GB), 프로젝트 전용 서버.
- 브라우저: 서버의 전용 Chrome 프로필을 컨테이너에서 실행하고 CDP 포트를 서버 loopback
  `127.0.0.1:9222`로 넘겨 키트에 연결.
- 키트: Python 3.12 + `uv sync`, `~/naver-blog-automation` 체크아웃에서 실행.
- 초안: 서버 안의 작은 데모 RSS 피드 3건을 수집·선별하고 OpenAI 호환 LLM(OpenRouter
  `google/gemini-3.8-flash`)으로 한국어 초안 생성.
- 테스트 글: 제목 + 텍스트 문단 2개, 비공개.

## 실행 결과

| 단계 | command | 결과 |
| --- | --- | --- |
| 오프라인 자기점검 | `naver-blog selfcheck` | `ok=19 fail=0 skip=4 info=1`, exit 0 (설정·키 삭제 전 임시 상태에서도 동일) |
| 로그인 세션 점검 | `naver-blog login-check --json` | `{"ok": true, "state": "logged_in", ...}`, exit 0 (직접 연 탭에서 편집기 앵커가 뜬 뒤 보고) |
| 서버 라이브 자기점검 | `naver-blog selfcheck --live` | `ok=26 fail=0 skip=0 info=1`, exit 0 (CDP 도달·대상 블로그 일치·로그인·설정·상태 파일). 리뷰 뒤 편집기 준비 확인(`publish.editor_ready`)을 더한 재실행은 API 키를 뺀 환경에서 `ok=26 fail=0 skip=1 info=1`, `login-check`도 `logged_in` 재확인 |
| 수집·선별 | `collect`, `rank --date 2026-12-22` | `fetched=3 inserted=3 errors=0`, `eligible=3` |
| 초안·검증 | `draft --date 2026-12-22`, `check <post_id>` | 다중 블록(텍스트·구분선·소제목·인용·표) 한국어 초안 생성, `passed` |
| 다중 블록 리허설 | `publish <post_id> --rehearse` | `error: editor_control_missing:[data-mock-control="divider"]` — 실제 SmartEditor의 소제목·인용·표·구분선·이미지 도구 선택자는 아직 mock 전용임을 확인. fail-closed로 중단. |
| 텍스트 비공개 리허설 | `publish oracle-live-20261222 --rehearse` | 첫 실행에서 `editor_readback_mismatch:sequence_mismatch:expected=text,text,observed=text` 발견 → 연속 텍스트 블록은 실제 SmartEditor에서 한 텍스트 컴포넌트로 묶인다는 것을 확인하고 expected readback을 고친 뒤 `status=rehearsed` |
| 비공개 발행 | `publish oracle-live-20261222` | `status=published`, attempt `att-b254ec893f5f`, 가시성 `private` |
| 발행 되읽기 | `verify oracle-live-20261222` | 첫 실행 `mismatch` — `tags_mismatch`만. 실제 PostView 태그 앵커(`a.itemTagfont`, `PostListByTagName`)는 `.se-main-container` 밖 외부 페이지에 있고 콘텐츠 프레임 뒤에 렌더된다는 것을 확인 → 외부 문서 태그 추출·짧은 유한 폴링으로 고친 뒤 `verified` (제목·시퀀스·문단·태그·비공개 표시 모두 일치) |
| 검색 노출(읽기 전용) | `exposure check --query <읽기 전용 검색어> --url <공개 글>` | 라이브 네이버 블로그 탭 결과에서 대상 글 순위 `4 / top 30` 확인. 별도 검색어에서 `rank=not_found`와 `exposure_missing` 경고도 정상 출력. |
| 댓글 수집(읽기 전용) | `comments collect --post-url <공개 글>` | `collected=0` — 실제 네이버 댓글 DOM 선택자는 아직 mock 전용이라 라이브 수집·답글·검증은 미검증으로 남김. |
| 정리 | 브라우저에서 테스트 글 삭제 | 삭제 확인창("삭제된 글은 복구할 수 없습니다") 수락 → 글 목록으로 이동, 공개 글 없음. 임시 CDP 포워딩·데모 피드 서버·임시 키 파일 제거. |

## 화면

리허설 영수증 (실제 SmartEditor 화면, 테스트 글):

![비공개 리허설 영수증 — 실제 SmartEditor](assets/live-demo/editor-rehearsed.png)

발행 뒤 되읽기 영수증 (실제 PostView, 블로그 식별 정보와 사이드바는 가림):

![되읽기 영수증 — 실제 PostView 비공개 글](assets/live-demo/postview-verified.png)

## 이 실행에서 고친 것

- 연속된 텍스트 블록은 실제 SmartEditor에서 하나의 텍스트 컴포넌트(여러 문단)로 들어갑니다.
  리허설·검증의 기대 시퀀스와 비교가 연속 텍스트를 하나로 접도록 고쳤고, 문단 목록은 블록
  단위로 유지합니다.
- 실제 PostView의 태그 앵커는 콘텐츠 프레임 밖 외부 페이지에 있고 콘텐츠 프레임 뒤에 나타납니다.
  되읽기가 전체 문서와 외부 페이지에서 태그를 읽고, 짧게 유한 폴링하며, 이미 같은 글에 있으면
  다시 이동하지 않도록 고쳤습니다.

## 아직 라이브 미검증

- 공개 발행, 이미지·소제목·인용·표·구분선 블록의 실제 SmartEditor 조판(현재 mock 선택자뿐이라
  fail-closed로 멈춤), `link_card`(의도적 미지원).
- 댓글 수집·초안 승인 뒤 게시·되읽기의 실제 네이버 DOM.
- 성장 지표는 계정 내보내기 파일 기반이라 라이브 검증 대상이 아니며, 페르소나 LLM 보강의 실제
  모델 호출은 이번 실행에 포함하지 않았습니다.

## English (short)

On 2026-12-22 the v0.3 kit ran on an always-on Oracle Cloud A1 server (Ubuntu 24.04) against a
dedicated Chrome profile over a loopback CDP forward. Offline `selfcheck` (19 ok), `login-check`,
`selfcheck --live` (26 ok), demo-feed collect/rank, LLM draft and check passed; a multi-block
rehearsal failed closed because heading/quotation/table/divider/image editor controls are still
mock-only. A private two-paragraph text post exposed two real-editor findings — consecutive text
blocks share one SmartEditor text component, and PostView tag anchors live outside the content frame
— both fixed, after which rehearse -> publish (private) -> verify returned `verified`. Read-only
`exposure check` found a public post at rank 4/30. Live comment collection still returns 0 because
real comment DOM selectors are not implemented; those remain mock-verified only. The test post was
deleted and temporary server state was cleaned up.
