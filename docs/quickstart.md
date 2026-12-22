# Quickstart

이 문서는 공개 키트를 처음부터 로컬에서 실행하는 순서입니다. 모든 예시 값은 일반 데모 값입니다.

## 1. 설치

```bash
git clone https://github.com/<your-github-account>/naver-blog-automation.git
cd naver-blog-automation
uv sync
uv run playwright install chromium   # 미디어 렌더·발행용 (macOS/Linux)
```

Python 3.12 이상이 필요하며 `uv`가 자동으로 맞춰 줍니다.

## 2. 전용 Chrome 프로필 + CDP 실행

운영자의 평소 Chrome 프로필을 쓰지 말고, 블로그 자동화 전용 프로필을 따로 띄워 CDP 포트를 엽니다. `NAVER_CDP_ENDPOINT`는 반드시 loopback(`127.0.0.1`)이어야 합니다.

```bash
# macOS 예시
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --user-data-dir="$HOME/chrome-naver-blog" \
  --remote-debugging-port=9222 \
  --remote-debugging-address=127.0.0.1
```

Linux에서는 `google-chrome` 또는 `chromium` 바이너리 경로를 사용합니다. 이 창에서 네이버에 **직접 한 번 로그인**합니다. 이 키트는 네이버 비밀번호·쿠키를 저장하지 않으며 로그인 정보를 대신 입력하지 않습니다.

로그인이 만료되면 발행·리허설·검증이 `needs_login`(또는 `naver_login_required`)으로 멈춥니다. 이때는 이 전용 Chrome 창에서 네이버에 다시 로그인한 뒤 같은 명령을 다시 실행하세요. 키트는 로그인 화면을 자동으로 채우지 않습니다.

## 3. 환경 변수

```bash
cp .env.example .env
# .env 를 열어 OPENROUTER_API_KEY, NAVER_BLOG_ID, NAVER_CDP_ENDPOINT, NAVER_BLOG_MODEL 값을 채웁니다.
set -a
source .env
set +a
```

`.env`는 커밋하지 않습니다. 셸 환경 변수가 이미 있으면 `.env` 값보다 우선합니다.

## 4. 초기화와 상태 확인

```bash
uv run naver-blog init
uv run naver-blog doctor
```

`init`은 `$NAVER_BLOG_HOME`(기본 `~/.naver-blog-automation`) 아래에 `config/config.yaml`, `config/sources.yaml`, `knowledge/example.md`와 상태 디렉터리를 만듭니다. `config/config.yaml`에서 `blog_id`, `model`, `draft_weekdays`, `official_suffixes`, `official_hosts`, `visibility`(기본 `private`)를 조정합니다. `config/sources.yaml`에 RSS/Atom 또는 HTML 소스를 등록합니다.

`doctor`는 설정 파일, 소스 레지스트리, 환경 변수, 상태 디렉터리, CDP 주소/연결, 대상 블로그 아이디, 로그인 상태를 점검합니다.

이어서 블록 자체 점검을 돌립니다. 개발·기여 순서는 [../AGENTS.md](../AGENTS.md), 블록 표는 [blocks.md](blocks.md)입니다.

```bash
uv run naver-blog selfcheck
uv run naver-blog selfcheck --json
uv run naver-blog login-check
uv run naver-blog login-check --json
```

- `selfcheck` 기본값은 오프라인입니다. 네트워크, CDP, LLM 없이 임시 상태에서 블록 기능을 검사하며, 설정이나 API 키가 없어도 됩니다. `skip`은 실패가 아닙니다. `--json`은 `version`, `live`, `ok`, `checks` 객체 하나를 출력합니다. `checks[].status`는 `ok`, `fail`, `skip`, `info`입니다.
- `selfcheck --live`는 설정·상태 디렉터리, loopback CDP 도달, 대상 블로그 일치, 로그인 세션을 점검합니다. 직접 연 탭에서 편집기 페이지를 한 번 열어(일반 GET) 보이는 편집기 앵커가 뜬 뒤에만 세션을 판단하고, 클릭·입력·발행·상태 쓰기·로그인은 하지 않습니다(페이지 자체 자동저장 상태는 남을 수 있음). 라이브 실패는 명령을 실패로 끝냅니다. CDP가 떠 있을 때 실행하세요.
- `login-check`는 loopback CDP로 세션을 확인합니다. 직접 연 탭에서 편집기 URL을 한 번 열어 편집기 앵커가 뜬 뒤에만 `logged_in`을 보고하며, 클릭·입력·발행·상태 쓰기는 없습니다. 사람용 출력은 `logged_in <blog_id>`, `needs_login <blog_id>`, `error: <reason>`(편집기 시간 초과는 `editor_ready_timeout`)입니다. 대상이 맞고 로그인된 경우에만 종료 코드 0입니다. 로그인 폼은 채우지 않습니다. 만료되었으면 2절의 전용 Chrome 창에서 직접 다시 로그인한 뒤 같은 명령을 다시 실행합니다.

