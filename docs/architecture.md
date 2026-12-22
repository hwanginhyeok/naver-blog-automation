# Architecture — Naver Blog Automation Kit (v0.1)

This document is the build contract for the public kit. The canonical picture is
`docs/system-block-diagram.html`; every block id there maps 1:1 to a module in
`src/naver_blog_automation/` and is checked by `scripts/check_blocks.py`
(v0.2: 19 blocks).

## 1. Purpose

A local-first pipeline for a Naver Blog run by one operator:

1. collect official and press sources (RSS/Atom/HTML) on a schedule,
2. rank topics and pick at most one eligible topic per draft day,
3. generate a Korean post draft with an LLM (OpenAI-compatible API),
4. verify the draft with deterministic checks and calculator hooks,
5. render cover / preview images,
6. hold the post at a human approval gate bound to the exact draft digest,
7. compose the approved post block-by-block into Naver SmartEditor ONE through
   the operator's dedicated Chrome profile (CDP),
8. publish (default: private) and read the post back to verify what is live,
9. record state, receipts and notifications.

The kit never stores Naver credentials: the operator signs in once in a
dedicated Chrome profile. Every stage is idempotent, fail-closed and has a
dry-run path. Nothing publishes without an explicit approval bound to the
exact digest.

## 2. Blocks

| id | 모듈 | 책임 | 읽기 | 쓰기 / 외부 |
|---|---|---|---|---|
| `cli` | `cli.py` | `naver-blog` 명령 디스패치, `run` 오케스트레이션, 잠금 | config, state | stdout, exit code |
| `collectors` | `collectors.py` | 소스 레지스트리 로드, RSS/HTML 수집, 공식 도메인 허용목록, URL 정규화·중복 제거 | `config/sources.yaml` | `items`, HTTP(읽기) |
| `topics` | `topics.py` | 점수화(관련도·최신성·출처 가중치), `off_audience` 제외, 기존 글 커버리지 제외, 초안 요일 선택 | `items`, `posts/*` | `topics` |
| `content` | `content.py` | 프롬프트 템플릿, OpenAI 호환 Chat Completions 호출, JSON 스키마 검증, 한국어 고정 포맷 초안 | `topics`, `knowledge/*` | `drafts`, OpenRouter |
| `verify` | `verify.py` | 스키마·금지 표현·공식 URL·수치 검증, 결정론적 계산기 훅 | `drafts`, `knowledge/*` | `verifications` |
| `media` | `media.py` | Jinja2 HTML 템플릿 → Playwright 스크린샷(PNG) 표지·미리보기, AI 이미지 백엔드 인터페이스(v0.1 미구현) | `drafts` | `runs/<id>/media/*` |
| `compose` | `compose.py` | Canonical Post → SmartEditor 블록 계획과 승인용 미리보기 HTML | `drafts` | `compose_plans` |
| `gate` | `gate.py` | digest 생성, 승인/반려/보류 상태 전이, 승인 토큰을 digest에 바인딩 | `drafts`, `verifications` | `approvals` |
| `publish` | `publish.py` | 대상 가드, 로그인 확인, SmartEditor 블록 조판, 편집기 되읽기 비교, 발행(기본 비공개), 재시도 금지 | `approvals`, `compose_plans`, Chrome CDP | `publish_attempts`, Chrome CDP |
| `outcome` | `outcome.py` | 발행 URL 되읽기: 공개 글은 비로그인 조회, 비공개 글은 로그인 세션 조회, 스크린샷·영수증 저장 | `publish_attempts` | `outcomes`, `receipts/*` |
| `state` | `state.py` | SQLite(WAL) 스키마·마이그레이션, 단일 인스턴스 잠금, JSONL 실행 로그 | config | `state.db`, `runs/*.jsonl` |
| `schedule` | `schedule.py` | launchd plist / cron 예제 생성, KST 스케줄, `run` 호출 | config | `scripts/`, 안내 출력 |
| `notify` | `notify.py` | 이벤트 알림: stdout 기본, 선택적 웹훅 POST, 비밀값·본문 미전송 | config | stdout, 웹훅 |
| `ops` | `ops.py` | `doctor`(설정·환경변수 존재·상태 디렉터리·CDP·대상 블로그·로그인), `stats` | config, state | stdout |

Block id ↔ module file parity is enforced by `scripts/check_blocks.py`.

## 3. Data flow and state

Home directory: `NAVER_BLOG_HOME` (default `~/.naver-blog-automation`).

```
config/config.yaml        # user config (not secret)
config/sources.yaml       # source registry
knowledge/*.md            # short reference excerpts (optional)
state.db                  # SQLite WAL
runs/<run_id>/            # media, previews, compose plans
posts/<post_id>/draft.json
receipts/<post_id>/<ts>.json + .png
runs/runs.jsonl           # one JSON object per stage run
run.lock                  # single-instance lock
```

SQLite tables (schema version 1):

- `items(item_id PK, source_id, url, canonical_url, title, summary, published_at, fetched_at, content_hash)`
- `topics(topic_id PK, item_id, day, title, score, topic_class, reasons_json, status, created_at)`
- `drafts(post_id PK, topic_id, digest, title, status, path, created_at, updated_at)`
- `verifications(post_id PK, passed INTEGER, reasons_json, checked_at)`
- `compose_plans(post_id PK, digest, path, created_at)`
- `approvals(post_id PK, digest, status, note, decided_at)`
- `publish_attempts(attempt_id PK, post_id, digest, visibility, status, target_url, error, started_at, finished_at)`
- `outcomes(post_id PK, attempt_id, status, observed_json, receipt_path, checked_at)`
- `runs(run_id PK, stage, started_at, finished_at, status, info_json)`

Identifiers:

- `item_id` = first 16 hex of SHA-256 of the canonical URL.
- `topic_id` = first 16 hex of SHA-256 of `item_id + "\n" + title`.
- `post_id` = `<YYYY-MM-DD>-<slug>-<hash4>`.
- `digest` = SHA-256 of the canonical draft JSON (sorted keys, UTF-8, compact):
  `title, category, tags, visibility, blocks, media` (media by SHA-256 of bytes).

State machines:

