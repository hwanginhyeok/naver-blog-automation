# 네이버 리뷰쓰기 자동화 가능성 조사

이 문서는 공개 키트가 "리뷰쓰기"로 부를 수 있는 두 가지를 구분하고, 그중 네이버 Place 방문리뷰를 왜 자동화하지 않는지 정리합니다. 특정 계정, 블로그, 장소 이름, 영수증, 개인정보는 넣지 않습니다. Place 리뷰 화면에 대한 라이브 조사 결과는 없습니다.

## English summary

"Review writing" here means two different products. (a) A Naver Blog review post (restaurant, product, or experience-group write-up: title, body, photos, tags, comments) is in this kit: draft, deterministic verify, human digest approval, SmartEditor publish, read-back verify, and the comments workflow. (b) A Naver Place visit review (receipt or visit proof, mobile form, stars, keywords, photos, body, then a URL check) is research-only. The public kit does not register Place reviews. `naver-blog selfcheck` reports `review_place` as `info`. Login stays manual. A later implementation would need a recorded live DOM survey with no personal data, an operator-owned test place, and a fresh terms reading. This file does not claim any of that work has been done.

## 1. 같은 말로 불리는 두 가지

### (a) 네이버 블로그 리뷰 글

맛집, 제품, 체험단 후기처럼 블로그 글 한 편입니다. 제목, 본문, 사진, 태그, 댓글이 글의 구성입니다. 발행 위치는 네이버 블로그 SmartEditor ONE입니다.

이 키트가 다루는 범위입니다.

1. 초안을 만들고 (`content`) 결정론적 검증을 돌립니다 (`verify`).
2. 사람이 그 초안의 digest를 승인합니다 (`gate`). digest가 다르면 발행하지 않습니다.
3. 승인된 초안만 SmartEditor에 조판하고, 기본 공개 범위는 비공개입니다 (`publish`).
4. 발행된 URL을 다시 읽어 영수증을 남깁니다 (`outcome`, `verify`).
5. 댓글 답글은 별도 흐름입니다. 가져오기, 초안, digest 승인, 한 번 게시, 되읽기 (`comments`). 자동 대량 댓글은 없습니다.

자세한 명령과 상태는 [blocks.md](blocks.md), 약관과 자격 증명 원칙은 [security.md](security.md)에 있습니다.

### (b) 네이버 Place 방문리뷰

지도/플레이스에 남는 방문리뷰입니다. 영수증이나 방문 인증이 전제이고, 작성 화면은 모바일 형태입니다. 별점, 키워드, 사진, 짧은 본문을 넣고, 등록한 뒤 리뷰 URL이 생겼는지 확인하는 흐름입니다.

이 경로는 공개 자동화 범위 밖입니다. 모듈이 없고, CLI 명령이 없으며, `selfcheck`에서는 정보(`info`)로만 보고합니다. 블록 id는 `review_place`이고 `scripts/check_blocks.py`의 19개 블록에 포함되지 않습니다.

## 2. Place 방문리뷰를 자동화한다고 가정할 때의 조건

아래는 구현 절차가 아닙니다. 공개 키트에 넣지 않는 이유를 항목별로 적습니다. 선택자, 화면 좌표, 요청 형식은 조사된 적이 없으므로 적지 않습니다.

### 로그인과 세션

블로그 발행과 같습니다. 전용 Chrome 프로필에서 사람이 한 번 로그인합니다. CDP는 loopback `http://127.0.0.1:<port>`만 허용합니다. 키트는 비밀번호를 묻거나 저장하거나 로그인 폼을 채우지 않습니다. 세션이 없으면 `needs_login`으로 멈추는 것이 맞습니다. Place 리뷰라고 해서 자동 로그인을 추가하지 않습니다.

### 장소와 방문 조회

대상 장소는 운영자가 지정한 값이어야 합니다. 검색 결과에서 비슷한 이름의 다른 장소를 고르면 안 됩니다. 방문 여부, 영수증 인정 여부, 이미 리뷰를 썼는지 여부는 사람이 확인합니다. 이 저장소에는 그 조회를 수행한 기록이 없습니다.

