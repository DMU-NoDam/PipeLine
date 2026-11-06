# 크롤 산출물 dump 와 back 적재 (수동)

크롤 DB 는 `NoDam_crawl`, back DB 는 `NoDam` 으로 분리돼 있습니다.
```
파이프라인 실행  →  단계마다 dump  →  최종 dump 의 INSERT 를 back/insert_places.sql 에 붙여넣기  →  실행
```

| # | 실행 | 새로 채워지는 테이블 | dump 파일 |
|---|---|---|---|
| 0 | `nearby.py` 격자 스캔 | `source` `google-source` `google-skip` `google-user` · `scanned_cells` | `NoDam_source_*` · `NoDam_scan_*` |
| 1 | `google.py` | `google` `google-open` `google-discard` | `NoDam_google_*` |
| 2 | `POST /crawl/{region}` | `crawl-data` | `NoDam_crawl-data_*` |
| 3 | `POST /validate/{region}` | `crawl-validate` `google-discard`, `google` 갱신 | `NoDam_validate_*` |
| 4 | `POST /analyze/{region}` | `crawl-result` | `NoDam_analyze_*` |
| → | back 적재 (§2) | back 의 `place` `place-open` | `crawl_result_*` |

`place` / `place-open` 은 back 소유라 크롤 DB 에 아예 없습니다. 크롤이 넘기는 것은 마지막 줄의 crawl 테이블 셋뿐입니다.

---

## 1. dump

공통 옵션은 한 번만 잡아두고 씁니다.

```bash
DUMP="docker exec mysql mysqldump -uroot -proot --no-tablespaces \
  --set-gtid-purged=OFF --default-character-set=utf8mb4"
```

| | |
|---|---|
| `--complete-insert` | 컬럼명을 명시해 컬럼 순서가 바뀌어도 안 깨집니다. 단계 dump 와 적재용 dump 에 붙입니다 |
| `--replace` **금지** | `REPLACE INTO` 는 DELETE + INSERT 입니다. 크롤 DB 로 복원하면 대상이 비어 있지 않은 한 id 가 새로 채번되고, back 으로 넣으면 `place.id` 가 바뀝니다. `place_plan.place_id` 에는 FK 가 없어 참조가 **에러 없이** 끊깁니다 |

### 1-1. 단계별 보관용

단계마다 **새로 채워지는 테이블만** 담습니다. 되돌릴 때는 단계 순서대로 넣습니다.

```bash
# 0. 시드
$DUMP --complete-insert NoDam_crawl source google-source google-skip google-user \
  > NoDam_source_{count}_$(date +%Y%m%d_%H%M).sql
$DUMP --complete-insert NoDam_crawl scanned_cells \
  > NoDam_scan_{count}_$(date +%Y%m%d_%H%M).sql

# 1. Google 적재
$DUMP --complete-insert NoDam_crawl google google-open google-discard \
  > NoDam_google_{count}_$(date +%Y%m%d_%H%M).sql

# 2. 크롤링
$DUMP --complete-insert NoDam_crawl crawl-data \
  > NoDam_crawl-data_{count}_$(date +%Y%m%d_%H%M).sql

# 3. 검증
$DUMP --complete-insert NoDam_crawl google crawl-validate google-discard \
  > NoDam_validate_{count}_$(date +%Y%m%d_%H%M).sql

# 4. 분석
$DUMP --complete-insert NoDam_crawl crawl-result \
  > NoDam_analyze_{count}_$(date +%Y%m%d_%H%M).sql
```

- `google-skip` / `google-user` 는 PK 가 `source.id` 인 사용자 판단 테이블이라 `source` 와 함께 복원해야 정합합니다.
- `scanned_cells` 는 격자 스캔 재개 기록이라 `source` 와 수명이 다릅니다. `source` 를 갈아엎어도 스캔 이력은 남기고 싶은 경우가 있어 따로 뺍니다.
- 1단계 시점의 `google.score` / `score_top3` 는 아직 `NULL` 입니다.
- `google-discard` 가 1단계가 아니라 3단계에 있는 이유는 `schema.sql:93` 대로 버림 판단을 `validate.py` 만 하기 때문입니다.

**`google` 은 1 · 3 · 적재용 세 파일에 모두 들어갑니다.** `validate.py:813` → `repo.py:497` 이 `UPDATE google SET score, score_top3` 를 하므로 검증 산출물이 `google` 에도 남습니다. 순서를 뒤집어 3단계 파일보다 1단계 파일을 나중에 복원하면 점수가 `NULL` 로 되돌아갑니다.

### 1-2. back 적재용

§2-4 의 staging 임시 테이블에 붙여넣을 파일입니다. 자기완결적이어야 하므로 1단계에서 이미 뽑은 `google` 을 다시 담습니다.

