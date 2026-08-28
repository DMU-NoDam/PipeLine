# Ameblo Crawling Service Specification (Playwright)

## 1. Overview
일본의 블로그 플랫폼인 `ameblo.jp` (Ameba Blog)에서 장소 이름을 검색하고, 검색 결과로 나온 게시글들의 본문 내용을 Playwright를 사용하여 수집합니다.

## 2. Technical Strategy
- **주 사용 언어**: `ja` (일본어)
- **Tool**: Playwright (Python)
- **Browser**: Chromium (Headless / Headful)
- **Search URL**: `https://search.ameba.jp/search.html?q={query}`
- **Config**: `mcp/ameblo_analysis.json`

## 3. Workflow
1.  **Search Phase**:
    - Playwright로 검색 URL (`https://search.ameba.jp/search.html?q={query}`) 접속.
    - 상위 3~5개의 게시글 URL 추출 (`li.PcEntryListItem` -> `a.PcEntryListItem_Link`).
2.  **Scraping Phase**:
    - 각 게시글 페이지 방문 (`https://ameblo.jp/...`).
    - 본문 텍스트 (`#entryBody, .skin-entryBody` 영역 등) 추출.
    - 노이즈 셀렉터 (헤더, 푸터, 사이드바, 광고 등) 제거.
3.  **Processing Phase**:
    - 불필요한 연속 공백 제거 및 텍스트 정제.
    - 수집된 게시글 텍스트 통합 (`---` 구분자).

## 4. Resilience & Retry
- 페이지 로딩 실패 또는 요소 미발견 시 재시도.
- 최종적으로 수집된 텍스트가 없을 경우 Empty String 반환.
