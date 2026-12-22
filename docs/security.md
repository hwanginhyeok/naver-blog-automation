# 보안·약관·개인정보 고지

이 문서는 `naver-blog-automation` 키트의 보안 기본값과 네이버 블로그 자동화에 따르는 약관·책임 범위를 정리합니다.

## 1. 네이버 약관과 자동화 위험

- 네이버 블로그의 자동 발행·대량 게시·비공식 자동화는 네이버 이용약관 및 운영 정책에 따라 제한되거나 계정 제재를 받을 수 있습니다. 정책은 예고 없이 바뀔 수 있습니다.
- 이 키트를 사용해 블로그를 운영할 책임은 전적으로 사용자 본인에게 있습니다. 게시 전에 네이버의 최신 약관과 운영 정책을 직접 확인하세요.
- 키트는 공식 Open API가 아니라 사용자가 직접 로그인한 브라우저 세션(CDP)을 통해 SmartEditor ONE을 조판합니다. 화면 구조가 바뀌면 `src/naver_blog_automation/browser.py`의 `SELECTORS`를 갱신해야 하며, 갱신 전에는 발행이 실패하도록 되어 있습니다.
- 자동화로 인한 게시 중단, 계정 제한, 데이터 손실, 제3자 권리 침해 등에 대해 키트 작성자는 책임을 지지 않습니다. 먼저 비공개 글로 리허설하고, 실제 발행은 사람이 최종 확인한 승인된 초안에만 허용하세요.

## 2. 자격 증명 정책

- 네이버 비밀번호, 쿠키, 세션 토큰은 어디에도 저장하지 않습니다. 소스·상태 DB·영수증·로그·저장소에 남지 않습니다.
- 사용자는 자동화 전용 Chrome 프로필을 따로 만들어 그 창에서 네이버에 **직접 한 번 로그인**합니다. 평소 쓰는 Chrome 프로필을 연결하지 마세요.
- Chrome 원격 디버깅 포트는 반드시 루프백 주소(`http://127.0.0.1:<port>`)만 엽니다. `browser.attach()`와 `PublishTarget`은 비루프백 CDP 주소를 거부합니다.
- 이 키트는 로그인 화면을 만나면 `needs_login` / `naver_login_required`로 멈추며, 자격 증명을 입력·요청·대리 제출하지 않습니다.
- LLM API 키(`OPENROUTER_API_KEY`)는 `.env` 또는 셸 환경 변수로만 주입하고 커밋하지 않습니다.

## 3. 안전 기본값

