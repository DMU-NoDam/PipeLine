"""
nearby.py — 도쿄 장소 탐색 (Google Places Nearby Search New)

전제:
  - MySQL은 사용자가 직접 띄움 (local:3306, root/root). 이 스크립트는 연결해 사용만 함.
  - 도쿄 경계는 GeoJSON 파일로 제공 (Polygon / MultiPolygon).
  - 1차 스캔: New API, 셀당 20개, 모든 type, 포화 처리 없음.

필요 패키지:
  pip install requests shapely mysql-connector-python

DB 접근은 모두 repo.py를 경유합니다(google.py 등 파이프라인과 동일). 직접 mysql.connector를 쓰지 않음.
"""

import os
import json
import time
import math

import requests
from shapely.geometry import shape, Point

# 모든 DB 접근은 repo.py를 통해서만 수행합니다. (repo import 시 .env도 로드됨)
import repo

# ============================================================
# 설정 변수 (여기만 바꾸면 됨)
# ============================================================

# --- DB 접속 ---
# DB 접속 정보(host/user/password/DB명)는 repo.py의 DB_CONFIG가 소유한다. 여기선 설정하지 않음.
REGION = os.getenv("REGION_CODE", "jp-tokyo")   # .env 공유 지역 코드. source/scanned_cells의 region 컬럼에 저장.

# --- Google Places API ---
API_KEY = os.getenv("GOOGLE_API_KEY", "")   # .env: google.py의 GOOGLE_API_KEY와 공유
NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"
# source는 id/name/좌표만 있으면 되므로 필드마스크는 최소로 유지 (google.py는 적재용이라 더 넓음)
FIELD_MASK = "places.id,places.displayName,places.location"
LANGUAGE_CODE = "ko"
REGION_CODE = "JP"
# 수집 범위(includedTypes)는 google.py의 searchNearby와 동일하게 맞춤 →
# seed되는 source가 파이프라인의 조회 대상 범위와 일치하도록.
INCLUDED_TYPES = [
    "art_gallery", "museum", "zoo", "park", "plaza", "garden", "tourist_attraction",
    "aquarium", "cafe", "restaurant", "bakery", "bar", "cafeteria", "pub",
    "bed_and_breakfast", "budget_japanese_inn", "campground", "camping_cabin",
    "cottage", "farmstay", "guest_house", "hostel", "hotel", "inn", "japanese_inn",
    "lodging", "motel", "private_guest_room", "resort_hotel", "market", "store",
    "supermarket", "ski_resort", "fishing_pond", "golf_course", "airport",
]
MAX_RESULT_COUNT = 20        # New Nearby 하드캡 (변경 불가, 페이지네이션 없음)

# --- 격자 ---
GEOJSON_PATH = os.getenv("GEOJSON_PATH", "japan_prefectures.geojson")   # 일본 47 도도부현 전체 (FeatureCollection)
# ★사용자 입력★ 스캔할 도도부현 key(.env: PREFECTURE_KEY) = 파일의 properties.nam 값 그대로 (지역 목록: geojson.md)
# 대소문자는 무시. region(DB 컬럼, 예 jp-tokyo)과는 별개 — 여긴 '어느 경계를 훑을지'만 결정.
PREFECTURE_KEY = os.getenv("PREFECTURE_KEY", "Tokyo To")
# 현재 허용 지역: 도쿄만. 다른 지역을 열려면 여기에 key를 추가한다.
ALLOWED_KEYS = {"Tokyo To"}
CELL_SIZE_M = 2000.0             # 정사각형 셀 한 변 길이(m). 1차 = 2km
SCAN_LEVEL = 1                   # scanned_cells.level 에 기록할 차수
COORD_PRECISION = 6              # 중심점 좌표 반올림 자릿수 (중복/재개 판정용)

# --- 호출 제어 ---
REQUEST_DELAY_SEC = 0.1      # 호출 간 최소 대기 (QPS 보호)
MAX_RETRIES = 3              # 429/5xx 재시도 횟수
RETRY_BACKOFF_SEC = 2.0      # 재시도 백오프 기준 (지수)

# ============================================================
# 지오메트리 유틸
# ============================================================

EARTH_R = 6371000.0  # m


def load_boundary(path, key):
    """일본 도도부현 GeoJSON(FeatureCollection)에서 key(properties.nam, 대소문자 무시)에
       해당하는 도도부현 하나를 골라 본토(면적 최대) 폴리곤을 반환한다 (섬 제외).

       현재는 ALLOWED_KEYS에 있는 지역만 허용하며, 그 외 key는 에러로 막는다(도쿄만 개방)."""
    norm = key.strip().casefold()

    # 허용 지역 게이트 (도쿄만)
    allowed_norm = {k.strip().casefold() for k in ALLOWED_KEYS}
    if norm not in allowed_norm:
        raise ValueError(
            f"'{key}'는 현재 허용되지 않는 지역입니다. 허용: {sorted(ALLOWED_KEYS)} "
            f"(전체 지역 목록/입력값은 geojson.md 참고, ALLOWED_KEYS에 추가하면 개방)"
        )

    with open(path, "r", encoding="utf-8") as f:
        gj = json.load(f)
    if gj.get("type") != "FeatureCollection":
        raise ValueError(f"{path}는 FeatureCollection이어야 합니다 (도도부현 묶음).")

    # key(properties.nam)로 해당 도도부현 feature 찾기
    matched = None
    for feat in gj["features"]:
        nam = str((feat.get("properties") or {}).get("nam", "")).strip().casefold()
        if nam == norm:
            matched = feat
            break
    if matched is None:
        raise ValueError(f"key '{key}'에 해당하는 도도부현을 찾지 못했습니다 (properties.nam 기준, 목록: geojson.md).")

    geom = shape(matched["geometry"])
    # MultiPolygon 이면 면적 최대 폴리곤(본토)만
    if geom.geom_type == "MultiPolygon":
        geom = max(geom.geoms, key=lambda g: g.area)
    return geom


