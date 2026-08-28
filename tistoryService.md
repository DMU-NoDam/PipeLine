# Tistory Crawling Service Specification (Playwright)

## 1. Overview
카카오(Daum)가 운영하는 한국 블로그 플랫폼 `tistory.com`에서 장소 이름을 검색하고, 검색 결과 게시글들의 본문을 Playwright로 수집합니다.

- **주 사용 언어**: `ko` (한국어) → `crawl-site.lang = 'ko'` → `findNextPlace`가 `name_ko`를 `displayName`으로 내려줌
- **site_name**: `tistory`
- **포트**: `TISTORY_PORT` (기본 8113 — 8112는 hatena가 사용)
- **Config**: `mcp/tistory_analysis.json`

`naver`(검색 API 요약문만)와 달리 **게시글 본문 전체**를 얻으므로, 같은 한국어권이라도 수집 정보량이 훨씬 많습니다. 두 서비스는 중복이 아니라 보완 관계입니다.

## 2. Technical Strategy — 왜 Playwright인가 (MCP 실측 근거)
| 검증 항목 | 결과 |
| :--- | :--- |
| 티스토리 자체 통합검색 존재 | O — `https://www.tistory.com/search?keyword={q}&type=post&sort=ACCURACY&page=1` |
| 검색 결과 SSR 여부 | **X** — Next.js 앱라우터. 최초 HTML에는 결과가 없고 클라이언트가 `/api/v1/search/posts`를 XHR로 호출해 렌더 |
| 결과 건수 | 1페이지 30건, 페이지네이션 있음 (`page` 파라미터) |
| 게시글 본문 SSR 여부 | O — 스킨이 서버 렌더 |

검색 결과가 **JS 렌더**라 정적 HTTP 요청만으로는 목록을 얻을 수 없습니다. 따라서 note/ameblo와 동일하게 **Playwright(브라우저)** 로 구현합니다. 프로젝트 전체가 브라우저 기반 크롤러는 Playwright로 통일되어 있어 스택 일관성도 유지됩니다.

> **참고(미사용)**: 목록 데이터의 실제 출처는 내부 JSON API `GET https://www.tistory.com/api/v1/search/posts?keyword={q}&page={n}&sort=ACCURACY`이며 응답은 `data.searchedEntries[]`(`entryTitle`/`entryUrl`/`entrySummary`/`blogUrl`/`entryPublished`)입니다. 비공식 내부 API이므로 **의존하지 않습니다.** 스킨 개편으로 셀렉터가 깨졌을 때의 참고 경로로만 기록합니다.

## 3. Workflow
1. **Search Phase**
    - `search_url_pattern`에 URL 인코딩한 검색어를 넣어 이동 (`wait_until="domcontentloaded"`).
    - `list_item_selector`(`.list_tistory_top a.link_cont`)를 **명시적으로 wait** — 이동 직후 DOM을 읽으면 XHR 미완료로 빈 결과처럼 보입니다(실측 함정).
    - `link_href_pattern`으로 게시글 링크만 필터 + href 중복 제거 → 상위 `MAX_ARTICLES`(5)개.
2. **Scraping Phase**
    - 각 게시글 방문 → `noise_selectors` 제거 → `content_selector` → 실패 시 `content_fallback_selectors` 순차 시도(**첫 매치 채택**).
3. **Processing Phase**
    - 연속 공백 정리 후, 글 경계 보존용 공용 구분자 `\n\n---\n\n`로 통합 (validate.py가 글 단위로 쪼개 검증하므로 필수).

## 4. Selector 실측 결과

