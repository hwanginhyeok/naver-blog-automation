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
uv run naver-blog verify <post_id>
```

- `publish <post_id>`는 `approve`로 묶인 digest와 현재 초안 digest가 정확히 같을 때만 진행하며, 승인이 없거나 다르면 `not_approved`/`digest_mismatch`로 거부합니다. `--dry-run`과 `--rehearse`도 승인 확인을 거칩니다.
- `--rehearse`는 실제 SmartEditor에서 제목·문단·소제목·인용·이미지·표·구분선·태그·공개범위를 조판하고 편집기 DOM을 되읽어 기대값과 비교합니다. `receipts/<post_id>/`에 JSON과 PNG 영수증을 남기고 저장·발행 버튼을 누르지 않은 채 탭을 닫습니다. 불일치는 `editor_readback_mismatch`로 거부합니다.
- 실제 발행은 기본 비공개(`visibility: private`)이며, 초안이 `public`일 때 나오는 비공개→공개 확인 팝업을 처리합니다. 발행 버튼을 누른 뒤 예외가 나면 시도는 `unknown`으로 기록되고 자동 재시도하지 않습니다.
- `verify <post_id>`는 공개 글은 비로그인 HTTP 조회, 비공개 글은 로그인된 CDP 탭으로 읽어 제목·본문·블록 순서·이미지 수/순서·인용·표·태그·공개범위·카테고리를 비교하고 `receipts/<post_id>/`에 영수증을 저장합니다. 비공개 글인데 세션이 없으면 `unverified`로 남기며 `failed`로 처리하지 않습니다.
- **검증 상태(v0.1):** v0.1은 로컬 모의 SmartEditor fixture(`tests/fixtures/mock_editor.html`)에 대해서만 끝단 검증되었으며 실제 네이버 블로그에서는 미검증입니다. `browser.py`의 `SELECTORS`는 best-effort이므로 실제 발행 전에 반드시 자기 블로그에서 `publish <post_id> --rehearse`로 먼저 확인하세요. v0.1의 실제(live) 발행은 미검증 상태입니다.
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
