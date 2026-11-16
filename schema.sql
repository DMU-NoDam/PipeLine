CREATE DATABASE IF NOT EXISTS `NoDam_crawl`
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE NoDam_crawl;

-- ---------------------------------------------------------------------
-- 0. crawl-site : 크롤링 서비스 마스터 (정적, 지역 무관 → region 컬럼 없음 / 1회만)
--    행 수 = 분석 완료 판정 분모. 실동작 서비스와 반드시 일치.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `crawl-site` (
    name VARCHAR(50) NOT NULL,
    lang VARCHAR(10),                 -- 크롤 검색/검증 언어(ko/ja/en). 단일 출처. NULL=ko
    PRIMARY KEY (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO `crawl-site` (name, lang) VALUES
  ('naver', 'ko'), ('tistory', 'ko'), ('note', 'ja'), ('ameblo', 'ja'), ('hatena', 'ja'), ('site', 'en');

-- ---------------------------------------------------------------------
-- 1. source : 크롤링 대상 후보 (최상류, 장소명 + google_id/좌표)
--    조회 조건: google_id 또는 (lat AND lon) 필요 (둘 다 없으면 제외)
--    UNIQUE(region, google_id) → 지역별 중복 방지 + nearby.py UPSERT 근거
--    (MySQL은 UNIQUE라도 NULL 다중 허용 → 좌표-only 후보와 공존)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `source` (
    id        BIGINT NOT NULL AUTO_INCREMENT,
    region    VARCHAR(50) NOT NULL,
    name      VARCHAR(255) NOT NULL,
    google_id VARCHAR(255),
    lat       DOUBLE,
    lon       DOUBLE,
    PRIMARY KEY (id),
    UNIQUE KEY uq_src_region_google (region, google_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 1-b. google-source / back-source : source 행의 **출처 마커** (source_id FK만)
--    source는 단일 테이블로 전 데이터·id·UNIQUE(region,google_id)를 그대로 유지한다(findNextSource/from_id 무영향).
--    출처 구분은 이 마커 테이블 멤버십으로 한다:
--      - google-source : nearby.py 격자 스캔에서 유입된 source
--      - back-source   : 앱(back)이 만든 place에서 유입된 source
--                        스키마 분리 후 자동 편입(ingestBackSource)은 제거됨 → 수동 등록
--    한 source가 양쪽 출처면 두 마커를 모두 가질 수 있다(중복 데이터 추적 용이).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `google-source` (
    source_id BIGINT NOT NULL,             -- source.id 참조 (스캔 출처)
    PRIMARY KEY (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `back-source` (
    source_id BIGINT NOT NULL,             -- source.id 참조 (back 앱 출처)
    PRIMARY KEY (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 2. google : Google Places 보강 데이터 (크롤링 기준 테이블)
--    from_id → source.id (연결 존재 = 처리 완료 표시)
--    UNIQUE(region, google_id) → 지역별 중복 적재 방지 + UPSERT 근거
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `google` (
    id               BIGINT NOT NULL AUTO_INCREMENT,
    region           VARCHAR(50) NOT NULL,
    google_id        VARCHAR(255) NOT NULL,
    name_ko          VARCHAR(255) NOT NULL,        -- displayName(languageCode=ko)
    name_en          VARCHAR(255) NOT NULL,        -- displayName(languageCode=en)
    name_jp          VARCHAR(255) NOT NULL,        -- displayName(languageCode=ja)
    formattedAddress VARCHAR(500) NOT NULL,
    rating           FLOAT NOT NULL,
    user_rating_count INT,                          -- userRatingCount (총 평점 수 = 유명도 신호)
    -- 통합 유명도 점수 2종 (validate에서 산출, 추천 정렬/버림 기준). 둘 다 사이트 수 독립.
    score            DOUBLE,                         -- 방법7(대표): 10r + 15log(1+urc) + 8·K + 0.15·(통과 conf 합)  (K=통과 사이트 수)
    score_top3       DOUBLE,                         -- 방법4: 10r + 15log(1+urc) + 0.4·(블로그 상위3 conf 합)
    googleMapUri     VARCHAR(500) NOT NULL,
    webSiteUri       VARCHAR(500),
    priceLevel       VARCHAR(30),
    startPrice       INT,
    endPrice         INT,
    parking          BOOLEAN,
    -- Google API 응답 원본(적재 시 Place Details 1회 호출로 함께 저장). validate가 앵커로 소비한다.
    -- 가공/가중치 없이 원본 그대로 담는다 — 검증 파라미터가 바뀌어도 재적재가 필요 없게.
    phone              VARCHAR(50),                 -- nationalPhoneNumber
    editorial_summary  TEXT,                        -- editorialSummary.text (Google 장소 설명)
    reviews            LONGTEXT,                    -- reviews 원본 JSON
    address_components TEXT,                        -- addressComponents 원본 JSON {"ko":[...],"ja":[...],"en":[...]}
    types              TEXT,                        -- types 원본 JSON 배열 ["coffee_shop","cafe",...]. 매핑/가공 없이 그대로.
                                                    -- LLM place_type 판정의 힌트로만 소비(정답은 LLM). 적재 전 데이터는 NULL.
    google_lat       DOUBLE NOT NULL,
    google_lon       DOUBLE NOT NULL,
    from_id          BIGINT,                       -- source.id 참조
    PRIMARY KEY (id),
    UNIQUE KEY uq_google_region_id (region, google_id),  -- region 조회는 이 키의 왼쪽 접두로 커버
    KEY idx_google_from (from_id)                   -- findNextSource/findNextPlace의 from_id 조인용
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 2-b. google-discard : 검증 단계에서 버린 대상 격리 (validate.md §4)
--     버림 판단은 validate.py만 한다(google.py는 적재만 하고 거르지 않음) → stage는 사실상 verify.
--     reason 통계가 임계 튜닝 근거.
--     식별자는 google_id 하나다. region은 두지 않는다 — google을 조인하면 얻어지고
--     google.UNIQUE(region, google_id)가 인덱스 seek을 보장한다.
--     적재(findNextSource)는 이 테이블을 보지 않는다: discard는 google 적재 이후 단계에서만 생기므로
--     이미 `google.from_id IS NULL` 조건에서 걸러진다.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `google-discard` (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    google_id  VARCHAR(255),
    stage      VARCHAR(30) NOT NULL,               -- verify (validate.py)
    reason     VARCHAR(50) NOT NULL,               -- low_score
    detail     TEXT,                               -- 참조/메모(JSON 등)
    time       DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_discard_google (google_id)             -- google 조인 키(구 idx_discard_source 대체)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 3. google-open : 요일별 영업시간 (분 단위) — 대체키(surrogate) PK
--    한 장소에 요일·시간대(브레이크타임) 다중 행이 정상이므로, 자체 AUTO_INCREMENT id를
--    PK로 두고 google.id 참조(place_id)에는 일반 인덱스만 건다. (UNIQUE 아님)
--    유일성은 google 테이블의 UNIQUE(region, google_id)가 이미 보장하므로 불필요.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `google-open` (
    id        BIGINT NOT NULL AUTO_INCREMENT,       -- 자체 대체키(PK)
    place_id  BIGINT NOT NULL,                       -- google.id 참조 (기존 id 역할)
    region    VARCHAR(50) NOT NULL,
    day       INT NOT NULL,                          -- Google 요일값 그대로: 0=일 … 6=토
    `open`     INT,                                   -- 개점(분). NULL = 알 수 없음
    `close`    INT,                                   -- 폐점(분). NULL = 알 수 없음
    PRIMARY KEY (id),
    KEY idx_google_open_place (place_id)              -- 조회/조인용. UNIQUE 아님(장소당 다중 행)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 4. crawl-data : 사이트별 크롤링 원본/상태 — 복합 PK (id, site_name)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `crawl-data` (
    id        BIGINT NOT NULL,                     -- google.id 참조
    region    VARCHAR(50) NOT NULL,
    site_name VARCHAR(50) NOT NULL,                -- crawl-site.name 참조
    status    BOOLEAN NOT NULL,
    raw_data  LONGTEXT NOT NULL,
    PRIMARY KEY (id, site_name),
    KEY idx_cdata_region (region)                    -- region 단위 집계/조회용
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 4-b. crawl-validate : 검증(validate.py) 결과 — 사이트별 (validate.md §5.2/§5.3)
--     crawl-data를 검증해 "유력 글만" 남긴 결과. place당 사이트별 1행.
--     verified 행만 llm이 통합에 사용. 이 테이블 존재 = 그 place는 검증 완료(재검증 안 함).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `crawl-validate` (
    id         BIGINT NOT NULL AUTO_INCREMENT,
    region     VARCHAR(50) NOT NULL,
    place_id   BIGINT NOT NULL,                     -- google.id 참조
    site_name  VARCHAR(50) NOT NULL,
    verified   BOOLEAN NOT NULL,
    confidence INT NOT NULL DEFAULT 0,
    raw_data   LONGTEXT,                            -- 검증 통과(유력) 글만
    time       DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_validate_place (place_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 5. crawl-result : LLM 분석 최종 결과 (구 crawl-{region})
-- ---------------------------------------------------------------------
-- 값은 실서비스 place enum과 동일하게 대문자로 저장(LLM이 직접 대문자 출력) → export는 그대로 복사.
--   place_type: RESTAURANT/CAFE/SIGHT/SHOP/HOTEL (AIRPORT는 개발자 수동, LLM 제외)
--   price_type: CHEEP/NORMAL/LUXURY,  weather: SUNNY/RAINY/SNOWY
--   season: SPRING/SUMMER/FALL/WINTER,  theme: FOOD/HEALING/LANDMARK
CREATE TABLE IF NOT EXISTS `crawl-result` (
    source_id                 BIGINT NOT NULL,     -- google.id 참조
    region                    VARCHAR(50) NOT NULL,
    place_type                VARCHAR(25),          -- PlaceType (AIRPORT 제외)
    recommend_weather_type    VARCHAR(25),          -- WeatherType
    recommend_season_type     VARCHAR(25),          -- SeasonType
    recommend_trip_theme_type VARCHAR(25),          -- TripThemeType
    price_type                VARCHAR(20),          -- PriceType (구 price_level, 한글→대문자 enum)
    summary                   VARCHAR(500),
    time                      INT,
    PRIMARY KEY (source_id),
    KEY idx_cresult_region (region)                  -- region 단위 집계용
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 6. 사용자 판단 테이블 (id = source.id 참조)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `google-skip` (
    id     BIGINT NOT NULL,
    region VARCHAR(50) NOT NULL,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `google-user` (
    id          BIGINT NOT NULL,
    region      VARCHAR(50) NOT NULL,
    found_count INT NOT NULL,
    results     JSON,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Place ID 만료: Place Details가 404 + "no longer valid"로 응답한 후보 (사람 판단이 아니라 자동 기록)
-- findNextSource가 제외한다. 이후 셀 재스캔으로 새 ID를 받는 근거 목록 (scan-todo.md)
CREATE TABLE IF NOT EXISTS `google-expired` (
    id          BIGINT NOT NULL,                  -- source.id
    region      VARCHAR(50) NOT NULL,
    google_id   VARCHAR(255),                     -- 만료된 Place ID
    message     VARCHAR(500),                     -- 응답 본문 error.message
    expired_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------------
-- 7. scanned_cells : nearby.py 격자 스캔 재개 기록 (seed(nearby.py) 실행 시 사용)
--    repo.py는 더 이상 자동 생성하지 않음 → 이 스크립트로 반드시 생성해 둬야 함
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `scanned_cells` (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    region       VARCHAR(50) NOT NULL,
    center_lat   DOUBLE,
    center_lng   DOUBLE,
    radius_m     DOUBLE,
    level        INT,
    result_count INT,
    status       VARCHAR(32),                      -- ok / zero_results / error
    scanned_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    KEY idx_scan_region_level (region, level)        -- loadScannedCenters(재개) 조회용
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