### 4.1 검색 결과 카드 구조
```
div.item_group
├── div.wrap_profile > a.link_blog > span.txt_g      ← 블로그 이름
└── a.link_cont.zoom_cont                            ← 게시글 링크 (flat 모드: 카드가 아니라 <a> 자체를 잡음)
    ├── div.wrap_tit
    │   ├── strong.tit_cont                          ← 제목
    │   ├── div.wrap_desc > p.desc_g                 ← 요약
    │   └── div.wrap_info > span.txt_g               ← 날짜 (2026.04.09)
    └── div.wrap_thumb
```
`item_group`의 클래스는 안정적이지만 **`a.link_cont`를 직접 잡는 flat 모드**가 더 단순합니다(noteService의 `_collect_links` flat 모드와 동일 방식).

### 4.2 게시글 URL 형태
같은 검색 결과 안에 3종이 섞여 나옵니다.
- `https://{blog}.tistory.com/{entryId}` — 예: `quicksanz.tistory.com/174`
- `https://{blog}.tistory.com/entry/{제목-슬러그}` — 예: `o0m0a.tistory.com/entry/도쿄-야경-투어...`
- **커스텀 도메인** — 예: `lovely-days.co.kr/5953`, `racetory.com/entry/...`, `milifegarden.com/entry/...`

커스텀 도메인도 티스토리 스킨이라 **본문 셀렉터는 동일**합니다. 따라서 host를 `*.tistory.com`으로 제한하면 안 됩니다(실측 30건 중 3건이 커스텀 도메인). `link_href_pattern`은 host를 열어두고 **경로 형태**(`/{숫자}` 또는 `/entry/`)로 판별하며, 서비스 자체 페이지(`www.tistory.com`, `notice.tistory.com`)만 제외합니다.

### 4.3 본문 셀렉터 — 스킨 6종 실측
`.contents_style`(티스토리 에디터 본문 래퍼)이 스킨/도메인 무관하게 가장 안정적입니다.

| 게시글 | `.contents_style` | `.tt_article_useless_p_margin` | `.entry-content` | `#tt-body-page` |
| :--- | :--- | :--- | :--- | :--- |
| `quicksanz.tistory.com/174` | 1032 | 1032 | 1078 | 1386 |
| `unicellular.tistory.com/1660` | 6253 | 6253 | 6277(`.article-view`) | 8175 |
| `lovely-days.co.kr/5953` (커스텀) | 3754 | 3754 | 4303 | 5689 |
| `o0m0a.tistory.com/entry/...` | 6926 | 6926 | 7276 | 7749 |
| `fumikawa.tistory.com/3173` | 1960 | **없음** | 2374 | 3716 |
| `racetory.com/entry/...` (커스텀) | 4002 | **없음** | 4327 | 4690 |

(숫자 = `innerText` 길이)

**판단**
- `.contents_style` → **6/6 존재**. 1순위.
- `.tt_article_useless_p_margin` → 4/6. 신형 에디터에만 삽입되므로 1순위로 쓰면 안 됨.
- `.entry-content` / `.article-view` → 존재하지만 본문 + 태그·댓글 등 잉여 포함(길이 초과분).
- `#tt-body-page` → 페이지 전체(내비·사이드바 포함) → **폴백에서도 제외**.

> **폴백 방식은 "첫 매치 채택"(순차)이며 "가장 긴 것 선택"이 아닙니다.** 길이 기준으로 고르면 항상 잉여 포함 래퍼가 이겨서 노이즈가 늘어납니다. (hatena의 `content_pick: longest`는 *동일 셀렉터 다중 매치* 상황용이라 여기엔 부적합)

### 4.4 노이즈
`.contents_style` **내부**에 애드센스가 삽입됩니다 — 실측: `ins.adsbygoogle` 14개, `iframe` 2개가 본문 안에 존재. 본문 밖에는 `.revenue_unit_wrap`(티스토리 자체 광고), `.container_postbtn`(공감/공유 버튼), `.another_category`(같은 카테고리 글 목록)가 있습니다. `<ins>`/`<iframe>`은 `innerText`가 비어 큰 오염은 아니지만, 광고 스크립트가 텍스트를 채우는 경우가 있어 **제거 후 추출**합니다.

