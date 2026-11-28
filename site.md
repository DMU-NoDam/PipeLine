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

## 7. 단계 4 — sub uri 추출

main 페이지에서 **③(오버레이 제거) 전에** 모든 `<a href>`를 수집한다. 고정(`fixed`) 헤더의 메뉴 링크가 ③에서 지워지기 때문이다. AI 후보의 링크도 이 목록으로 만든다.

### 후보 제외

- 다른 도메인 (서브도메인 `www.` 차이는 같은 도메인으로 본다)
- `#앵커`, `tel:`, `mailto:`, `javascript:`
- 파일 링크: `.pdf, .jpg, .png, .zip, .doc, .xls` 등
- main 자신, 중복 URL (쿼리 스트링과 끝 `/`를 정규화한 뒤 비교)
- 텍스트나 URI에 `SITE_NOISE_KW`가 걸리는 링크 (채용, 뉴스 등)
- URI 경로 세그먼트가 `ir`, `information`, `topics`, `whats_new`, `news`, `press`인 링크 (공지·뉴스 목록과 상세)
- 같은 경로에 쿼리만 다른 링크(`floor-guide.html?area=7`, `?area=8` …)는 처음 1개만. 같은 페이지의 탭으로 본다. 단 사이트 루트, `*.php`, `?page_id=`·`?p=`처럼 쿼리가 페이지를 구분하는 경우는 예외
- **경로 제한**: `webSiteUri`에 경로가 있으면(예: `brand.jp/shop/shibuya/`) 그 경로 아래 링크만 허용한다. 체인 사이트에서 다른 지점 정보가 섞이는 것을 막기 위해서다.

### 선택: AI 우선, 키워드는 대체 경로

1. **AI가 고른다** (§9 `sub`). 제외 규칙을 통과한 링크 전체(키워드 매칭과 무관)와 href 없는 클릭 요소를 후보로 보내고, AI가 장소를 설명하는 페이지를 최대 `SITE_MAX_SUBPAGES`개 고른다.
   - AI가 빈 배열을 주면 한 페이지짜리 사이트로 보고 main만 쓴다 (예: 체인 지점 상세 페이지).
2. **AI가 꺼졌거나 실패하면**(호출 실패, 응답 형식 깨짐) 아래 키워드 매칭으로 고른다.
3. frameset은 main frame에 후보가 없어 키워드 매칭으로 간다.

### 키워드 매칭 (대체 경로)

링크의 **URI**와 **링크 텍스트** 둘 다 `SITE_SUB_KW`와 대조한다. 텍스트가 비어 있으면(이미지 메뉴) 안의 `img[alt]`나 `title` 속성을 텍스트로 쓴다.

`SITE_SUB_KW` 초기값:

```
about|concept|story|menu|price|fee|plan|course|access|guide|facility|service|room|spa|onsen|
概要|について|こだわり|コンセプト|メニュー|料金|価格|プラン|コース|アクセス|施設|設備|ご案内|案内|サービス|客室|温泉|季節
```

- 키워드에 걸린 링크를 문서에 나온 순서대로 최대 `SITE_MAX_SUBPAGES`개 고른다.
- `info`는 키워드에서 뺐다. `/information/…`(공지)·`flightInfo`(운항 정보)를 잡았기 때문이다.

### 공통

- sub 페이지는 1→2→3단계만 수행하고 **sub를 다시 추출하지 않는다** (깊이 1).
- sub 하나가 열리지 않으면(타임아웃, 에러) 로그만 남기고 건너뛴다. 건 전체를 실패로 보지 않는다.

---

## 8. 판정 (main 1~3단계 직후)

위에서부터 순서대로 검사하고, **처음 걸리는 것 하나**를 `reason`으로 남긴다.

| 순서 | reason | 신호 | 처리 |
|---|---|---|---|
| 0 | `error_page` | HTTP 400 이상, 또는 `title`에 `404`·`Not Found`·`お探しのページ`·`ページが見つかりません` 포함 | **fail. AI 호출 안 함** |
| 1 | `frameset` | `<body>` 없음 + `<frameset>` 존재 | 코드가 frame src를 따라감 (§4). AI 없음 |
| 2 | `overlay` | 아래 중 하나 (③ 강제 제거 **후** 검사) | AI: 닫을 버튼 선택 (§9) |
| 3 | `not_rendered` | 아래 중 하나 | AI: 들어갈 버튼 선택 (§9) |
| 4 | `no_sub` | HTML 링크 중 키워드(§7)에 걸린 sub uri가 0개 | **기록용.** sub 선택은 이 판정과 무관하게 매 건 AI가 한다 (§7) |
| 5 | `ok` | 해당 없음 | 정상 진행 |

