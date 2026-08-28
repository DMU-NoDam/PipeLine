# nearby — 도쿄 장소 탐색 프로젝트

## 1. 개요

입력받은 **도쿄 테두리 좌표(bounding box)** 영역을 **정사각형 격자**로 분할하고,
각 격자 중심점을 기준으로 Google Places **Nearby Search (New)** 를 호출해
도쿄 관광 명소를 수집한다. 어떤 좌표를 이미 탐색했는지 DB에 기록해
중단 후 재개(resume)와 중복 호출 방지를 지원한다.

- 스캔 범위: **도쿄도 본토(23구 + 다마), 섬 제외** — 입력 폴리곤 내부만
- 방식: 다단계 스캔. **본 문서는 1차만 확정**, 2·3차는 이후 결정.

---

## 2. 입력 / 출력

### 입력
| 값 | 설명 |
|---|---|
| 도쿄 경계 | **GeoJSON Polygon** (좌표 배열, [lng, lat] 순서) |
| Google API Key | Places API (New) 사용 키 |
| 격자 크기 | 정사각형 한 변 길이 (예: 1차 2km) |

입력 형태 예: `{ "type": "polygon", "coords": [[139.6, 35.5], [139.9, 35.5], ...] }`

**경계 데이터 소싱**: OpenStreetMap의 도쿄도(東京都) relation을 GeoJSON으로 추출
(polygons.openstreetmap.fr 또는 Overpass API). 멀티폴리곤으로 나오면
**면적 최대 폴리곤(본토)만** 취해 섬을 제외한다.

### 출력 (장소 1건)
| 필드 | 설명 |
|---|---|
| place name | 장소명 (`displayName.text`) |
| google id | Google Place ID (`id`) — 고유 식별자 |
| y (lat) | 위도 (`location.latitude`) |
| x (lng) | 경도 (`location.longitude`) |

---

## 3. 처리 방식

### 3.1 격자 ↔ 원 관계
- 검색 단위는 **원**(중심 좌표 + 반경). 격자는 **원의 중심점 배치 패턴**이다.
- 정사각형 셀 한 변 `s`를 덮으려면 반경 `r ≥ 0.707 · s` (셀 대각선의 절반).
  - 셀 2km → 반경 ≈ 1.4km / 셀 1km → 반경 ≈ 0.7km
- 폴리곤의 bounding box를 계산해 격자로 채운 뒤, **각 격자 중심점이
  폴리곤 내부인지 point-in-polygon 판정** → 내부 셀만 스캔(밖은 스킵).
  이로써 바다·인접 현 셀의 낭비 호출을 제거한다.
- 인접 원끼리 겹침 → 같은 장소 중복 수집 → `google id`로 dedup.

### 3.2 1차 스캔 규칙 (확정)
- **Nearby Search (New)** 사용.
- 셀당 **최대 20개** (`maxResultCount: 20`). **페이지네이션 없음** = 셀당 20개가 끝.
- **모든 type 적용**: `includedTypes`에 대상 type을 모두 넣어 **한 호출로** 스캔 (셀당 1콜).
- `rankPreference` 생략 → POPULARITY(인기순) 기본.
- **포화 처리 없음**: 결과가 20개 꽉 차도 자동 세분화하지 않음. bbox를 격자로 한 번 훑고 종료.

### 3.3 2·3차 (미확정, 이후 결정)
후보 중 택일 예정:
- (a) type별 분리 검색
- (b) 범위 좁혀 재스캔 (작은 격자)
- (c) Legacy API pagetoken으로 셀당 60개

---

## 4. API 명세 (Nearby Search New)

```
POST https://places.googleapis.com/v1/places:searchNearby
```

헤더
```
Content-Type: application/json
X-Goog-Api-Key: {API_KEY}
X-Goog-FieldMask: places.id,places.displayName,places.location
```