- 수집·초안·발행 미리보기는 `--dry-run`으로 먼저 확인할 수 있으며, `run` 파이프라인은 승인·발행을 절대 하지 않습니다.
- 발행 기본 공개 범위는 `private`입니다. 공개 전환은 사용자가 초안의 `visibility`를 `public`으로 승인한 경우에만 일어나며, 편집기의 비공개→공개 확인 팝업을 처리합니다.
- 승인은 초안 canonical JSON의 SHA-256 digest에 묶입니다. 초안·태그·블록·미디어가 바뀌면 기존 승인은 무효화되고, 발행은 승인 누락·digest 불일치를 이름 있는 이유(`not_approved`, `digest_mismatch`)로 거부합니다.
- 편집기 되읽기(readback)가 기대 내용과 다르면 `editor_readback_mismatch`로 거부하고 저장·발행 없이 탭을 닫습니다.
- 편집기 복원 팝업(`.se-popup-alert-confirm`의 "작성 중인 글"/"이어서 작성" 문구)이 보이면 아무것도 누르거나 입력하기 전에 기본값으로 `restore_prompt_present`로 거부하며, 취소로 다른 초안을 자동 폐기하지 않습니다. 운영자가 전용 Chrome에서 직접 해소합니다. `--allow-restore-cancel`은 사용자가 명시적으로 선택한 경우에만 팝업의 취소 버튼을 눌러 남은 자동저장 초안을 폐기하고 진행하는 옵트인이며, 자기 초안에만 사용해야 합니다.
- `publish`/`publish --rehearse`는 편집기 SPA 준비(타이틀 표시와 늦게 뜨는 복원 팝업 재확인)를 최대 20초 기다리며, 시간 초과는 `editor_not_ready`로 멈춥니다.
- 발행 레이어는 상단 `tpb.publish`로 열고 `#tag-input`이 보일 때만 진행하며, 열리지 않으면 커밋 전에 `publish_layer_not_open`으로 거부합니다. 실제 편집기 기본 공개범위가 공개일 수 있으므로 `label[for="open_private"]`를 눌러 `#open_private` 체크를 확인한 뒤에만 비공개로 커밋합니다.
- 발행 버튼(`tpb*i.publish`)을 한 번 누른 뒤의 예외·시간 초과는 `unknown`으로 기록하며 **자동 재시도하지 않습니다**. 파이프라인 단계는 멱등하지만 발행은 글당 한 번만 허용됩니다: 같은 글에 `started`/`unknown`/`published` 발행 시도가 있으면 사람이 대조할 때까지 새 발행을 거부(`publish_in_progress`, `publish_outcome_unknown`, `already_published`)하고, `publish.lock` 단일 인스턴스 잠금으로 동시 발행을 막습니다(`publish_lock_busy`).
- 발행·리허설은 `--rehearse`를 먼저 실행해 실제 편집기에서 전체 조판과 되읽기를 확인한 뒤 진행하는 것을 권장합니다.
- **검증 상태(v0.1):** v0.1은 로컬 모의 SmartEditor fixture(`tests/fixtures/mock_editor.html`, 2026-12 실측 DOM 구조 반영)와 모의 PostView iframe fixture(`tests/fixtures/mock_post.html`)로 자동 검증했고, 2026-12-21 운영자 소유 블로그의 비공개 테스트 글 1건(텍스트 1블록)에서 CLI rehearsal·private publish·verify를 1회 확인 후 삭제했습니다(공개 발행·다른 블록·댓글·노출/성장 라이브는 당시 미검증; 이후 v0.4·공개 발행·persona LLM·성장 리포트 라이브로 해소 — `docs/blocks.md` 참조). SPA 대기, `--allow-restore-cancel`, PostView 콘텐츠 프레임/`비공개` 마커 파서는 2026-12 실측 관찰을 반영했지만, 실제 발행 전 자기 블로그에서 `publish --rehearse`와 `verify`로 먼저 확인해야 합니다.

## 4. 데이터 처리

- 상태·초안·미디어는 `NAVER_BLOG_HOME`(기본 `~/.naver-blog-automation`) 아래 로컬에만 저장됩니다.
- 발행 결과 검증은 `receipts/<post_id>/` 아래 JSON 영수증과 스크린샷 PNG를 저장합니다. 영수증에는 공개 글의 관찰 내용과 비교 결과가 포함됩니다.
- 공개 글 검증은 비로그인 HTTP 조회로, 비공개 글 검증은 로그인된 CDP 탭으로 읽습니다. 공개 글의 비로그인 HTTP가 데스크톱 빈 셸만 반환하면 모바일 PostView(`m.blog.naver.com`) HTML로 폴백합니다. 비공개 글에 사용할 로그인 세션이 없으면 `unverified`로 남기며 `failed`로 바꾸지 않습니다.
- 텔레메트리·원격 수집은 없습니다. 알림 웹훅을 설정하면 이벤트 제목·요약만 보내고 본문·비밀값은 보내지 않습니다.
- `.env`, `state.db*`, `runs/`, `receipts/`, `posts/`, `config/config.yaml`은 `.gitignore`로 저장소에서 제외합니다.

## 5. 공개 저장소 데이터 원칙

- 이 공개 저장소에는 일반 데모 값(`your-naver-blog-id`, `example.go.kr`, `example.com`)만 둡니다.
- 실제 블로그 아이디, 실명, 개인 홈 디렉터리 경로, 실제 글 URL, 쿠키, 스크린샷, 비밀값을 커밋하지 마세요.
- 테스트는 네트워크나 실제 네이버에 접속하지 않으며, 로컬 모의 편집기(`tests/fixtures/mock_editor.html`)와 주입한 가짜 HTTP/드라이버만 사용합니다.


