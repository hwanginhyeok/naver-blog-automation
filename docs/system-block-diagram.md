# System block diagram (Mermaid source)

The canonical visual is [`system-block-diagram.html`](system-block-diagram.html).
Block ids match modules in `src/naver_blog_automation/` (checked by
`scripts/check_blocks.py`).

```mermaid
flowchart LR
  CLI["cli · naver-blog CLI / run"] --> COL
  COL["collectors · 소스 수집"] --> TOP
  TOP["topics · 선별·일정"] --> CON
  CON["content · 초안 생성"] --> VER
  VER["verify · 검증·계산기"] --> MED
  MED["media · 미디어·미리보기"] --> GATE
  GATE{{"gate · 승인 게이트 (digest)"}} --> CMP
  CMP["compose · SmartEditor 조판"] --> PUB
  PUB["publish · 브라우저 발행 (CDP)"] --> OUT
  OUT["outcome · 발행 결과 검증"]

  SRC[/"공식·언론·일정 소스"/] -.-> COL
  LLM[/"LLM API (OpenRouter 호환)"/] -.-> CON
  NAVER[/"Naver Blog · SmartEditor ONE (전용 Chrome + CDP)"/] -.-> PUB
  NAVER -.-> OUT
  WH[/"알림 웹훅 (선택)"/] -.-> NOTIFY

  subgraph X["공통 계층 (cross-cutting)"]
    STATE["state · SQLite + outbox + 로그"]
    SCHED["schedule · launchd/cron (KST)"]
    NOTIFY["notify · stdout/웹훅"]
    OPS["ops · doctor/stats"]
  end
  STATE -.-> CLI
  SCHED -.-> CLI
  NOTIFY -.-> CLI
  OPS -.-> CLI
```
