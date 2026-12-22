# Capability matrix

Developer and agent map of every block. Block ids and the diagram live in [system-block-diagram.md](system-block-diagram.md) and [system-block-diagram.html](system-block-diagram.html). Parity is [../scripts/check_blocks.py](../scripts/check_blocks.py) (19 block modules). The build contract is [architecture.md](architecture.md). Place review is not a block module: [naver-review-research.md](naver-review-research.md).

CLI flags below are the `naver-blog <cmd> --help` surface, plus the v0.3 commands `selfcheck` and `login-check` (contract in [../AGENTS.md](../AGENTS.md)).

## Automation class

- **fully automated** — local work, or a read that the kit performs without a human click on Naver.
- **approval-gated external write** — a Naver write only after a matching human digest.
- **read-only** — fetch or read-back, no submit.
- **planning-only** — proposes an action and does not perform it.
- **manual-login prerequisite** — needs a session the operator created in the dedicated Chrome profile. The kit never types a password.
- **research-only** — documented, not executed.

## Verification status

Live evidence on record is one run on 2026-12-21: operator-owned blog, private post, title plus one text block, CLI `publish --rehearse --allow-restore-cancel`, then `publish` (private), then `verify` (verified), then the test post was deleted. Public publishing, image, quotation, table, and other editor blocks, comments, exposure, and growth have no live result. Mock and fixture passes are not live passes. Do not add a newer live claim here until a recorded run exists.

## `selfcheck` coverage

`naver-blog selfcheck` defaults to offline. It uses a temp state and does not touch the network, CDP, or an LLM. A fresh clone with no config and no API key can run it. Each block row below is that offline check, with two narrower scopes called out by the contract: `publish` checks pure selectors and guards, and `exposure` checks the parser. `review_place` is an `info` row and does not fail the offline run.

`naver-blog selfcheck --live` adds read-only probes only: config and state directory, loopback CDP reachability, target blog match, and login session state. It does not click, type, publish, write state, or log in. Offline skips do not fail the process. A live failure does.

`naver-blog selfcheck --json` prints one object:

```json
{"version": "", "live": false, "ok": true, "checks": [{"block": "", "name": "", "status": "ok", "detail": ""}]}
```

`status` is `ok`, `fail`, `skip`, or `info`. Human mode prints symbols and a summary. Exit 0 only when `ok` is true.

`naver-blog login-check` is the dedicated read-only session command (loopback CDP, target match, `login_state`). It is not a publish. Exit 0 only when `logged_in` and the target matches. `--json` prints `{"ok", "state", "blog_id", "detail"}`.

## Matrix