## 6. v0.2 추가: 페르소나·댓글 자동화 위험과 기본값

- 댓글 자동화는 글 발행보다 계정 제재 위험이 큽니다. 네이버는 비공식 자동화, 반복적·홍보성 댓글, 자동 팔로우/언팔로우를 제한할 수 있으며 정책은 예고 없이 바뀝니다. 이 키트는 댓글 자동 탐색, 자동 팔로우, 대량 댓글 작성 기능을 두지 않습니다.
- 보수적 기본 상한: KST 날짜 기준 `posted`와 `unknown` 시도를 합쳐 하루 10건(`comments.max_per_day`), 마지막 `posted`/`unknown` 시도(`finished_at`, 없으면 `started_at`) 후 최소 300초 5분(`comments.min_interval_seconds`), 대기 답글 50건(`comments.max_pending`). 결과가 불확실한 `unknown` 제출도 예산을 씁니다. 상한을 낮추는 방향으로만 조정하고, 대량 댓글에 사용하지 마세요.
- 기본 존댓말 가드(`comments.require_polite: true`)는 해요체/존댓말로 끝나지 않는 답글을 최대 3회 교정 후 거부합니다(`comment_polite_guard`). 스팸 댓글과 내 블로그(`blog_id`) 작성 댓글은 가져올 때 `skipped`로 두고 초안을 만들지 않습니다.
- 답글 초안은 마크업(HTML, 마크다운, 편집기 토큰, 체크리스트/목록 기호)을 제거하고 링크·URL을 금지합니다(`comment_link_forbidden`). 페르소나 신원 용어·금지 표현이 글/댓글에 나타나면 `persona_identity_leak`로 거부합니다.
- 댓글 신원은 `(post_url, comment_id)`입니다. 같은 `comment_id`가 다른 글 URL에 있으면 별개 댓글로 취급하고 답글·시도·되읽기·승인도 두 값을 함께 묶어 다른 글의 댓글과 섞이지 않게 합니다.
- 게시·리허설은 입력 전에 대상 댓글을 선택·확인하며 대상이 없으면 타자를 치기 전에 `comment_target_not_found`로 거부합니다. 되읽기의 대상 댓글 id가 초안과 다르면 `comment_readback_mismatch`로 등록하지 않고 닫습니다. 등록 클릭 전 기존 댓글을 스냅샷하고, 클릭 후 새로 생긴 댓글 항목이 정확히 일치할 때만 성공으로 보고 새 댓글 id를 `posted_comment_id`로 저장합니다(기존 댓글 부분 문자열·같은 본문은 성공 아님).
- 댓글 게시는 사람이 승인한 digest와 정확히 일치할 때만 허용하며(`not_approved`, `digest_mismatch`), 승인 없이 `--dry-run`/리허설 외 게시하지 않습니다. once-only 가드는 답글 id가 아니라 대상 댓글 `(post_url, comment_id)`에 묶여 새 초안·새 `reply_id`로도 우회할 수 없으며(`comment_already_posted`, `comment_outcome_unknown`, `comment_in_progress`), 등록 클릭 이후 실패는 `unknown`으로 기록하고 자동 재시도하지 않습니다. `comments.lock`으로 동시 실행을 막습니다(`comment_lock_busy`).
- 수집한 댓글(작성자, 본문, 게시글 URL), 페르소나 표본과 프로필, 답글 영수증은 `NAVER_BLOG_HOME` 아래 로컬에만 저장됩니다. 개인정보가 포함될 수 있으므로 `state.db`, `persona/`, `receipts/`를 공개 저장소·외부로 내보내지 마세요. 알림 웹훅에는 댓글 본문을 보내지 않습니다.
- **검증 상태(v0.2, v0.4 갱신):** 모의 CBOX 페이지와 가짜 LLM 전송 테스트를 유지하며, 2026-12-22 Oracle A1에서 실제 PostView 댓글 DOM으로 자기 공개 테스트 글의 자기 댓글 수집 → LLM 초안 → digest 승인 → 리허설 → 게시 → 새 댓글 id/본문 되읽기(`verified`)를 확인한 뒤 테스트 글과 댓글을 삭제했습니다. 실제 사용 전에는 그래도 자기 블로그에서 `comments post <reply_id> --rehearse`로 먼저 확인하세요. 2026-12-22 로컬 Chrome에서 공개 테스트 글 공개 발행 → 로그아웃 데스크톱/모바일 노출(HTTP 200) → `verify` verified → 삭제(로그아웃 404)까지 확인했고, 페르소나 `--llm` OpenRouter 보강과 실제 라이브 상태 기반 성장 스냅샷·리포트도 확인했습니다.