### 4.5 결과 0건 판정
| 상태 | DOM |
| :--- | :--- |
| 결과 있음 | `.cont_result > [.screen_out, .list_tistory_top, .wrap_paging_tistory]` |
| **결과 0건** | `.cont_result > [.empty_area, .wrap_paging_tistory]` — `.list_tistory_top` **자체가 없음**, "검색 결과가 없습니다" 문구 |

즉 `wait_for(list_item_selector)` 타임아웃 = 0건. 별도 empty 판정 로직이 필요 없습니다.

## 5. 검색어 폴백 (project.md TODO 구현)
project.md "TODO (검색 실패 시 쿼리 폴백)"을 **이 서비스에서 구현**했습니다. note/ameblo/naver는 아직 미구현이라, 동작 차이를 인지하고 쓰세요.

- 장소명 전체로 검색해 0건이면 **띄어쓰기 단위로 뒤에서부터 토큰을 하나씩 떼며** 재검색합니다.
- 예: `MEGA돈키호테 카미츠루마점` → 0건 → `MEGA돈키호테`로 재시도.
- 첫 성공에서 중단. 토큰이 1개인 이름은 폴백 없음(= 기존 동작과 동일).

`retry`(총 시도 횟수)는 **네트워크/렌더 실패**에 대한 재시도이고, 쿼리 폴백은 **0건**에 대한 대응입니다. 동일 쿼리를 그대로 다시 던지는 `retry`만으로는 0건이 절대 해결되지 않기 때문에 분리했습니다.

### 5.1 검색 매칭 방식 실측 — 토큰 AND
티스토리 검색은 **입력 토큰을 모두 포함하는 글**만 반환합니다(OR 아님). 실측 건수:

| 쿼리 | 건수 | 상위 결과 |
| :--- | :--- | :--- |
| `Starbucks Coffee` | 580 | 마카오/광저우 스타벅스 글 |
| `Starbucks Coffee Machida` | **0** | — |
| `Starbucks Coffee Machida Kanamori` | **0** | — |
| `Starbucks Coffee - Machida Kanamori` | **0** | — |
| `MEGA Don Quijote` | 49 | 오키나와 기노완점 / 삿포로 메가 돈키호테 |
| `MEGA Don` | 121 | 위와 동일 |
| `MEGA` | 564 | **MEGA 파일 동기화 프로그램, MegaETH 코인** |

두 가지가 확인됩니다.
- 하이픈은 **검색 연산자가 아닙니다**(`-` 포함/미포함 모두 0건). 장소명의 특수문자를 전처리할 필요 없음.
- **로마자 일본 지명 토큰(`Machida`, `Kanamori`)이 들어가면 사실상 0건**입니다. 한국어 블로그 본문에 로마자 지점명이 등장하지 않기 때문입니다. → §5.2의 `name_ko` 품질 문제와 직결.

### 5.2 광검색 상한 — `max_query_drops` (기본 1)
project.md는 "최소 토큰 수(예: 1~2개) 아래로 내려가지 않음"만 규정하는데, `min_query_tokens=1`만으로는 **3토큰 이상 이름이 1토큰으로 붕괴하는 것을 막지 못합니다**(1토큰이 하한이라 통과).

붕괴 시 위험은 위 표가 그대로 보여줍니다 — `MEGA Don Quijote`를 끝까지 떼면 남는 `MEGA`는 564건이지만 내용은 **파일 동기화 프로그램과 암호화폐** 글입니다. 브랜드명이 조각나면 장소와 무관한 글이 대량으로 들어옵니다.

→ **`max_query_drops`(기본 1)**: 떼어낼 수 있는 토큰 수의 **상한**. project.md가 의도한 "지점명 하나 제거"와 정확히 일치하며 3→1 붕괴를 구조적으로 차단합니다.

> 참고: place_id 1(`MEGA Don Quijote`)의 실제 크롤은 **폴백 없이 전체 쿼리에서 5건이 잡혔습니다**(49건 중 상위 5). 즉 이 케이스에서 상한은 발동하지 않았고, 상한은 어디까지나 예방적 장치입니다.

