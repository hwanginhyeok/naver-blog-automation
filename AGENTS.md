# AGENTS.md

Entry point for a coding agent working in this repository.

This is a public, local-first Naver Blog automation kit (MIT). One operator collects sources, drafts a Korean post, checks it, and publishes only after a human approval bound to the exact draft digest. The kit does not store Naver passwords, cookies, or session tokens.

Read [docs/blocks.md](docs/blocks.md) for the capability matrix, [docs/architecture.md](docs/architecture.md) for the build contract, [docs/security.md](docs/security.md) before any browser write, and [docs/quickstart.md](docs/quickstart.md) for setup. Place review registration is research-only: [docs/naver-review-research.md](docs/naver-review-research.md).

## Layout

| Path | Role |
|---|---|
| `src/naver_blog_automation/*.py` | One module per block. The block id is the module stem. |
| `scripts/check_blocks.py` | Parity check: 19 `data-block` ids in `docs/system-block-diagram.html` match 19 block modules. |
| `templates/` | Jinja2 cover, preview, and prompt templates. |
| `tests/` | Offline unit tests and mock-page tests. No test may call live Naver. |
| `docs/` | Contract, block matrix, quickstart, security, diagram. |
| `config/example.yaml`, `config/sources.example.yaml` | Generic examples only (`your-naver-blog-id`, `example.go.kr`, `example.com`). |

Support modules are not block ids. `scripts/check_blocks.py` allows `config`, `models`, `llm`, `browser`, `__init__`, and `__main__`.

## Commands

```bash
uv sync
uv run ruff check .
uv run pytest -q
NAVER_BLOG_BROWSER_TESTS=1 uv run pytest -q   # Playwright Chromium; marker: browser
python3 scripts/check_blocks.py               # 19/19 block parity
uv run naver-blog selfcheck                   # offline default
uv run naver-blog selfcheck --live            # non-mutating live probes
uv run naver-blog selfcheck --json            # one JSON object
uv run naver-blog login-check                 # non-mutating CDP session
uv run naver-blog login-check --json
uv run naver-blog doctor
```

`uv run pytest -q` is offline: no network, no CDP, no API key. Browser screenshot tests stay skipped unless `NAVER_BLOG_BROWSER_TESTS=1`.

### `selfcheck`

- Default is offline and hermetic. It checks every block with a temp state: collectors, topics, content, verify, media, gate, compose, publish (pure selectors and guards only), outcome, persona, comments, exposure (parser only), growth, engagement, state, schedule, notify, ops, and cli. It also prints an `info` row for Place review (`review_place`). That row is research-only and is not a failure.
- A fresh clone with no config file and no API key must be able to run the offline check. No network, no CDP, no LLM.
- `--live` adds diagnostic probes: config and state directory, loopback CDP reachability, editor-ready anchor, target blog match, login session state. On its own tab it loads the blog editor URL once (a normal GET, no clicks/typing/publish/state writes), waits for a visible SmartEditor anchor, and only then reports target/login. `target matched` means the configured blog id matches the page URL/DOM, not proof of edit permission; the page itself may keep its own autosave state. It never logs in. Offline skips do not fail the command. A live failure does.
- `--json` prints one object: `{"version", "live", "ok", "checks": [{"block", "name", "status", "detail"}]}`. `status` is `ok`, `fail`, `skip`, or `info`. Human output is symbols plus a summary.
- Exit 0 only when `ok` is true.

### `login-check`

Non-mutating session check over CDP. A loopback endpoint is required. On its own tab it loads the blog editor URL once (normal GET), waits for a visible editor anchor, then checks target blog match and `login_state`; editor timeout returns state `error` with `editor_ready_timeout`. It performs no clicks, typing, publish, or state writes, never fills the login form, and never asks for or stores credentials.

- Human: `logged_in <blog_id>`, `needs_login <blog_id>`, or `error: <reason>`.
- `--json`: `{"ok", "state", "blog_id", "detail"}` with `state` of `logged_in`, `needs_login`, or `error`.
- Exit 0 only when the session is `logged_in` and the target blog matches.

## Blocks

The 19 block ids match `docs/system-block-diagram.md` and `scripts/check_blocks.py`. Full columns (CLI, state, automation class, verification, selfcheck) are in `docs/blocks.md`.

| Block | Module | Role |
|---|---|---|
| `cli` | `cli.py` | Dispatch and `run` (never approves or publishes). |
| `collectors` | `collectors.py` | RSS/Atom/HTML collect, allowlist, URL canonicalization. |
| `topics` | `topics.py` | Score, drop covered items, pick at most one topic per draft day. |
| `content` | `content.py` | Korean draft via an OpenAI-compatible LLM. |
| `verify` | `verify.py` | Deterministic checks and calculator hooks. |
| `media` | `media.py` | Cover and preview PNG from HTML. AI image backend is not implemented. |
| `gate` | `gate.py` | Human approve/reject bound to the draft digest. |
| `compose` | `compose.py` | SmartEditor block plan and preview HTML. |
| `publish` | `publish.py` | CDP compose, read-back, once-only publish (private by default). |
| `outcome` | `outcome.py` | Read the post back and write a receipt. |
| `persona` | `persona.py` | Style profile, slices, identity-leak guard. |
| `comments` | `comments.py` | Import, draft, approve, once-only reply post, verify. |
| `exposure` | `exposure.py` | Read-only Naver blog-search rank parser. |
| `growth` | `growth.py` | Import operator-exported metrics; snapshot and report. |
| `engagement` | `engagement.py` | Neighbor plan only. No auto-follow or auto-comment. |
| `state` | `state.py` | SQLite WAL, additive migrations, locks, JSONL run log. |
| `schedule` | `schedule.py` | launchd/cron template text (KST). The operator registers the job. |
| `notify` | `notify.py` | stdout, optional webhook. No post body and no secrets. |
| `ops` | `ops.py` | `doctor` and `stats`. |

