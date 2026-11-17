# Crawl Project: Google Place Enrichment

## 1. Goal
Enrich existing `google` data by crawling blogs (Naver, Note 등) and official websites. All collected raw text is processed by an LLM to extract specific attributes (place type, weather, season, theme, price type, summary, duration) and stored in the `crawl-result` table.

**파이프라인**: `google(적재) → crawl(수집) → validate(검증) → llm(분석)` → 이후 dump 로 back 에 수동 적재

> **단계별 책임 경계 (중요)**
> - `google.py` = **Google API 호출 + 응답 원본 적재까지**. 장소를 거르지 않고, 판정용 파생값도 만들지 않는다.
> - 크롤 서비스 = **크롤 + 저장만**. 검증하지 않는다.
> - `validate.py` = **버림·유명도 판정·검증 가중치 전부**. 임계는 튜닝 대상이라 한곳에 모은다.
> - `llm.py` = 검증 통과분만 분석.
> - **back 적재 = 크롤 코드가 하지 않는다.** 스키마 분리(`NoDam_crawl` / `NoDam`) 이후 크롤은 back 테이블을 건드리지 않는다.
>   분석 완료분을 `place` 로 UPSERT 하는 절차는 `export.md` 에 SQL 로 있고 수동으로 실행한다.
>
> 파생값(가중치·점수)을 적재 단계에 굳혀 저장하면 **튜닝할 때마다 전량 재적재**가 필요해진다.
> 원본만 저장하고 파생은 소비 시점에 계산한다. 상세는 [validate.md](validate.md) 참고.
> Google API 호출 전수는 [../google.api](../google.api) 참고.

## 2. Database Schema

테이블은 **더 이상 지역별로 분리하지 않습니다.** 지역 구분은 각 테이블의 **`region` 컬럼**(back `NoDam.region` 테이블의 code 문자열, 예: `'jp-tokyo'`)으로 합니다. back의 `region` 테이블이 `super_id`로 계층(관동 ⊃ 도쿄/요코하마…)을 이루므로, 테이블당 1지역이 아니라 **한 테이블에 여러 하위 지역을 `region` 컬럼으로 담습니다.** 물리 테이블명 일부가 하이픈을 사용하므로 쿼리 시 **백틱 필수**입니다. DB는 크롤 전용 `NoDam_crawl`이며 back의 `NoDam`과 분리돼 있습니다.

| 논리명 | 물리 테이블 | 역할 |
| :--- | :--- | :--- |
| source_place | `source` | 크롤링 대상 장소 후보 리스트 (장소명 + 좌표) |
| google_source | `google-source` | source 출처 마커: nearby 격자 스캔 유입 (source_id FK) |
| back_source | `back-source` | source 출처 마커: back 앱 place 유입 (source_id FK). 자동 편입은 제거됨 — 수동 |
| google_place | `google` | Google Places 응답 원본 (**크롤링 기준 테이블**) |
| google_place_open | `google-open` | 요일별 영업시간 |
| google_place_discard | `google-discard` | 검증에서 버린 대상 격리 (validate 전용) |
| site | `crawl-site` | 크롤링 사이트(서비스) 목록 (지역 무관 → region 컬럼 없음) |
| crawl_data | `crawl-data` | 사이트별 크롤링 원본/상태 |
| crawl_validate | `crawl-validate` | 사이트별 검증 결과 (유력 글만 보관) |
| crawl | `crawl-result` | LLM 분석 최종 결과 (구 `crawl-{region}`) |
| google_place_skip | `google-skip` | 사용자가 skip 판정한 장소 |
| google_place_user | `google-user` | 사용자 판단이 필요한 장소 |
| google_place_expired | `google-expired` | Place ID가 만료된 장소 (자동 기록) |
| scanned_cells | `scanned_cells` | nearby.py 격자 스캔 재개 기록 (seed 시만) |

> **DDL의 단일 출처는 [`schema.sql`](schema.sql)입니다.** 아래 표는 컬럼의 *의미*를 설명하며,
> 타입·인덱스·제약의 정본은 항상 `schema.sql`입니다. 둘이 어긋나면 `schema.sql`이 맞습니다.

> **`region` 컬럼**: `crawl-site`를 제외한 모든 테이블에 `VARCHAR(50) NOT NULL region`을 둡니다. `id`/`source_id`는 단일 테이블 안에서 전역 유일(AUTO_INCREMENT)이라 자식 테이블 FK·복합 PK는 그대로 성립합니다.

### [Source] `source`
크롤링 대상 장소 **후보 리스트**입니다. `google.py`가 이 목록을 Google Places로 조회하여 `google`을 채웁니다. 최대한 단순하게 유지합니다.

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | 자체 발급 id | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 (back region.code, 예: `jp-tokyo`) | VARCHAR(50) | NOT NULL |
| `name` | 장소명 | VARCHAR | NOT NULL |
| `google_id` | Google place id (있으면 직접 조회) | VARCHAR | NULL |
| `lat` | 좌표 y | DOUBLE | NULL |
| `lon` | 좌표 x | DOUBLE | NULL |

> **완료 여부 판단**: 이 테이블에는 **status 컬럼을 두지 않습니다.** 해당 후보가 처리되었는지는 `google`에 적재되었는지(`google.from_id` = `source.id`) 여부로 판단합니다. skip / 사용자판단 / Place ID 만료는 `google-skip` / `google-user` / `google-expired`로 관리합니다.
> **조회 가능 조건**: `google_id`가 있거나 (`lat` AND `lon`)가 있어야 합니다. **둘 다 없는 후보는 `findNextSource`가 영구 제외**합니다.
> **UNIQUE(`region`, `google_id`)**: 지역별 중복 방지 + UPSERT 기반 수집 도구(`nearby.py`) 근거. **MySQL은 UNIQUE라도 NULL 다중 허용**이므로 google_id 없는 좌표-only 후보와 문제없이 공존한다.
> **후보 리스트를 어디서·어떻게 채울지는 미정(TBD)입니다.** 아래는 **한 가지 방법(격자 스캔)**일 뿐입니다.

#### 채우는 방법 (한 가지 예시) — `nearby.py` 격자 스캔
지역 경계(GeoJSON)를 정사각형 격자로 나눠, **각 셀 중심에서 `searchNearby`를 한 번씩 호출**해 장소를 훑어 모으는 단발성 수집 스크립트입니다. (파이프라인 서버가 아니라 **업스트림 seed 도구**)