```bash
$DUMP --complete-insert NoDam_crawl google crawl-result google-open \
  > crawl_result_{count}_$(date +%Y%m%d_%H%M).sql
```

`google` dump 에 **`from_id` 가 반드시 포함**되어야 합니다. 빠지면 `place-open` 변환이 불가능합니다.

이 파일에서 **`INSERT INTO ...` 문장만** 복사해 `back/insert_places.sql` 의 붙여넣기 자리(§2-5)에 넣습니다. `DROP TABLE` / `CREATE TABLE` / `LOCK TABLES` / `/*!40000 ALTER TABLE ... */` 는 복사하지 않습니다 — 임시 테이블이 아니라 base 테이블을 대상으로 하기 때문입니다.

`google` 이 1MB 를 넘어 `INSERT` 가 둘로 쪼개집니다. 문장이 3개가 아니라 **4개**이므로 복사할 때 빠뜨리지 않도록 합니다.

### 1-3. 전체 백업

```bash
$DUMP --databases NoDam_crawl \
  > NoDam_crawl_backup_$(date +%Y%m%d_%H%M).sql

$DUMP --databases NoDam \
  > NoDam_backup_$(date +%Y%m%d_%H%M).sql
```

`--databases` 를 주면 `CREATE DATABASE` + `USE` 가 들어가 대상 스키마가 고정됩니다. 백업본에는 반드시 넣습니다.

---

## 2. `back/insert_places.sql`

```sql

-- | ------------------------- crawl data들 모두 여기에 ------------------------ |

CREATE TEMPORARY TABLE `google` (
  id                 BIGINT NOT NULL,
  region             VARCHAR(50)  NOT NULL,
  google_id          VARCHAR(255) NOT NULL,
  name_ko            VARCHAR(255) NOT NULL,
  name_en            VARCHAR(255) NOT NULL,
  name_jp            VARCHAR(255) NOT NULL,
  formattedAddress   VARCHAR(500) NOT NULL,
  rating             FLOAT NOT NULL,
  user_rating_count  INT,
  score              DOUBLE,
  score_top3         DOUBLE,
  googleMapUri       VARCHAR(500) NOT NULL,
  webSiteUri         VARCHAR(500),
  priceLevel         VARCHAR(30),
  startPrice         INT,
  endPrice           INT,
  parking            BOOLEAN,
  phone              VARCHAR(50),
  editorial_summary  TEXT,
  reviews            LONGTEXT,
  address_components TEXT,
  types              TEXT,
  google_lat         DOUBLE NOT NULL,
  google_lon         DOUBLE NOT NULL,
  from_id            BIGINT,
  PRIMARY KEY (id),
  KEY idx_google_gid (google_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TEMPORARY TABLE `crawl-result` (
  source_id                 BIGINT NOT NULL,
  region                    VARCHAR(50) NOT NULL,
  place_type                VARCHAR(25),
  recommend_weather_type    VARCHAR(25),
  recommend_season_type     VARCHAR(25),
  recommend_trip_theme_type VARCHAR(25),
  price_type                VARCHAR(20),
  summary                   VARCHAR(500),
  `time`                    INT,
  PRIMARY KEY (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TEMPORARY TABLE `google-open` (
  id       BIGINT NOT NULL,
  place_id BIGINT NOT NULL,
  region   VARCHAR(50) NOT NULL,
  day      INT NOT NULL,
  `open`   INT,
  `close`  INT,
  PRIMARY KEY (id),
  KEY idx_go_place (place_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- ===================== 여기에 dump 의 INSERT 문 붙여넣기 =====================

INSERT INTO `google` ...;
INSERT INTO `crawl-result` ...;
INSERT INTO `google-open` ...;

-- ===========================================================================

-- 사전 검증 : region code 오타. 0행이어야 정상. 있으면 아래 JOIN 에서 에러 없이 행이 빠집니다
SELECT DISTINCT r.region AS unknown_region
FROM `crawl-result` r
LEFT JOIN `region` reg ON reg.code = r.region
WHERE reg.id IS NULL;

-- place 적재. 신규는 auto increment, 기존은 google_id 로 매칭돼 id 를 유지한 채 갱신
INSERT INTO `place`
  (crawl_id, google_id, region_id, name, name_en, name_jp, address, lat, lon,
   place_type, price_type, recommend_weather_type, recommend_season_type,
   recommend_trip_theme_type, `time`, score, score_top3, summary,
   status, is_deleted, created_at, updated_at)
SELECT * FROM (
  SELECT g.from_id                   AS crawl_id,
         g.google_id                 AS google_id,
         reg.id                      AS region_id,
         g.name_ko                   AS name,
         g.name_en                   AS name_en,
         g.name_jp                   AS name_jp,
         g.formattedAddress          AS address,
         g.google_lat                AS lat,
         g.google_lon                AS lon,
         r.place_type                AS place_type,
         r.price_type                AS price_type,
         r.recommend_weather_type    AS recommend_weather_type,
         r.recommend_season_type     AS recommend_season_type,
         r.recommend_trip_theme_type AS recommend_trip_theme_type,
         r.`time`                    AS `time`,
         g.score                     AS score,
         g.score_top3                AS score_top3,
         r.summary                   AS summary,
         'CRAWLED'                   AS status,
         0                           AS is_deleted,
         NOW(6)                      AS created_at,
         NOW(6)                      AS updated_at
  FROM `crawl-result` r
  JOIN `google` g   ON g.id = r.source_id AND g.region = r.region
  JOIN `region` reg ON reg.code = r.region
) AS new
ON DUPLICATE KEY UPDATE
  crawl_id   = new.crawl_id,
  region_id  = new.region_id,
  name       = new.name,
  name_en    = new.name_en,
  name_jp    = new.name_jp,
  address    = new.address,
  lat        = new.lat,
  lon        = new.lon,
  score      = new.score,
  score_top3 = new.score_top3,
  place_type                = COALESCE(new.place_type,                place.place_type),
  price_type                = COALESCE(new.price_type,                place.price_type),
  recommend_weather_type    = COALESCE(new.recommend_weather_type,    place.recommend_weather_type),
  recommend_season_type     = COALESCE(new.recommend_season_type,     place.recommend_season_type),
  recommend_trip_theme_type = COALESCE(new.recommend_trip_theme_type, place.recommend_trip_theme_type),
  `time`     = COALESCE(new.`time`,  place.`time`),
  summary    = COALESCE(new.summary, place.summary),
  status     = 'CRAWLED',
  updated_at = NOW(6);

-- google-open.place_id 는 google.id 인데 place.crawl_id 는 source.id 라 google 을 한 번 거칩니다
INSERT INTO `place-open` (place_id, day, `open`, `close`)
SELECT p.id, o.day, o.`open`, o.`close`
FROM `google-open` o
JOIN `google` g ON g.id = o.place_id
JOIN `place`  p ON p.crawl_id = g.from_id;


-- ===================== 사후 검증 =====================

-- crawl_id 중복. UNIQUE 가 아니라 DB 가 막아주지 않음. 0행이어야 정상
SELECT crawl_id, COUNT(*) AS n FROM `place`
WHERE crawl_id IS NOT NULL GROUP BY crawl_id HAVING COUNT(*) > 1;

-- temporary table 삭제 (이게 왜 필요한 걸까? 왜 임시 table인데 왜 바로 안사라질까....?)
drop TEMPORARY table `google`;
drop TEMPORARY table `crawl-result`;
drop TEMPORARY table `google-open`;


-- | ------------------------- crawl data 끝 -------------------------------- |

```