| Block | Module | CLI | What it does (inputs → outputs) | State tables | Automation class | Verification | `selfcheck` |
|---|---|---|---|---|---|---|---|
| `cli` | `src/naver_blog_automation/cli.py` | every subcommand; `run [--dry-run] [--force] [--date YYYY-MM-DD]` | Parses argv and runs one command. `run` stops at collect → rank → draft (draft weekday and an eligible topic) → check → media/preview → needs-review notify. | reads `drafts`, `runs`; writes `runs` | fully automated | `tests/test_cli.py` offline. No live Naver run of `run`. | offline functional check |
| `collectors` | `src/naver_blog_automation/collectors.py` | `sources list`; `collect [--dry-run] [--since ISO]` | Loads `config/sources.yaml`, fetches RSS/Atom/HTML, keeps official hosts, canonicalizes URLs, dedupes. Input: source registry. Output: items. | `items` | fully automated | Offline fixtures `tests/fixtures/feed.xml`, `tests/fixtures/page.html`. Live feeds are not part of the recorded verification. | offline functional check |
| `topics` | `src/naver_blog_automation/topics.py` | `rank [--date YYYY-MM-DD] [--dry-run]` (`--date` repeatable) | Scores relevance, recency, and source weight; drops `off_audience` and already covered items; picks at most one eligible topic on a draft day. | `topics` (reads `items`, `drafts`) | fully automated | Offline unit tests `tests/test_topics.py`. | offline functional check |
| `content` | `src/naver_blog_automation/content.py` | `draft [--date YYYY-MM-DD] [--topic ID] [--force] [--dry-run] [--persona NAME]` | Builds a prompt from `templates/prompts/post.md`, calls an OpenAI-compatible chat API, validates Canonical Post JSON. Optional persona slice. | `drafts`; file `posts/<post_id>/draft.json` | fully automated | Offline tests with an injected fake LLM (`tests/test_content.py`). No live model call is recorded. | offline functional check (no LLM) |
| `verify` | `src/naver_blog_automation/verify.py` | `check <post_id>` | Schema, forbidden phrases, official URLs, numbers, and zero-arg calculator hooks (`calc_refs`). Failure holds the draft. | `verifications` | fully automated | Offline `tests/test_verify.py`. | offline functional check |
| `media` | `src/naver_blog_automation/media.py` | `preview <post_id>` (also used by `run`) | Renders Jinja2 HTML to cover and preview PNG. `generate_image` is not implemented. | files under `runs/<run_id>/media/` | fully automated | Pure tests plus local Playwright HTML (`tests/test_media_pure.py`, `tests/test_media_browser.py`). Not a live Naver page. | offline functional check |
| `gate` | `src/naver_blog_automation/gate.py` | `review list`; `review show <post_id>`; `approve <post_id> --digest SHA256 [--note TEXT]`; `reject <post_id> [--note TEXT]` | SHA-256 of canonical draft JSON. Approve/reject/hold. A changed draft invalidates the approval. | `approvals` (reads `verifications`, `drafts`) | approval gate (human decision, local state only) | Offline `tests/test_gate.py`. | offline functional check |
| `compose` | `src/naver_blog_automation/compose.py` | `preview <post_id>` | Canonical Post → SmartEditor block plan and preview HTML. Refuses unknown shapes by name. `link_card` is refused at publish (`unsupported_block:link_card`). | `compose_plans` | fully automated | Offline `tests/test_compose.py`. | offline functional check |
| `publish` | `src/naver_blog_automation/publish.py` | `publish <post_id> [--dry-run \| --rehearse] [--allow-restore-cancel]` | Target guard, login check, block compose, editor read-back, publish layer, one commit. Private by default. Once-only: prior `started` / `unknown` / `published` refuses. Lock `publish.lock`. `--rehearse` does not open the publish layer. | `publish_attempts`; receipts `receipts/<post_id>/` | approval-gated external write; manual-login prerequisite | Mock editor `tests/fixtures/mock_editor.html` (`tests/test_publish.py`, `tests/test_publish_browser.py`). Live: the single 2026-12-21 private title + one text block only. | offline: pure selectors and guards (no CDP) |
| `outcome` | `src/naver_blog_automation/outcome.py` | `verify <post_id>` | Reads the post URL back. Public: logged-out HTTP. Private: logged-in CDP frame. Missing private session stays `unverified`. Writes JSON and PNG receipts. | `outcomes`; `receipts/<post_id>/` | read-only; manual-login prerequisite for a private post | Mock PostView `tests/fixtures/mock_post.html` (`tests/test_outcome.py`). Live: `verify` on that same 2026-12-21 private text post returned verified. | offline functional check (compare and receipt logic) |
| `persona` | `src/naver_blog_automation/persona.py` | `persona extract --name NAME --from FILE [--identity-term TERM] [--llm]`; `persona list`; `persona show [NAME]`; `persona use NAME` | Deterministic style profile from samples. Optional LLM enrichment falls back to the deterministic profile. Blog slice vs comment slice. Identity terms in generated text refuse. | `personas`, `settings`; file `persona/<name>.json` | fully automated | Offline tests and a fake LLM (`tests/test_persona.py`). No live Naver page. | offline functional check |
| `comments` | `src/naver_blog_automation/comments.py` | `comments import FILE`; `comments collect --post-url URL [--dry-run]`; `comments list [--status STATUS]`; `comments draft [--comment-id ID] [--all] [--dry-run]`; `comments show REPLY_ID`; `comments approve REPLY_ID --digest SHA256`; `comments reject REPLY_ID [--note TEXT]`; `comments post REPLY_ID [--dry-run \| --rehearse]`; `comments verify REPLY_ID`; `comments stats` | Classify, draft a polite reply, require a digest, post once per `(post_url, comment_id)`, read back a new comment id. Caps: daily, interval, pending. Lock `comments.lock`. No mass comment. | `comments`, `comment_replies`, `comment_attempts`; `receipts/comments/<reply_id>/` | approval-gated external write for `post`; import and draft are local; manual-login prerequisite to post | Mock page `tests/fixtures/mock_comment.html` (`tests/test_comments.py`, `tests/test_comments_browser.py`) and a fake LLM. Live Naver comment DOM is not verified. | offline functional check |
| `exposure` | `src/naver_blog_automation/exposure.py` | `exposure check [--query Q] [--url URL \| --post-id ID] [--top-n N] [--dry-run]` | Parses Naver blog-tab result HTML into canonical `https://blog.naver.com/<id>/<log_no>` URLs and records rank. Read-only HTTP. `--dry-run` does not fetch or write. Outside top-N notifies `exposure_missing`. | `exposure_checks` | read-only | Parser and mock HTTP in `tests/test_exposure.py` (inline HTML fixture). Live search pages are not verified. | offline: parser only |
| `growth` | `src/naver_blog_automation/growth.py` | `growth import FILE`; `growth snapshot [--day YYYY-MM-DD] [--days N]`; `growth report [--days N] [--format md\|markdown\|html\|json] [--out PATH]` | Upserts operator-exported view/like/comment rows. Snapshot and Markdown/HTML/JSON report from local state. Naver does not provide a public view-count API. | `growth_metrics`, `growth_snapshots` | fully automated (local file in, local report out) | Offline `tests/test_growth.py`. No live account export is recorded. | offline functional check |
| `engagement` | `src/naver_blog_automation/engagement.py` | `engagement import FILE`; `engagement vet`; `engagement plan [--date YYYY-MM-DD] [--limit N] [--force]`; `engagement record BLOG_ID --date YYYY-MM-DD --status done\|skipped [--note TEXT]`; `engagement list [--status pool\|dropped\|planned\|done\|skipped]` | Vet neighbor candidates and write a daily plan. Recording `done`/`skipped` is a local note. Any real comment still goes through `comments`. | `engagement_candidates`, `engagement_actions` | planning-only | Offline `tests/test_engagement.py`. No live neighbor graph. | offline functional check |
| `state` | `src/naver_blog_automation/state.py` | `init`; `status [--post ID]`; `stats` | SQLite WAL, schema migrations (current version 2, additive), `run.lock` / `publish.lock` / `comments.lock`, JSONL run log. | all tables in this column, plus `runs` | fully automated | Offline migration and lock tests `tests/test_state.py`. | offline functional check |
| `schedule` | `src/naver_blog_automation/schedule.py` | `schedule print [--format launchd\|cron]` | Prints a KST launchd plist or cron line that calls `naver-blog run`. Examples also live in `scripts/schedule/`. The kit does not register the job. | none (reads config) | fully automated (template text only) | Offline `tests/test_schedule.py`. | offline functional check |
| `notify` | `src/naver_blog_automation/notify.py` | no dedicated command; `run` and `exposure_missing` call it | stdout by default. Optional `NOTIFY_WEBHOOK_URL` sends a title and summary, not the post body and not secrets. | none | fully automated | Offline `tests/test_notify.py`. | offline functional check |
| `ops` | `src/naver_blog_automation/ops.py` | `doctor`; `stats`; `login-check [--json]` | `doctor` checks config, sources, key presence (not the value), model, state dir, loopback CDP, and, when a driver is attached, target blog and login. `login-check` is the read-only session command from the v0.3 contract. | reads state; `doctor` / `login-check` do not publish | read-only | Offline `tests/test_ops.py` with injected HTTP. Live `doctor` / `login-check` against a real profile is operator-run, not a recorded pass in this matrix. | offline functional check; `--live` and `login-check` are the read-only session probes |
| `review_place` | none (research) | no command; `selfcheck` `info` row only | Naver Place visit-review registration. Out of public automation. | none | research-only | No fixture and no live result. See `naver-review-research.md`. | `info` (does not fail offline) |

## How the blocks chain

`collectors` writes items, `topics` picks a draft-day topic, `content` writes a Canonical Post, `verify` holds or passes it, `media` renders local images, and `gate` waits for a human digest. After approval, `compose` builds the editor plan and `publish` types it into SmartEditor ONE over loopback CDP, then `outcome` reads the URL back. `persona` only changes prompt slices for `content` and `comments`. `comments` is a side chain: import or collect, draft, human digest, one post, verify. `exposure` parses search HTML and may notify. `growth` reports numbers the operator already exported. `engagement` writes a plan; it does not visit or comment. `state`, `schedule`, `notify`, `ops`, and `cli` sit under every chain. `review_place` is not in the chain.

## What is intentionally not automated

- Naver password login, cookie capture, and any non-loopback CDP endpoint ([security.md](security.md), `src/naver_blog_automation/browser.py`).
- Place review registration (`review_place`, [naver-review-research.md](naver-review-research.md)).
- Auto-follow, auto-unfollow, mass comment, and automatic neighbor discovery (`engagement` is planning-only).
- Automatic retry after a publish or comment outcome of `unknown`.
- Automatic approval. `run` never calls `approve` or `publish`.
- `link_card` insertion (refused by name) and the AI image backend (`media.generate_image` is not implemented).