- **흐름**: 경계 GeoJSON 로드(본토 폴리곤) → 2km 셀 격자 생성(중심이 폴리곤 내부인 셀만) → 셀별 `searchNearby`(반경 = 셀 대각선/2 ≈ 1414m, 셀당 최대 20개) → **`source` 직접 UPSERT**(`region`=REGION) → `scanned_cells` 기록(재개용).
- **재개(resume)**: `scanned_cells`에 해당 `region`·`status <> 'error'`로 기록된 셀은 다음 실행에서 건너뜀.
- ⚠️ **한계**: New Nearby는 **셀당 20개 하드캡·페이지네이션 없음**. 밀집 지역은 20개에서 잘림(포화 미처리). 셀을 더 잘게 쪼개는 2차 스캔은 미구현.

**`source`에 곧바로 적재 (이관 단계 없음)**
`nearby.py`는 project.md 스키마에 맞춰 **`source`에 직접 UPSERT**합니다(`region`은 스크립트의 `REGION` 값). 별도 `places` 테이블도, 복사(이관) 단계도 없습니다. API 필드 → 컬럼 대응은 다음과 같습니다.

| Google API 필드 | `source` 컬럼 | 비고 |
| :--- | :--- | :--- |
| (스크립트 `REGION`) | `region` | UPSERT 키의 일부 |
| `id` | `google_id` | UNIQUE(region, google_id) 근거. 값이 있으므로 google.py는 **Place Details 직접 조회 경로**를 탐 |
| `displayName.text` | `name` | 없으면 `"(이름없음)"`로 대체(NOT NULL 보호) |
| `location.latitude` | `lat` | |
| `location.longitude` | `lon` | API는 `lng`이지만 컬럼은 `lon` |

**추가로 필요한 DB — `scanned_cells` (nearby.py 전용 보조 테이블)**
격자 스캔 진행/재개 기록용입니다. 파이프라인 본 흐름과는 무관하며 **이 수집 방법을 쓸 때만** 필요합니다. 생성은 `schema.sql`이 담당합니다(`nearby.py`는 테이블을 만들지 않습니다).

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | 자체 발급 id | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `center_lat` | 셀 중심 위도 | DOUBLE | NULL |
| `center_lng` | 셀 중심 경도 | DOUBLE | NULL |
| `radius_m` | 조회 반경(m) | DOUBLE | NULL |
| `level` | 스캔 차수 (1차=1) | INT | NULL |
| `result_count` | 해당 셀 수집 건수 | INT | NULL |
| `status` | `ok`/`zero_results`/`error` | VARCHAR(32) | NULL |
| `scanned_at` | 스캔 시각 | TIMESTAMP | DEFAULT NOW |


> **DB 정합**: `nearby.py`도 **모든 DB 접근을 `repo.py` 경유**로 합니다(google.py 등 파이프라인과 동일). DB 접속 정보는 repo.py의 `DB_CONFIG`(스키마 `NoDam_crawl`)가 소유하고, seed 전용 함수 `loadScannedCenters` / `upsertSourcePlaces` / `recordScannedCell`를 호출해 `source`·`scanned_cells`를 다룹니다(지역은 `region` 컬럼). **테이블 생성은 하지 않습니다 — 모든 테이블은 이미 존재한다고 가정하며 생성은 `schema.sql`이 일괄 처리합니다.** 격자·API 호출부만 독립(`requests`/`shapely` 의존)입니다. 실제 실행 시 `API_KEY`와 `GEOJSON_PATH`, `REGION`만 채우면 됩니다.

### [Input] `google`
크롤링 대상이 되는 기준 테이블입니다. **`source` 후보를 Google Places API로 조회하여 채웁니다.** PK는 자체 발급 `id`입니다. 후보 원본과는 `from_id`(→ `source.id`)로 연결하며, **이 연결의 존재 여부가 곧 해당 후보의 처리 완료 표시**입니다.

**이 테이블은 Google API 응답 원본 저장소입니다.** 가공·판정 결과는 담지 않습니다.
유일한 예외가 `score` / `score_top3`로, validate가 산출해 되써넣는 **유일한 파생 컬럼**입니다(추천 정렬 키). 사본이 아니라 이 두 컬럼이 정본입니다.

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | 자체 발급 id | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 (back region.code, 예: `jp-tokyo`) | VARCHAR(50) | NOT NULL |
| `google_id` | Google place id | VARCHAR | NOT NULL **[UNIQUE(region, google_id)]** |
| `name_ko` / `name_en` / `name_jp` | `displayName.text` — languageCode별 3회 조회 | VARCHAR(255) | NOT NULL |
| `formattedAddress` | 주소 | VARCHAR(500) | NOT NULL |
| `rating` | 별점 평균 | FLOAT | NOT NULL |
| `user_rating_count` | 총 평점 수 (유명도 신호) | INT | NULL |
| `score` | **validate 산출** 통합 유명도 점수(대표) | DOUBLE | NULL |
| `score_top3` | **validate 산출** 통합 유명도 점수(상위3) | DOUBLE | NULL |
| `googleMapUri` | 구글 지도 URL | VARCHAR(500) | NOT NULL |
| `webSiteUri` | 공식 웹사이트 주소 | VARCHAR(500) | NULL |
| `priceLevel` | 금액 type (Google 원본 enum) | VARCHAR(30) | NULL |
| `startPrice` | 시작 금액 (엔화) | INT | NULL |
| `endPrice` | 끝 금액 (엔화) | INT | NULL |
| `parking` | 주차 여부 (`parkingOptions.freeParkingLot`) | BOOLEAN | NULL |
| `phone` | `nationalPhoneNumber` | VARCHAR(50) | NULL |
| `editorial_summary` | `editorialSummary.text` (Google 장소 설명) | TEXT | NULL |
| `reviews` | `reviews` 원본 JSON | LONGTEXT | NULL |
| `address_components` | `addressComponents` **원본** JSON `{"ko":[…],"ja":[…],"en":[…]}` | TEXT | NULL |
| `google_lat` | google y | DOUBLE | NOT NULL |
| `google_lon` | google x | DOUBLE | NOT NULL |
| `from_id` | 후보 원본 id (`source.id` 참조) | BIGINT | NULL |