`review_place` is not a module and not one of the 19. It is an `info` row in `selfcheck`. See `docs/naver-review-research.md`.

Cross-cutting support code: `config.py` (load and precedence), `models.py` (schemas), `llm.py` (HTTP chat completions), `browser.py` (loopback CDP and `SELECTORS`).

## Hard invariants

- No publish and no comment post without a human approval whose digest matches the exact draft.
- Publish is once-only per post. A `started`, `unknown`, or `published` attempt blocks another publish until a human reconciles. Same rule for a comment, keyed by `(post_url, comment_id)`.
- No automatic retry after `unknown`.
- Default visibility is private. The kit does not flip a post to public unless the approved draft says so.
- No automated Naver password login. No credential, cookie, or session-token storage.
- CDP is loopback-only (`http://127.0.0.1:<port>`). Non-loopback endpoints are refused.
- Caps stay conservative (comments per day, comment interval, pending replies, engagement actions per day). Do not raise them to support mass posting.
- Fail closed: a named refusal beats a partial write. `run` never approves and never publishes.
- No auto-follow, auto-unfollow, mass comment, or automatic neighbor discovery.
- Read-only first: `--dry-run` and `publish --rehearse` / `comments post --rehearse` before a real write.
- Place review registration is out of public automation.

## How to add or change a block

1. Add or edit `src/naver_blog_automation/<block_id>.py`. The block id and the module stem stay the same.
2. Keep `data-block` parity in `docs/system-block-diagram.html` and the matching id in `docs/system-block-diagram.md`. `python3 scripts/check_blocks.py` must still pass. If the block count changes, update `EXPECTED_BLOCKS` in that script in the same change.
3. Wire commands in `src/naver_blog_automation/cli.py` only when the block has a user-facing command. Keep `naver-blog <cmd> --help` accurate.
4. State changes are additive migrations in `state.py`: new tables or columns, schema version bump, no rewrite of a migration that already shipped.
5. Tests live under `tests/` and inject fakes for HTTP, LLM, and CDP. No live network. Example values stay generic: `your-naver-blog-id`, `example.go.kr`, `example.com`.
6. Update `docs/blocks.md` (and `docs/architecture.md` when the contract changes), plus README / quickstart / security when operator-visible behavior changes.
7. Add the block's offline `selfcheck` row. Place-review style research stays `info`, not a fake pass.
8. Definition of done: code, tests, and docs in the same change, plus command output you actually ran (`uv run pytest -q` for the narrow tests, `uv run ruff check .`, `python3 scripts/check_blocks.py`, `uv run naver-blog <cmd> --help`). Label anything you did not run as not verified.

## How to verify safely

1. Offline first: `uv run pytest -q`, `uv run ruff check .`, `python3 scripts/check_blocks.py`, `uv run naver-blog selfcheck` (and `--json`).
2. Live checks only on the operator's own blog, from the operator's machine, never from a worker session: `selfcheck --live`, `login-check`, then `publish <post_id> --rehearse` before `publish`. Leave visibility private. Delete the test post when the check is done. Do not rehearse repeatedly while an unsaved draft is open.
3. A worker does not run live CDP, does not publish, and does not post comments against Naver.
4. Live results on record: 2026-12-21 private title-and-text publish + verify; 2026-12-22 Oracle Cloud A1 (`selfcheck --live` including editor-ready gate, `login-check`, text publish + verify, read-only exposure rank); v0.4 same day — private post with heading, quotation line/corner+source, divider, 3×2 table, image+caption published + verified (caption compared in readback/verify), and real PostView comment DOM collect/LLM draft/approval/rehearse/post/verify verified on an own public test post/comment (reply parent target checked; deleted after). Public publishing and live growth/persona LLM calls have no live result. See docs/live-demo.md. Do not document a newer live pass unless a recorded run exists.

## State, config, secrets

State lives under `$NAVER_BLOG_HOME` (default `~/.naver-blog-automation`):

```
config/config.yaml
config/sources.yaml
knowledge/*.md
persona/<name>.json
state.db
runs/<run_id>/
posts/<post_id>/draft.json
receipts/<post_id>/
runs/runs.jsonl
run.lock
publish.lock
comments.lock
```

Precedence is defaults, then `config/config.yaml`, then environment variables. A `.env` file fills only variables that are not already set. `NAVER_BLOG_ID`, `NAVER_CDP_ENDPOINT`, and `NAVER_BLOG_MODEL` override those yaml fields. `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL`, and `NOTIFY_WEBHOOK_URL` are read from the environment at use time (`llm.py`, `notify.py`). `NAVER_BLOG_HOME` selects the home directory before yaml is read.

Never commit `.env`, `state.db`, `runs/`, `receipts/`, `posts/`, `config/config.yaml`, cookies, screenshots of a real blog, or real blog ids. `doctor` may report whether `OPENROUTER_API_KEY` is set; it must not print the value.