- draft: `needs_review` → `approved` | `rejected` | `held`
- verification failure sets `held`; a changed draft invalidates approvals.
- publish attempt: `started` → `published` | `failed` | `unknown`.
  Any exception after the final publish click marks `unknown`; **no automatic
  retry**. Reconcile by checking the blog / URL and recording the outcome.
- outcome: `verified` | `mismatch` | `unverified`.

## 4. Contracts

### 4.1 Canonical Post JSON

```json
{
  "post_id": "2026-01-05-example-topic-1a2b",
  "title": "제목",
  "category": "카테고리",
  "tags": ["태그1", "태그2"],
  "visibility": "private",
  "blocks": [
    {"type": "text", "text": "한 줄 또는 문단"},
    {"type": "heading", "text": "소제목"},
    {"type": "quotation", "style": "line", "text": "인용", "source": "출처"},
    {"type": "image", "path": "runs/<run_id>/media/cover.png", "alt": "", "caption": ""},
    {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
    {"type": "divider"},
    {"type": "link_card", "url": "https://example.go.kr/..."}
  ],
  "sources": [{"title": "출처 제목", "url": "https://example.go.kr/..."}]
}
```

Rules: only the block types above; `link_card` is interface-only in v0.1 and
the publisher refuses it by name (`unsupported_block:link_card`). Table ≤ 5
columns and rectangular. Headings use one level only. A text block has no
embedded `\n`; multi-line display is expressed as separate text blocks (the
publisher inserts soft breaks only when explicitly planned). Any unsupported or
shape-invalid block is refused with a named reason, never degraded.

Optional verification field: `"calc_refs": {"<calculator_name>": <number>}`.
`verify.check_post` runs each registered calculator (`CALCULATORS`, zero-arg
deterministic callables) and compares the numeric result to the referenced
value (equal at 6 decimals); unknown names or mismatches fail the check.

### 4.2 Config

`config/config.yaml` (see `config/example.yaml`):

```yaml
blog_id: your-naver-blog-id
cdp_endpoint: "http://127.0.0.1:9222"
model: "your/openrouter-model-id"
draft_weekdays: [0, 2, 4]        # 0 = Monday (KST)
min_score: 30
official_suffixes: [".go.kr", ".korea.kr"]
official_hosts: ["korea.kr"]
visibility: private              # publish default; never silently public
knowledge_dir: "knowledge"
media:
  width: 1200
  height: 630
```

Environment (`.env`, never committed):

- `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL` (default `https://openrouter.ai/api/v1`)
- `NAVER_BLOG_ID`, `NAVER_CDP_ENDPOINT`
- `NAVER_BLOG_MODEL` (overrides config `model`)
- `NOTIFY_WEBHOOK_URL` (optional)
- `NAVER_BLOG_HOME` (optional)

### 4.3 CLI (`naver-blog`)

```
naver-blog init
naver-blog doctor
naver-blog sources list
naver-blog collect [--dry-run] [--since ISO]
naver-blog rank [--date YYYY-MM-DD] [--date ...]
naver-blog draft [--date YYYY-MM-DD] [--topic ID] [--force] [--dry-run]
naver-blog check <post_id>
naver-blog preview <post_id>
naver-blog review list
naver-blog review show <post_id>
naver-blog approve <post_id> --digest <sha256>
naver-blog reject <post_id> --note "..."
naver-blog publish <post_id> [--dry-run | --rehearse]
naver-blog verify <post_id>
naver-blog run [--dry-run] [--force] [--date YYYY-MM-DD]
naver-blog status [--post ID]
naver-blog stats
naver-blog schedule print [--format launchd|cron]
```

`run` executes collect → rank → draft (only on draft weekdays and when an
eligible topic exists) → check → media/preview → notify "needs review". It
never approves and never publishes. Publishing is a separate explicit command
after `approve`, or `publish <post_id>` refuses without a matching approval.

### 4.4 Module interface contracts (frozen for workers)

```python
# collectors
@dataclass(frozen=True)
class RawItem: url: str; title: str; summary: str; published_at: str | None; source_id: str
def load_sources(path: Path) -> list[Source]
def fetch_source(source: Source, *, since: datetime | None, client: httpx.Client) -> list[RawItem]
def canonical_url(url: str) -> str
def is_official(url: str, suffixes: Sequence[str], hosts: Sequence[str]) -> bool

# topics
@dataclass(frozen=True)
class ScoredTopic: topic_id: str; title: str; score: int; topic_class: str; reasons: list[str]
def score_item(item: Item, source: Source, cfg: Config) -> ScoredTopic
def pick_eligible(topics: Sequence[ScoredTopic], covered_ids: set[str], covered_urls: set[str], cfg: Config) -> ScoredTopic | None

# content
def generate_post(topic: Topic, cfg: Config, knowledge: Sequence[str], *, transport=None) -> dict   # validated Canonical Post dict
def build_prompt(topic: Topic, cfg: Config, knowledge: Sequence[str]) -> list[dict]

# verify
@dataclass(frozen=True)
class CheckResult: passed: bool; reasons: list[str]
def check_post(post: dict, cfg: Config, calculators: Mapping[str, Callable[[], dict]] | None = None) -> CheckResult
CALCULATORS: dict[str, Callable[[], dict]]   # deterministic sample calculators, results referenced by draft JSON

# media
def render_cover(post: dict, out_dir: Path, cfg: Config) -> Path
def render_preview(post: dict, out_dir: Path, cfg: Config) -> Path
def generate_image(prompt: str, out_dir: Path, cfg: Config) -> Path  # raises NotImplementedError in v0.1

# compose
@dataclass(frozen=True)
class ComposePlan: post_id: str; digest: str; blocks: list[dict]; preview_path: str | None
def compose(post: dict) -> list[dict]   # plan ops per block; refuses unsupported shapes by name
def preview_html(post: dict) -> str

# gate
def post_digest(post: dict) -> str
def record_verification(state: State, post_id: str, result: CheckResult) -> None
def approve(state: State, post_id: str, digest: str, note: str = "") -> Approval  # raises NotApproved/ DigestMismatch
def require_approved(state: State, post_id: str) -> Approval

# publish
@dataclass(frozen=True)
class PublishTarget: blog_id: str; cdp_endpoint: str
def assert_target(page, target: PublishTarget) -> None        # refuses wrong blog before composing
def login_state(page) -> str                                  # "logged_in" | "needs_login"
def compose_in_editor(page, post: dict, *, delay_ms: int = 500) -> None
def editor_readback(page) -> dict
def compare_readback(expected: dict, observed: dict) -> list[str]
def rehearse(page, post: dict, *, delay_ms: int = 500) -> dict   # never saves/publishes
def publish(page, post: dict, approval: Approval, *, delay_ms: int = 500) -> PublishRecord

# outcome
def verify_outcome(post: dict, attempt: PublishAttempt, *, driver=None, http=None) -> Outcome

# state / notify / ops
class State: ...  # sqlite3 wrapper, migrate(), transaction context
def notify(cfg: Config, event: str, title: str, text: str, *, level: str = "info") -> None
def doctor(cfg: Config, state: State) -> list[Check]
def stats(state: State) -> dict
```