바디 (셀 1개, 모든 type 적용)
```json
{
  "includedTypes": ["tourist_attraction", "museum", "park", "art_gallery", "zoo", "aquarium", "amusement_park"],
  "maxResultCount": 20,
  "locationRestriction": {
    "circle": {
      "center": { "latitude": 35.6812, "longitude": 139.7671 },
      "radius": 1414.0
    }
  },
  "languageCode": "ko",
  "regionCode": "JP"
}
```

응답에서 사용하는 필드
- `places[].id` → google id
- `places[].displayName.text` → place name
- `places[].location.latitude` / `.longitude` → y / x

---

## 5. DB 설계

두 테이블을 분리하고 **FK는 두지 않는다**.

### 5.1 places — 수집된 장소
| 컬럼 | 타입 | 설명 |
|---|---|---|
| id | INTEGER PK | 내부 식별자 |
| google_place_id | TEXT UNIQUE | Google Place ID (dedup 키) |
| name | TEXT | 장소명 |
| lat | REAL | 위도 (y) |
| lng | REAL | 경도 (x) |

- `google_place_id`에 UNIQUE → 겹치는 원에서 같은 장소가 여러 번 나와도 1건. UPSERT 저장.

### 5.2 scanned_cells — 탐색한 좌표 기록
| 컬럼 | 타입 | 설명 |
|---|---|---|
| id | INTEGER PK | 내부 식별자 |
| center_lat | REAL | 스캔한 원 중심 위도 |
| center_lng | REAL | 스캔한 원 중심 경도 |
| radius_m | REAL | 스캔 반경(m) |
| level | INTEGER | 스캔 차수 (1 = 1차, 2 = 2차 …) |
| result_count | INTEGER | 반환된 장소 수 |
| status | TEXT | ok / zero_results / error |
| scanned_at | TIMESTAMP | 스캔 시각 |

- 재개: 시작 시 이 테이블을 읽어 이미 스캔한 (center, level)은 스킵.
- 에러 재시도: `status = error` 셀만 재시도.
- 두 테이블 간 FK 없음 — 조인 필요 시 애플리케이션 레벨에서 처리.

---

## 6. 처리 흐름 (1차)

```
1. 입력: 도쿄 경계 폴리곤(GeoJSON), API key, 격자 크기
2. 폴리곤 bbox 계산 → 격자 중심점 리스트 생성 (반경 = 0.707 × 격자크기)
3. 각 중심점 point-in-polygon 판정 → 폴리곤 내부 셀만 남김
4. scanned_cells(level=1) 조회 → 이미 완료된 중심점 제외
5. 각 중심점에 대해:
     a. Nearby Search (New) POST 호출 (모든 type)
     b. 응답 파싱 → places UPSERT (google_place_id 기준 dedup)
     c. scanned_cells INSERT (level=1, result_count, status)
     d. QPS 제한 준수 (호출 간 delay)
6. 종료 (포화 처리 없음)
```

---

## 7. 이후 고려사항

- **2·3차 방식 확정**: type별 분리 / 범위 축소 / Legacy pagetoken 중 택일.
- **type 목록 확정**: 어떤 관광 type을 `includedTypes`에 포함할지.
- **비용 상한**: 호출 수 × New API 필드 티어 단가. 실제 단가는 Google pricing 재확인.
- **Rate limit**: 429/5xx backoff, 호출 간 delay.
- **Google ToS 캐싱 정책**: Place ID 외 필드의 DB 영구 저장 가능 여부 확인.
- **언어**: `languageCode`(ko/ja/en)에 따라 name이 달라짐. 저장 기준 결정.
- **폴리곤/판정 구현**: Python이면 `shapely` (`shape()`로 GeoJSON 로드,
  `polygon.contains(point)`로 판정) 권장.
- **경계 데이터 정확도**: OSM 도쿄도 경계의 상세도/최신성 확인. 멀티폴리곤 처리(본토만) 필요.
