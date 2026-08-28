# Naver Blog Crawling Service Specification

## 1. Overview
네이버 검색 API(Blog 전용)를 사용하여 검색 결과를 취득하고, 검색된 블로그들의 본문 텍스트(요약문)를 수집하여 통합합니다.

## 2. API Details
- **주 사용 언어**: `ko` (한국어)
- **API 종류**: Naver Search API (Blog)
- **Endpoint**: `https://openapi.naver.com/v1/search/blog.json`
- **Authentication**: 
    - `X-Naver-Client-Id`: `UdmwLfyf2RRO39yI3RRw`
    - `X-Naver-Client-Secret`: `BSRQxu8NT3`
- **Parameters**:
    - `query`: `{displayName}`
    - `display`: 20
    - `sort`: `sim`

## 3. Workflow
1.  **Search Phase**:
    - 네이버 검색 API 호출 -> 블로그 검색 결과(JSON) 취득.
    - 결과에서 `description` 필드 추출.
2.  **Processing Phase (HTML Tag & Entity Handling)**:
    - **Tag Removal**: 정규식을 사용하여 강조 태그(`<b>`, `</b>`)를 모두 제거.
    - **Entity Decoding**: `&quot;`, `&lt;`, `&gt;`, `&amp;`, `&apos;` 등의 HTML 엔티티를 일반 문자로 복원 (Python `html.unescape` 사용).
    - **Space Cleanup**: 불필요한 공백 및 특수문자 정제.
    - **Integration**: 수집된 20개의 텍스트를 하나의 문자열로 통합.

## 4. Resilience & Retry
- API 호출 오류 시 최대 1회 재시도.
- 모든 시도 후 수집된 텍스트가 0자일 경우 최종 실패(Empty String) 반환.