Tests inject fakes for LLM transport, HTTP client and CDP browser; no unit
test touches the network or a real Chrome.

## 5. Publishing protocol (SmartEditor ONE)

Learned the hard way from a live Naver SmartEditor ONE; this is normative.

1. **Attach, never drive a stray Chrome.** `NAVER_CDP_ENDPOINT` must be loopback
   (`127.0.0.1`). The operator launches a dedicated Chrome profile with a
   remote-debugging port and signs in there manually. Playwright connects with
   `connect_over_cdp`.
2. **Target guard first.** Open the blog home; verify the logged-in blog id /
   title matches `cfg.blog_id`; refuse on mismatch (`naver_target_mismatch`)
   before opening the editor.
3. **Login check.** If the write screen redirects to login, stop with
   `naver_login_required`; the tool never submits credentials.
4. **Editor SPA readiness + restore prompt.** After navigation to postwrite,
   `wait_for_editor_ready` polls up to 20 s for `.se-documentTitle` (or
   `.se-title-text`) and re-checks the restore popup after a short settle window
   because the popup may appear after the title; timeout refuses
   `editor_not_ready`. A visible `.se-popup-alert-confirm` whose text carries
   `작성 중인 글` / `이어서 작성` means an unsaved draft can be restored. By default
   refuse `restore_prompt_present` before any click or typing and never
   auto-click cancel (cancel discards the draft); the operator resolves it
   manually in the dedicated Chrome profile. Only with explicit
   `--allow-restore-cancel` (`allow_restore_cancel=True`) does the kit click the
   popup's cancel button (`.se-popup-button-cancel` or exact text `취소`) to
   discard that leftover auto-save and proceed.
5. **Block-by-block composition, not HTML paste.** The editor root is
   `.se-content` inside `.se-body`. The title component is
   `.se-component.se-documentTitle`; click `.se-title-text`, use
   `page.keyboard.type(title)`, wait and verify `.se-documentTitle .se-text-paragraph`.
   Body text is `.se-component.se-text` paragraphs (`.se-text-paragraph`); click
   the last body paragraph, wait, then use the existing `insertText` quirks.
   Consecutive text blocks stay in that one `se-text` component (Enter adds a
   paragraph). Non-text blocks use the real toolbar anchors:
   - **Heading.** Open `button[data-group="propertyToolbar"][data-name="text-format"]`
     and choose the option `[data-role="option"][data-value="sectionTitle"]`.
     That converts the current paragraph in place to
     `.se-component.se-sectionTitle .se-text-paragraph`; typing appends. End
     then Enter starts the next `se-text` paragraph and the editor clears the
     format label itself. Do not choose `[data-value="text"]` again and do not
     click the heading a second time: that converts the heading back to `se-text`.
   - **Quotation.** Open `div[data-name="insert-quotation"] button[aria-haspopup="true"]`
     and choose `button[data-name="quotation"][data-role="option"]`. Kit style
     `line` maps to `quotation_line` and `corner` to `quotation_corner`
     (module class `se-l-quotation_line` / `se-l-quotation_corner`). Quote text
     is `.se-module-text.se-quote .se-text-paragraph`. The cite module
     `.se-module-text.se-cite .se-text-paragraph` is present by default
     (placeholder `출처 입력`); type it only when the block has a source.
     Enter stays inside the quotation. When another block follows, click
     `.se-canvas-bottom-button` (본문 추가) to append a focused `se-text`
     paragraph. Do not press Enter to leave the quote.
   - **Divider.** `div[data-name="insert-horizontal-line"] button.se-insert-horizontal-line-default-toolbar-button`
     inserts `.se-component.se-horizontalLine` directly and already opens a
     focused empty `se-text` after it. Click that paragraph. Do not press Enter.
     There is no style field.
   - **Table.** `button[data-group="documentToolbar"][data-name="table"]` inserts
     a default 3×3 `.se-component.se-table table.se-table-content` with
     `tr.se-tr` / `td.se-cell`. Shrink by clicking the last extra
     `.se-cell-controlbar-column .se-cell-select-button` (or the row bar) with
     a DOM `element.click()`, then Delete once — not Backspace; a second
     Delete on an empty selection removes the whole table. A pointer click
     times out: `.se-cell-size-button` inside `.se-cell-size-controlbar-height`
     sits on those buttons. Grow the same way with `.se-cell-add-button` (the
     last one appends). Re-count after each step, bounded. Fill `td.se-cell`
     with a normal click and `keyboard.insert_text`. Insert does not add a
     trailing paragraph. When another block follows, click
     `.se-canvas-bottom-button` to append one.
   - **Image.** `button[data-group="documentToolbar"][data-name="image"]` opens
     a native file chooser (`page.expect_file_chooser`, then `set_files`).
     The new `.se-component.se-image img.se-image-resource` starts as a
     `data:` placeholder and becomes `https://…/<filename>?type=…`. Wait up
     to 15 s until that src is `http(s)` (`image_not_ready` on timeout). A
     non-empty caption is typed into
     `.se-module-text.se-caption .se-text-paragraph` after clicking the image
     (`img.se-image-resource`), which is what makes the caption visible.
     Insert already opens a focused empty `se-text` after the image; click
     that paragraph and do not press Enter. Alt is not settable and is not
     compared. Match images by the uploaded file's basename.
   Known typing quirks to code around:
   - `insertText` followed immediately by Enter can lose the paragraph tail:
     press End, wait `delay_ms` (default 500 ms), then Enter.
   - an in-block newline is dropped by `insertText`: insert line runs, wait,
     then `Shift+Enter` for a soft break in the same paragraph; use Enter only
     between blocks, never after the last block.
   - a block starting with an emoji can truncate: insert the emoji run
     separately, wait, then continue.
   - placeholder text (`.se-placeholder` spans) in an empty editor is not body
     content; ignore it.
   - close first-run help/side panels through their own controls before typing.