> **`phone` / `editorial_summary` / `reviews` / `address_components`는 validate의 앵커 재료**입니다.
> 적재 시 Place Details 1회 + 이름 3회 호출로 함께 받아 두므로 **검증 중 추가 API 호출이 없습니다.**
> 단 **가중치·점수는 여기 저장하지 않습니다** — `address_components`는 Google이 준 그대로이고,
> 지역 토큰 가중치는 `validate.py`의 `area_tokens()`가 매깁니다. (튜닝해도 재적재 불필요)

**`priceLevel` 값 (Google 원본 enum)**

| 값 | 의미 |
| :--- | :--- |
| `PRICE_LEVEL_UNSPECIFIED` | 알 수 없음 |
| `PRICE_LEVEL_FREE` | 무료 |
| `PRICE_LEVEL_INEXPENSIVE` | 저렴 |
| `PRICE_LEVEL_MODERATE` | 보통 |
| `PRICE_LEVEL_EXPENSIVE` | 비쌈 |
| `PRICE_LEVEL_VERY_EXPENSIVE` | 매우 비쌈 |

> `startPrice` / `endPrice`는 **둘 다 엔화(JPY) 기준**입니다.
> 이 `priceLevel`은 Google 원본 값이며, `crawl-result.price_type`(CHEEP/NORMAL/LUXURY)과는 **별개 체계**입니다.

#### 적재 방법 (Populating)
`source` 후보를 1건씩 꺼내(= `google`에 아직 없는 `id`) Google Places API로 조회하여 채웁니다. 적재 주체는 `google.py`입니다.
**조회된 장소는 무조건 저장합니다** — 유명한지/쓸만한지 판단해 버리는 일은 하지 않습니다(validate의 몫).
- **조회 방식(google_id 우선 → 좌표)**:
  - `google_id`가 있으면 **Place Details**(`GET /v1/places/{placeId}`)로 **직접 단건 조회**한 뒤, **source `name`과 조회된 `displayName`을 비교**한다.
    - 이름 일치 → 바로 `google`에 저장.
    - 이름 불일치 → `google-user`(사용자 판단)로 등록.
  - `google_id`가 없고 좌표가 있으면 `searchNearby`(좌표 반경)로 조회.
- **결과 판정(searchNearby)**: 정확히 1건이면 저장, 0건·2건 이상이면 `google-user`(사용자 판단)로.
- **중복 처리**: `google`에 **UNIQUE(`region`, `google_id`) 제약**. 이 제약이 있어야 같은 place가 지역 내에서 두 번 적재되지 않고 UPSERT가 성립한다.
  > ⚠️ **현재 코드 불일치(todo)**: `saveGooglePlace`는 아직 plain INSERT라 UPSERT가 아니다. UNIQUE를 걸면 중복 (region, google_id)는 **INSERT 에러**가 난다. UPSERT로 바꿀지(덮어쓰기) / 에러로 막을지(중복 거부) 정책 결정 필요.

> ⚠️ **google_id 만료(expiry)는 현재 고려하지 않습니다.** Place id는 시간이 지나면 무효화될 수 있으나, 만료 감지/갱신 로직은 미구현입니다. (todo)

> ⚠️ **미정(TBD)**: `source` 후보 리스트를 **어디서·어떻게 얻어올지**는 아직 정하지 않았습니다.

### [Open Hours] `google-open`
장소별 요일 영업시간입니다.

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | 자체 대체키 | BIGINT AUTO_INCREMENT | NOT NULL **[PK]** |
| `place_id` | `google.id` 참조 | BIGINT | NOT NULL |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `day` | Google 요일값 그대로 (`0=일` … `6=토`) | INT | NOT NULL |
| `open` | 오픈 시각(분) | INT | NULL |
| `close` | 마감 시각(분) | INT | NULL |

> **PK는 대체키 `id` 단독입니다.** 브레이크타임 때문에 한 장소가 같은 요일에 여러 행을 가질 수 있어 `(place_id, day)`로는 유일성을 만들 수 없습니다. `place_id`에는 조회용 일반 인덱스만 겁니다.
> **시각은 분 단위 정수**입니다. (오전 7시 30분 → `450`)
> `open` / `close`가 `null`이면 "알 수 없음"을 의미합니다.

### [Discard] `google-discard`
검증에서 버린 대상을 격리합니다. **기록 주체는 `validate.py` 하나뿐입니다.**

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | 자체 발급 id | BIGINT | NOT NULL **[PK]** |
| `google_id` | Google place id (유일 식별자) | VARCHAR(255) | NULL |
| `stage` | `verify` | VARCHAR(30) | NOT NULL |
| `reason` | `low_score` | VARCHAR(50) | NOT NULL |
| `detail` | 판정 근거 JSON (점수·사이트별 결과) | TEXT | NULL |
| `time` | 기록 시각 | DATETIME | DEFAULT NOW |

> 식별자는 `google_id` 하나입니다. `region`은 `google`을 조인해 얻으며,
> `google.UNIQUE(region, google_id)`가 인덱스 seek을 보장하므로 비용 차이가 없습니다.
> **적재(`findNextSource`)는 이 테이블을 보지 않습니다** — discard는 `google` 적재 이후 단계에서만
> 생기므로 `google.from_id IS NULL` 조건에서 이미 걸러집니다.
> **`reason` 통계가 임계 튜닝의 근거**입니다.

### [Site] `crawl-site`
크롤링 사이트(서비스) 목록을 관리합니다. 정적 마스터 테이블이며 수동으로 채웁니다.

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `name` | 사이트명 (`naver`, `tistory`, `note`, `ameblo`, `hatena`, `site`) | VARCHAR(50) | NOT NULL **[PK]** |
| `lang` | 크롤 검색어·검증 언어 (`ko`/`ja`/`en`, NULL=ko) | VARCHAR(10) | NULL |

> **주의**: 이 테이블의 행 수가 `findReadyToValidate` / `findReadyToAnalyze`의 완료 판정 기준입니다. 실제 동작하는 크롤링 사이트와 행 수가 반드시 일치해야 합니다.
> **`lang`은 단일 출처**입니다. 크롤 시 검색어 언어(`name_ko`/`name_jp`/`name_en` 중 무엇으로 검색할지)와 검증 시 지역 토큰 언어를 모두 이 값으로 정합니다. 현재: naver·tistory=`ko` / note·ameblo·hatena=`ja` / site=`en`.