---

## 3. back → back-source 편입

**미정.** 방법을 나중에 정합니다.

`ingestBackSource` 가 하던 일입니다. 앱이 만든 place(`status=CREATED`)를 크롤 대상 `source` 로 편입하고 `back-source` 에 출처 마커를 남깁니다. 이걸 안 하면 사용자가 앱에서 고른 미크롤 장소가 영영 크롤되지 않고 쌓이기만 합니다.

대상 조회는 `crawl_id` 덕분에 단일 조건으로 가능합니다. 기존에는 `source` / `back-source` 조인이 필요했습니다.

```sql
SELECT COUNT(*) FROM `NoDam`.`place`
WHERE crawl_id IS NULL AND status = 'CREATED' AND is_deleted = 0;
```

단 §2-0 대로 `insert_places.sql` 이 `place` 를 `TRUNCATE` 하므로, 이 파일을 돌릴 때마다 편입 대상이 사라집니다. 편입 절차를 정할 때 같이 풀어야 합니다.

---

## 4. 주의사항

### `COALESCE` 를 쓰는 이유

크롤이 판정을 못 해 NULL 을 뱉어도 기존 값을 잃지 않습니다. 크롤 품질이 오르면 채워지고, 퇴보해도 안전합니다.

`TRUNCATE` 후 전체 재구축에서는 대상이 항상 비어 있어 실제로 동작하지 않습니다. 적재만 따로 돌릴 때를 위한 장치입니다.

### region 경계 장소

`google` 은 `UNIQUE(region, google_id)` 라 지역이 다르면 같은 장소가 다른 `google.id` 로 두 번 들어갑니다. 반면 `place` 는 `google_id` 단독 UNIQUE 라 한 행입니다.

지금은 크롤 지역이 사실상 도쿄 하나라 안 드러나지만, 지역을 늘리면 `crawl_id` 가 두 값 사이를 오갑니다. `place` 를 `UNIQUE(region_id, google_id)` 로 바꿀지, "먼저 들어온 것을 고정" 할지 지역 확장 전에 정해야 합니다.