### overlay 신호 (팝업이 안 닫힘)

- **숨겨진 본문**: `body.textContent` 길이에 비해 `body.innerText`(보이는 텍스트) 길이가 `SITE_HIDDEN_TEXT_RATIO` 미만. 본문이 DOM에 있는데 안 보인다는 뜻이다.
- **중앙 덮임**: `elementFromPoint`로 화면 중앙 5곳을 찍었을 때, 과반이 `fixed` 요소나 dialog 안에 있음.
- **스크롤 잠금 + 중앙 덮임 1곳 이상**: `html`이나 `body`가 여전히 `overflow: hidden`. 본문을 내부 스크롤 컨테이너에 두는 정상 사이트도 걸리므로 단독으로는 보지 않는다.
- 숨겨진 본문은 전체 텍스트가 `SITE_MIN_CHARS` 이상일 때만 본다 (짧은 페이지의 비율 오탐 방지).
- **모달 잔존**: 보이는 `[role=dialog]`나 `[aria-modal=true]`가 남아 있음.

### not_rendered 신호 (본문이 안 나옴)

- body 직속 요소 수가 `SITE_MIN_BODY_CHILDREN` 이하이고, 보이는 텍스트도 짧음
- 비어 있는 SPA 루트: `#app`, `#root`, `#__next`, `#__nuxt` 안의 텍스트가 거의 없음
- 보이는 텍스트가 `noscript` 안에만 있음 ("JavaScript를 켜 주세요")
- 스플래시: 보이는 텍스트와 링크가 거의 없고 큰 이미지 1~2개만 있음
- `meta[http-equiv=refresh]` → AI 없이 코드가 대상 URL로 이동한 뒤 다시 판정

### 보조 신호: 텍스트 길이

구조 신호가 모두 정상이면 본문이 짧아도 **원래 짧은 사이트**로 보고 정상 처리한다. 길이(`SITE_MIN_CHARS`)는 최종 성공 여부를 가르는 데만 쓴다 (§10).

---

## 9. AI 사용 — "후보를 주고 번호를 고르게 한다"

AI에게 브라우저를 맡기지 않는다. 코드가 후보를 모아 보내면, AI는 번호만 답하고, **클릭은 코드가 우리 브라우저에서 한다.**

- 호출: `llm_cli.run(prompt, agentic=False)` 단발 호출. MCP와 도구 권한이 필요 없다.
- 모델: 저렴한 모델로 충분하다 (`SITE_AI_MODEL`로 따로 지정. 비워 두면 `llm_cli` 기본값 사용).
- 1건당 AI 호출 상한: `SITE_AI_MAX_CALLS` (기본 3). sub 선택 1회 + 동의 → 연령 확인처럼 두 겹인 경우를 대비한다. 예외 처리에서 상한을 다 쓰면 sub 선택은 키워드 매칭으로 간다.
- 프롬프트에 장소 이름(`displayName`)을 함께 보낸다. 체인 사이트에서 다른 지점을 고르지 않게 하기 위해서다.
- `SITE_AI_ENABLED=false`면 AI를 부르지 않고 판정 결과대로 진행하거나 실패 처리한다.

### 후보 수집

| reason | 후보 범위 | 후보 대상 |
|---|---|---|
| `overlay` | 화면을 덮고 있는 요소 안 | `button`, `a`, `[role=button]`, `[onclick]`, `input[type=submit\|button]` |
| `not_rendered` | 페이지 전체의 보이는 요소 | 위와 같음 + `cursor:pointer`인 요소 |
| `sub` | ① ③ 전에 모은 링크 목록 ② 라이브 DOM의 href 없는 클릭 요소 | ① §7 제외 규칙을 통과한 같은 도메인 `<a href>` 전부 (텍스트 + URI 경로를 함께 보냄). 같은 링크가 여러 번 나오면 다른 글자를 label로 합친다 (`READ MORE` / `客室`) ② `[onclick]`, `[role=button]`, `[role=menuitem]`, `cursor:pointer`인 요소, `href` 없는 `a`. 숫자·기호만 있거나 `prev`/`next`/`page top`인 것은 뺀다 |