## 7. v0.2 추가: 노출·성장·교류 계획

- 검색 노출 확인(`exposure`)은 네이버 블로그 검색 결과 페이지를 비로그인 읽기 전용 HTTP GET으로만 가져오며, 로그인·쿠키·자격 증명을 사용하거나 저장하지 않습니다. 요청 사이 `exposure.delay_seconds`(기본 2초) 대기하고 `--dry-run`은 네트워크와 DB를 건드리지 않습니다.
- 교류 계획(`engagement`)은 후보 정리와 일일 제안만 하며 자동 방문·자동 팔로우·자동 댓글·자동 좋아요를 하지 않습니다. 계획은 메시지를 보내지 않으며, 실제 댓글은 반드시 `comments`의 사람 승인 digest·상한·once-only 경로를 거칩니다. 후보 데이터에는 다른 블로그의 이름·URL·활동 정보가 포함될 수 있으므로 공개 저장소나 외부로 내보내지 마세요.
- 성장 지표(`growth`)는 네이버가 제공하지 않는 조회·공감·댓글 수를 운영자가 내보낸 파일로만 가져오며, `state.db`의 `growth_metrics`와 `growth_snapshots`에 로컬 저장됩니다. 텔레메트리·원격 전송은 없고, HTML 리포트는 스크립트·외부 네트워크 자원 없이 이스케이프된 정적 HTML입니다.
- **검증 상태(v0.2, v0.4 갱신):** 노출 파싱은 2026-12-22 Oracle A1에서 읽기 전용 실제 네이버 검색 결과(공개 글 순위 4/30, `not_found`+`exposure_missing` 경고)로 확인했습니다. 성장은 실제 공개/검증 발행 상태로 `growth snapshot`·마크다운 리포트를 생성해 확인했고(지표는 운영자 내보내기 파일 기반), 교류 계획은 로컬 fixture와 모의 HTTP로만 검증되었으며 실제 이웃 그래프는 라이브 미검증입니다.

## 8. v0.3: selfcheck, login-check, Place 리뷰

- `selfcheck` 기본 모드는 임시 상태에서 블록 기능을 오프라인으로만 검사합니다. 네트워크, CDP, LLM을 쓰지 않고 API 키도 읽지 않습니다. `--live`는 설정·상태 디렉터리, loopback CDP 도달, 편집기 준비 앵커, 대상 블로그 일치, 로그인 세션을 점검합니다. 직접 연 탭에서 편집기 URL을 한 번 열되(일반 GET) 클릭, 입력, 발행, 상태 쓰기, 로그인을 하지 않으며, 페이지 자체 자동저장 상태는 남을 수 있습니다.
- `login-check`는 loopback CDP로 세션을 확인합니다. 직접 연 탭에서 편집기 앵커가 뜬 뒤에만 `logged_in`을 보고하며, 클릭·입력·발행·상태 쓰기는 없습니다. 로그인 폼을 채우지 않고, 자격 증명을 묻거나 저장하지 않습니다. 대상 블로그가 맞고 `logged_in`일 때만 종료 코드 0입니다.
- 네이버 Place 방문리뷰 자동 등록은 포함하지 않습니다. 영수증·방문 인증 기반 리뷰를 대신 제출하면 약관·계정 제재 위험이 커서, 가능성 조사([naver-review-research.md](naver-review-research.md))로만 둡니다. `selfcheck`는 이 항목을 `info`로만 보고합니다.