6. **Editor read-back before publish.** Read the title via
   `.se-documentTitle .se-text-paragraph`; read body paragraphs from
   `.se-content .se-component.se-text .se-text-paragraph` (drop empty and
   placeholder-only paragraphs); build the ordered sequence from
   `.se-content > .se-component` excluding `.se-documentTitle`, mapping
   `se-text` (non-empty only), `se-sectionTitle`→heading, `se-quotation`,
   `se-image`, `se-table`, `se-horizontalLine`→divider. Consecutive text
   blocks are one text component in real SmartEditor, and the expected
   sequence collapses contiguous text runs (compare applies the same
   collapse; the stored observed sequence stays one entry per component).
   Compare title, sequence,
   paragraphs (whitespace-normalized, zero-width dropped), headings, image
   basenames (http(s) src path, not a `data:` placeholder) and image captions
   (one per image, whitespace-normalized; placeholder caption text is excluded
   and an omitted caption is an empty string), quotation
   text/source/style (cite placeholder text is not a source) and table cells
   from `tr.se-tr` / `td.se-cell`. A sequence
   difference refuses `sequence_mismatch`; any mismatch closes the tab without
   saving and refuses `editor_readback_mismatch`. Tags/visibility/category are
   set in the publish layer, not composed.
7. **Publish layer.** After content read-back passes, click top-bar
   `[data-click-area="tpb.publish"]` and wait for `#tag-input` to be visible; if
   the layer does not open, refuse `publish_layer_not_open` before any commit.
   Tags: clear pre-filled tags with Backspace in the focused `#tag-input`, enter
   approved tags one per Enter, read chips back. Visibility: real editor default
   may be public, so click `label[for="open_private"]` (or `open_public`) and
   assert the corresponding `#open_private`/`#open_public` radio is checked.
   Current time: if `#radio_time1` exists and is unchecked, click its label and
   assert checked (never schedule). Category: empty leaves the layer's current
   selection (live demo passes `category: ""`); non-empty selects through
   `[data-click-area="tpb*i.category"]` or refuses `category_not_found` /
   `editor_control_missing`. Commit `[data-click-area="tpb*i.publish"]` once;
   handle a visible confirm popup with `.se-popup-button-confirm`, then wait for
   the URL to leave `postwrite` and match `PostView`, `logNo=`, or
   `/<blog>/<digits>`.
8. **No auto-retry.** Once the publish commit click happened, a failure/timeout
   is `unknown`, because a post may exist. Report it; reconcile by hand or
   verify.
9. **Rehearse mode.** Waits for editor readiness, composes title/body blocks in
   the real editor, performs content read-back, screenshots receipts, then
   discards the tab — never opens the publish layer and never clicks save or
   publish. A real blog may still keep an autosave draft, so do not rehearse
   repeatedly on an account with an active unsaved draft; the restore prompt
   gate protects it.
10. **Once-only publish guard.** Before a publish attempt (not rehearsal),
   check prior attempts for the same `post_id`: `published` refuses
   `already_published`, `unknown` refuses `publish_outcome_unknown`, `started`
   refuses `publish_in_progress`. A `failed` attempt (before the publish click)
   may be retried. A single-instance lock `publish.lock` serializes publish
   runs; a concurrent run refuses `publish_lock_busy`. Checked both early in
   `run_publish` (before attaching the browser) and inside `publish()`.

## 6. Outcome verification

After a publish attempt, read the post URL:

- `public` → fetch as a logged-out client and compare blocks. A successful
  unauthenticated read is the only inference allowed for observed visibility.
- private/other → read through the bound logged-in driver in a throwaway tab
  (a logged-out read would report a false mismatch). Real PostView pages wrap
  the post in a child frame: wait for and read the frame containing
  `.se-main-container` (fallback `.se-title-text`), parse paragraphs only from
  `.se-component.se-text .se-text-paragraph`, headings from `se-sectionTitle`,
  and map `se-horizontalLine` → divider. Quotations read
  `.se-module-text.se-quote` / `.se-module-text.se-cite` (older
  `.se-quotation-text` / `.se-quotation-source` and plain `blockquote` still
  parse). Table cells stay `td`/`th`, including `td.se-cell`. Image ids are
  the src basename; a `data:` src is ignored. Captions come from
  `.se-module-text.se-caption` (fallback `.se-image-caption`), aligned with
  those images; placeholder caption text is excluded and an omitted caption
  is an empty string. Detect private visibility only from a
  visible short element with exact text `비공개` outside `.se-main-container`;
  absence leaves visibility empty (mismatch, not inferred private).
  Real PostView tags live outside the content container and are read from the
  outer page / whole document. Outer tags may render just after the content
  frame, so the logged-in read polls the outer page for a short bounded
  interval and does not navigate again when that post is already open.
- no session available for a non-public post → `unverified`, never `failed`.
- Observed visibility and category are never backfilled from expected values.
  A missing or different observation is a mismatch (`visibility_mismatch`,
  `category_mismatch`), never `verified`.

Checks: title, body paragraphs, image count/order and captions, quotations (style/source),
table cells, tags, visibility. Save a JSON receipt and screenshot under
`receipts/<post_id>/`.

## 7. Tech stack