### [Crawl Data] `crawl-data`
장소별·사이트별 크롤링 상태와 원본 텍스트를 저장합니다.

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | `google.id` 참조 | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `site_name` | `crawl-site.name` 참조 | VARCHAR | NOT NULL **[PK]** |
| `status` | 크롤링 성공 여부 | BOOLEAN | NOT NULL |
| `raw_data` | 크롤링 원본 텍스트 | LONGTEXT | NOT NULL |

> **PK는 `(id, site_name)` 복합키입니다.** 한 장소(`id`)가 사이트(naver / site / note …)마다 1행씩 가지므로 `id` 단독 PK로는 표현할 수 없습니다.

### [Validate] `crawl-validate`
`crawl-data`를 검증해 **유력 글만 남긴** 결과입니다. place당 사이트별 1행. 기록 주체는 `validate.py`입니다.

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | 자체 발급 id | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `place_id` | `google.id` 참조 | BIGINT | NOT NULL |
| `site_name` | `crawl-site.name` 참조 (+가상 소스 `google_review`) | VARCHAR(50) | NOT NULL |
| `verified` | 검증 통과 여부 | BOOLEAN | NOT NULL |
| `confidence` | 채택 글 중 최고 점수 (0~100) | INT | NOT NULL |
| `raw_data` | **검증 통과(유력) 글만** | LONGTEXT | NULL |
| `time` | 기록 시각 | DATETIME | DEFAULT NOW |

> **이 테이블에 그 place의 행이 존재 = 검증 완료**입니다(재검증하지 않음). 미통과 사이트도 행을 남깁니다.
> `verified=TRUE` 행만 `llm`이 통합에 사용합니다.
> `google_review`는 크롤 사이트가 아니라 **`google.reviews` + `editorial_summary`를 검증 통과 소스로 주입**한 가상 소스입니다(conf 100).

### [Target] `crawl-result`
LLM 분석이 완료된 최종 데이터를 저장하는 완성 테이블입니다. (구 `crawl-{region}`)

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `source_id` | `google.id` 참조 | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `place_type` | 장소 종류 | VARCHAR(25) | NULL |
| `recommend_weather_type` | 추천 날씨 | VARCHAR(25) | NULL |
| `recommend_season_type` | 추천 계절 | VARCHAR(25) | NULL |
| `recommend_trip_theme_type` | 추천 테마 | VARCHAR(25) | NULL |
| `price_type` | 체감 가격대 (구 `price_level`) | VARCHAR(20) | NULL |
| `summary` | 한 줄 소개 | VARCHAR(500) | NULL |
| `time` | 평균 소요 시간 (시간 단위) | INT | NULL |

**크롤링으로 얻어내야 하는 7개 항목** (= LLM 추출 대상)

값은 **실서비스 place enum과 동일하게 대문자로 저장**합니다(LLM이 직접 대문자로 출력 → back 적재 시 그대로 복사).

| 필드 | 값 |
| :--- | :--- |
| `place_type` | RESTAURANT, CAFE, SIGHT, SHOP, HOTEL (`AIRPORT`는 개발자 수동 — LLM 제외) |
| `recommend_weather_type` | SUNNY, RAINY, SNOWY |
| `recommend_season_type` | SPRING, SUMMER, FALL, WINTER |
| `recommend_trip_theme_type` | FOOD, HEALING, LANDMARK |
| `price_type` | CHEEP, NORMAL, LUXURY |
| `summary` | 한 줄 소개 (자유 텍스트) |
| `time` | 평균 소요 시간 (시간 단위 정수) |

> 알맞은 값이 없으면 억지로 생성하지 말고 `null`을 반환합니다.

> ✅ **정합 완료**: `llm.py`가 7키·대문자 enum(`place_type`/`price_type` 포함)을 산출하고 `_normalize`
> 화이트리스트 가드로 검증하며, `repo.saveFinalEnrichment`도 `place_type`/`price_type` 컬럼에 저장합니다.

> **TODO (`time` 판단 기준)**: 현재 LLM에 "장소에서 보낼 평균 시간을 정수 시간으로, 모르면 null"만 지시하고 **세부 기준이 없다**(업종/규모별 기본값·범위 반올림 규칙 등 미정). 프롬프트에 업종별 가이드를 넣을지 추후 결정. 지금은 skip.

### [User Decision] `google-skip` / `google-user`
Google 적재 단계에서 후보(`source`)에 대한 판단 결과를 기록합니다.

| 테이블 | 의미 |
| :--- | :--- |
| `google-skip` | skip 판정한 후보 (다음 적재에서 제외) |
| `google-user` | 매칭이 애매(0건 or 2건 이상)해 **사용자 판단이 필요한** 후보 |

**`google-skip`**

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | `source.id` 참조 | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |

**`google-user`** (애매한 매칭 → 사람이 후보를 보고 선택)

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | `source.id` 참조 | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `found_count` | Google 검색 결과 개수 | INT | NOT NULL |
| `results` | 후보 전체 JSON (사람이 보고 선택) | JSON | NULL |

**두 테이블의 차이**

| | `google-skip` | `google-user` |
| :--- | :--- | :--- |
| 등록 주체 | 사람이 명시적으로 (`POST /google/skip/{id}`) | 시스템이 자동 (`POST /google`에서 애매할 때) |
| 의미 | "이 후보는 안 함" — **결정** | "판단 필요" — **미결 대기열** |
| 제거 | 없음. **영구 종착점**(되돌리는 API 없음) | `PUT /google/{id}` 시 `deleteSourceUser`로 삭제 |
| 재등록 | plain INSERT → 중복 시 PK 에러 | `ON DUPLICATE KEY UPDATE`로 덮어씀 |
| 조회 | 없음 | `GET /google/user` (밀린 목록 재조회) |

> 공통점: **`findNextSource`가 둘 다 조인해 제외**하므로, 어느 쪽이든 다시 적재 대상이 되지 않습니다.
> `google-user`에 후보 JSON을 통째로 담아두는 것은 **대기열 성격** 때문입니다 — 배치를 넘겼거나 새로고침해도
> Google API 재호출 없이 `GET /google/user`로 후보를 다시 띄워 이어서 고를 수 있게 합니다.