| 이름 | 폴백 목록 (`max_query_drops=1`) |
| :--- | :--- |
| `MEGA돈키호테 카미츠루마점` | `MEGA돈키호테 카미츠루마점` → `MEGA돈키호테` ✅ 의도대로 |
| `MEGA Don Quijote` | `MEGA Don Quijote` → `MEGA Don` (여기서 정지, `MEGA` 없음) ✅ |
| `시부야 스카이` | `시부야 스카이` → `시부야` |

### 5.3 남은 한계 — 체인점의 "맞는 브랜드, 다른 지점"
상한 1 안에서도 체인점은 다른 지점 글이 잡힙니다. 실측:

| 대상 | 잡힌 글 |
| :--- | :--- |
| `MEGA Don Quijote` (마치다/가미츠루마) | 오키나와 기노완점, 삿포로점 쇼핑글 |
| `Sushiro Kamitsuruma` → `Sushiro` | 방콕 시암파라곤점, 다카마쓰점 |

**브랜드 단위로 넓히는 것 자체는 폴백의 의도된 동작**입니다. 그 글이 이 지점 글인지는 파이프라인 1-b **검증 단계(validate.py)** 가 판정하도록 설계되어 있습니다(validate.md). ⚠️ **검증 단계를 건너뛰고 llm으로 바로 보내면 다른 지점 정보로 오염됩니다.**

### 5.4 선행 데이터 품질 문제 (이 서비스 범위 밖)
현재 `google.name_ko`에 한국어가 아니라 **영문명**이 들어있는 행이 많습니다 (`MEGA Don Quijote`, `Sushiro Kamitsuruma`, `Starbucks Coffee - Machida Kanamori`, `OK Store Machida Ogawa`…). tistory는 `lang=ko`라 `name_ko`로 검색하는데, §5.1에서 확인한 대로 **로마자 지명 토큰이 들어가면 검색이 0건**입니다.

→ `name_ko`에 실제 한국어 이름이 채워지면 적중률이 크게 올라갑니다. 지금 상태로는 한국인에게 유명하지 않은 마치다/사가미하라 근교 점포가 대부분 fail인 것이 **정상 동작**입니다.

## 6. Resilience & Retry
- 검색 페이지 진입: `domcontentloaded` + 결과 셀렉터 명시 대기(10s). 타임아웃 시 쿼리 폴백 → 그래도 0건이면 `""`.
- 게시글 개별 실패(타임아웃/셀렉터 부재/삭제된 글)는 **건너뛰고 계속** 진행.
- 최종 수집 텍스트가 0자면 `status=false`(fail)로 `crawl-data`에 기록 → 같은 대상을 다시 잡지 않음(무한루프 방지).

## 7. 파이프라인 등록 (통일 계약)
| 항목 | 값 |
| :--- | :--- |
| `POST /` | `region`, `retry` → `{status, place_id, site_name, display_name, length}` |
| `GET /status` | 헬스체크 + `browser_open` / `gui_mode` |
| `GET /open` | 브라우저 수동 오픈 |
| `POST /restart?gui=` | GUI/headless 전환 재시작 |

- **선행조건 없음**: note와 달리 로그인이 불필요합니다. 서버 기동 시 lifespan이 브라우저를 자동으로 띄우므로 `POST /`가 400을 낼 일은 정상 상황에서 없습니다.
- **등록 3곳**: `crawl-site`에 `('tistory','ko')` INSERT (`schema.sql`), `crawl.py`의 `SERVICE_PORTS`에 `"tistory"` 한 줄, `.env`에 `TISTORY_PORT`.
- ⚠️ `crawl-site` 행 수 = `findReadyToAnalyze`의 완료 판정 분모입니다. **tistory를 INSERT하면 기존 장소들은 tistory 크롤이 끝날 때까지 분석 대기 상태가 됩니다.**