| layer | choice | why |
|---|---|---|
| runtime | Python 3.12, `uv`, `src/` layout | matches the operator's existing tooling |
| HTTP / feeds | `httpx`, `feedparser`, `beautifulsoup4` | small, well-known, sync, injected in tests |
| models | `pydantic` v2, `PyYAML` | strict config and post schema validation |
| LLM | OpenAI-compatible HTTP via `httpx` (OpenRouter default) | provider-agnostic, configurable model |
| browser | Playwright + Chromium over CDP | block-level editor control + read-back |
| templates / media | Jinja2, Pillow, Playwright screenshots | HTML→PNG cover/preview without a design tool |
| state | `sqlite3` stdlib (WAL) + JSONL run log | zero-server, durable, inspectable |
| CLI | `argparse` subcommands | stdlib, no extra dependency |
| schedule | launchd plist + cron examples | macOS + Linux usage notes |
| quality | ruff, pytest, GitHub Actions (Python 3.12) | CI on a fresh ubuntu-latest |

## 8. Security, privacy and Naver terms

- `docs/security.md` carries the disclaimer: users are responsible for their
  blog and for Naver's terms; automated publishing may be restricted.
- No Naver credentials are stored anywhere. Never commit cookies, profiles,
  tokens, state DBs, receipts, or generated posts.
- Defaults: dry-run for collection/draft/publish previews; `visibility:
  private`; one post per run; action delays; explicit approval bound to digest;
  no auto-retry after an ambiguous publish.
- The public repo contains generic demo values only; no real blog ids, URLs,
  personal names, brand names, or screenshots of a real blog.
- `.gitignore` excludes `.env`, `state.db*`, `runs/`, `receipts/`, `posts/`,
  `config/config.yaml`.

## 9. Testing strategy

- **Unit (no network):** feed/HTML fixtures, canonical URL dedupe, scoring,
  coverage exclusion, prompt/response schema validation, digest stability,
  verification failures (`held`), approval transitions and digest mismatch,
  compose plan shape and named refusals, notify payload (no body by default),
  state migration and idempotent inserts.
- **Mock SmartEditor E2E:** `tests/fixtures/mock_editor.html` mirrors the
  Dec-2026 DOM plus the quirks above (`.se-content`, `.se-documentTitle`
  `.se-title-text`, `.se-component.se-text` paragraphs, `.se-placeholder`,
  newline drop, leading-emoji truncation, Enter cut guard, soft-break paragraph,
  text-format heading conversion, Enter after a heading starts a body
  paragraph and clears the format, quotation option menu plus cite source,
  divider quick insert with a trailing empty text, 3×3 table with
  select+Delete/add resize and no trailing text, `.se-canvas-bottom-button`
  appending a text component, quotation Enter staying inside the quote,
  image file chooser that swaps a `data:` src for an `https` src, and a
  caption that stays hidden until the image is clicked,
  top-bar publish open, publish
  layer with `#tag-input`/`#radio_time1`/visibility radios/labels/category,
  in-layer commit, confirm popup, restore prompt `.se-popup-alert-confirm`,
  read-back DOM). `tests/fixtures/mock_post.html` mirrors a PostView iframe with
  `.se-main-container` and a `비공개` marker. Playwright tests cover: successful
  compose + readback, delayed editor title SPA wait, restore prompt refusal with
  zero cancel/submit clicks, delayed-after-title restore popup, explicit
  `--allow-restore-cancel` cancel, `editor_not_ready` timeout, mismatch refusal,
  publish layer must open before commit, visibility private checked, tags
  cleared, empty category allowed, success URL wait, timeout after commit →
  `unknown` and no retry, rehearse never opens the layer or saves, and
  `verify_post` reading the PostView iframe frame with its private marker.
- **Mock LLM:** a fake OpenAI-compatible server (or injected transport).
- **CI:** ruff + pytest; Playwright Chromium installed; zero secrets; no live
  network calls.
- **Live check (manual, gated):** requires explicit operator approval;
  `--rehearse` first; private-by-default, with a public verification run only
  on an own clearly labeled test post that is deleted immediately after
  capture.
- **Verification status:** mock and fixture tests (`tests/fixtures/mock_editor.html`,
  `tests/fixtures/mock_post.html`, mirroring the Dec-2026 observed DOM) remain
  the offline gate. Live evidence on record is summarized in `docs/blocks.md`
  and `docs/live-demo.md`: private multi-block posts, public publish + logged-out
  verify + delete, real PostView comments collect/reply/verify, read-only
  exposure check, live OpenRouter persona enrichment, and a growth
  snapshot/report from real published/verified state. `link_card` stays
  intentionally unsupported, `review_place` stays research-only, and growth
  metrics still come from operator-exported files. Run `publish --rehearse`
  and `verify` on your own blog before any real publish.

## 10. Repository layout

```
src/naver_blog_automation/
  cli.py config.py models.py state.py collectors.py topics.py content.py
  verify.py media.py compose.py gate.py publish.py outcome.py notify.py
  schedule.py ops.py llm.py browser.py
  persona.py comments.py exposure.py growth.py engagement.py   # v0.2 additions
config/example.yaml config/sources.example.yaml
templates/media/cover.html templates/preview.html templates/prompts/
knowledge/example.md
tests/ (unit + mock editor/comment E2E + fixtures)
templates/prompts/{post,comment,persona}.md
scripts/check_blocks.py scripts/schedule/ launchd + cron examples
docs/architecture.md docs/system-block-diagram.html docs/system-block-diagram.md
docs/quickstart.md docs/security.md
.github/workflows/ci.yml
README.md LICENSE pyproject.toml .env.example .gitignore
```

## 11. v0.1 scope and non-goals

In scope: the blocks above, private-by-default publishing, rehearsal mode,
mock-editor E2E tests, outcome receipts, schedule templates, doctor and stats.

Out of scope for v0.1 (interfaces only): comment monitoring/reply automation,
bulk publishing, multi-account hosting, AI image generation backend,
link-card insertion, automatic approval, cloud deployment.


## 12. v0.2 additions — persona, comments, exposure, growth, engagement

v0.2 adds five blocks to the same rules: fail-closed, dry-run first, human approval bound to a
digest, once-only external writes with a single-instance lock and no automatic retry, mock-editor
verification plus the live evidence summarized in `docs/blocks.md`.

### Blocks