**수동 처리 과정** (`front.html` `showSelection()`)
`-user`에 올라온 후보는 프론트에서 두 가지 중 하나로 처리합니다.
1. **후보 카드 선택** → `PUT /google/{source_id}` → `google` 저장 + `-user`에서 제거
2. **"이 후보 스킵"** → `POST /google/skip/{source_id}` → `google-skip` 등록

> `searchNearby` 결과가 **0건일 때도 2건 이상과 동일하게 `-user`로** 들어갑니다(`found_count=0`, `results=[]`).

**`google-expired`** (Place ID 만료 → 자동 기록, 사람 판단 아님)

| 컬럼 | 설명 | 타입 | NULL |
| :--- | :--- | :--- | :--- |
| `id` | `source.id` 참조 | BIGINT | NOT NULL **[PK]** |
| `region` | 지역 코드 | VARCHAR(50) | NOT NULL |
| `google_id` | 만료된 Place ID | VARCHAR(255) | NULL |
| `message` | 응답 본문 `error.message` | VARCHAR(500) | NULL |
| `expired_at` | 기록 시각 | TIMESTAMP | NULL |

- 격자 스캔 때 받은 Place ID가 시간이 지나 무효가 되면 Place Details가 **404 + 본문 `"The provided Place ID is no longer valid"`**로 응답합니다.
- `google.py`는 **상태 코드와 본문을 함께 확인**해(`error.status == NOT_FOUND` 이고 message에 `no longer valid`) 만료일 때만 여기에 기록하고 `{"status": "expired"}`를 반환한 뒤 다음 후보로 넘어갑니다. 본문이 다른 404는 지금처럼 실패(502)로 남깁니다 — 원인 모를 404를 조용히 버리지 않기 위해서입니다.
- 기록하지 않으면 `findNextSource`가 같은 후보를 계속 꺼내 적재가 멈춥니다(2026-10 source 1591 사례).
- 만료 장소는 나중에 해당 셀을 재스캔해 새 ID로 다시 받습니다(`scan-todo.md`, 미구현).

#### MySQL DDL
> **DDL은 [`schema.sql`](schema.sql) 하나만 봅니다.** 이 문서에는 중복해서 적지 않습니다.
> 지역은 테이블명이 아니라 `region` 컬럼으로 구분하며, DB는 `NoDam_crawl`입니다.


---

## 3. Component Specifications

### `repo.py` (Data Access Layer)
모든 데이터베이스 작업을 집중 관리합니다.

모든 식별자는 `google.id`(이하 `place_id`)를 기준으로 합니다. **`osm_id`가 아닙니다.**

**1. Google 적재용 (Google Place Populating) — `google.py`가 사용**
- `findNextSource(region)`: 아직 적재/skip/user/expired 되지 않은 `source` 후보 1건을 반환합니다(`region`으로 필터, `google_id` 포함). 완료 판단 = `google.from_id` 존재. **`google_id`도 좌표도 없는 후보는 조회 대상에서 제외.** `google-discard`는 보지 않습니다 — discard는 적재 이후 단계에서만 생기므로 `google.from_id` 조건에 이미 걸립니다.
- `saveGooglePlace(region, source_id, place, periods)`: `google` INSERT 후 그 auto id로 `google-open`(영업시간)까지 저장합니다. 반환값은 새 `place_id`. **`place`에는 Google API 원본값만 담깁니다.**
- `saveSourceSkip(region, source_id)`: 후보를 `google-skip`에 등록.
- `saveSourceUser(region, source_id, found_count, results)`: 애매(0/2건+) 후보를 `google-user`에 등록(후보 JSON 포함).
- `saveSourceExpired(region, source_id, google_id, message)`: Place ID가 만료된 후보를 `google-expired`에 등록.
- `deleteSourceUser(region, source_id)`: 사용자 판단이 끝난 후보를 `-user`에서 제거.
- `getSourceUsers(region)`: `-user` 대기 목록 조회.
- `getGoogleStatus(region)`: 적재 진행 상황(전체/완료/스킵/사용자/만료/남음/진행률).

**2. 크롤링 서비스용 (Crawling Services)**
- `findNextPlace(region, site_name)`: 특정 사이트(`site_name`)에서 아직 크롤링하지 않은 대상의 상세 정보를 반환합니다. 검색어 언어는 `crawl-site.lang`으로 정해 `name_ko`/`name_jp`/`name_en` 중 하나를 반환합니다. skip/user는 `source.id` 기준이므로 `google.from_id`로 연결해 제외합니다.
- `saveCrawlData(region, place_id, site_name, status, raw_data)`: 크롤링 결과를 `crawl-data`에 저장합니다. (`status`는 BOOLEAN)
- `getCrawlSites()` / `getSiteLang(site_name)` / `getSiteLangs()`: `crawl-site` 마스터 조회.
- `getCrawlStatus(region)`: 크롤/검증/분석 진행 지표 종합.

**3. 검증 서비스용 (Validation) — `validate.py`가 사용**
- `findReadyToValidate(region)`: 검증 대기 **1건 + 앵커 값을 한 번에** 반환(없으면 `None`). 대상 조건은 전 사이트 크롤 시도 완료(`crawl-site` 행 수 기준) & 미검증(`crawl-validate`에 행 없음). 앵커(`phone`, `editorial_summary`, `reviews`, `address_components`, `rating`, `user_rating_count`, 이름/주소, `from_id`)를 `google`에서 **`LEFT JOIN`** 으로 붙입니다.
  > **`LEFT JOIN`은 의도적입니다.** `INNER JOIN`이면 앵커 없는 place가 결과에서 조용히 빠져(=암묵적 스킵) 정합성 파손이 묻힙니다. 행은 그대로 반환하되 `google_id`가 `NULL`이면 호출자가 **error로 중단**하게 합니다. (`google.google_id`는 NOT NULL이므로 `NULL` = 조인 실패)
- `getCrawlDataRows(region, place_id)`: 그 place의 사이트별 크롤 원본.
- `saveValidateResult(region, place_id, site_name, verified, confidence, raw_data)`: 사이트별 검증 결과를 `crawl-validate`에 기록(미통과도 기록 → 재검증 방지).
- `updatePlaceScores(region, place_id, score_top3, score)`: 산출한 유명도 점수 2종을 `google`에 UPDATE.
- `saveDiscard(google_id, stage, reason, detail)`: 버린 대상을 `google-discard`에 격리. **호출자는 `validate.py` 하나뿐입니다.**

