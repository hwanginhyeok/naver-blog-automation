# Naver Blog Automation Kit (v0.4)

로컬에서 혼자 운영하는 네이버 블로그 자동화 파이프라인입니다: 소스 수집 → 토픽 선별 → 한국어 초안 생성(LLM) → 결정론적 검증 → 표지·미리보기 이미지 → 사람 승인 게이트(digest) → SmartEditor 발행(기본 비공개) → 발행 결과 검증. 파이프라인 단계는 멱등하고 실패 시 멈추며(fail-closed), `--dry-run` 경로가 있습니다. 발행은 글당 한 번만 허용됩니다(`started`/`unknown`/`published` 발행 시도가 있으면 사람이 대조할 때까지 새 발행을 거부하고 자동 재시도하지 않음). 승인 없이는 절대 발행하지 않습니다.

블록 구조는 [docs/system-block-diagram.html](docs/system-block-diagram.html) (Mermaid: [docs/system-block-diagram.md](docs/system-block-diagram.md)), 계약 스펙은 [docs/architecture.md](docs/architecture.md)를 봅니다. 발행·약관·보안 고지는 [docs/security.md](docs/security.md)를 따릅니다.

## English (short)

A local-first, single-operator kit for a Naver Blog: collect official/press sources (RSS/Atom/HTML), rank topics, draft Korean posts through an OpenAI-compatible LLM, run deterministic verification and calculator hooks, render cover/preview PNGs from Jinja2 HTML, hold every post at a human approval gate bound to the exact draft digest, compose the approved post block-by-block into Naver SmartEditor ONE through a dedicated Chrome profile (CDP), publish (private by default), and read the post back to record an outcome receipt. Pipeline stages are idempotent, but publishing is once-only per post: a `started`/`unknown`/`published` attempt blocks new publishes until a human reconciles, and nothing auto-retries. Rehearse first with `publish <post_id> --rehearse` (composes and reads back without saving or publishing), then `publish`, then `verify`; a stale login stops with `needs_login`, and the operator signs in again in the dedicated Chrome profile (no credentials are stored or asked for). See the block diagram in `docs/system-block-diagram.html`, the build contract in `docs/architecture.md`, the step-by-step setup in [docs/quickstart.md](docs/quickstart.md), and terms/security notes in [docs/security.md](docs/security.md). License: MIT.

## 연결된 곳 / Where it is used

