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
| 댓글 수집(읽기 전용) | `comments collect --post-url <공개 글>` | `collected=0` (v0.3 시점; v0.4에서 실제 PostView 댓글 DOM 수집·게시·검증 완료 — 아래 댓글 섹션). |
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

## v0.3 시점의 미검증 항목 (이후 해소)

v0.3 실행 당시 남아 있던 항목과 이후 결과입니다.

- 공개 발행, 이미지·소제목·인용·표·구분선 블록의 실제 SmartEditor 조판: v0.4 비공개 전 블록 글과
  아래 공개 발행 라이브 실행으로 해소. `link_card`는 의도적 미지원 유지.
- 댓글 수집·초안 승인 뒤 게시·되읽기의 실제 네이버 DOM: 아래 v0.4 댓글 섹션에서 해소.
- 페르소나 LLM 보강의 실제 모델 호출: 아래 공개 발행 섹션에서 OpenRouter로 확인. 성장 지표는
  계정 내보내기 파일 기반이며, 실제 라이브 시도 상태로 스냅샷·리포트를 생성해 확인했습니다.

## v0.4: 비텍스트 블록과 댓글 라이브 (2026-12-22, Oracle A1)

같은 서버에서 비텍스트 블록과 실제 댓글 DOM을 이어서 검증했습니다. 테스트 글·댓글은 공개 범위에 맞춰
정리 후 삭제했고, 개인 계정·블로그 식별 정보는 가렸습니다.

### 비텍스트 블록

비공개 테스트 글 `oracle-v04-20261222` (제목·문단·소제목·인용 line+출처·인용 corner·구분선·3×2 표·
이미지+캡션)로 실행했습니다.

- 실제 SmartEditor 조판: 소제목은 문단 서식을 소제목으로 바꿔 입력하고 Enter로 다음 본문을 자동
  시작, 인용은 도구 메뉴에서 line/corner를 고르고 인용 본문·출처 입력, 구분선은 기본 삽입 버튼,
  표는 기본 3×3을 열/행 선택+Delete와 추가 버튼으로 3×2로 조정해 셀 입력, 이미지는 파일 선택기로
  업로드한 뒤 이미지를 눌러 캡션 입력. 인용·표 뒤에는 하단 "본문 추가" 버튼(`.se-canvas-bottom-button`)으로
  다음 문단을 시작했습니다.
- `publish oracle-v04-20261222 --rehearse` -> rehearsed, `publish` -> published(private, attempt
  `att-f640700cabd3`), `verify` -> `verified`. 되읽기 시퀀스: text, heading, text, quotation, divider,
  table, text, image, quotation, text. 테스트 글은 삭제 확인창을 수락해 삭제했습니다.

![비공개 리허설 영수증 — 이미지 캡션과 인용 corner](assets/live-demo/v04-editor-rehearsed.png)

![되읽기 영수증 — 전체 블록(광고 영역 제외)](assets/live-demo/v04-postview-content.png)

### 댓글

자기 소유 공개 테스트 글(문단 1개)을 비공개 리허설 후 공개 발행하고, 그 글에 자기 댓글 1건을 직접
남긴 뒤 키트로 이어서 검증했습니다.

- `comments collect --post-url <공개 글>`: 실제 PostView CBOX에서 댓글 1건 수집(`collected=1 imported=1`).
- `comments draft --all`: OpenRouter로 답글 초안 생성, `comments approve`로 digest 승인.
- `comments post <reply_id> --rehearse`: 실제 답글 입력란에 채우고 되읽기, 게시 안 함(`rehearsed`).
- `comments post <reply_id>`: `posted` (attempt `catt-0d8e7f441edc`), `comments verify` -> `verified`
  (새 댓글 id와 본문 일치). 공개 테스트 글과 댓글·답글은 삭제 확인창을 수락해 함께 삭제했습니다.

![댓글 되읽기 영수증 — 테스트 댓글과 키트가 게시한 답글(식별 정보 가림)](assets/live-demo/v04-comments-verify.png)

### 이 실행에서 고친 것

- 소제목 다음 블록은 Enter가 문단 서식을 본문으로 자동 복귀시키므로 별도 서식 초기화를 하지 않습니다.
- 인용·표 뒤에는 Enter가 블록 안에 머뭅니다. 하단 `본문 추가` 버튼으로 다음 텍스트 문단을 시작합니다.
- 표 행/열 선택·추가 버튼은 크기 조절 오버레이에 가려지므로 요소 클릭(`element.click()`)으로 누릅니다.
- 이미지 캡션은 이미지를 클릭해 선택해야 보입니다.
- 댓글 입력란은 안내 오버레이가 포인터 클릭을 가로채므로 포커스로 입력하고, 등록 버튼은 요소 클릭으로
  한 번 누릅니다. 댓글이 없는 글에서는 두 번째 `a.btn_comment`(댓글 쓰기)가 입력 폼을 엽니다.