## 5. 파이프라인 실행

```bash
# 수집: 먼저 dry-run으로 확인
uv run naver-blog collect --dry-run
uv run naver-blog collect

# 토픽 순위와 초안 (초안 요일: 기본 월/수/금, KST)
uv run naver-blog rank --date 2026-01-05
uv run naver-blog draft --date 2026-01-05 --dry-run
uv run naver-blog draft --date 2026-01-05

# 검증과 검토
uv run naver-blog check <post_id>
uv run naver-blog review list
uv run naver-blog review show <post_id>

# 승인 게이트: review show에 표시된 digest를 그대로 넘깁니다
uv run naver-blog approve <post_id> --digest <sha256>
# 반려: uv run naver-blog reject <post_id> --note "이유"

# 발행 전 리허설(실제 편집기에 조판 후 저장·발행 없이 버림) → 발행(기본 비공개) → 결과 검증
uv run naver-blog publish <post_id> --dry-run   # 브라우저 열지 않고 계획만 출력
uv run naver-blog publish <post_id> --rehearse  # 먼저 리허설: 조판+되읽기, 영수증 후 탭 버림
uv run naver-blog publish <post_id>
uv run naver-blog publish <post_id> --allow-restore-cancel  # 남은 자동저장 초안 팝업의 취소를 명시적으로 누름(폐기)
uv run naver-blog verify <post_id>
```

