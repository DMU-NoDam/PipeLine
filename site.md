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

## 4. 단계 1 — 로드

1. `page.goto(url, wait_until="domcontentloaded", timeout=SITE_GOTO_TIMEOUT)`
2. `networkidle`을 최대 `SITE_IDLE_WAIT`까지 기다린다. 시간이 넘어도 실패로 보지 않고 진행한다.
3. 응답의 HTTP 상태 코드를 기록한다 (판정 0번에 씀).
4. 지연 로딩 유도: 페이지 끝까지 2~3회 나눠 스크롤한 뒤 맨 위로 돌아온다.

### frameset 처리

`<body>`가 없고 `<frameset>`이 있으면 일본 구형 사이트다. AI 없이 코드가 처리한다.

- 같은 도메인의 `<frame src>`를 차례로 열어 각각 2~3단계를 수행한다.
- 결과는 **main 본문으로 합친다** (sub가 아님).
- sub uri 추출(4번)은 각 frame 안에서 수행한다. 메뉴 frame에 링크가 몰려 있다.

---

## 5. 단계 2 — 팝업·광고 닫기

본문은 보통 팝업 뒤 DOM에 이미 있다. 그래서 **클릭에 실패해도 ③에서 지우면 된다.** 클릭은 "동의해야 본문을 불러오는" 사이트를 위한 것이다.

### ① 알려진 동의 배너 클릭

| 서비스 | 셀렉터 |
|---|---|
| OneTrust | `#onetrust-accept-btn-handler` |
| Cookiebot | `#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll` |
| Didomi | `#didomi-notice-agree-button` |
| TrustArc | `#truste-consent-button` |
| Quantcast | `.qc-cmp2-summary-buttons button[mode=primary]` |

보이는 것만 클릭하고, 각각 타임아웃은 500ms로 둔다.

### ② 텍스트로 버튼 찾기

화면에 보이는 `button`, `a`, `[role=button]` 중 텍스트가 아래 정규식과 **전체 일치**하는 것을 클릭한다 (각 500ms, 최대 3개).

```
同意|同意する|すべて許可|すべて同意|承諾|OK|閉じる|×|✕|Accept|Accept all|Agree|Allow all|Close|ENTER|Enter|入場|入る|はい|Yes
```

### ③ 오버레이 강제 제거 (클릭 결과와 관계없이 항상 실행)

CSS가 살아 있는 상태에서 실행한다.

- `position`이 `fixed` 또는 `sticky`이면서, 다음 중 하나에 해당하는 요소를 제거한다.
  - 화면 면적의 `SITE_OVERLAY_COVER` 이상을 덮음
  - `z-index`가 `SITE_OVERLAY_ZINDEX` 초과
  - `id`나 `class`에 `cookie|consent|gdpr|modal|popup|overlay|banner` 포함
- 보이는 `[role=dialog]`, `[aria-modal=true]` 요소를 제거한다.
- Shadow DOM 배너는 호스트 요소째 제거한다.
- `html`과 `body`의 `overflow: hidden`, `position: fixed`를 해제한다.

### ④ 광고 요소 제거

class·id가 지워지기 전(3번의 C 이전)에 실행한다.

- `ins.adsbygoogle`, `[id^="google_ads"]`
- class·id **토큰**이 `ad, ads, advert, sponsor, banner, recommend, sns, share`이거나 `-ad-`·`_banner`처럼 그 단어를 `-`/`_`로 품은 요소
  - 부분 문자열(`[class*="ad-"]`)로 찾으면 `head-`·`load-`까지 잡혀서 토큰 단위로 본다.
  - `pr`은 Tailwind `pr-4`(padding-right)와 겹쳐서, 단독 `pr`이나 `pr-area`·`pr-box`류만 본다.
- 안의 링크 대부분(`SITE_EXTERNAL_LINK_RATIO` 이상)이 다른 도메인으로 향하고 링크 텍스트 위주인 블록. 본문이 긴 블록은 링크 텍스트 비율로 보호한다.

---

## 6. 단계 3 — 정리·추출