def meters_to_deg_lat(m):
    return m / 111320.0


def meters_to_deg_lng(m, lat):
    return m / (111320.0 * math.cos(math.radians(lat)))


def generate_grid_centers(polygon, cell_size_m):
    """폴리곤 bbox를 격자로 채우고, 중심점이 폴리곤 내부인 셀만 반환.
       반환: [(lat, lng), ...]"""
    min_lng, min_lat, max_lng, max_lat = polygon.bounds
    centers = []

    dlat = meters_to_deg_lat(cell_size_m)
    lat = min_lat + dlat / 2.0
    while lat < max_lat + dlat / 2.0:
        dlng = meters_to_deg_lng(cell_size_m, lat)
        lng = min_lng + dlng / 2.0
        while lng < max_lng + dlng / 2.0:
            if polygon.contains(Point(lng, lat)):
                centers.append((round(lat, COORD_PRECISION),
                                round(lng, COORD_PRECISION)))
            lng += dlng
        lat += dlat
    return centers


def search_radius_m(cell_size_m):
    """정사각형 셀을 덮는 원 반경 = 대각선 절반 = 0.7071 * s."""
    return cell_size_m * math.sqrt(2) / 2.0


# ============================================================
# DB — 모든 접근은 repo.py 경유 (테이블은 schema.sql로 이미 생성돼 있다고 가정)
#   repo.loadScannedCenters()  : 재개용 완료 셀 목록
#   repo.upsertSourcePlaces()  : source UPSERT
#   repo.recordScannedCell()   : scanned_cells 기록
# ============================================================


# ============================================================
# API 호출
# ============================================================

def nearby_search(lat, lng, radius_m):
    """한 셀 조회 → (places_rows, status)
       places_rows: [(google_place_id, name, lat, lng), ...]"""
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": API_KEY,
        "X-Goog-FieldMask": FIELD_MASK,
    }
    body = {
        "includedTypes": INCLUDED_TYPES,
        "maxResultCount": MAX_RESULT_COUNT,
        "locationRestriction": {
            "circle": {
                "center": {"latitude": lat, "longitude": lng},
                "radius": radius_m,
            }
        },
        "languageCode": LANGUAGE_CODE,
        "regionCode": REGION_CODE,
    }

    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.post(NEARBY_URL, headers=headers,
                                 json=body, timeout=30)
        except requests.RequestException:
            time.sleep(RETRY_BACKOFF_SEC * (attempt + 1))
            continue

        if resp.status_code == 200:
            data = resp.json()
            rows = []
            for p in data.get("places", []):
                pid = p.get("id")
                name = (p.get("displayName") or {}).get("text") or "(이름없음)"
                loc = p.get("location") or {}
                rows.append((pid, name, loc.get("latitude"),
                             loc.get("longitude")))
            status = "ok" if rows else "zero_results"
            return rows, status

        # 429 / 5xx → 백오프 후 재시도
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(RETRY_BACKOFF_SEC * (2 ** attempt))
            continue

        # 그 외(4xx) → 재시도 불가
        print(f"  API error {resp.status_code}: {resp.text[:200]}")
        return [], "error"

    return [], "error"


# ============================================================
# 메인
# ============================================================

def main():
    # 테이블(source / scanned_cells)은 이미 존재한다고 가정 — 생성은 schema.sql이 처리.
    print(f"[1/3] 경계 로드 & 격자 생성  (지역={PREFECTURE_KEY!r} → region 컬럼={REGION!r})")
    polygon = load_boundary(GEOJSON_PATH, PREFECTURE_KEY)
    radius_m = search_radius_m(CELL_SIZE_M)
    centers = generate_grid_centers(polygon, CELL_SIZE_M)
    print(f"    셀 크기 {CELL_SIZE_M:.0f}m / 반경 {radius_m:.0f}m / "
          f"폴리곤 내부 셀 {len(centers)}개")

    print("[2/3] 이미 스캔한 셀 제외 (재개)")
    done = {(round(la, COORD_PRECISION), round(ln, COORD_PRECISION))
            for la, ln in repo.loadScannedCenters(REGION, SCAN_LEVEL)}
    todo = [c for c in centers if c not in done]
    print(f"    완료 {len(done)} / 남은 대상 {len(todo)}")

    print("[3/3] 스캔 시작")
    total_new = 0
    for i, (lat, lng) in enumerate(todo, 1):
        rows, status = nearby_search(lat, lng, radius_m)

        # dedup은 DB UNIQUE + 응답 내 중복 제거로 처리
        uniq = {}
        for r in rows:
            if r[0]:
                uniq[r[0]] = r
        rows = list(uniq.values())

        repo.upsertSourcePlaces(REGION, rows)
        repo.recordScannedCell(REGION, lat, lng, radius_m, SCAN_LEVEL, len(rows), status)
        total_new += len(rows)

        if i % 25 == 0 or i == len(todo):
            print(f"    {i}/{len(todo)}  last=({lat},{lng}) "
                  f"status={status} got={len(rows)}")

        time.sleep(REQUEST_DELAY_SEC)

    print(f"완료. 이번 실행에서 수집(중복 포함 raw) {total_new}건. "
          f"source 테이블에서 최종 고유 건수 확인 가능.")


if __name__ == "__main__":
    main()