- `publish <post_id>`는 `approve`로 묶인 digest와 현재 초안 digest가 정확히 같을 때만 진행하며, 승인이 없거나 다르면 `not_approved`/`digest_mismatch`로 거부합니다. `--dry-run`과 `--rehearse`도 승인 확인을 거칩니다.
- `publish`와 `--rehearse`는 편집기 SPA가 준비될 때까지(`.se-documentTitle`/`.se-title-text` 표시, 타이틀 뒤 늦게 뜨는 팝업 재확인) 최대 20초 기다리고, 시간 초과는 `editor_not_ready`로 멈춥니다.
- `--rehearse`는 실제 SmartEditor에서 제목·문단·소제목·인용·이미지·표·구분선을 조판하고 편집기 DOM을 되읽어 본문 기대값과 비교합니다. 발행 레이어는 열지 않으며 저장·발행 버튼을 누르지 않은 채 탭을 닫고 `receipts/<post_id>/`에 JSON과 PNG 영수증을 남깁니다(영수증 경로 출력). 불일치는 `editor_readback_mismatch`로 거부합니다. 실제 블로그에서는 자동저장 초안이 남을 수 있으므로 작성 중인 초안이 있는 계정에서는 리허설을 반복하지 마세요.
- 편집기 시작 시(또는 타이틀 표시 직후) `.se-popup-alert-confirm`에 "작성 중인 글이 있습니다/이어서 작성하시겠습니까?" 복원 팝업이 보이면 클릭·입력 전에 `restore_prompt_present`로 멈춥니다. 키트는 취소(초안 폐기)를 자동으로 누르지 않으며, 운영자가 전용 Chrome에서 직접 확인/취소를 결정합니다. `--allow-restore-cancel`을 명시한 경우에만 팝업 안의 취소 버튼(`.se-popup-button-cancel` 또는 정확한 텍스트 `취소`)을 눌러 남은 자동저장 초안을 폐기하고 진행합니다. 자기 초안에만 사용하세요.
- 실제 발행은 편집기 되읽기 뒤 상단 `[data-click-area="tpb.publish"]`로 발행 레이어(`#tag-input`)를 열어야 진행합니다(열리지 않으면 커밋 전에 `publish_layer_not_open`). 레이어에서 태그를 비우고 승인 태그를 Enter로 입력하며, 공개범위 라벨(`label[for="open_private"]`/`label[for="open_public"]`)을 눌러 라디오(`#open_private`/`#open_public`)의 체크를 확인합니다(실제 기본값이 공개일 수 있어 비공개를 명시적으로 선택·확인). `#radio_time1`이 있으면 현재 시각을 확인하고, 카테고리가 빈 값이면 레이어의 현재 선택을 그대로 둡니다. 커밋은 `[data-click-area="tpb*i.publish"]`를 한 번만 누르고 확인 팝업(`.se-popup-button-confirm`)이 보이면 처리한 뒤 `PostView`/`logNo=`/`/<blog>/<digits>` URL을 기다립니다. 커밋 뒤 예외·시간 초과는 `unknown`으로 기록되고 자동 재시도하지 않습니다.
- `verify <post_id>`는 공개 글은 비로그인 HTTP 조회, 비공개 글은 로그인된 CDP 탭으로 읽어 제목·본문·블록 순서·이미지 수/순서·인용·표·태그·공개범위·카테고리를 비교하고 `receipts/<post_id>/`에 영수증을 저장합니다. 실측 PostView처럼 최상위 페이지에 프레임이 있으면 `.se-main-container`(없으면 `.se-title-text`)가 있는 콘텐츠 프레임을 최대 12초 기다려 찾아 읽습니다. 비공개는 `.se-main-container` 밖의 짧은 요소에 정확한 텍스트 `비공개`가 보일 때만 판별하며(마커가 없으면 추정하지 않음), 기대가 비공개인데 마커가 없으면 `visibility_mismatch`로 불일치 처리하고 `verified`로 만들지 않습니다. 공개 범위 기본값은 공개 HTTP 조회에만 적용됩니다. 공개 글의 비로그인 HTTP가 데스크톱 빈 셸만 반환하면 모바일 PostView(`m.blog.naver.com`) HTML로 폴백합니다. 비공개 글인데 세션이 없으면 `unverified`로 남기며 `failed`로 처리하지 않습니다.
- **검증 상태(v0.1–v0.4):** 로컬 모의 SmartEditor fixture(`tests/fixtures/mock_editor.html`, 2026-12 실측 DOM 구조 반영)와 모의 PostView iframe fixture(`tests/fixtures/mock_post.html`)로 자동 검증합니다. 실제 네이버에서는 2026-12-21/22 비공개 텍스트 발행·되읽기, 2026-12-22 Oracle A1에서 소제목·인용(line/corner+출처)·구분선·3×2 표·이미지+캡션 비공개 발행·되읽기(`verified`)를 확인한 뒤 테스트 글을 삭제했습니다. 2026-12-22 실제 PostView 댓글 DOM 수집·게시·검증(verified)과 로컬 Chrome 공개 테스트 글 공개 발행 → 로그아웃 데스크톱/모바일 노출(HTTP 200) → `verify` verified → 삭제(로그아웃 404), 페르소나 `--llm` OpenRouter 보강, 실제 라이브 상태 기반 성장 스냅샷·리포트도 확인했습니다. 테스트 글·댓글은 삭제했습니다. 실제 발행 전에 반드시 자기 블로그에서 `publish <post_id> --rehearse`와 `verify`로 먼저 확인하세요.
- 발행은 글당 한 번만 허용됩니다. 같은 글에 `started`/`unknown`/`published` 발행 시도가 있으면 사람이 대조할 때까지 새 발행을 거부(`publish_in_progress`, `publish_outcome_unknown`, `already_published`)하며, 동시 실행은 `publish.lock`으로 막고 `publish_lock_busy`로 멈춥니다. 자동 재시도하지 않습니다.
- 발행·리허설·검증이 `needs_login` 또는 `naver_login_required`로 멈추면 전용 Chrome 프로필에서 다시 로그인한 뒤 같은 명령을 재실행하세요. 약관·책임·보안 고지는 [security.md](security.md)를 봅니다.

`uv run naver-blog run --dry-run`은 collect → rank → draft 계획까지만 출력하고 아무것도 쓰지 않습니다. 실제 `run`은 초안 요일에만 초안을 만들고 검증·미리보기·"needs review" 알림까지 수행하며, 승인과 발행은 하지 않습니다.

## 6. 스케줄 예시

```bash
uv run naver-blog schedule print --format launchd
uv run naver-blog schedule print --format cron
```

생성된 launchd plist / cron 예시는 KST 기준 매일 07:00에 `naver-blog run`을 호출합니다. 실제 등록은 운영자가 직접 하며, 리포지토리에는 템플릿 예시(`scripts/schedule/`)만 둡니다.

## 7. 테스트

```bash
uv run ruff check .
uv run pytest -q
NAVER_BLOG_BROWSER_TESTS=1 uv run pytest -q
python3 scripts/check_blocks.py
```