## 8. 검증 샘플 (sample_text)
`unicellular.tistory.com/1660` — 6253자 수집. 일부:

> 도쿄 시부야 여행코스 추천, 스크램블 교차로부터 시부야 스카이까지 하루 코스 정리

`o0m0a.tistory.com/entry/도쿄-야경-투어-...` — 6926자 수집. 앞부분:

> 도쿄 전망대 완벽 비교 도쿄 여행의 하이라이트인 야경 명소 3대장, 시부야스카이, 도쿄타워, 스카이트리를 완벽 비교합니다. 각 전망대의 독점적인 뷰 포인트부터 입장료, 예약 성공 팁까지 한눈에 확인하고 나에게 딱 맞는 최적의 밤 여행 코스를 계획해 보세요.

`racetory.com/entry/...` (커스텀 도메인) — 4002자 수집. 앞부분:

> 도쿄역에 위치한 아식스 매장에서 판매 중인 SUPERBLAST 3 모델과 MEGABLAST 모델의 러닝화 이번 도쿄여행에서 도쿄역에 위치한 아식스 런스테이션에서 러닝화를 사고 우에노 공원을 달렸습니다.

## 8.1 실측 결과 — jp-tokyo 10건 전체 크롤 (2026-07-30)
`crawl.py` 관제탑 경유(`POST /crawl/jp-tokyo?sites=tistory&batch=7&retry=1`)로 10건 소진.

| place_id | `name_ko` | status | 수집 길이 |
| :--- | :--- | :--- | :--- |
| 1 | MEGA Don Quijote | ✅ | 19,782 |
| 2 | Starbucks Coffee - Machida Kanamori | ✗ | 0 |
| 3 | OK Store Machida Ogawa | ✗ | 0 |
| 4 | Sanwa | ✅ | 10,169 |
| 5 | 2nd Street Machida Kanamori | ✗ | 0 |
| 6 | BOOKOFF PLUS 16gou Sagamihara Kamitsuruma Store | ✗ | 0 |
| 7 | Steak House Bronco Billy Sagamihara-Kamitsuruma Branch | ✗ | 0 |
| 8 | Sushiro Kamitsuruma | ✅ | 8,610 |
| 9 | WORKMAN Plus Machidakaido Kanamori | ✗ | 0 |
| 10 | ルームズ大正堂 本店 | ✅ | 7,031 |

**성공 4 / 실패 6.** 실패 6건은 전부 §5.1의 원인(로마자 지점명 토큰 AND) — 코드 오류가 아닙니다.

### 사이트별 비교 (같은 10개 장소, `crawl-data` 기준)
| site | 성공 | 실패 | 평균 길이 |
| :--- | :--- | :--- | :--- |
| `site` | 10 | 0 | 935 |
| `naver` | 4 | 6 | 947 |
| **`tistory`** | **4** | **6** | **4,559** |
| `note` | 3 | 7 | 3,269 |
| `ameblo` | 2 | 8 | 327 |

`naver`와 **성공 건수는 같지만 평균 수집량이 약 4.8배**입니다. naver는 검색 API의 `description`(요약문)만 얻고 tistory는 게시글 본문 전체를 얻기 때문입니다. §1에서 말한 "중복이 아니라 보완" 주장이 수치로 확인됩니다.

## 9. Maintenance
검색 결과 페이지는 Next.js 앱라우터라 **컨테이너 클래스가 개편에 취약**합니다. 깨졌을 때 확인 순서:
1. `.list_tistory_top a.link_cont`가 여전히 존재하는가 (MCP `wait_for`).
2. 없으면 `.cont_result` 자식 클래스를 덤프해 새 목록 컨테이너 확인.
3. 그래도 안 되면 §2 참고의 내부 JSON API(`/api/v1/search/posts`)로 목록만 대체 검토.
4. 본문(`.contents_style`)은 에디터 산출물이라 개편 영향이 거의 없습니다.