**4. LLM 분석 서비스용 (Analysis Service)**
- `findReadyToAnalyze(region)`: 검증을 통과했고(`crawl-validate.verified=TRUE`) 아직 최종 분석(`crawl-result`)이 이루어지지 않은, 그리고 `google-discard`에 없는 `place_id` 목록을 반환합니다.
- `getCombinedRawData(region, place_id)`: 분석을 위해 **검증 통과 글만** `confidence` 내림차순으로 결합해 반환합니다.
- `saveFinalEnrichment(region, place_id, result)`: LLM 분석 완료 데이터를 `crawl-result`에 저장합니다. (`source_id` = `place_id`) `INSERT … SELECT FROM google` 형태인 것은 부모 행 존재 가드입니다 — `google` 행이 없으면 0행이 삽입되어 고아 행이 생기지 않습니다.

### Independent Services (FastAPI)
`naverService.py`(8105), `noteService.py`(8107), `siteService.py`(8106) 각 서비스는 독립적인 FastAPI 서버로 작동하며, `repo.py`를 사용하여 데이터를 관리합니다.
- **Logic**: 자신의 `site_name`에 해당하는 미작업 대상을 `repo.py`를 통해 가져와 크롤링을 수행하고 결과를 DB에 저장합니다.
- **Independence**: 타 서비스의 진행 상태와 상관없이 자신의 작업을 수행합니다.

#### 크롤링 서비스 공통 계약 (naver / site / note 동일)
세 서비스의 "1건 크롤" 엔드포인트는 **입력·출력·동작이 동일**합니다.

- **Endpoint**: `POST /`
- **입력 (query)**:
    - `region` (기본 `jp-tokyo`)
    - `retry` (기본 2): **총 시도 횟수**. 마지막 시도까지 실패하면 `status=false`(fail)로 DB에 기록합니다.
- **출력 (JSON)** — 공통 필드:
    | 필드 | 설명 |
    | :--- | :--- |
    | `status` | `done`(대상 없음) / `success` / `fail` / `skipped`(site: URL 없음) |
    | `place_id` | `google.id` |
    | `site_name` | `naver` / `site` / `note` |
    | `display_name` | 장소명 |
    | `length` | 수집 원문 길이 (실패·스킵 시 0) |
- **동작 규칙 (통일)**:
    1. `repo.findNextPlace(region, site_name)`로 미작업 대상 1건 조회 (없으면 `done`).
    2. `retry` 횟수만큼 크롤 시도, 성공 시 즉시 종료.
    3. **성공/실패 무관 항상** `repo.saveCrawlData(status=BOOLEAN)`로 기록 → 재조회 시 같은 대상을 다시 잡지 않음(무한루프 방지).

> **TODO (검색 실패 시 쿼리 폴백)**: 장소명 전체로 검색해서 결과가 0건이면, **띄어쓰기 단위로 뒤에서부터 토큰을 하나씩 떼며 재검색**한다.
> - 예: `MEGAドン・キホーテ 上鶴間店` → 실패 → `MEGAドン・キホーテ`(지점명 `上鶴間店` 제거)로 재시도.
> - 이유: 지점 접미사(`~店`)까지 포함하면 그 지점을 콕 집은 글이 적어 note/naver에서 결과가 빈약함. 브랜드+지역 수준으로 넓히면 매칭이 잘 됨.
> - 규칙: 각 서비스 크롤 함수에서 `display_name.split()` 후, 전체 → 마지막 토큰 제거 → … 순으로 단계적 재시도. 첫 성공에서 중단. 최소 토큰 수(예: 1~2개) 아래로는 내려가지 않음(과도한 광검색 방지).
> - 적용 대상: 검색어 기반 서비스(**naver, note, ameblo**). site는 URL 기반이라 해당 없음.

- **서비스별 특이 사항**:
    - `site`: 대상에 `webSiteUri`가 없으면 크롤하지 않고 `skipped`(fail 기록). 실패 판정은 LLM CLI 결과가 `"STATUS: FAIL"`로 시작하는지로 판단.
    - `note`: Playwright 로그인 세션이 필요. 브라우저 미오픈 시 `POST /`는 **400**(선행조건) — `GET /open`으로 먼저 로그인. 관제탑은 400을 받으면 해당 단계를 중단.
    - `naver`: 별도 선행조건 없음.
- **부가 엔드포인트**: 각 서비스 `GET /status`(헬스), `siteService`는 `POST /restart`·`POST /gui-open`, `noteService`는 `GET /open`.

**Dynamic Site Service (`siteService.py`)**
- **Role**: 장소별 공식 웹사이트(`webSiteUri`)와 같이 구조가 고정되지 않은 사이트의 크롤링을 담당합니다.
- **Logic**: 직접 크롤링 코드를 실행하는 대신, 내부적으로 **`site-llm` (Gemini CLI)** 인스턴스를 관리합니다.
- **site-llm**: MCP(Playwright) 도구를 사용하여 실시간으로 사이트를 탐색(팝업 처리, 메뉴 이동 등)하고 본문 텍스트를 추출합니다.
- **Workflow**:
    1. `repo.py`를 통해 `webSiteUri`가 포함된 미작업 대상을 가져옵니다.
    2. `site-llm`에게 URL과 정적 가이드(Static Prompt)를 전달하여 실행합니다.
    3. `site-llm`으로부터 반환받은 텍스트를 `saveCrawlData`를 통해 DB에 저장합니다.

### `llm.py` (Analysis Service)
사용자의 제어에 따라 최종 데이터를 생성하는 서비스입니다.
- **Endpoint**: `POST /` `{"region": ...}` — 분석 대기 1건 처리(drain 계약).
- **Logic**: 
    - **검증을 통과한** 글만 취합해(`getCombinedRawData`, `confidence` 내림차순) LLM 분석을 수행합니다.
      소스별 confidence를 함께 표기해 `google_review`(정답 지문)가 최우선 가중되게 합니다.
    - **추출 대상**: `place_type`, `recommend_weather_type`, `recommend_season_type`, `recommend_trip_theme_type`, `price_type`, `summary`, `time` (7개)
    - **Single Processing**: 성능과 안정성을 위해 배치 처리 없이 한 번에 하나의 `place_id`씩 순차적으로 처리합니다.
    - **Prompt Strategy**: 알맞는 type 값이 없는 경우 억지로 값을 생성하지 않고 `null`을 반환하도록 설계합니다.