오프라인 단위 테스트는 네트워크·실제 Chrome 없이 실행됩니다. 브라우저 스크린샷 테스트는 `NAVER_BLOG_BROWSER_TESTS=1`일 때만 실행되며 Chromium 설치가 필요합니다.


## 8. v0.2: 페르소나와 댓글

### 페르소나

```bash
uv run naver-blog persona extract --name my-style --from sample1.md sample2.md \
  --identity-term demo-blog --llm
uv run naver-blog persona show my-style
uv run naver-blog persona list
uv run naver-blog persona use my-style
uv run naver-blog draft --date 2026-01-05 --persona my-style
```

- `extract`는 표본 글에서 해요체/합니다체/반말 어미 비율, 평균 문장·문단 길이, 이모지·느낌표·물음표 빈도, 목록·소제목·인사말·CTA 구조 습관을 결정론적으로 계산합니다. `--llm`은 선택이며 실패하거나 JSON이 잘못되면 결정론적 결과로 폴백합니다(2026-12-22 OpenRouter 실제 호출로 보강 확인).
- 프로필은 `$NAVER_BLOG_HOME/persona/<name>.json`과 state `personas`에 저장됩니다. 활성 페르소나는 state 설정 `active_persona`가 config `persona.active`보다 우선하며, `draft --persona NAME`은 호출 시점에만 덮어씁니다. `run`도 활성 페르소나를 사용합니다.
- 블로그 프롬프트에는 어투·어미·길이·구조 습관·블로그 규칙이 들어가고, 댓글/답글에는 어투·어미·이모지 빈도·금지어·신원 용어·댓글 규칙만 들어갑니다. `identity_terms`/`forbidden`이 결과에 나타나면 `persona_identity_leak`로 거부합니다.

### 댓글

```bash
# 댓글 가져오기/수집
uv run naver-blog comments import comments.json
uv run naver-blog comments collect --post-url https://blog.example/123 --dry-run
uv run naver-blog comments collect --post-url https://blog.example/123
uv run naver-blog comments list --status new

# 초안 → 승인 → 게시(리허설 먼저) → 검증
uv run naver-blog comments draft --all --dry-run
uv run naver-blog comments draft --all
uv run naver-blog comments show <reply_id>
uv run naver-blog comments approve <reply_id> --digest <sha256>
uv run naver-blog comments post <reply_id> --dry-run
uv run naver-blog comments post <reply_id> --rehearse   # 입력+되읽기+영수증, 등록 버튼 누르지 않음
uv run naver-blog comments post <reply_id>
uv run naver-blog comments verify <reply_id>
uv run naver-blog comments stats
```