### 리뷰 보강과 재검증

- 이미지 캡션을 편집기 되읽기와 PostView 되읽기 비교에 포함했습니다(캡션이 다르거나 빠지면 mismatch).
- 댓글 게시·검증은 새 답글의 부모 댓글(`parentCommentNo`/중첩 부모)이 의도한 대상 댓글인지도 확인합니다.
- 답글 버튼 바인딩이 첫 클릭에서 늦게 붙는 경우를 위해 한 번만 다시 찾아 클릭합니다.
- 같은 날 재실행: 비공개 전 블록 글(attempt `att-813dbcd61ce8`) `publish` -> `verify` verified, 삭제;
  공개 테스트 글의 자기 댓글에 대한 답글(attempt `catt-6396e83debfd`) `verify` verified(대상 부모 확인 포함),
  공개 글과 댓글·답글 삭제.

## 공개 발행·페르소나 LLM·성장 리포트 라이브 (2026-12-22, 로컬 Mac Chrome)

자기 소유 블로그의 공개 테스트 글(제목 + 문단 2개)로 공개 발행 경로를 확인했습니다. 식별 정보는
가렸고 테스트 글은 검증 직후 삭제했습니다.

- `publish <post_id> --rehearse` -> rehearsed, `publish <post_id>` -> `published`(public, attempt
  `att-28473f325e56`), `verify <post_id>` -> `verified`.
- 로그아웃 상태 확인: 쿠키 없는 별도 Chromium에서 데스크톱 글 URL과 모바일 URL 모두 제목·본문이
  보였고, 비로그인 HTTP 조회도 200과 제목·본문을 반환했습니다. 공개 글 비로그인 HTTP가 데스크톱
  빈 셸만 주는 경우 모바일 PostView(`m.blog.naver.com`) HTML로 폴백하도록 고쳤고 단위 테스트를
  추가했습니다.
- 삭제: 로그인된 Chrome에서 삭제 확인창("삭제된 글은 복구할 수 없습니다")을 수락한 뒤 로그아웃
  모바일 조회가 404임을 확인했습니다.
- 페르소나 LLM: `persona extract --name live-llm --from <sample1> --from <sample2> --llm`을
  OpenRouter 실제 키로 실행해 어투·어미·구조 습관·블로그 규칙이 보강된 프로필을 저장했습니다.
- 성장 리포트: 실제 공개/검증 발행 시도가 있는 로컬 상태에서 `growth snapshot --day ... --days 7`과
  `growth report --days 7 --format markdown`을 실행해 7일 리포트를 생성했습니다. 성장 조회·공감·
  댓글 지표 자체는 계정 내보내기 파일 기반이며 네이버가 공개 조회수 API를 제공하지 않습니다.

## English (short)

On 2026-12-22 the v0.3 kit ran on an always-on Oracle Cloud A1 server (Ubuntu 24.04) against a
dedicated Chrome profile over a loopback CDP forward. Offline `selfcheck` (19 ok), `login-check`,
`selfcheck --live` (26 ok), demo-feed collect/rank, LLM draft and check passed; a multi-block
rehearsal failed closed because heading/quotation/table/divider/image editor controls are still
mock-only. A private two-paragraph text post exposed two real-editor findings — consecutive text
blocks share one SmartEditor text component, and PostView tag anchors live outside the content frame
— both fixed, after which rehearse -> publish (private) -> verify returned `verified`. Read-only
`exposure check` found a public post at rank 4/30. v0.4 later the same day verified all non-text blocks (heading, quotation line/corner+source, divider,
resized 3x2 table, image+caption) in a private post (verified) and the real PostView comment DOM
(collect, live LLM draft, approval, rehearse, post, verify; verified) on an own public test post and
comment, then deleted both. A public publish live run on the operator's Mac Chrome (2 text blocks) then
verified via the logged-out mobile PostView fallback, appeared to a cookie-free browser and raw
logged-out HTTP (desktop+mobile, 200), and was deleted (logged-out mobile 404). OpenRouter persona
`--llm` enrichment on two samples and a 7-day growth snapshot/report from real published/verified
state also ran live; growth metrics remain operator-exported files. The first text test post was
deleted and temporary server state was cleaned up.