`page.evaluate` 1회로 아래를 **이 순서대로** 수행한다. A만 라이브 DOM에서 하고, 나머지는 body **사본**에서 한다. 라이브 DOM이 남아 있어야 추출 뒤에도 AI가 고른 요소를 클릭할 수 있다.
U1~U5는 화면 조각(폼 라벨, 버튼, 메뉴 글자, 슬라이더 번호 등)을 지우는 규칙이다.

| 순서 | 단계 | 처리 |
|---|---|---|
| A | 숨김 요소 제거 | `getComputedStyle` 기준 `display:none`·`visibility:hidden`, `aria-hidden=true`, 크기 0. **CSS가 살아 있을 때 해야 한다** |
| — | 헤더 수집 | `<title>`, `meta[name=description]`, `meta[property^="og:"]` (`og:image`·`og:url` 제외). **JSON-LD는 넣지 않는다** — 실측에서 대부분 WebSite·Breadcrumb·로고 같은 사이트 구조 정보였고 장소 정보는 없었다 |
| U3 | 경로 표시 제거 | class·id·aria에 `breadcrumb`, `pankuzu`, `topicpath`가 들어간 요소 (`検索トップ > 東京都 > 大田区`) |
| U1 | 폼 블록 제거 | 입력 컨트롤(`input`(hidden 제외), `select`, `textarea`)을 품은 블록을 라벨째 제거. 텍스트 200자 미만인 범위까지만 거슬러 올라간다 (body 전체를 감싼 `<form>`은 지키기 위해) |
| B | 노이즈 태그 제거 | `style, link, script, noscript, svg, canvas, iframe, video, audio, template, object, embed, button, select, input, textarea, nav, header, footer, aside`. **`form`은 지우지 않는다** — ASP.NET 사이트는 body 전체를 `<form>`으로 감싼다 |
| — | 이미지 | `alt`가 있으면 `[img: alt]` 텍스트로 바꾸고, 없으면 제거 |
| C | CSS·속성 제거 | 출력이 텍스트라 F에서 속성이 모두 사라진다. 별도 처리 없음 |
| D | 섹션 노이즈 제거 | `h1~h3` 제목 기준으로 섹션을 나눠, 제목에 `SITE_NOISE_KW`가 들어간 섹션을 통째로 제거 |
| E | 평탄화 | 빈 요소와 주석 제거, 연속 공백·빈 줄 축약 |
| F | 텍스트화 | `h1~h6`, `p`, `li`, `tr`, `br`, `dt/dd` 경계에서 줄을 바꿔 텍스트로 변환. 제목은 `# 제목` 형태로 표시 |
| U2 | 링크로만 된 짧은 줄 제거 | 줄 전체가 링크 텍스트이고 15자 이하 (`詳細を見る`, `もっと見る`, 메뉴 글자). **`tel:`·`mailto:` 링크는 내용으로 본다** (전화번호 보존) |
| U4 | 숫자·기호만 있는 짧은 줄 제거 | 6자 이하의 숫자·기호 줄 (슬라이더 `1~10`, 지도 `＋`·`ー`), 축척(`50m`). 시각(`15:00`)과 전화번호는 남긴다 |
| U5 | 이미지만 있는 줄 제거 | 한 줄 전체가 `[img: …]`인 줄 (로고, `READ MORE` 배너). 표 안에 섞인 이미지(취급 상품 아이콘 등)는 남긴다 |

`SITE_NOISE_KW` 초기값:

```
採用|求人|リクルート|募集|お知らせ|ニュース|NEWS|News|プライバシー|個人情報|サイトマップ|会社概要|IR|Recruit|Privacy|Sitemap|Cookie
```

- 저장 형식은 HTML이 아니라 **텍스트**다. 이 단계 뒤에 HTML을 읽는 AI가 없고, `llm.py`에는 텍스트가 더 짧고 깔끔하다.
- `header`를 지우면 가게 이름이나 캐치프레이즈가 함께 사라질 수 있다. 이는 헤더 수집(`title`, `og:`)으로 보완한다. 남길지는 실데이터로 비교해 결정한다.
- U2는 서비스 이름처럼 의미 있는 짧은 링크 목록(`展望デッキ 南`, 공항 서비스 목록)도 지우는 부작용이 있다. 실측으로 판단한다.

---

