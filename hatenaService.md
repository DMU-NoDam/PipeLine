# Hatena Crawling Service Specification (Playwright)

## 1. Overview
일본의 블로그 플랫폼인 `はてなブログ`에서 はてな 통합검색을 통해 장소 이름을 검색하고, 검색 결과로 나온 게시글들의 본문 내용을 Playwright를 사용하여 수집합니다.

## 2. Technical Strategy
- **주 사용 언어**: `ja` (일본어)
- **Tool**: Playwright (Python)
- **Browser**: Chromium (Headless / Headful)
- **Search Top URL**: `https://www.hatena.ne.jp/o/search/top`
- **Config**: `mcp/hatena_analysis.json`
- **Port**: `HATENA_PORT` (기본 8112)

### 2.1. 검색 방식이 note/ameblo와 다른 이유 (중요)
はてな 통합검색은 **Google Programmable Search(CSE) 오버레이**입니다
(`cx=015480583267785814064:4hhjs6r-sr8`). 검색을 실행해도 URL이 바뀌지 않으므로
`search_url_pattern` 방식(note/ameblo)을 쓸 수 없고, `search_mode: "form"`
(입력창 fill + Enter)만 동작합니다. 아래 대안은 모두 검증 후 폐기했습니다.

| 시도한 방식 | 결과 |
|---|---|
| `.../search/top#gsc.q={query}` 해시 URL | cold load에서 검색이 실행되지 않음 (결과 0) |
| `cse.google.com/cse?cx=...&#gsc.q=` 직접 진입 | 빈 셸만 반환 |
| `blog.hatena.ne.jp/-/search?q=` | HTTP 404 |

## 3. Workflow
1.  **Search Phase**:
    - `search_top_url` 접속 → `input[name=search]`에 질의 입력 → `Enter`.
    - CSE가 XHR로 결과를 채우므로 `.gsc-expansionArea .gsc-webResult.gsc-result`
      등장까지 폴링 (URL은 변하지 않음).
    - `a.gs-title[href]`에서 링크 추출 후 상위 3~5개 확보.
2.  **Filtering Phase** (CSE 특성상 필수):
    - **중복 제거**: `a.gs-title`이 제목/표시URL로 2번 렌더되어 같은 href가 중복됨.
    - **광고 배제**: `.gsc-adBlock` 계열 컨테이너 내부 카드 제외.
    - **비기사 배제**: `link_href_pattern`으로 `/entry/` 경로만 통과시키고
      `b.hatena.ne.jp`(북마크 목록/코멘트 페이지 — 본문 없음)는 제외.
3.  **Scraping Phase**:
    - 각 게시글 페이지 방문 (`*.hatenablog.com`, `*.hatenadiary.jp`, 커스텀 도메인 등).
    - 노이즈 셀렉터(광고 슬롯, 푸터, 사이드바, 스타/코멘트 등) 제거.
    - 본문 텍스트 `.entry-content.hatenablog-entry` 추출.
      테마/광고에 따라 `.entry-content`가 2개 존재하고 **첫 번째가 광고 슬롯**인
      경우가 있어, `content_pick: "longest"`로 매치 중 가장 긴 텍스트를 선택.
    - `.entry-title` + `.entry-date`를 본문 앞에 부착 (장소명이 제목에만 있는 경우가 많음).
4.  **Processing Phase**:
    - 불필요한 연속 공백 제거 및 텍스트 정제.
    - 수집된 게시글 텍스트 통합 (`---` 구분자).

## 4. Resilience & Retry
- 페이지 로딩 실패 또는 요소 미발견 시 재시도 (`retry`, 기본 2회 총 시도).
- 주 본문 셀렉터 실패 시 `content_fallback_selectors` 순차 시도.
- 최종적으로 수집된 텍스트가 없을 경우 Empty String 반환 → `status=false`로 DB 기록.

## 5. Registration
사이트 추가 계약(`crawl.py` 주석)에 따라 아래 3곳에 등록되어 있습니다.
- `schema.sql`: `crawl-site`에 `('hatena', 'ja')` INSERT (행 수 = 분석 완료 판정 분모).
- `crawl.py`: `SERVICE_PORTS`에 `"hatena": HATENA_PORT` 한 줄.
- `.env`: `HATENA_PORT=8112`.
