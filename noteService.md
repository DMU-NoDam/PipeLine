# Note.com Crawling Service Specification (Playwright)

## 1. Overview
일본의 지식 공유 플랫폼인 `note.com`에서 장소 이름을 검색하고, 검색 결과로 나온 게시글들의 본문 내용을 Playwright를 사용하여 수집합니다.

## 2. Technical Strategy
- **주 사용 언어**: `ja` (일본어)
- **Tool**: Playwright (Python)
- **Browser**: Chromium (Headless)
- **Search URL**: `https://note.com/search?q={query}&context=note&mode=search`

## 3. Workflow
1.  **Search Phase**:
    - Playwright로 검색 URL 접속.
    - 상위 3~5개의 게시글 URL 추출.
2.  **Scraping Phase**:
    - 각 게시글 페이지 방문.
    - 본문 텍스트(`article` 영역 등) 추출.
3.  **Processing Phase**:
    - HTML 태그 제거 및 `service.py` 공준 규격에 따른 텍스트 정제.
    - 수집된 텍스트 통합.

## 4. Resilience & Retry
- 페이지 로딩 실패 또는 요소 미발견 시 최대 2회 재시도.
- 최종적으로 수집된 텍스트가 없을 경우 Empty String 반환.
