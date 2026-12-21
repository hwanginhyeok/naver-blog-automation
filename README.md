# Naver Blog Automation Kit (v0.1)

로컬에서 혼자 운영하는 네이버 블로그 자동화 파이프라인입니다: 소스 수집 → 토픽 선별 → 한국어 초안 생성(LLM) → 결정론적 검증 → 표지·미리보기 이미지 → 사람 승인 게이트(digest) → SmartEditor 발행(기본 비공개) → 발행 결과 검증. 파이프라인 단계는 멱등하고 실패 시 멈추며(fail-closed), `--dry-run` 경로가 있습니다. 발행은 글당 한 번만 허용됩니다(`started`/`unknown`/`published` 발행 시도가 있으면 사람이 대조할 때까지 새 발행을 거부하고 자동 재시도하지 않음). 승인 없이는 절대 발행하지 않습니다.

블록 구조는 [docs/system-block-diagram.html](docs/system-block-diagram.html) (Mermaid: [docs/system-block-diagram.md](docs/system-block-diagram.md)), 계약 스펙은 [docs/architecture.md](docs/architecture.md)를 봅니다. 발행·약관·보안 고지는 [docs/security.md](docs/security.md)를 따릅니다.

## English (short)

A local-first, single-operator kit for a Naver Blog: collect official/press sources (RSS/Atom/HTML), rank topics, draft Korean posts through an OpenAI-compatible LLM, run deterministic verification and calculator hooks, render cover/preview PNGs from Jinja2 HTML, hold every post at a human approval gate bound to the exact draft digest, compose the approved post block-by-block into Naver SmartEditor ONE through a dedicated Chrome profile (CDP), publish (private by default), and read the post back to record an outcome receipt. Pipeline stages are idempotent, but publishing is once-only per post: a `started`/`unknown`/`published` attempt blocks new publishes until a human reconciles, and nothing auto-retries. Rehearse first with `publish <post_id> --rehearse` (composes and reads back without saving or publishing), then `publish`, then `verify`; a stale login stops with `needs_login`, and the operator signs in again in the dedicated Chrome profile (no credentials are stored or asked for). See the block diagram in `docs/system-block-diagram.html`, the build contract in `docs/architecture.md`, the step-by-step setup in [docs/quickstart.md](docs/quickstart.md), and terms/security notes in [docs/security.md](docs/security.md). License: MIT.

## 검증 상태 / Verification status (v0.1)

v0.1은 로컬 모의 SmartEditor fixture(`tests/fixtures/mock_editor.html`)에 대해서만 끝단(조판·되읽기·발행 결과 검증)까지 검증되었으며, 실제 네이버 블로그에서는 검증되지 않았습니다. `browser.py`의 `SELECTORS`는 최선 노력(best-effort) 기준값이라 네이버 화면 구조가 바뀌면 갱신이 필요합니다. 실제 발행 전에 반드시 자기 블로그에서 `publish <post_id> --rehearse`로 먼저 확인하세요. v0.1의 실제(live) 발행은 미검증 상태입니다.

**English:** v0.1 was verified end-to-end only against the local mock SmartEditor fixture (`tests/fixtures/mock_editor.html`), NOT against live Naver. The selectors in `browser.py SELECTORS` are best-effort. Run `publish --rehearse` on your own blog before any real publish; live publishing is unverified in v0.1.

## 빠른 시작

```bash
uv sync
cp .env.example .env          # 값을 채우고 셸에 export (커밋 금지)
uv run naver-blog init
uv run naver-blog doctor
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

발행은 승인된 digest에만 허용됩니다. `--rehearse`는 실제 SmartEditor에 전체 글을 조판하고 되읽기 비교 후 `receipts/<post_id>/`에 JSON/PNG 영수증을 남기고 탭을 버리며 저장·발행을 누르지 않습니다. 실제 발행 전에 `--rehearse`를 먼저 실행하세요. 발행·리허설·검증 중 `needs_login`(또는 `naver_login_required`)으로 멈추면 전용 Chrome 프로필의 로그인이 만료된 것이므로 그 창에서 다시 로그인한 뒤 같은 명령을 다시 실행합니다. 키트는 비밀번호를 묻거나 저장하지 않습니다.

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
naver-blog publish <post_id> [--dry-run | --rehearse]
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
python3 scripts/check_blocks.py                # 블록도 data-block ↔ 모듈 파일 14개 일치
```

기본 테스트 스위트는 네트워크·실제 Chrome 없이 오프라인으로 돕니다. Playwright 실제 스크린샷 테스트는 `browser` 마커가 붙어 있고 `NAVER_BLOG_BROWSER_TESTS=1`일 때만 실행됩니다.

## v0.1 범위와 비목표

포함: 수집·선별·초안 생성·검증(계산기 훅 포함)·미디어 렌더·사람 승인 게이트·SmartEditor 블록 조판·CDP 발행(기본 비공개)·발행 결과 검증·상태/실행 로그·알림·스케줄 템플릿·doctor/stats.

v0.1에서 인터페이스만 두는 것(미구현): 댓글 모니터링·답글 자동화, 대량 발행, 다계정 호스팅, AI 이미지 생성 백엔드, 링크 카드 삽입, 자동 승인, 클라우드 배포.

## 라이선스

MIT — [LICENSE](LICENSE) 참고. Copyright (c) 2026 hwanginhyeok.