- **강의 영상**: [네이버 블로그 자동화, 실제 네이버에서는 이렇게 됩니다](https://www.youtube.com/watch?v=IH0dhk7TuKE) (YouTube @BE:Analogue, 8:56) — 실제 운영 중인 네이버 페이지·SmartEditor·검색·댓글 화면으로 이 키트의 단계를 따라가는 강의입니다.
- **AI로 같이 만들기 — 13번째 수업 주제**: [네이버 블로그 자동화](https://hwanginhyeok.github.io/ai-build-together/topics/naver-blog-automation/) — 이 키트의 19블록 구조를 오프라인 작은 버전으로 연습하는 공개 수업 자료. 수업 소개: [AI로 같이 만들기 1:1 레슨](https://hwanginhyeok.github.io/builder-hwang/class/)
- **포트폴리오**: [황인혁 포트폴리오 — 인성이 블로그 케이스](https://hwanginhyeok.github.io/portfolio/cases/insung-blog/)에서 이 키트를 공개 도구로 소개합니다.
- **하네스 도구**: HIH 하네스에서는 `naver-blog` 명령이 PATH(`~/bin/naver-blog`)와 `hih tools list`(`make` 영역, `naver-blog`) 도구로 등록되어 있습니다.

## 검증 상태 / Verification status (v0.1–v0.4)

`browser.py`의 `SELECTORS`는 2026-12 SmartEditor ONE 실측 DOM 앵커(`.se-content`, `.se-documentTitle .se-title-text`, `[data-click-area="tpb.publish"]`/`tpb*i.publish`, `#tag-input`, `#radio_time1`, `#open_private`/`#open_public`, `.se-popup-alert-confirm` 등)로 갱신했습니다. `publish`/`publish --rehearse`는 편집기 SPA가 준비될 때까지(`.se-documentTitle`/`.se-title-text` 표시, 타이틀 뒤 늦게 뜨는 팝업 재확인) 최대 20초 기다리며 시간 초과는 `editor_not_ready`로 멈춥니다. 편집 중인 글이 있다는 복원 팝업(`.se-popup-alert-confirm`의 "작성 중인 글"/"이어서 작성" 문구)이 보이면 아무것도 누르거나 입력하기 전에 `restore_prompt_present`로 거부하며, 취소(초안 폐기)를 자동으로 누르지 않습니다. 운영자가 전용 Chrome에서 직접 해소하세요. `--allow-restore-cancel`은 이 팝업의 취소를 명시적으로 눌러 남은 자동저장 초안을 폐기하는 옵트인이며 자기 초안에만 사용하세요. `verify`는 PostView 콘텐츠 프레임(`.se-main-container`/`.se-title-text`)을 찾아 본문을 읽고, `.se-main-container` 밖의 짧은 `비공개` 마커로 비공개를 판별합니다(마커 없으면 비공개로 추정하지 않아 불일치). 리허설은 발행 레이어를 열지 않지만 실제 블로그에서는 자동저장 초안이 남을 수 있으니 작성 중인 초안이 있는 계정에서는 `--rehearse`를 반복하지 마세요. SPA 대기·프레임 파서는 로컬 모의 fixture(`tests/fixtures/mock_editor.html`, `tests/fixtures/mock_post.html`)로 자동 검증했습니다. 2026-12-21 운영자 소유 블로그에서 CLI `publish --rehearse --allow-restore-cancel` → `publish`(비공개) → `verify`(verified)를 1회 실행하고 테스트 글을 삭제했습니다(제목·본문 텍스트 1블록 기준). 공개 발행, 이미지·표·인용 등 다른 블록, 댓글, 노출·성장의 라이브 경로는 여전히 미검증이므로 실제 발행 전에 자기 블로그에서 `publish <post_id> --rehearse`로 먼저 확인하세요. v0.3은 오프라인 `selfcheck`와 읽기 전용 `login-check`를 더합니다. 2026-12-22 Oracle Cloud A1 always-on 서버에서 `selfcheck --live`(26 ok, 편집기 준비 확인 포함), `login-check`, 텍스트 2문단 비공개 발행·되읽기(`verified`), 검색 노출 읽기 전용 확인(순위 4/30)을 기록했고, 그 과정에서 찾은 실제 SmartEditor 연속 텍스트 묶임과 PostView 태그 위치를 수정했습니다. 같은 날 v0.4에서 소제목·인용(라인/코너+출처)·구분선·표(3×2)·이미지+캡션을 포함한 비공개 테스트 글을 실제 SmartEditor에서 조판·발행·되읽기(`verified`)하고, 실제 PostView 댓글 DOM으로 수집·LLM 초안·승인·리허설·게시·검증(`verified`)을 자기 공개 테스트 글/댓글에서 확인한 뒤 테스트 글을 삭제했습니다. 이미지 캡션 비교와 댓글 대상 부모 확인을 보강해 같은 날 재검증(`verified`)했습니다. 공개 발행은 2026-12-22 로컬 Chrome에서 공개 테스트 글 발행 → 로그아웃 데스크톱/모바일 노출(HTTP 200) → `verify` verified → 삭제(로그아웃 404)까지 확인했고, 페르소나 `--llm` OpenRouter 보강과 실제 라이브 상태 기반 성장 스냅샷·리포트도 확인했습니다. 자세한 실행 기록과 캡처는 [docs/live-demo.md](docs/live-demo.md)입니다.

**English:** `browser.py SELECTORS` now uses the real Dec-2026 SmartEditor ONE DOM anchors (`.se-content`, `.se-documentTitle .se-title-text`, top-bar `[data-click-area="tpb.publish"]`, in-layer `[data-click-area="tpb*i.publish"]`, `#tag-input`, `#radio_time1`, `#open_private`/`#open_public`, `.se-popup-alert-confirm`). `publish` and `publish --rehearse` wait for the editor SPA (`.se-documentTitle`/`.se-title-text` visible, re-checking a restore popup that appears after the title) up to 20 s and fail with `editor_not_ready` on timeout. When the restore prompt is visible (`.se-popup-alert-confirm` with "작성 중인 글"/"이어서 작성" text) the kit refuses `restore_prompt_present` before any click or typing and never cancels/discards the draft automatically; resolve it manually in the dedicated Chrome profile. `--allow-restore-cancel` explicitly clicks cancel in that popup and discards the leftover auto-save draft — an opt-in for your own draft only. `verify` reads the PostView content frame (`.se-main-container`/`.se-title-text`) and detects private visibility from a short exact `비공개` marker outside `.se-main-container` (missing marker never infers private, so it mismatches). Rehearsing does not open the publish layer or click save, but a real blog may still keep an autosave draft, so do not rehearse repeatedly on an account with an active unsaved draft. The SPA wait and frame parser are also covered by mocks (`tests/fixtures/mock_editor.html`, `tests/fixtures/mock_post.html`). On 2026-12-21 the CLI `publish --rehearse --allow-restore-cancel` -> `publish` (private) -> `verify` (verified) ran once on an operator-owned blog (title + one text block) and the test post was deleted; public publishing, other block types, comments and exposure/growth live paths remain unverified, so run `publish --rehearse` on your own blog before any real publish. v0.3 adds offline `selfcheck` and read-only `login-check`. On 2026-12-22 an always-on Oracle Cloud A1 server recorded `selfcheck --live` (26 ok, including an editor-ready gate), `login-check`, a private two-paragraph text publish + verify (`verified`), and a read-only exposure rank check (4/30); it also surfaced two real-editor issues (consecutive text blocks share one SmartEditor text component; PostView tag anchors live outside the content frame) that are now fixed. In v0.4 (same day) a private test post with heading, quotation (line/corner + source), divider, 3×2 table and image + caption composed, published and verified on real SmartEditor, and real PostView comment DOM collect, LLM draft, approval, rehearsal, posting and verification returned verified on an own public test post/comment (deleted after). A public publish live run on the operator's Mac Chrome then verified via the logged-out mobile PostView fallback, appeared to a cookie-free browser and raw logged-out HTTP (desktop+mobile, 200), and was deleted (logged-out mobile 404); OpenRouter persona `--llm` enrichment and a growth snapshot/report from real published/verified state also ran live. See [docs/live-demo.md](docs/live-demo.md).

## v0.3 도구 / Tools

에이전트로 개발·기여를 시작하려면 [AGENTS.md](AGENTS.md)를 엽니다. 블록별 명령·상태·검증은 [docs/blocks.md](docs/blocks.md), 블로그 리뷰 글과 Place 방문리뷰의 차이는 [docs/naver-review-research.md](docs/naver-review-research.md)입니다. 실제 서버 라이브 실행 기록과 화면은 [docs/live-demo.md](docs/live-demo.md)입니다.

### `selfcheck`

```bash
uv run naver-blog selfcheck
uv run naver-blog selfcheck --json
uv run naver-blog selfcheck --live
uv run naver-blog selfcheck --live --json
```

- 기본값은 오프라인입니다. 네트워크, CDP, LLM 없이 임시 상태에서 블록 기능을 검사합니다. 설정 파일이나 API 키가 없는 새 클론에서도 동작합니다. `skip`은 실패가 아닙니다. 종료 코드 0은 전체 `ok`가 참일 때만입니다.
- `--live`는 설정·상태 디렉터리, loopback CDP 도달, 대상 블로그 일치, 로그인 세션을 점검합니다. 도구가 직접 연 탭에서 편집기 페이지를 한 번 열고(일반 GET) 보이는 편집기 앵커가 뜬 뒤에만 세션을 로그인으로 판단하며, 클릭·입력·발행·상태 쓰기·로그인은 하지 않습니다. 페이지 자체의 자동저장 상태는 남을 수 있습니다. `target_blog` 일치는 설정한 블로그 아이디가 페이지 URL/DOM과 맞는다는 뜻이며 편집 권한 자체를 증명하지는 않습니다. 라이브 항목이 실패하면 명령도 실패합니다.
- `--json`은 객체 하나를 출력합니다. `{"version", "live", "ok", "checks": [{"block", "name", "status", "detail"}]}`. `status`는 `ok`, `fail`, `skip`, `info`입니다. Place 방문리뷰(`review_place`)는 `info`입니다.
- 사람용 출력은 기호와 요약입니다.

### `login-check`

```bash
uv run naver-blog login-check
uv run naver-blog login-check --json
```

loopback CDP가 필요합니다. 도구가 직접 연 탭에서 대상 블로그 편집기 URL을 한 번 열어(클릭·입력·발행·상태 쓰기 없음, 일반 GET) 편집기 앵커가 뜬 뒤 대상 블로그 일치와 로그인 상태를 확인합니다. 사람용 한 줄은 `logged_in <blog_id>`, `needs_login <blog_id>`, `error: <reason>`입니다. JSON은 `{"ok", "state", "blog_id", "detail"}`이고 `state`는 `logged_in`, `needs_login`, `error`입니다. 종료 코드 0은 로그인되어 있고 대상 블로그가 일치할 때만입니다. 로그인 폼을 채우거나 자격 증명을 저장하지 않습니다.

**English.** `selfcheck` is the agent-facing block check. Offline is the default (hermetic temp state, no network, no CDP, no LLM, no config or key required). `--live` adds probes that never click, type, publish, write state, or log in; on its own tab it loads the editor URL once (a normal GET), requires a visible editor anchor, and only then checks target and session. `target_blog` matching means the configured blog id matches the page URL/DOM, not proof of edit permission. `--json` prints one object. `login-check` loads that editor URL on its own tab for the same session/target read and exits 0 only when `logged_in` and the target blog matches. Place review registration stays research-only (`info` on selfcheck).

### 능력 요약 / Capability summary

| 묶음 | 블록 | 자동화 | 검증 |
|---|---|---|---|
| 수집부터 발행 | `collectors` `topics` `content` `verify` `media` `compose` `gate` `publish` `outcome` | 초안까지는 로컬 자동. 발행은 digest 승인 뒤 한 번, 기본 비공개 | 2026-12-21·22 비공개 발행·검증(텍스트+소제목+인용 line/corner+출처+구분선+3×2 표+이미지+캡션, Oracle A1). 2026-12-22 로컬 Chrome에서 공개 발행 → 로그아웃 데스크톱/모바일 노출 → verify verified → 삭제(로그아웃 404)까지 확인 |
| 페르소나·댓글 | `persona` `comments` | 추출·초안은 로컬. 댓글 게시는 승인된 digest와 상한 뒤 한 번 | 2026-12-22 실제 PostView 댓글 DOM으로 수집·LLM 초안·승인·리허설·게시·검증(verified) 자기 테스트 글/댓글에서 확인 후 삭제. |
| 노출·성장·교류 | `exposure` `growth` `engagement` | 검색은 읽기 전용. 성장은 가져온 파일. 교류는 계획만 | 2026-12-22 노출 읽기 전용 라이브 1건(순위 4/30). 성장은 실제 라이브 시도 상태로 스냅샷·리포트 생성(지표는 운영자 내보내기 파일), 교류는 fixture. 페르소나 `--llm` OpenRouter 보강은 라이브 확인 |
| 공통 | `cli` `state` `schedule` `notify` `ops` | 로컬 명령·상태·알림. `doctor`/`login-check`는 비변경 점검 | 오프라인 테스트. 2026-12-22 Oracle A1에서 `selfcheck --live`(26 ok, skip 1)·`login-check` 실행 기록 |
| Place 방문리뷰 | `review_place` | 연구만. 등록 명령 없음 | 라이브 결과 없음. `selfcheck`는 `info` |

행 단위 표는 [docs/blocks.md](docs/blocks.md)에 있습니다.

## 빠른 시작

```bash
uv sync
cp .env.example .env          # 값을 채우고 셸에 export (커밋 금지)
uv run naver-blog init
uv run naver-blog doctor
uv run naver-blog selfcheck
uv run naver-blog collect --dry-run
uv run naver-blog rank
uv run naver-blog draft --date 2026-01-05
uv run naver-blog review list
uv run naver-blog approve <post_id> --digest <sha256>
uv run naver-blog publish <post_id> --dry-run
uv run naver-blog publish <post_id> --rehearse   # 먼저 리허설: 저장·발행 없이 버림
uv run naver-blog publish <post_id>              # 발행(기본 비공개)
uv run naver-blog verify <post_id>               # 발행 결과 되읽기·영수증
```

발행은 승인된 digest에만 허용됩니다. `publish`/`--rehearse`는 편집기 SPA가 준비될 때까지 기다린 뒤(시간 초과 `editor_not_ready`) 조판을 시작합니다. `--rehearse`는 실제 SmartEditor에 본문 블록을 조판하고 되읽기 비교 후 `receipts/<post_id>/`에 JSON/PNG 영수증 경로를 출력하고 탭을 버리며 발행 레이어·저장·발행을 열거나 누르지 않습니다(실제 블로그에서는 자동저장 초안이 남을 수 있어 작성 중 초안이 있는 계정에서는 반복하지 마세요). 실제 발행은 편집기 되읽기 후 발행 레이어를 열어 태그·공개범위·현재 시각·카테고리를 설정하고 한 번 커밋합니다. 복원 팝업이 보이면 기본적으로 `restore_prompt_present`로 멈추며 자동으로 취소하지 않습니다. `--allow-restore-cancel`을 명시하면 팝업의 취소를 눌러 남은 자동저장 초안을 폐기하고 진행합니다(자기 초안에만 사용). 실제 발행 전에 `--rehearse`를 먼저 실행하세요. 발행·리허설·검증 중 `needs_login`(또는 `naver_login_required`)으로 멈추면 전용 Chrome 프로필의 로그인이 만료된 것이므로 그 창에서 다시 로그인한 뒤 같은 명령을 다시 실행합니다. 키트는 비밀번호를 묻거나 저장하지 않습니다.

자세한 설치·전용 Chrome 실행·로그인·`.env` export·명령 흐름은 [docs/quickstart.md](docs/quickstart.md)에 있습니다. 약관·책임·보안 고지는 [docs/security.md](docs/security.md)를 봅니다.

## 안전 기본값

- 수집·초안·발행 미리보기는 `--dry-run` 경로가 있고, `run`은 절대 승인하거나 발행하지 않습니다.
- 발행 기본 가시성은 `private`입니다. 설정에서 명시하지 않으면 공개로 바뀌지 않습니다.
- 승인은 초안 canonical JSON의 SHA-256 digest에 묶입니다. 초안이 바뀌면 기존 승인은 무효화되고 다시 검증·승인이 필요합니다.
- 검증 실패는 초안을 `held`로 두고, 발행 클릭 이후의 예외는 `unknown`으로 기록하며 **자동 재시도하지 않습니다**. 파이프라인 단계는 멱등하지만 발행은 글당 한 번만 허용됩니다: 같은 글에 `started`/`unknown`/`published` 발행 시도가 있으면 사람이 대조할 때까지 새 발행을 거부(`publish_in_progress`, `publish_outcome_unknown`, `already_published`)하고, `publish.lock` 단일 인스턴스 잠금으로 동시 발행을 막습니다(`publish_lock_busy`).
- LLM API 키·쿠키·브라우저 프로필·state DB·영수증·생성 글·`.env`는 저장소에 커밋하지 않습니다(`.gitignore` 참고).
- 공개 저장소의 예시 값은 모두 일반 데모 값(`your-naver-blog-id`, `example.go.kr`, `example.com`)입니다.

## 설정과 환경 변수

사용자 홈(기본 `~/.naver-blog-automation`, `NAVER_BLOG_HOME`으로 변경) 아래에 상태가 쌓입니다:

```
config/config.yaml      # 사용자 설정 (비밀값 아님)
config/sources.yaml     # 소스 레지스트리
knowledge/*.md          # 선택: 짧은 참고 지식 발췌
state.db                # SQLite(WAL) 상태
runs/<run_id>/          # 미디어, 미리보기, compose plan
posts/<post_id>/draft.json
receipts/<post_id>/     # 발행 결과 영수증
runs/runs.jsonl         # 단계 실행 로그 (JSONL)
run.lock                # 단일 인스턴스 잠금
publish.lock            # 발행 단일 인스턴스 잠금
```

설정 예시는 [config/example.yaml](config/example.yaml), 소스 예시는 [config/sources.example.yaml](config/sources.example.yaml)입니다. 우선순위는 **기본값 < `config/config.yaml` < 환경 변수**이며, `.env` 파일은 아직 없는 환경 변수만 채웁니다.

| 환경 변수 | 의미 |
|---|---|
| `OPENROUTER_API_KEY` | OpenAI 호환 LLM API 키 (필수, 저장소에 커밋 금지) |
| `OPENROUTER_BASE_URL` | API 기본 URL (기본 `https://openrouter.ai/api/v1`) |
| `NAVER_BLOG_ID` | 대상 네이버 블로그 아이디 (config `blog_id` 덮어쓰기) |
| `NAVER_CDP_ENDPOINT` | 전용 Chrome CDP 주소 (loopback `http://127.0.0.1:9222`) |
| `NAVER_BLOG_MODEL` | 사용할 모델 ID (config `model` 덮어쓰기) |
| `NOTIFY_WEBHOOK_URL` | 선택: 알림 웹훅 주소 (본문·비밀값은 보내지 않음) |
| `NAVER_BLOG_HOME` | 상태 홈 디렉터리 (기본 `~/.naver-blog-automation`) |

## CLI

```
naver-blog init
naver-blog doctor
naver-blog selfcheck [--live] [--json]
naver-blog login-check [--json]
naver-blog sources list
naver-blog collect [--dry-run] [--since ISO]
naver-blog rank [--date YYYY-MM-DD] [--date ...] [--dry-run]
naver-blog draft [--date YYYY-MM-DD] [--topic ID] [--force] [--dry-run]
naver-blog check <post_id>
naver-blog preview <post_id>
naver-blog review list
naver-blog review show <post_id>
naver-blog approve <post_id> --digest <sha256>
naver-blog reject <post_id> --note "..."
naver-blog publish <post_id> [--dry-run | --rehearse] [--allow-restore-cancel]
naver-blog verify <post_id>
naver-blog run [--dry-run] [--force] [--date YYYY-MM-DD]
naver-blog status [--post ID]
naver-blog stats
naver-blog schedule print [--format launchd|cron]
```

`run`은 collect → rank → (초안 요일이며 적격 토픽이 있을 때만) draft → check → media/preview → "needs review" 알림까지만 수행합니다. 승인과 발행은 별도 명령입니다.

## 테스트

```bash
uv run ruff check .
uv run pytest -q
NAVER_BLOG_BROWSER_TESTS=1 uv run pytest -q   # Playwright Chromium 필요
python3 scripts/check_blocks.py                # 블록도 data-block ↔ 모듈 파일 19개 일치
```

기본 테스트 스위트는 네트워크·실제 Chrome 없이 오프라인으로 돕니다. Playwright 실제 스크린샷 테스트는 `browser` 마커가 붙어 있고 `NAVER_BLOG_BROWSER_TESTS=1`일 때만 실행됩니다.

## v0.2 범위와 비목표

포함(v0.1): 수집·선별·초안 생성·검증(계산기 훅 포함)·미디어 렌더·사람 승인 게이트·SmartEditor 블록 조판·CDP 발행(기본 비공개)·발행 결과 검증·상태/실행 로그·알림·스케줄 템플릿·doctor/stats.

포함(v0.2 추가): 페르소나 추출·적용·신원 누출 가드, 댓글 가져오기·수집·분류·답글 초안·승인·게시·검증·상한, 네이버 블로그 검색 노출 점검, 운영자 지표 가져오기·성장 스냅샷·리포트, 이웃/교류 후보 베팅·일일 계획.

v0.2에서도 인터페이스만 두는 것(미구현) / 비목표: 대량 발행·대량 댓글, 다계정 클라우드 호스팅, AI 이미지 생성 백엔드, 링크 카드 삽입, 자동 승인, 자동 팔로우·언팔로우·자동 방문·대댓글 자동 탐색, 실제 네이버 화면에서의 라이브 검증(모의 fixture로만 검증).

## 라이선스

MIT — [LICENSE](LICENSE) 참고. Copyright (c) 2026 hwanginhyeok.


## v0.2 추가: 페르소나와 댓글

**페르소나.** 표본 글에서 어투(해요체/합니다체/반말 비율), 문장·문단 길이, 이모지·문장부호 빈도, 구조 습관, 금지어와 신원 용어를 뽑아 `persona/<name>.json`과 state에 저장합니다.

```bash
uv run naver-blog persona extract --name my-style --from sample1.md sample2.md --identity-term demo-blog
uv run naver-blog persona list
uv run naver-blog persona show my-style
uv run naver-blog persona use my-style          # 활성 페르소나(state 설정 active_persona)
uv run naver-blog draft --date 2026-01-05 --persona my-style   # 호출 시점 덮어쓰기
```

- 활성 페르소나 우선순위는 state 설정 `active_persona` > config `persona.active` > 없음이며, `draft --persona NAME`이 호출 시점에 덮어씁니다. `run`도 활성 페르소나를 사용합니다.
- 블로그 글에는 어투·어미·길이·구조 습관·블로그 규칙을, 댓글/답글에는 어투·어미·이모지 빈도·금지어·신원 용어·댓글 규칙만 주입합니다(블로그 구조 습관·규칙은 댓글에 넣지 않음).
- 생성된 글에 신원 용어나 금지 표현이 들어가면 `persona_identity_leak`로 거부합니다. LLM 보강은 선택(`--llm`)이며 실패하면 결정론적 결과로 폴백합니다.

**댓글.** 댓글을 가져와 분류(`question`/`praise`/`spam`/`other`)하고, 활성 페르소나의 댓글 슬라이스로 답글 초안을 만든 뒤, 사람이 digest로 승인한 답글만 한 번 게시합니다.

```bash
uv run naver-blog comments import comments.json
uv run naver-blog comments collect --post-url https://blog.example/123 --dry-run
uv run naver-blog comments list [--status new]
uv run naver-blog comments draft --all --dry-run        # 계획만 출력, LLM/브라우저 없음
uv run naver-blog comments draft --all
uv run naver-blog comments show <reply_id>
uv run naver-blog comments approve <reply_id> --digest <sha256>
uv run naver-blog comments reject <reply_id> --note "이유"
uv run naver-blog comments post <reply_id> --dry-run    # 브라우저 열지 않고 계획만
uv run naver-blog comments post <reply_id> --rehearse   # 먼저 리허설: 입력+되읽기+영수증, 등록 안 누름
uv run naver-blog comments post <reply_id>
uv run naver-blog comments verify <reply_id>
uv run naver-blog comments stats
```

**v0.2 안전 기본값**

- 댓글 신원은 `(post_url, comment_id)`입니다. 같은 `comment_id`가 서로 다른 글 URL에 있으면 별개 댓글로 함께 저장되고, 답글·시도·되읽기·승인 digest도 각 글의 `post_url`과 `comment_id`를 함께 써서 조인합니다.
- 댓글 게시는 승인 digest가 정확히 일치해야 하며(`not_approved`, `digest_mismatch`), 승인 전에는 거부합니다.
- 게시·리허설은 입력 전에 대상 댓글을 먼저 선택합니다(`select_reply_target`): 대상 댓글을 찾지 못하거나 폼이 그 댓글에 묶이지 않으면 입력 전에 `comment_target_not_found`로 거부합니다. 입력 후 되읽기에는 입력 본문과 함께 묶인 대상 댓글 id가 포함되며, 초안의 `comment_id`와 다르면 `comment_readback_mismatch`로 등록하지 않고 닫습니다.
- 등록 클릭 전에 페이지의 기존 댓글 id를 스냅샷하고, 클릭 후에는 기존에 없던 새 댓글 항목이 정규화 본문과(페이지가 노출하면) 대상 댓글이 정확히 일치할 때만 `posted`로 봅니다. 기존 댓글의 부분 문자열·같은 본문은 성공으로 치지 않으며, 등록 클릭 후 새 항목이 없으면 `unknown`으로 기록합니다. 성공 시 새 댓글 id를 `posted_comment_id`로 시도에 저장합니다.
- 보수적 상한: KST 날짜 기준 `posted`와 `unknown` 시도를 모두 세어 `max_per_day: 10`, 마지막 `posted`/`unknown` 시도(`finished_at`, 없으면 `started_at`) 이후 최소 `min_interval_seconds: 300`(5분), 대기 답글 `max_pending: 50`을 넘으면 `comment_daily_cap_reached` / `comment_interval_not_elapsed` / `comment_backlog_cap_reached`로 멈춥니다. 결과가 불확실한 `unknown` 제출도 예산을 씁니다.
- 기본 존댓말 가드(`require_polite: true`): 해요체/존댓말로 끝나지 않으면 최대 3회 교정 후 `comment_polite_guard`로 거부합니다.
- 마크업 정리: HTML 태그, 마크다운(`** __ # ` 백틱), 편집기 토큰(`[H2]`, `[unknown_01]`), 체크리스트 기호, 다중 행 목록 기호를 제거하고 공백을 정리합니다. 링크·URL은 `comment_link_forbidden`, 신원 누출은 `persona_identity_leak`, 빈 답글은 `comment_empty`로 거부합니다. 길이는 `max_length: 220`자로 자릅니다.
- 스팸 댓글(`spam`)과 자기 글 작성자(`blog_id`) 댓글은 가져올 때 `skipped`로 두고 초안을 만들지 않습니다.
- 댓글 게시는 대상 댓글 `(post_url, comment_id)` 단위의 once-only입니다. 같은 댓글에 `posted`/`unknown`/`started` 시도가 있으면 새 `reply_id`나 다른 답글 본문으로 다시 초안·승인해도 `comment_already_posted` / `comment_outcome_unknown` / `comment_in_progress`로 막으며, `queue_reply`/`draft_replies`와 게시·리허설 모두 브라우저를 열기 전에 같은 가드를 적용합니다. 등록 클릭 이후 실패는 `unknown`으로 기록하고 자동 재시도하지 않습니다. `comments.lock`으로 동시 실행을 막습니다(`comment_lock_busy`). 등록 전 실패(`failed`)만 새 `reply_id`로 다시 시도할 수 있습니다.
- `comments verify <reply_id>`는 최신 시도에 저장된 `posted_comment_id`가 있어야 하며, 그 id의 댓글 항목 본문과 대상 댓글을 대조해 일치할 때만 `verified`입니다. id가 페이지에 없으면 `mismatch`, 기록된 id가 없거나 세션이 없으면 `unverified`입니다.
- 자동 팔로우·언팔로우·대량 댓글·자동 탐색은 없습니다. 계획(`comments draft --dry-run`)과 리허설(`--rehearse`)이 기본 확인 경로입니다.
- **검증 상태(v0.2, v0.4 갱신):** 모의 CBOX 페이지와 가짜 LLM 테스트를 유지하며, 2026-12-22 Oracle A1에서 실제 PostView 댓글 DOM으로 자기 공개 테스트 글의 자기 댓글 수집 → OpenRouter 초안 → digest 승인 → 리허설 → 게시 → 새 댓글 id/본문 되읽기(`verified`)를 확인한 뒤 테스트 글과 댓글을 삭제했습니다. 2026-12-22 로컬 Chrome에서 공개 테스트 글 공개 발행 → 로그아웃 데스크톱/모바일 노출(HTTP 200) → `verify` verified → 삭제(로그아웃 404)까지 확인했고, 페르소나 `--llm` OpenRouter 보강과 실제 라이브 상태 기반 성장 스냅샷·리포트도 확인했습니다. 실제 사용 전에는 자기 블로그에서 `--rehearse`로 먼저 확인하세요.

**English (v0.2 short).** v0.2 adds personas and comments. `persona extract/show/list/use` builds a deterministic Korean style profile from sample posts (endings, lengths, emoji/punctuation rates, structure, forbidden/identity terms) with optional LLM enrichment; `draft --persona NAME` or the active persona injects a blog-only slice into post prompts, while comment/reply prompts get only tone, endings, emoji rate, forbidden/identity terms and comment rules. Identity leaks refuse generation (`persona_identity_leak`). `comments import/collect/list/show/draft/approve/reject/post/verify/stats` triages comments (`question`/`praise`/`spam`/`other`, spam skipped), keys comment identity on `(post_url, comment_id)`, drafts polite Korean replies with markup stripped and no links (`comment_link_forbidden`, `comment_polite_guard`, `comment_empty`), stores pending replies with a digest-bound approval, and posts once through loopback CDP after `--dry-run`/`--rehearse`. Posting and rehearsing select the target comment first and read the bound target back (`comment_target_not_found`, `comment_readback_mismatch`); success requires a NEW comment entry with the exact normalized text after a pre-submit id snapshot (never a substring or existing-comment hit), and the new id is stored as `posted_comment_id` for `verify` (`mismatch` when missing, `unverified` without a recorded id or session). Conservative defaults: KST-day cap and 5-minute interval count both `posted` and `unknown` attempts (`comment_daily_cap_reached`, `comment_interval_not_elapsed`), 50 pending backlog (`comment_backlog_cap_reached`), and the once-only guard is per target comment `(post_url, comment_id)` across draft/queue/post so a new reply id cannot bypass it (`comment_already_posted`, `comment_outcome_unknown`, `comment_in_progress`), with `comments.lock` (`comment_lock_busy`). No auto-follow or mass commenting. On 2026-12-22 the real PostView CBOX path returned verified for collect, LLM draft, approval, rehearse, post and verify on an own public test post/comment (deleted after); public publishing, OpenRouter persona `--llm` enrichment, and a growth snapshot/report from real state also ran live (test post deleted, logged-out 404).

## v0.2 추가: 검색 노출·성장 리포트·교류 계획

**검색 노출 (`exposure`).** 네이버 블로그 검색 탭 결과를 읽기 전용 HTTP로 가져와 대상 글의 순위를 확인하고 `exposure_checks`에 기록합니다. 결과 URL은 `https://blog.naver.com/<id>/<log_no>`로 정규화하며, 데스크톱·모바일(`m.blog.naver.com`)·`PostView.naver?blogId=...&logNo=...` 형식을 지원합니다. 검색 결과에서 대상 글이 상위 N개 밖이면 `exposure_missing` 경고 알림을 보냅니다.

```bash
uv run naver-blog exposure check --query "검색어" --url https://blog.naver.com/<id>/<log_no> --dry-run
uv run naver-blog exposure check --query "검색어" --post-id <post_id> --top-n 30
```

- 기본값: `exposure.top_n: 30`, `exposure.delay_seconds: 2.0`(검색어 사이 대기). `--dry-run`은 HTTP 요청과 DB 쓰기를 하지 않습니다.
- 읽기 전용이며 로그인·쿠키를 사용하지 않습니다.

**성장 리포트 (`growth`).** 운영자가 내보낸 조회·공감·댓글 지표를 가져와(`growth_metrics`, `(date,url)` 기준 upsert) 상태 기반 스냅샷과 Markdown/HTML/JSON 리포트를 만듭니다. 스냅샷에는 초안 상태, 기간 내 발행 시도/검증 결과, 댓글 답글/시도, 노출 검사(횟수·노출·최고 순위·적중률), 기간 내 지표 합계(조회·공감·댓글, NULL 제외)와 조회수 상위 글이 포함됩니다.

```bash
uv run naver-blog growth import metrics.json
uv run naver-blog growth snapshot --day 2026-01-15 --days 30
uv run naver-blog growth report --days 30 --format md
uv run naver-blog growth report --format html --out growth.html
```

- 기본값: `growth.default_days: 30`. 네이버 조회수는 공개 API로 제공되지 않으므로 지표는 운영자가 직접 가져온 파일만 사용합니다.
- 지표 입력은 로컬에만 저장되며, 리포트는 스냅샷 값을 그대로 사용합니다(날짜를 추측하지 않음). HTML 리포트는 자체 완결형이며 스크립트·외부 네트워크 자원이 없고 값을 이스케이프합니다.

**교류 계획 (`engagement`).** 이웃/교류 후보를 가져와 규칙으로 걸러내고(vetting), 유입 댓글·관심 태그·최신성 순으로 하루 계획을 제안합니다. 계획은 제안일 뿐 자동 방문·팔로우·댓글은 하지 않습니다. 실제 댓글은 반드시 `comments` 승인 게이트와 상한을 거칩니다.

```bash
uv run naver-blog engagement import candidates.json
uv run naver-blog engagement vet
uv run naver-blog engagement plan --date 2026-01-15 --limit 5
uv run naver-blog engagement record <blog_id> --date 2026-01-15 --status done --note "댓글 남김"
uv run naver-blog engagement list --status planned
```

- 기본값: `engagement.max_actions_per_day: 5`, `engagement.cooldown_days: 14`, `engagement.focus_tags: []`.
- 거르기 이유: `blank`, `self_blog`, `inactive`(최근 글 14일 초과), `low_activity`(30일 4건 미만), `burst`(하루 최대 5건 이상), `farm`(이웃 5000명 이상), `business`, `ad`. 선택 필드가 없으면 거르지 않습니다.
- `plan`은 같은 날짜에 멱등하며 `--force`로 다시 계산합니다. 이미 그날 `done`/`skipped`로 기록한 실행 수도 일일 상한에 포함하고, 최근 `cooldown_days` 안에 교류한 블로그는 제외합니다.
- **검증 상태(v0.2, v0.4 갱신):** 노출(`exposure`)은 2026-12-22 Oracle A1에서 읽기 전용 실제 네이버 검색으로 공개 글 순위 4/30과 `not_found`+`exposure_missing` 경고를 기록했습니다. 성장은 2026-12-22 실제 공개/검증 발행 상태로 `growth snapshot`·마크다운 리포트를 생성해 확인했고(지표 가져오기는 운영자 내보내기 파일 기반), 교류는 로컬 fixture·모의 HTTP로만 검증했으며 라이브 이웃 그래프는 미검증입니다.

**English (v0.2 additions).** `exposure check` fetches Naver blog-tab search results read-only (no login), parses desktop, mobile and `logNo` links into canonical `https://blog.naver.com/<id>/<log_no>` URLs, records ranks in `exposure_checks`, paces queries by `exposure.delay_seconds` (default 2.0), and sends an `exposure_missing` warning when the target is outside `exposure.top_n` (default 30); `--dry-run` makes no HTTP calls or writes. `growth import/snapshot/report` upserts owner-exported `{date,url,views,likes,comments}` metrics (Naver view counts are not public), builds deterministic windowed snapshots from local state (drafts, publish attempts/outcomes, comment replies/attempts, exposure stats, metric sums, top posts), saves them by day, and renders Markdown, self-contained escaped HTML, or JSON reports without scripts or network assets. `engagement import/vet/plan/record/list` vets neighbor candidates deterministically (`blank`, `self_blog`, `inactive`, `low_activity`, `burst`, `farm`, `business`, `ad`; missing optional fields never fail), ranks the daily plan by inbound comments, case-insensitive tag overlap, recency, then blog id, respects `engagement.max_actions_per_day` (default 5) and `engagement.cooldown_days` (default 14) with per-day idempotency (`--force` recomputes), and records `done`/`skipped` actions toward the daily cap. Engagement is planning/proposal only: no auto-visit, auto-follow, or auto-comment; any reply still goes through the comments approval gate and caps. Metrics stay local. The new features are verified against fixtures and mocks only; live Naver search pages remain unverified.