- **Trigger**: FastAPI 엔드포인트를 통해 사용자가 직접 호출합니다. (자동 실행 아님)
- **CLI 연동**: LLM CLI를 1회성(`<cli> -p "<프롬프트>"`)으로 실행해 분석합니다. 어떤 CLI를 쓸지는 `.env`의 `LLM_PROVIDER`(기본 `claude`)가 정하고, 호출 코드는 `llm_cli.py` 한 곳에 있습니다.

> ✅ **정합 완료**: `llm.py` 프롬프트가 7개 항목·대문자 enum(`place_type`/`price_type`)을 산출하고
> `_normalize` 가드로 정규화하며, `repo.saveFinalEnrichment`가 `place_type`/`price_type` 컬럼에 INSERT합니다.


### `google.py` (Populating Service) — source → google place
`source` 후보를 Google Places API로 조회하여 `google`을 채우는 FastAPI 서버입니다. 모든 DB 접근은 `repo.py`를 통합니다. (포트 8000)

> **역할 경계**: **Google API를 호출해 응답을 원본 그대로 적재하는 것까지**가 전부입니다.
> - 장소를 **거르지 않습니다** — 유명도 판정도, `google-discard` 기록도 하지 않습니다. (전부 `validate.py`)
> - 판정용 **파생값을 만들지 않습니다** — `addressComponents`는 가중치 없이 원본 JSON으로 저장하고,
>   지역 토큰 가중치는 `validate.py`의 `area_tokens()`가 매깁니다.
> - 유일한 판단은 **이름 매칭**(`name_matches`)인데, 이는 검증이 아니라 *"조회 결과가 그 후보가 맞는가"* 를
>   사람에게 물을지 정하는 적재 분기입니다(불일치 → `-user`).
>
> **왜**: 임계·가중치는 계속 튜닝해야 하는 값이라, 적재 시점에 굳히면 튜닝마다 전량 재적재가 필요해집니다.

- **적재 시 호출하는 Google API** (place 1건당 총 4회):
    - Place Details 1회 — `_DETAIL_FIELDS`(기본 필드 + `nationalPhoneNumber`, `editorialSummary`, `reviews`, `userRatingCount`)
    - 이름/주소 3회 — `languageCode`를 `ko`/`en`/`ja`로 바꿔 `displayName.text` + `addressComponents`
    - → 검증에 필요한 재료를 이때 다 받아두므로 **validate 단계에서 추가 API 호출이 없습니다.**
    - `searchNearby`는 후보 발견용이라 lean FieldMask(리뷰·전화 없음). 그래서 **1건으로 확정된 뒤 Details를 다시 조회**해 적재합니다.
- **Endpoints**:
    - `GET /status` — 적재 진행 상황
    - `POST /google` — 미처리 후보 1건 적재. **`google_id` 있으면 Place Details 직접 조회 → 이름 일치 시 저장(`success`)·불일치 시 `-user`(`ambiguous`)**. `google_id` 없으면 좌표로 `searchNearby` → **1건이면 저장**(`success`), **0/2건 이상이면 후보 반환** 후 `-user`(`ambiguous`)
    - `PUT /google/{source_id}` — 사용자가 고른 place 데이터로 수동 저장(+`-user`에서 제거)
    - `POST /google/skip/{source_id}` — 후보 skip 등록
    - `GET /google/user` — **사용자 판단 대기(-user) 목록 조회**. 배치를 넘겼거나 새로고침해도 밀린 수동 선택건을 다시 불러옴 (`results` JSON을 `places`로 파싱해 반환)
- **두 판단 테이블 처리 정리**: `-skip`은 사용자가 명시적으로 `POST /google/skip`으로 등록. `-user`는 `POST /google`(애매)에서 **자동 등록**되고 `PUT`(선택 완료)에서 **자동 제거**되며, 밀린 목록은 `GET /google/user`로 조회.
- **Human-in-the-loop**: 애매한 매칭은 프론트에서 후보를 보고 직접 선택.
- **조회 분기(google_id 우선 → 좌표)**:
    - `google_id` 있음 → **Place Details 단건 직접 조회** 후 **source `name` ↔ 조회 `name_ko` 비교**(`name_matches`: 공백/기호 제거·소문자화 후 완전일치 또는 포함). 일치 저장, 불일치 `-user`.
    - `google_id` 없음 + 좌표 있음 → `searchNearby`.
    - **둘 다 없는 후보는 `findNextSource`가 조회 단계에서 아예 제외**하므로 적재 대상이 아니며, `POST /google`에 도달하면 정합성 오류로 **422 에러**(안전장치).
    - ⚠️ **google_id 만료는 미고려**(todo). 이름 기반 `searchText`도 TBD.
    - ⚠️ **이름 매칭 기준 재설계 예정**(todo): 현재 `name_ko` 하나로만 비교합니다. 어느 언어/퍼지 기준을 쓸지 미정.

### `validate.py` (Validation Service) — crawl → 검증
크롤 결과가 그 장소가 맞는지 `google` 앵커로 다층 검증하고, **유명도 점수로 place 통과/버림을 판정**합니다. (포트 8109)
- **Endpoint**: `POST /` `{"region": ...}` — 검증 대기 1건 처리(drain 계약: 대상 없으면 `status: done`). `GET /status`는 현재 튜닝값 노출.
- **버림·유명도 판정·검증 가중치를 전부 소유**합니다. 파이프라인에서 장소를 버리는 유일한 지점입니다.
- **상세 설계·신호·튜닝값은 [validate.md](validate.md) 참고.**

### `crawl.py` (Control Tower / Dashboard) — google place → crawling
크롤링 단계의 관제탑 겸 대시보드 FastAPI 서버입니다. (구 `main.py`, 포트 8102) **사용자가 직접 붙어(human-in-the-loop) 배치 단위로 진행**합니다. 자체 DB 접근 없이 모든 상태는 `repo.getCrawlStatus` 경유.

