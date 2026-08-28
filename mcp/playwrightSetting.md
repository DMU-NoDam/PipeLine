# Playwright AI-Agent Setting Specification

## 1. Goal
본 프로젝트의 핵심 목표는 **상세한 장소 데이터를 구축하기 위해 여러 블로그(Naver, Ameblo, Note 등) 및 웹사이트의 정보를 크롤링하는 것**입니다. 

이를 위해 LLM은 MCP(Model Context Protocol) 도구를 활용하여 대상 웹사이트의 HTML 구조를 실시간으로 탐색하고, 신뢰도 높은 데이터를 추출하는 데 필요한 최적의 **분석 데이터(Selector, Navigation Flow, Wait conditions)**를 도출합니다. 이 분석 결과는 이후 실제 크롤링 서비스 구현의 핵심 설계 자료가 됩니다.

## 2. MCP Tools for LLM (Model Context Protocol)
LLM은 다음 MCP 함수들을 사용하여 사이트를 분석해야 합니다.

| Function | Parameters | Description |
| :--- | :--- | :--- |
| **navigate** | `url: string` | 대상 사이트 주소로 이동 |
| **click** | `selector: string` | 버튼, 링크 등을 클릭 (검색 실행 등) |
| **fill** | `selector: string, text: string` | 검색창 등에 키워드 입력 |
| **wait_for** | `selector: string, timeout: number` | 특정 요소가 나타날 때까지 대기 |
| **get_html** | - | 현재 페이지의 DOM 구조 전체를 가져옴 (분석용) |
| **screenshot** | - | 현재 페이지 상태를 이미지로 확인 (레이아웃 파악용) |
| **evaluate** | `script: string` | 커스텀 자바스크립트 실행 (무한 스크롤 등 처리) |
| **press** | `key: string` | 특정 키 입력 (예: 'Enter') |

## 3. Analysis Workflow (LLM's Responsibility)
1. **Trigger**: 새로운 크롤링 대상 사이트 분석 요청 발생.
2. **AI Discovery (MCP)**:
    - LLM이 MCP 브라우저로 사이트 탐색.
    - 검색창 위치, 검색어 입력 방식 파악.
    - 검색 결과 목록에서 상세 페이지 링크 추출용 CSS Selector 파악.
    - 상세 페이지(본문) 메인 컨테이너 및 노이즈 영역 식별.
3. **Evidence Check**: 도출된 셀렉터로 실제 데이터 1건을 테스트 크롤링하여 결과가 유효한지 스스로 검증.

## 4. Final Output Specification (Result)
분석 완료 후, LLM은 반드시 다음 형식을 갖춘 리포트를 제출해야 함:
- **site_name**: 사이트 이름
- **language**: 주로 사용하는 언어 (`ko`, `ja`, `en` 중 선택)
- **search_url_pattern**: 검색 URL 패턴 (예: `https://.../search?q={query}`)
- **list_selector**: 결과 목록 링크 셀렉터
- **content_selector**: 본문 메인 컨테이너 셀렉터
- **noise_selectors**: 제외할 요소 리스트 (광고, 사이드바 등)
- **sample_text**: 실제 추출 테스트에 성공한 데이터 샘플 (최소 100자 이상)

## 5. Maintenance Responsibility
- 사이트 개편으로 기존 분석 데이터가 작동하지 않을 경우, 다시 Discovery 단계를 수행하여 업데이트된 리포트를 생성함.