- `import`는 `{comment_id, post_url, text, author?, post_id?}` 목록을 `(post_url, comment_id)`로 중복 제거하고 `question`/`praise`/`spam`/`other`로 분류합니다. 댓글 신원은 `(post_url, comment_id)`라서 같은 `comment_id`가 다른 글 URL에 있으면 별개 댓글로 저장·조인됩니다. `spam`과 내 블로그 아이디(`blog_id`)가 쓴 댓글은 `skipped`로 저장되고 초안 대상에서 빠집니다.
- `draft`는 새 댓글의 답글을 해요체/존댓말 1~2문장으로 만들고 마크업을 제거합니다. 링크/URL(`comment_link_forbidden`), 신원 누출(`persona_identity_leak`), 빈 답글(`comment_empty`)은 거부하고, 존댓말이 아니면 최대 3회 교정 후 `comment_polite_guard`로 멈춥니다. 길이는 `comments.max_length`(기본 220자)로 자릅니다.
- 승인은 `sha256(comment_id\npost_url\ntext)` digest와 정확히 일치해야 하며(`digest_mismatch`), 승인 전 `post`는 `not_approved`로 거부합니다.
- 게시·리허설은 입력 전에 대상 댓글을 먼저 선택합니다. 대상 댓글이 없거나 폼이 그 댓글에 묶이지 않으면 입력 전에 `comment_target_not_found`로 거부하고, 되읽기의 대상 댓글 id가 초안과 다르면 `comment_readback_mismatch`로 등록하지 않고 닫습니다.
- 등록 클릭 전 기존 댓글 id를 스냅샷하고, 클릭 후에는 기존에 없던 새 댓글 항목의 정규화 본문(과 페이지가 노출하면 대상 댓글)이 정확히 일치할 때만 `posted`로 봅니다. 기존 댓글의 부분 문자열·같은 본문은 성공으로 치지 않으며, 새 항목이 없으면 `unknown`으로 기록합니다. 성공한 새 댓글 id는 시도에 `posted_comment_id`로 저장됩니다.
- 상한은 게시 전에 확인합니다: KST 날짜 기준 `posted`+`unknown` 시도 `comments.max_per_day`(기본 10), 마지막 `posted`/`unknown` 시도(`finished_at`, 없으면 `started_at`) 후 `comments.min_interval_seconds`(기본 300초), 대기 답글 `comments.max_pending`(기본 50). 초과 시 각각 `comment_daily_cap_reached`, `comment_interval_not_elapsed`, `comment_backlog_cap_reached`로 멈춥니다. `unknown` 제출도 상한과 간격 예산을 씁니다.
- 게시는 글 발행과 같은 once-only 규칙이되 대상 댓글 `(post_url, comment_id)` 단위입니다. 같은 댓글에 `posted`/`unknown`/`started` 시도가 있으면 새 `reply_id`·다른 본문으로 다시 초안/승인해도 `comment_already_posted`/`comment_outcome_unknown`/`comment_in_progress`로 거부하며, `draft`/`queue`/게시·리허설 모두 브라우저를 열기 전에 같은 가드를 적용합니다. 등록 클릭 후 실패는 `unknown`으로 기록하고 자동 재시도하지 않습니다. `comments.lock`이 겹치면 `comment_lock_busy`입니다. `failed`(클릭 전 실패)만 새 `reply_id`로 다시 시도할 수 있습니다.
- `verify`는 최신 시도에 저장된 `posted_comment_id`의 댓글 항목을 찾아 본문과 대상 댓글을 대조하고 일치할 때만 `verified`입니다. id가 페이지에 없으면 `mismatch`, 기록된 id가 없거나 세션이 없으면 `unverified`이며 `receipts/comments/<reply_id>/`에 JSON/PNG 영수증을 남깁니다. 게시 시도가 없으면 `no_comment_attempt`입니다.
- **검증 상태(v0.2, v0.4 갱신):** 모의 CBOX 페이지로 자동 검증하고, 2026-12-22 Oracle A1에서 실제 PostView 댓글 DOM으로 자기 공개 테스트 글의 자기 댓글 수집·LLM 초안·승인·리허설·게시·되읽기(`verified`)를 확인한 뒤 테스트 글과 댓글을 삭제했습니다. 실제 게시 전에는 자기 블로그에서 `--rehearse`로 먼저 확인하세요.

## v0.2 추가: 노출·성장·교류 계획

### 검색 노출 확인 (`exposure`)

```bash
uv run naver-blog exposure check --query "예시 검색어" --url https://blog.naver.com/your-naver-blog-id/1 --dry-run
uv run naver-blog exposure check --query "예시 검색어" --query "두 번째 검색어" --url https://blog.naver.com/your-naver-blog-id/1 --top-n 30
uv run naver-blog exposure check --post-id <post_id> --dry-run   # 최신 발행 시도 URL과 초안 제목을 기본값으로 사용
```

- `--post-id`를 주면 그 글의 최신 발행 시도 `target_url`을 대상으로 삼고, `--query`가 없으면 초안 제목을 검색어로 씁니다. 발행 시도에 대상 URL이 없으면 `no_target_url`로 거부합니다.
- 검색어 여러 개는 `exposure.delay_seconds`(기본 2초) 간격으로 확인합니다. `--dry-run`은 HTTP 요청과 DB 쓰기를 하지 않습니다.
- 결과는 로컬 `state.db`의 `exposure_checks`에 저장되며, 대상이 상위 N개 밖이면 `exposure_missing` 경고 알림을 보냅니다.

### 성장 지표 가져오기·스냅샷·리포트 (`growth`)

`metrics.json`은 다음 형식의 배열(또는 `{"metrics": [...]}`)입니다.

```json
[
  {"date": "2026-01-10", "url": "https://blog.naver.com/your-naver-blog-id/1", "post_id": "2026-01-05-example-1a2b", "title": "예시 글", "views": 120, "likes": 8, "comments": 2}
]
```

```bash
uv run naver-blog growth import metrics.json
uv run naver-blog growth snapshot --day 2026-01-15 --days 30
uv run naver-blog growth report --days 30 --format md
uv run naver-blog growth report --days 30 --format json --out growth.json
uv run naver-blog growth report --days 30 --format html --out growth.html
```