- **Endpoints (크롤/분석 분리)**:
    - `GET /status/{region}` — **진행도 조회 전용(읽기만, 크롤을 하지 않음)**. 상세 지표 반환 (아래).
    - `POST /crawl/{region}?batch=&retry=&sites=` — **크롤링 단계만** 백그라운드 시작. `sites`(콤마 구분, 예: `naver,note`)로 **돌릴 서비스 선택**(생략 시 `crawl-site` 전체). 선택된 서비스들을 **병렬**로 각자 소진(또는 `batch`건)까지 호출하며 `retry`를 전달.
    - `POST /validate/{region}?batch=` — **검증 단계만** 백그라운드 시작. `validate.py`를 소진(또는 `batch`건)까지 호출.
    - `POST /analyze/{region}?batch=` — **분석 단계만** 백그라운드 시작. `llm.py`를 소진(또는 `batch`건)까지 호출.
    - `GET /services` — 각 크롤링 서비스의 `/status`를 관제탑이 대신 핑해 up/down을 종합(대시보드용). 대상 목록은 `crawl-site` 기준.
    - `POST /gui/{site_name}?on=` — 브라우저 서비스(site/note/ameblo)의 GUI 모드 토글 프록시. front는 CORS 때문에 개별 서비스에 직접 못 붙으므로 관제탑이 대신 그 서비스의 `POST /restart?gui=`를 호출.
    - 모든 단계는 비동기(BackgroundTask). **상호 배제 없음** — 크롤/검증/분석 동시 실행을 허용하며, 어떤 조합을 돌릴지는 실행하는 사용자가 판단합니다.

> **크롤링 병렬 실행 (구현됨)**: `run_crawl`은 선택된(기본 전체) 서비스를 **`asyncio.gather`로 병렬** 소진한다. `return_exceptions=True`라 한 서비스가 실패해도 나머지는 계속된다.
> - **어떤 place를 크롤할지는 각 서비스가 `findNextPlace`로 자율 선택**(관제탑은 place 지정 안 함). 서비스들이 같은 repo 함수·정렬(`ORDER BY g.id ASC`)을 쓰므로 조율 없이도 자연히 비슷한 순서로 진행된다. → 병렬화 범위는 **서비스 간**으로 한정, 각 서비스 내부의 "다음 1건씩"은 순차 유지(대상 중복 방지).
> - `sites` 미등록/포트 맵 누락 요청은 경고 후 제외. `note` 등 미기동 서비스는 호출 시 네트워크 에러로 스킵.
> - front(`front.html`) "크롤링 서비스 상태" 패널의 **체크박스로 서비스 선택**, `건수(batch)`로 서비스당 건수 지정 → `sites`/`batch` 파라미터로 전달.
- **`GET /status/{region}` 지표**:
    - place 단위: `total`(대상) / `not_started` / `in_progress` / `fully_crawled`
    - crawl-data 행 단위: `rows_total` / `rows_success`(status=TRUE) / `rows_fail`
    - 검증/분석: `ready`(분석 대기) / `analyzed`(crawl-result) / `verify_discarded`(검증에서 버려진 수)
    - 실행 상태: `running` / `phase`(idle | crawling:{sites}) / `services`(서비스별 진행 카운트)
- **재시도/실패 처리**: `retry`(총 시도 횟수)를 각 서비스에 전달하고, 서비스가 마지막 시도까지 실패하면 `status=false`로 DB 기록(관제탑은 status로 진행/종료만 판단).

### `front.html` (Unified Front)
`google.py`(적재)와 `crawl.py`(크롤링) 두 백엔드를 호출하는 단일 프론트입니다. Google 적재 패널 + 크롤링 패널로 구성됩니다.

---

## 4. Execution Workflow

**사용자가 `front.html`에 붙어 단계별(human-in-the-loop)로 진행합니다. `front.html`은 `google.py`(적재)와 `crawl.py`(크롤링)를 호출합니다. 한 번에 전체를 자동으로 돌리지 않습니다.**

0. **Google 적재** (`front.html` → `google.py`):
   - `source` 후보를 Google Places로 조회해 `google`을 채웁니다. **조회된 장소는 거르지 않고 전부 적재**합니다.
   - 애매한 매칭은 사용자가 프론트에서 후보를 보고 직접 선택(또는 skip)합니다.

1. **Interactive Crawling** (`front.html` → `crawl.py` → 서비스): `POST /crawl/{region}?batch=&retry=&sites=`
   - `crawl.py`가 크롤링 서비스(naver/tistory/note/ameblo/hatena/site)를 **배치 단위(예: 10개씩)** 로 **병렬** 호출합니다. (`retry`는 각 서비스에 전달)
   - 각 서비스는 `google`을 기준으로 각자 독립적으로 크롤링을 수행하고 `crawl-data`에 결과를 저장합니다. (실패도 fail로 기록 → 같은 대상 재선정 방지)
   - 사용자는 프론트에서 진행 상황을 **실시간 확인**합니다. (`GET /status/{region}`)

2. **검증 (Validation)** (`front.html` → `crawl.py` → `validate.py`): `POST /validate/{region}?batch=`
   - 전 사이트 크롤 시도가 끝난 place를 대상으로, 크롤 결과가 그 장소가 맞는지 Google 앵커로 **다층 검증**(전화·역/랜드마크·지역토큰·리뷰 키워드, 옵션: 임베딩 유사도·LLM 판정)하고 사이트별 **유력 글만** 남깁니다.
   - **유명도 점수 2종**(`score`, `score_top3`)을 산출해 `google`에 기록하고, 하한 미달이면 place를 버립니다(`google-discard`, `low_score`).
   - **파이프라인에서 장소를 버리는 유일한 지점입니다.** 상세 설계·튜닝값은 [validate.md](validate.md) 참고.

3. **Analysis Trigger** (`front.html` → `crawl.py`): `POST /analyze/{region}?batch=`
   - 크롤·검증과 분리된 별도 트리거. `crawl.py`가 `llm.py`를 배치 단위로 호출합니다. (llm.py 직접 호출도 가능)

4. **Data Aggregation & LLM**:
   - `llm.py`는 **검증 통과 글만** `confidence` 내림차순으로 결합해 LLM 분석을 진행합니다.

5. **Final Storage**:
   - 분석 결과가 최종 테이블 `crawl-result`에 저장됩니다. 이때 `google`의 유명도 점수도 함께 복사됩니다(추천 정렬용).