- 각 후보: `번호`, `태그`, `보이는 텍스트(최대 40자)`, `aria-label/title/alt`. 코드는 후보 요소에 `data-nodam-cand` 속성으로 번호를 표시해 두고 그것으로 클릭한다 (AI에게는 보내지 않는다).
- `sub` 후보도 `SITE_NOISE_KW`에 걸리는 텍스트는 뺀다.
- 후보는 최대 `SITE_AI_MAX_CANDIDATES`개. 후보가 0개면 AI를 호출하지 않는다.

### 프롬프트

```
너는 웹페이지 조작 보조다. 아래는 일본/영어 웹사이트에서 클릭 가능한 요소 목록이다.
상황: {상황 설명}
목표: {목표}
답은 JSON 한 줄만 출력한다. 설명 금지.

장소: {displayName}
사이트: {url}
페이지 제목: {title}
후보:
[0] button "同意する"
[1] a "詳細設定"
[2] div "×"
...
```

| reason | 상황 | 목표 | 응답 형식 |
|---|---|---|---|
| `overlay` | 팝업이나 동의 창이 본문을 가리고 있다 | 창을 닫거나 동의해서 본문이 보이게 할 요소 1개 | `{"click": 0}` 또는 `{"click": null}` |
| `not_rendered` | 본문이 나오지 않는다 (스플래시, 연령 확인, 언어 선택 등) | 본문으로 들어가는 요소 1개. 언어 선택이면 일본어 | `{"click": 3}` 또는 `{"click": null}` |
| `sub` | 이 장소 공식 사이트의 첫 화면에서 열어 볼 하위 페이지를 고른다 | 장소를 설명하는 페이지(소개·콘셉트·메뉴·요금·객실·시설·서비스·체험·이용 안내·접근·영업시간)를 중요한 순서로 최대 `SITE_MAX_SUBPAGES`개. **고르지 말 것**: 공지·뉴스·보도자료·채용·회사 정보, 예약·로그인·회원, 다른 지점·다른 장소, 다른 언어 버전, 같은 페이지의 탭·지도·경로 전환 | `{"click": [2, 5]}` 또는 `{"click": []}` |

### 응답 처리

- 응답에서 JSON을 찾지 못하거나 파싱에 실패하면 **AI 실패**로 본다. `sub`는 키워드 매칭으로, `overlay`/`not_rendered`는 클릭 없이 진행한다. 범위 밖 번호는 버린다.
- `overlay` / `not_rendered`: 클릭한 뒤 1~3단계를 다시 수행하고 다시 판정한다. 같은 reason이 또 나오면 상한 안에서 1회 더 시도한다.
- `sub`: 고른 후보를 하나씩 처리한다. `<a href>` 후보는 클릭하지 않고 그 URL을 sub로 바로 연다. 나머지 요소는 클릭한다.
  - URL이 바뀌면 그 URL을 sub로 보고 1~3단계를 수행한 뒤, main으로 돌아간다.
  - URL이 그대로면(SPA, 탭 전환) 클릭 후 DOM에서 2~3단계를 수행해 sub 본문으로 쓰고, main을 다시 로드한다.
- `sub`에서 AI가 `[]`를 주면 정상이다. 한 페이지짜리 사이트이므로 main 본문만 저장한다.

---

## 10. 출력과 저장

### raw_data 형식

```
=== META ===
title: ...
description: ...
og:title: ...
=== https://example.jp/ ===
<main 본문 텍스트>
=== https://example.jp/concept ===
<sub 본문 텍스트>
=== https://example.jp/menu ===
<sub 본문 텍스트>
```

- 페이지 하나당 최대 `SITE_MAX_PAGE_CHARS`, 전체 최대 `SITE_MAX_TOTAL_CHARS`. 넘으면 뒤에서 자른다. `llm.py` 입력 길이가 늘어나는 것을 막기 위해서다.
- 같은 줄이 여러 페이지에 반복되면(공통 문구) 처음 한 번만 남긴다.
- 같은 페이지 안에서는 **30자 이상 긴 줄**의 반복만 뺀다 (플랜마다 붙는 예약 규정 등). 짧은 반복(가격·시간)은 항목마다 의미가 있어 둔다.

### status 판정

| 결과 | status | raw_data |
|---|---|---|
| URL 없음 | `skipped` (DB에는 false) | `No URL` |
| `error_page` | `fail` | `STATUS: FAIL - error_page (HTTP 404)` |
| main+sub 본문 합계가 `SITE_MIN_CHARS` 미만 | `fail` | `STATUS: FAIL - {reason} (len=...)` |
| 그 외 | `success` | 위 형식의 텍스트 |