| id | 모듈 | 책임 | 읽기 | 쓰기 / 외부 |
|---|---|---|---|---|
| `persona` | `persona.py` | 표본 글에서 어투·문장 길이·이모지·구조·금지어·신원 용어 추출, 용도별 슬라이스(blog/comment/reply), 생성문 신원 누출 가드, 활성 페르소나 | `persona/*.json`, `config`, `topics`, `drafts` | `personas`, `settings` |
| `comments` | `comments.py` | 댓글 가져오기·수집, 분류(question/praise/spam/other), 페르소나 댓글 슬라이스로 답글 초안, markup 정리·존댓말 가드, 승인 digest, 상한(일일/간격/대기열), 브라우저 댓글 게시·되읽기·검증 | `comments`, `comment_replies`, `personas` | `comment_attempts`, Chrome CDP, `receipts/comments` |
| `exposure` | `exposure.py` | 네이버 블로그 검색(blog 탭) 결과 파싱, 대상 글/로그번호 순위 판정, 미노출 경고 알림 | `exposure_checks`, `publish_attempts` | `exposure_checks`, HTTP(읽기) |
| `growth` | `growth.py` | 운영자 지표 가져오기(조회/공감/댓글), 상태 기반 스냅샷(발행·검증·댓글·노출), Markdown/HTML/JSON 리포트 | `state` 전반 | `growth_metrics`, `growth_snapshots` |
| `engagement` | `engagement.py` | 이웃/교류 후보 가져오기, 베팅(vet) 규칙, 태그·유입·최신성 랭킹, 일일 교류 계획(상한·쿨다운·멱등), 실행 기록 | `engagement_candidates` | `engagement_actions` |

### Configuration (defaults)

```yaml
persona:
  active: null                # state setting 'active_persona' wins; CLI persona use sets it
comments:
  max_per_day: 10             # conservative cap, KST day, counted on posted attempts
  min_interval_seconds: 300   # between posted comments
  require_polite: true        # default 해요체/존댓말 endings; 반말 endings rejected
  max_length: 220
  max_pending: 50             # pending+draft backlog cap
  delay_ms: 500
exposure:
  top_n: 30
  delay_seconds: 2.0
growth:
  default_days: 30
engagement:
  max_actions_per_day: 5
  cooldown_days: 14
  focus_tags: []
```

### State schema v2 (migration 2, additive)

`settings(key, value)`, `personas(name, profile_json, created_at)`,
`comments(post_url, comment_id, post_id, author, text, topic_class, status, discovered_at)` with
PRIMARY KEY `(post_url, comment_id)`,
`comment_replies(reply_id, post_url, comment_id, digest, text, status, note, created_at, decided_at)`,
`comment_attempts(attempt_id, reply_id, post_url, comment_id, digest, status, posted_comment_id,
target_url, error, started_at, finished_at)`,
`exposure_checks(check_id, query, target_url, top_n, found_rank, checked_at)`,
`growth_metrics(metric_id, date, post_id, url, title, views, likes, comments, imported_at)`,
`growth_snapshots(snapshot_date, data_json, created_at)`,
`engagement_candidates(blog_id, url, name, tags_json, last_post_at, latest_post_url, latest_post_title,
commented_on_us, posts_last_30d, posts_per_day_max, neighbor_count, business, ads, status, reason, imported_at)`,
`engagement_actions(action_id, blog_id, day, kind, reason, status, created_at)`.

Status machines: comment reply `pending` → `approved` | `rejected`; comment attempt `started` →
`posted` | `failed` | `unknown` (once-only per **target comment** `(post_url, comment_id)`: any prior
`posted`/`unknown`/`started` attempt for that comment blocks queuing/drafting/posting another reply
for it until a human reconciles, so re-drafting text cannot bypass the guard; `failed` before the
submit click may retry; lock `comments.lock`). Engagement candidate `pool` | `dropped` (+ reason);
engagement action `planned` | `done` | `skipped`.

### Persona contract

- `extract_persona(samples, *, name, identity_terms=(), llm=None, cfg=None) -> PersonaProfile`:
  deterministic stats (sentence/paragraph length, ending distribution 해요/반말/평서, emoji and
  punctuation rates, greeting/CTA/structure habits, forbidden/identity terms) and optional LLM
  enrichment (OpenAI-compatible, JSON validated). Stored at `NAVER_BLOG_HOME/persona/<name>.json`
  and in `personas`.
- `slice_for(profile, use)` — `blog` gets tone, endings, structure habits and rules; `comment` and
  `reply` get ONLY tone, endings, emoji rate, forbidden/identity terms and comment/reply rules
  (never blog structure/formatting), matching our live persona rule.
- `persona_prompt(profile, use)` injects the slice into `content.build_prompt` when a persona is
  active (`--persona` or state setting or config `persona.active`).
- `identity_leaks(text, profile)` / `guard_text`: persona identity terms (names, handles, blog ids)
  and forbidden phrases must never reach generated posts or comments; content generation raises
  `ContentError`/`DraftError`, comment drafting rejects. Generated text is scrubbed of markup.
- CLI: `persona extract --name NAME --from FILE ... [--identity-term T] [--llm]`,
  `persona show [NAME]`, `persona list`, `persona use NAME`.

### Comments contract

- `import_comments(state, items)` accepts `{comment_id, post_url, author, text, post_id?}`; dedupe by
  `(post_url, comment_id)`. `collect_comments(page, post_url)` reads the PostView comment list.
  `_post_scope(page)` uses the nested frame whose URL contains `PostView.naver`, or whose document
  has `.se-main-container` / `.u_cbox` (bounded wait on a `blog.naver.com` shell, then the page
  itself for a flat mock). `_open_comments(scope)` tries each `a.btn_comment` until a comment
  item, `div[id^='naverComment_']`, `.u_cbox_write_wrap`, or the main write field is visible. It
  prefers a label containing `댓글 쓰기`, then `첫 댓글`, then any other opener. A hidden container
  does not count as open. It does not click again once that surface is visible, and it never clicks
  reply or submit. Each opener uses a pointer click with a JS click fallback. Each item id
  comes from the class `__comment_<digits>` or `data-info` `commentNo:'<digits>'`. Author and text
  come from that item's own `.u_cbox_comment_box` (`a.u_cbox_name`, `span.u_cbox_contents`), so a
  nested reply is a separate item. Returns `{comment_id, post_url, author, text}` with duplicate
  ids dropped. A missing list returns `[]`.