- `import`는 `(date, url)` 기준으로 upsert하고, 날짜·음수·타입 오류는 `invalid_metric_row`로 거부합니다. `views`/`likes`/`comments`는 `null`이어도 되며 합계에서 제외합니다.
- `snapshot`은 KST 기준일(`--day`, 기본 오늘)의 최근 `--days`(기본 `growth.default_days: 30`) 창을 집계해 `growth_snapshots`에 하루 한 건 upsert합니다.
- `report`는 기본 Markdown을 표준 출력으로 보내고 `--out`을 주면 파일로 쓰고 경로를 출력합니다.

### 교류 후보·계획·실행 기록 (`engagement`)

`candidates.json`은 다음 형식의 배열(또는 `{"candidates": [...]}`)입니다.

```json
[
  {"blog_id": "demo-neighbor", "url": "https://blog.naver.com/demo-neighbor", "name": "이웃 블로그", "tags": ["세금", "절약"], "last_post_at": "2026-01-14", "commented_on_us": 1, "posts_last_30d": 8, "posts_per_day_max": 1.5, "neighbor_count": 120, "business": false, "ads": false}
]
```

```bash
uv run naver-blog engagement import candidates.json
uv run naver-blog engagement vet
uv run naver-blog engagement plan --date 2026-01-15 --limit 5
uv run naver-blog engagement list --status planned
uv run naver-blog engagement record demo-neighbor --date 2026-01-15 --status done --note "댓글 남김"
uv run naver-blog engagement list --status done
```

- `import`는 가져온 뒤 바로 vetting 결과(`pool` 또는 `dropped`+이유)를 저장합니다. 기존에 `dropped`인 후보는 `force=True` 없이 다시 가져와도 유지됩니다.
- `vet`는 `pool` 후보를 현재 기준으로 다시 검사합니다. `plan`은 후보를 다시 검사한 뒤 일일 계획을 만들며 같은 날짜에 다시 실행하면 기존 계획을 그대로 반환합니다(`--force`면 그날의 `planned` 행을 지우고 다시 계산).
- 일일 상한은 `min(--limit 또는 engagement.max_actions_per_day, engagement.max_actions_per_day)`이고, 그날 이미 `done`/`skipped`로 기록한 실행 수도 상한에 포함합니다. 최근 `engagement.cooldown_days` 안에 교류한 블로그는 제외합니다.
- 계획은 제안만 합니다. 방문·팔로우·댓글을 자동으로 하지 않으며, 실제 댓글은 `comments` 승인과 상한을 거쳐야 합니다.

## always-on server (Linux)에서 실행

키트 프로세스는 서버 호스트에서 실행합니다. `NAVER_CDP_ENDPOINT`는 그 호스트의 loopback인 `http://127.0.0.1:9222`만 사용합니다. 공개 주소나 LAN 주소로 CDP를 열지 않습니다.

브라우저와 키트가 같은 호스트에 있으면, 전용 프로필로 Chrome을 loopback에만 붙입니다.

```bash
google-chrome \
  --user-data-dir="$HOME/chrome-naver-blog" \
  --remote-debugging-port=9222 \
  --remote-debugging-address=127.0.0.1
```

브라우저가 다른 머신에 있으면, 그 디버깅 포트를 키트가 도는 호스트의 `127.0.0.1:9222`로 넘깁니다. 작업 머신에서 서버의 loopback 브라우저에 닿게 하려면 SSH 로컬 포트를 엽니다.

```bash
ssh -L 9222:127.0.0.1:9222 <user>@<server>
```

이 터널은 작업 머신의 `127.0.0.1:9222`를 서버의 loopback 9222로 보냅니다. 키트를 서버에서 실행하는데 브라우저가 작업 머신에 있으면 방향이 반대입니다. 작업 머신에서 서버로 원격 포트를 넘깁니다.

```bash
ssh -R 9222:127.0.0.1:9222 <user>@<server>
```

어느 쪽이든 키트가 붙는 주소는 `http://127.0.0.1:9222`입니다. 프로필은 자동화 전용 디렉터리만 쓰고, 그 창에서 네이버에 한 번 직접 로그인합니다. 비밀번호 입력은 자동화하지 않습니다. `selfcheck --live`와 `login-check`도 이 loopback만 사용하고, 편집기 페이지를 한 번 열어 세션을 확인하되 클릭이나 로그인은 하지 않습니다. 호스트 이름, 계정 아이디, 실제 블로그 아이디는 명령 예시에 넣지 않습니다.
