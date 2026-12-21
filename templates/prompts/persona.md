아래는 한 블로그 운영자의 표본 글과 결정론적 문체 통계다. 표본의 말투를 요약해 JSON 객체 하나만 출력한다. 설명이나 마크다운 코드 펜스는 출력하지 않는다.

출력 JSON 필드:
- tone: 짧은 어투 설명 문자열 (예: "friendly-polite (해요체)")
- structure_habits: 구조 습관 문자열 배열 (예: "bullets", "headings", "greeting")
- blog_rules: 블로그 글 작성 규칙 문자열 배열
- comment_rules: 댓글 답글 작성 규칙 문자열 배열

## 페르소나 이름
{{ name }}

## 결정론적 통계
{{ stats }}

## 표본 글
{{ samples }}
