# siteService 설계 (공식 사이트 크롤러)

## 1. 목적

`google.webSiteUri`(공식 사이트)에서 장소를 설명하는 본문 텍스트를 뽑아 `crawl-data`(site_name=`site`)에 저장한다.

- **크롤은 코드(Playwright)가 한다.** 페이지 열기, 팝업 닫기, CSS 제거, 본문 추출, 하위 페이지 수집까지 전부 코드로 처리한다.
- **AI는 "어디를 열지·클릭할지"만 고른다.** 하위 페이지 선택(매 건 1회)과 예외 상황(팝업이 안 닫힘, 본문이 안 나옴)에서만 쓴다. 브라우저 조작은 하지 않는다. MCP는 쓰지 않는다.
- 테마·계절·가격 같은 분석은 이 단계에서 하지 않는다. 다음 단계인 `llm.py`가 맡는다.

### 기존 방식에서 바뀌는 점

| | 기존 | 변경 |
|---|---|---|
| 크롤 주체 | AI 에이전트(`agy -p`, agentic) + MCP Playwright | 코드(Playwright) |
| 건당 AI 호출 | 도구를 쓸 때마다 1회 (보통 5~10회 이상) | 하위 페이지 선택 1회 + 예외일 때만 추가 (상한 `SITE_AI_MAX_CALLS`) |
| AI 입력 | HTML 원문 전체 + 스크린샷 base64 | 링크·클릭 후보 목록 (텍스트 + 경로) |
| 브라우저 | 매 건 MCP가 새로 띄움 | 서비스가 1개를 띄워 두고 재사용 |
| 최악 소요 | 600초 × 재시도 2회 | 페이지 타임아웃 합계 수준 |

---

## 2. 전체 흐름

```
[main = webSiteUri]
  1. 로드         HTML·CSS를 가져와 렌더링
  4. sub uri 추출 (링크만 먼저 수집)
  2. 팝업·광고    닫기 → 강제 제거
  3. 정리·추출    CSS 제거, body 본문만 추출
  ── 판정 (§8) ── 이상 신호가 있으면 AI 개입(§9) 후 1~3 재수행
  ── sub 선택 (§7) ── AI가 링크 목록에서 고름. AI 실패 시 키워드 규칙

[sub uri 각각] (최대 SITE_MAX_SUBPAGES개)
  1 → 2 → 3      sub에서는 sub를 다시 추출하지 않는다 (깊이 1)

내용 = 헤더(메타) + main 본문 + sub 본문들  → 저장
```

**4번의 링크 수집은 2번보다 먼저 실행한다.** 메뉴 링크는 대부분 `nav`·`header`·`footer` 안에 있다. 고정 헤더(`fixed`)는 2번의 ③에서, 나머지는 3번에서 지워지기 때문이다.

---

## 3. 브라우저 설정

- 서비스가 기동할 때(lifespan) Chromium을 1회 띄워 두고 재사용한다. 장소 1건마다 `new_context()` → 끝나면 `context.close()`.
- GUI 모드: `headless = not gui`. 기존 `/restart?gui=` 계약을 그대로 유지한다 (crawl.py의 `/gui/{site_name}` 프록시가 호출함).
- context 옵션: 데스크톱 UA, `locale="ja-JP"`, `Accept-Language: ja,en;q=0.8`, 뷰포트 1280×900.
- **요청 차단(`context.route`)**
  - 이미지·폰트·동영상: `png, jpg, jpeg, gif, webp, svg, ico, woff, woff2, ttf, otf, mp4, webm`
  - 광고·트래커 도메인: `doubleclick.net, googlesyndication.com, googleadservices.com, adservice.google.*, google-analytics.com, googletagmanager.com, criteo.*, taboola.com, outbrain.com, facebook.net, ads.yahoo.co.jp, yimg.jp/images/listing` 등 (목록은 상수로 관리)
  - **CSS는 차단하지 않는다.** 숨김 요소와 오버레이를 판별하려면 CSS가 적용되어 있어야 한다. CSS는 3번에서 DOM으로부터 걷어낸다.

---