- 타임아웃이나 예외: `retry`(총 시도 횟수) 안에서 1~3단계 전체를 다시 시도한다. 마지막까지 실패하면 `STATUS: FAIL - exception: ...`.
- 실패 문자열은 기존 규칙(`STATUS: FAIL` 접두사)을 유지한다.
- 실패하면 크롤한 본문은 저장되지 않는다. 본문이 짧은 정상 페이지(편의점 지점, 공항 시설 등)도 `SITE_MIN_CHARS` 미만이면 실패로 처리된다 (§15).

---

## 11. API 계약

기존 크롤 서비스 공통 계약을 유지한다 (`project.md` "크롤링 서비스 공통 계약").

| 엔드포인트 | 변경 |
|---|---|
| `POST /?region=&retry=` | 출력에 `reason`, `ai_calls`, `pages`(main+sub 개수) 필드 추가. 나머지는 그대로. 장소 이름(`displayName`)을 AI 프롬프트에 넘긴다 |
| `POST /restart?gui=` | 브라우저를 GUI/headless로 다시 띄운다. AI 지침 재로드는 없어짐 |
| `GET /status` | `gui_mode` 유지. `instruction_len` 대신 `ai_enabled`, `browser_up` |
| `POST /gui-open` | 제거한다 (AI 에이전트 디버그용이었음). 필요하면 `/restart?gui=true` 후 `POST /` 사용 |
| `POST /debug?url=&name=` (신규) | DB 저장 없이 URL 1개를 처리하고 raw_data, reason, 후보 목록, AI 응답을 반환 (튜닝용). `name`은 장소 이름(선택) |

---

## 12. 설정값 (.env)

**아래 값은 모두 시작값이다. 실데이터로 측정한 뒤 조정한다.** 샘플 몇 건을 보고 바꾸지 않는다.

| 키 | 시작값 | 용도 |
|---|---|---|
| `SITE_GOTO_TIMEOUT` | 20000 (ms) | 페이지 로드 타임아웃 |
| `SITE_IDLE_WAIT` | 5000 (ms) | networkidle 최대 대기 |
| `SITE_MAX_SUBPAGES` | 10 | sub 페이지 최대 개수 |
| `SITE_MIN_CHARS` | 300 | 최종 성공 판정 최소 길이 (보조) |
| `SITE_MAX_PAGE_CHARS` | 15000 | 페이지당 최대 길이 |
| `SITE_MAX_TOTAL_CHARS` | 40000 | 전체 최대 길이 |
| `SITE_OVERLAY_COVER` | 0.3 | 오버레이로 볼 화면 면적 비율 |
| `SITE_OVERLAY_ZINDEX` | 999 | 오버레이로 볼 z-index |
| `SITE_EXTERNAL_LINK_RATIO` | 0.7 | 광고 블록으로 볼 외부 링크 비율 |
| `SITE_HIDDEN_TEXT_RATIO` | 0.2 | innerText / textContent 이 값 미만이면 숨겨진 본문 |
| `SITE_MIN_BODY_CHILDREN` | 3 | not_rendered로 볼 body 직속 요소 수 |
| `SITE_AI_ENABLED` | true | AI 개입 on/off |
| `SITE_AI_MODEL` | (빈 값) | AI 개입용 모델. 빈 값이면 llm_cli 기본 |
| `SITE_AI_MAX_CALLS` | 3 | 1건당 AI 호출 상한 (sub 선택 1 + 예외 처리) |
| `SITE_AI_MAX_CANDIDATES` | 150 | AI에 보낼 후보 수 상한 (sub는 링크 목록 전체를 보내므로 넉넉히) |
| `SITE_AI_TIMEOUT` | 120 (초) | AI 1회 호출 타임아웃 |

키워드 목록(`SITE_SUB_KW`, `SITE_NOISE_KW`, 동의 버튼 정규식, 광고 도메인)은 코드 상수로 둔다.

---

## 13. 다른 파일에 주는 영향