### 영수증과 사진

영수증과 방문 사진에는 결제 시각, 금액, 카드 일부, 사람 얼굴이 들어갈 수 있습니다. 자동화에 쓴 뒤에도 파일과 상태 DB에 남기면 공개 저장소와 백업으로 새어 나갑니다. 설령 나중에 비공개 도구를 만들더라도, 사용이 끝나면 영수증 파일을 지우고 저장소에 커밋하지 않아야 합니다. 이 공개 키트는 영수증을 받지 않습니다.

### 작성 화면

Place 리뷰 작성은 모바일 폭에 가까운 화면에서 열립니다. DOM은 예고 없이 바뀝니다. 블로그 SmartEditor와 선택자를 공유하지 않습니다. 코드를 넣기 전에 개인정보가 없는 녹화 DOM 조사가 필요하고, 그 조사는 아직 없습니다. 없는 선택자를 문서에 단정하지 않습니다.

### 본문 규칙

나중에라도 초안을 만든다면 다음을 깨면 안 됩니다.

- 운영자가 준 사실만 씁니다. 맛, 대기 시간, 동행, 가격을 지어내지 않습니다.
- 길이 상한을 둡니다.
- 대가성·체험단이면 고지를 본문에 넣습니다. 고지 없이 체험단 리뷰를 만들지 않습니다.
- 신원 용어와 비밀값은 글에 넣지 않습니다. 블로그 쪽 `persona` 가드와 같은 원칙입니다.

### 승인, 상한, 등록 후 확인, 실패

블로그 글·댓글과 같은 안전 기본값을 써야 합니다. 사람이 digest로 한 번 승인하고, 그 본문이 바뀔면 승인은 무효입니다. 하루 건수와 간격은 보수적으로 둡니다. 등록 버튼을 누른 뒤에는 URL을 다시 읽어 확인합니다. 결과가 `unknown`이면 자동으로 다시 누르지 않습니다. 최종 등록 동작은 사람에게 남깁니다.

### 약관과 계정 제재

네이버 이용약관과 리뷰 운영 정책은 비공식 자동화, 방문 인증 우회, 반복 등록, 허위·대가성 리뷰를 제한할 수 있습니다. 정책은 예고 없이 바뀝니다. 계정 제한의 책임은 사용자에게 있습니다. 블로그 글 자동화보다 Place 리뷰 자동 등록의 제재 위험이 큽니다. 최신 약관은 사용자가 직접 확인합니다. 이 문서는 법률 자문이 아닙니다.

## 3. 권고

- 공개 키트는 Place 방문리뷰 등록을 자동화하지 않습니다.
- 최종 등록은 사람이 합니다. 키트가 대신 제출하는 명령을 두지 않습니다.
- `selfcheck`는 `review_place`를 `info`로만 보고합니다. 오프라인 점검의 성공·실패에 넣지 않습니다.
- 블로그 리뷰 글은 기존 파이프라인을 씁니다. `publish --rehearse`를 먼저 하고, 기본값은 비공개입니다.

## 4. 나중에 범위에 넣으려면 필요한 근거

다음이 기록되기 전에는 구현 대상으로 올리지 않습니다. 지금은 어느 것도 수행되지 않았습니다.

- 개인정보와 영수증이 제거된 Place 리뷰 작성 화면의 라이브 DOM 조사 (모바일 폭 기준, 재현 가능한 fixture).
- 운영자 소유의 테스트 장소. 다른 사람 매장에 시험 리뷰를 쓰지 않습니다.
- 그 시점의 네이버 약관·리뷰 정책 재확인과, 자동 등록을 여전히 하지 않거나 사람에게 최종 클릭을 남긴다는 결정.

이 세 가지가 있어도 공개 기본값은 "등록하지 않음"입니다. 범위를 바꾸는 결정은 문서와 테스트를 같은 변경에 넣고, `docs/blocks.md`의 `review_place` 행을 그때의 증거에 맞게 고칩니다.