- `classify_comment(text)`: `question` | `praise` | `spam` | `other`; spam (URLs, repeated ads/phone,
  promo patterns) is never drafted by default.
- `draft_reply(comment, post_title, persona=None, llm, cfg)` → `strip_markup` (HTML/markdown/#,
  editor tokens `[H2]`, checklist glyphs removed), ≤ `max_length`, no URLs, no identity leaks, polite
  ending check when `require_polite` (retry up to 3, then refuse `comment_polite_guard`).
- `queue_reply(state, comment_id, text)` stores pending reply with digest
  `sha256(comment_id\npost_url\ntext)`; `approve_reply(state, reply_id, digest)` requires an exact
  digest; backlog cap `max_pending` refuses drafting when full (`comment_backlog_cap_reached`).
- `post_reply(page, draft, approval, cfg, state)` mirrors `publish`: loopback CDP only, prior
  attempts guard **per target comment** `(post_url, comment_id)`, `comments.lock`
  (`comment_lock_busy`), **select the target comment first** (`select_reply_target(page,
  comment_id)`: open the comment panel, find `li.u_cbox_comment` whose class is `__comment_<id>`,
  click its `a.u_cbox_btn_reply` with a JS click fallback and wait until that reply field
  is bound to the id. If it does not bind, pause briefly, re-find the button, and click once
  more with the same wait. Only then a missed bind refuses `comment_target_not_found`
  (`bind_failed`) before typing). Compose focuses the visible contenteditable
  `div.u_cbox_text` whose id contains `__reply_textarea_<id>` with `Locator.focus()` (JS `focus()`
  if that fails) and does not pointer-click or `fill()` the field: a `.u_cbox_guide` overlay
  intercepts those hits. Typing keeps the same insertText delay and leading emoji split as the
  editor. Readback uses that div's text and ignores a visible `.u_cbox_guide` sibling
  (`comment_readback_mismatch` includes the reply target id). Record existing comment ids
  BEFORE submit, then activate that wrap's `button.u_cbox_btn_upload` once with `element.click()`
  (`evaluate("e=>e.click()")`, not a pointer click), then wait for a NEW
  `li.u_cbox_comment` whose id was not in the snapshot, whose `.u_cbox_contents` text matches,
  and whose parent is the draft `comment_id`. Parent is `data-info` `parentCommentNo:'<id>'`
  when that id differs from the item's own id; otherwise the enclosing ancestor
  `li.u_cbox_comment` id; otherwise empty. A present parent that differs, or a missing parent
  while a target is expected, is `comment_post_mismatch` (not success). A substring hit on an
  existing comment is not success. Store `posted_comment_id` on the attempt.
  Any failure after submit → `unknown` with no new id, no auto-retry. Caps, digest, and once-only
  rules are unchanged. Caps enforced before opening the browser: `comment_daily_cap_reached`,
  `comment_interval_not_elapsed`; the KST-day count and interval include both `posted` and
  `unknown` attempts (conservative; an uncertain submission spends the budget).
- `rehearse_reply(page, draft)` selects the target comment, focuses and types into the reply
  field, reads it back, saves a receipt PNG/JSON, never clicks submit, clears the reply field
  and closes the tab. `verify_reply(driver,
  post_url, draft, posted_comment_id=None)` uses the same PostView scope and opens the comment
  panel, then requires the recorded `posted_comment_id` and checks that entry's text and that
  its parent comment id equals the draft `comment_id`. A missing or different parent is
  `mismatch`. Without a recorded id, or when the page is public/logged-out, it returns
  `unverified`. A substring match
  on a pre-existing comment is never `verified`. Saves `receipts/comments/<reply_id>/`.
- CLI: `comments import FILE`, `comments collect --post-url URL [--dry-run]`, `comments list
  [--status S]`, `comments show <reply_id>`, `comments draft [--comment-id ID | --all] [--dry-run]`,
  `comments approve <reply_id> --digest SHA`, `comments reject <reply_id> --note ...`,
  `comments post <reply_id> [--dry-run | --rehearse]`, `comments verify <reply_id>`, `comments stats`.

### Exposure contract

- `parse_search_results(html)` reads blog-tab result links (`blog.naver.com` / `m.blog.naver.com`
  `<id>/<logNo>`) in page order, dedupes, normalizes to `https://blog.naver.com/<id>/<log_no>`, and
  captures titles; `find_rank(results, target_url)` matches by log number first.
- `check_query(state, query, target_url, top_n, http)` fetches the Naver search results page through
  an injectable HTTP client, records `exposure_checks` row, returns rank/None; `run_checks` paces
  multiple queries by `exposure.delay_seconds`, defaults the query to the post title when `--post-id`
  is used, resolves the target URL from the latest publish attempt, and sends a warning notification
  when the target is not in the top-N.
- CLI: `exposure check --query Q [--query ...] [--url URL | --post-id ID] [--top-n N] [--dry-run]`.

### Growth contract

- `import_metrics(state, rows)` accepts `[{date, url, post_id?, title?, views?, likes?, comments?}]`
  (owner-exported metrics; Naver view counts are not public); upserts by `(date, url)`.
- `build_snapshot(state, day, days)` aggregates drafts/published/verified counts, publish attempts by
  status, comment replies/attempts, exposure checks (hit rate, best rank), imported metrics sums;
  `save_snapshot` upserts by day; `render_report(snapshot, format)` supports `json`, `markdown`,
  `html` deterministically.
- CLI: `growth import FILE`, `growth snapshot [--day YYYY-MM-DD] [--days N]`,
  `growth report [--days N] [--format md|html|json] [--out PATH]`.

### Engagement contract

- `import_candidates(state, rows)` accepts
  `[{blog_id, url, name?, tags?, last_post_at?, latest_post_url?, latest_post_title?,
  commented_on_us?, posts_last_30d?, posts_per_day_max?, neighbor_count?, business?, ads?}]`.
- `vet_candidate(candidate)` returns dropped reasons deterministically (`blank`,
  `self_blog`, `inactive` when last_post_at older than 14 days, `low_activity` posts_last_30d < 4,
  `burst` posts_per_day_max >= 5, `farm` neighbor_count >= 5000, `business`, `ad`); missing optional
  fields never fail. Vetting runs on import and before planning.