| 파일 | 변경 |
|---|---|
| `siteService.py` | 위 설계대로 다시 작성. `SiteLLMManager` 제거 |
| `site.md` | 이 문서. **더 이상 AI 프롬프트로 읽지 않는다** |
| `llm_cli.py` | `run`·`run_async`에 호출별 `model` 인자 추가 (claude만 적용, 다른 프로바이더는 무시) |
| `llm.py` | 프롬프트에 한 줄 추가: "site 텍스트에는 채용·공지·광고가 섞일 수 있으니 장소 속성 판단에 쓰지 말 것" |
| `validate.py` | `crawl-data.status`가 FALSE인 행(크롤 실패)은 내용을 보지 않고 미통과로 기록. 실패 문자열이 `has_content()`를 통과해 conf 100으로 llm까지 가던 문제 수정 |
| `crawl.py` | site 호출 타임아웃 15분(다른 서비스는 600초 그대로). 로그에 `reason`, `ai_calls`, `pages` 추가 |
| `mcp/mcp-playwright.py` | site에서는 쓰지 않음. 다른 곳에서 쓰는지 확인한 뒤 정리 |
| `requirements.txt` | 변경 없음 (playwright 이미 포함) |
| `project.md` | siteService 설명과 계약(출력 필드 추가) 갱신 |

---

## 14. 검증 계획

1. 이미 site 크롤 결과가 있는 장소 20~30건을 고른다. 체인점, 구형(frameset), SPA, 쿠키 배너가 있는 사이트를 섞는다.
2. 새 방식으로 돌리면서 건별로 기록한다: `reason`, `ai_calls`, `pages`, 소요 시간, 길이.
3. 확인할 것
   - reason별 빈도, 오탐(정상 사이트를 overlay/not_rendered로 판정한 경우)
   - AI 호출 비율, 건당 평균 소요 시간
   - 기존 AI 결과와 새 결과의 텍스트 비교 (빠진 정보, 섞인 노이즈)
   - 같은 장소를 `llm.py`로 분석했을 때 결과(가격·테마·계절)가 달라지는지
4. 측정 결과로 §12의 임계값과 키워드 목록을 조정한다.

---

## 15. 실측 기록 (2026-10-02, 10건)

하네다 공항 주변 장소 10건. 120~122는 AI sub 선택 도입 **전** 코드, 124~131은 도입 **후** 코드로 크롤해 DB에 저장했다.
비율은 글자 수 기준이며, 줄마다 사람이 분류한 대략값이다. 공항 정보와 다른 지점 정보는 쓸모 있는 정보로 셌고, JSON-LD는 제외하고 셌다.

| id | 장소 | 유형 | 쓸모 | 화면 조각 | 노이즈 | 비고 |
|---|---|---|---|---|---|---|
| 120 | ホテルJALシティ羽田 | 호텔 | 76% | 14% | 9% | 이전 코드 |
| 121 | ニトリ 大田大鳥居店 | 가구점 (체인) | 44% | 18% | 39% | 이전 코드. 경로 탭을 sub로 고름 |
| 122 | 羽田空港 | 공항 | 83% | 17% | 0% | 이전 코드. 공지 페이지를 sub로 고름 |
| 124 | ファーストキャビン 羽田T1 | 캡슐형 호텔 | 89% | 1% | 10% | |
| 125 | ヴィラフォンテーヌ プレミア | 호텔 | 80% | 5% | 15% | sub 10개 모두 적절 |
| 126 | ローソン 羽田T3 | 편의점 (체인) | — | — | — | 280자로 실패. 내용은 정상 |
| 127 | 人形町今半 羽田T3 | 스키야키 | 89% | 1% | 11% | |
| 128 | つるとんたん 羽田 | 우동 | 91% | 9% | 0% | |
| 129 | 第1ターミナル 展望デッキ | 전망대 | — | — | — | 약 250자로 실패. 내용은 정상 |
| 131 | セブン-イレブン 羽田T3 | 편의점 (체인) | 0% | — | 100% | URL이 브랜드 첫 화면(`sej.co.jp`) |

- 화면 조각은 U1~U5 도입 후 0~9%로 줄었다 (이전 12~18%).
- 남은 노이즈는 대부분 공지 목록과 규정·면책 문구다. 장소 정보를 다른 장소 정보로 오염시키는 종류는 아니다.
- 124·127·128은 전화번호 버그(U2·U4) 수정 전에 크롤해 전화번호가 빠져 있다.

### 남은 과제

| 과제 | 해당 |
|---|---|
| 본문이 짧은 정상 페이지가 실패 처리되고 내용도 저장되지 않음 (`SITE_MIN_CHARS`) | 126, 129 |
| `webSiteUri`가 지점이 아니라 브랜드 첫 화면인 경우 | 131 |
| 같은 이름의 클릭 후보가 중복으로 골라짐 (`メニュー` div × 3) | 127 |
| 클릭해도 URL·내용이 그대로라 sub가 추가되지 않음 | 128 |
| U2가 의미 있는 짧은 링크 목록까지 지움 | 122, 129 |