- `make_plan(state, day, limit, focus_tags, cooldown_days)` is idempotent per day, capped by
  `min(limit, max_actions_per_day)`, excludes dropped candidates and candidates actioned within the
  cooldown window, orders by inbound commenter (`commented_on_us`) first, then tag overlap with
  `focus_tags`/candidate tags, then recency; action kind `comment` when a latest post URL/title
  exists, else `visit`; stores `engagement_actions` rows. The plan only proposes; any actual comment
  still goes through the `comments` approval/limit pipeline.
- CLI: `engagement import FILE`, `engagement vet`, `engagement plan [--date YYYY-MM-DD]
  [--limit N]`, `engagement record <blog_id> --date YYYY-MM-DD --status done|skipped`,
  `engagement list [--status planned|done|skipped|dropped]`.

### v0.2 safety defaults and verification status

- Comments: human approval + digest required before posting; default `max_per_day: 10`,
  `min_interval_seconds: 300`; no auto-follow, auto-unfollow or automatic discovery; spam comments
  are skipped; polite default; once-only/no-retry; rehearsal never submits.
- Engagement: planning only; a plan is not a message; no automatic visiting or commenting.
- Exposure: read-only search fetch; no account login; conservative delay.
- Verification status: v0.2 additions are verified against local fixtures and mock pages
  (`tests/fixtures/mock_comment.html`, recorded search HTML). Comment list and reply anchors follow
  the 2026-12-22 PostView CBOX survey (nested frame, floating opener, `li.u_cbox_comment`). Live
  Naver comment submission is live-verified on an own test post (2026-12-22); still rehearse on your own blog first.

## 13. Capability self-check and login-check

Two read-only commands sit on top of the existing blocks. They do not publish, type, click,
navigate to a login form, or write the configured home.

`naver-blog selfcheck [--live] [--json]` calls `ops.selfcheck(cfg, state, *, live=False, driver=None, http=None)`.
The return value is:

```json
{"version": "<package version>", "live": false, "ok": true, "checks": [
  {"block": "collectors", "name": "parse", "status": "ok", "detail": "..."}
]}
```

`status` is `ok`, `fail`, `skip`, or `info`. `ok` is true only when no check is `fail`.
Human output prints one line per check (`✓ ok`, `✗ fail`, `△ skip`, `· info`) and a `summary:` line.
`--json` prints only that object. The process exits 0 when `ok` is true, else 1.

Offline (the default) is hermetic. Every capability block runs a real function against an inline
fixture or a private temporary home: collectors parse, topics score/pick, content prompt plus
JSON validation, verify, media HTML, gate digest/approve, compose (including `link_card` refusal),
publish selector table and pure `login_state`/`assert_target`, outcome HTML parse, persona extract
plus leak guard and slice, comments classify/queue/approve/caps, exposure rank, growth
import/snapshot/report, engagement vet/plan, state migrate/insert/query, schedule text, notify
no-op, doctor with an injected HTTP error, and CLI parser/`--version`. `review_place` is `info`.
An unset `OPENROUTER_API_KEY` is `skip`. CDP, target, and login are `skip` offline. Nothing is
written under `NAVER_BLOG_HOME`. The command works before `init`.

`--live` keeps those checks and adds diagnostics for the real config file, sources file, and
state file (SQLite opened with `mode=ro`; a missing file is `skip`). CDP reachability uses
`_check_cdp`. When that succeeds and no driver was injected, the command attaches with
`browser.attach` (a new blank tab), loads `editor_url(blog_id)` on that tab as a normal page GET,
and waits up to ~10 s (polling ~200 ms) for a visible SmartEditor anchor (`SELECTORS` keys
`body_root` `.se-content` or `title_click` `.se-documentTitle .se-title-text`). That wait is
reported as `publish.editor_ready` (`ok`, or `fail` with detail `editor_not_ready`); when it
fails, `target_blog` and `login` are `skip` with detail `editor not ready` and `ok` is false.
When the editor is ready, it checks `assert_target` and `login_state`, then closes the tab. An
injected driver is not navigated and does not run the editor-ready wait. Unreachable CDP,
`needs_login`, and a target mismatch are `fail` (`ok` false). It never attaches when the
endpoint is not loopback. A placeholder blog id skips the target check.

`naver-blog login-check [--json]` calls `ops.login_check(cfg, *, driver=None, http=None)`.
It requires a loopback `cdp_endpoint`, then either uses an injected driver or checks CDP and
attaches. When it attaches its own tab, it loads the same editor URL (a normal GET, no clicks or
typing) before reading the session or the target. `login_state` is read first; `needs_login`
returns without a target match. A `logged_in` session still requires `assert_target`, and on an
owned tab it also requires a visible editor anchor within the bounded ~10 s wait; timeout returns
state `error` with detail `editor_ready_timeout` instead of `logged_in`. The attached tab is
closed. An injected driver is not navigated and does not run the editor-ready wait. Human lines
are `logged_in <blog_id>`, `needs_login <blog_id>`, or
`error: <reason>`. JSON is
`{"ok": true|false, "state": "logged_in"|"needs_login"|"error", "blog_id": "...", "detail": "..."}`.
Exit 0 only when `state` is `logged_in` and the target matched. Expected failures do not traceback.

These commands never navigate to a login form. On a tab they opened themselves they load the blog
editor URL (`editor_url`, `https://blog.naver.com/<blog_id>/postwrite`) before reading the target
and session. "Read-only" here means the kit performs no clicks, typing, publish, or state writes;
the page load is a normal GET, and a live page itself may keep its own autosave state. `target
matched` means the configured blog id matches the loaded page/URL (or page DOM) and does not by
itself prove edit permission; live `login-check` and `selfcheck --live` require the editor anchor
to load before reporting `logged_in`.

Coverage: `tests/test_selfcheck.py` (hermetic CLI, JSON schema, forced failure, live
logged-in/needs-login/mismatch/unreachable, owned-tab editor load, owned editor-ready timeout and
delayed-ready paths) and `tests/test_ops.py` (login-check injected driver with no navigation,
owned login-check editor-ready timeout and delayed-ready paths, unreachable CDP does not attach,
and no writes to the caller state). Live Naver is not contacted.
