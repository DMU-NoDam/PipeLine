from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import os
import uvicorn
import httpx
import logging
import json
import re
from typing import Optional

# 모든 DB 접근은 repo.py를 통해서만 수행합니다.
import repo

# 로깅 설정
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

app = FastAPI()

# CORS 설정
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 처리되지 않은 예외를 전부 콘솔에 full traceback으로 남기고, 원인 메시지를 응답 body로 반환.
# (HTTPException은 FastAPI가 별도 처리하므로, 여기선 '예상 못 한' 에러의 가시성 확보용)
@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(f"[UNHANDLED] {request.method} {request.url.path}")
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}"},
    )

# --- Configuration Variables ---
TARGET_REGION = os.getenv("REGION_CODE", "jp-tokyo")   # .env 공유 지역 코드 (엔드포인트에서 override 가능)
DEFAULT_RADIUS = 10.0     # 기본 검색 반경 (미터)

# API 키 (.env: GOOGLE_API_KEY — nearby.py와 공유)
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "")


# --- Google API 응답 파싱 (DB 접근 없음) ---
def parse_place(top_place: dict) -> dict:
    """Google Places 응답 1건을 google 컬럼값 dict로 변환합니다.

    API 응답을 컬럼에 담는 것까지만 합니다. 판정·가공(유명도, 검증 가중치 등)은
    하지 않습니다 — 그건 validate.py의 몫입니다.

    이름(name_ko/en/jp)은 여기서 파싱하지 않습니다. 메인 조회 FieldMask에서
    displayName을 제외했기 때문에, 이름은 fetch_place_name()으로 언어별 3회 별도 조회합니다.
    """
    # parkingOptions
    parking_options = top_place.get("parkingOptions", {})
    free_parking_lot = parking_options.get("freeParkingLot") if isinstance(parking_options, dict) else None

    # priceRange (엔화 기준 unit 파싱)
    price_range = top_place.get("priceRange", {})
    start_price = None
    end_price = None
    if isinstance(price_range, dict):
        start_price_obj = price_range.get("startPrice", {})
        if isinstance(start_price_obj, dict) and start_price_obj.get("units") is not None:
            start_price = int(start_price_obj.get("units"))
        end_price_obj = price_range.get("endPrice", {})
        if isinstance(end_price_obj, dict) and end_price_obj.get("units") is not None:
            end_price = int(end_price_obj.get("units"))

    # location (좌표)
    location = top_place.get("location", {})
    google_lat = location.get("latitude") if isinstance(location, dict) else None
    google_lon = location.get("longitude") if isinstance(location, dict) else None

    # 전화/설명/리뷰: Place Details에만 존재(searchNearby lean에는 없음). 원본 그대로 저장한다.
    editorial = top_place.get("editorialSummary", {})
    editorial_summary = editorial.get("text", "") if isinstance(editorial, dict) else ""
    reviews_raw = top_place.get("reviews") or []

    # types: Google 원시 타입 태그 배열(["coffee_shop","cafe",...]). 매핑/필터 없이 원본 그대로 담는다.
    # LLM이 place_type을 판정할 때 힌트로만 쓴다 — 여기서 PlaceType으로 변환하지 않는다.
    types_raw = top_place.get("types") or []

    return {
        "google_id": top_place.get("id"),
        "formattedAddress": top_place.get("formattedAddress", ""),
        "rating": float(top_place.get("rating", 0.0)),
        "user_rating_count": top_place.get("userRatingCount"),
        "googleMapUri": top_place.get("googleMapsUri", ""),
        "webSiteUri": top_place.get("websiteUri"),
        "priceLevel": top_place.get("priceLevel"),
        "startPrice": start_price,
        "endPrice": end_price,
        "parking": free_parking_lot,
        "phone": top_place.get("nationalPhoneNumber"),
        "editorial_summary": editorial_summary or None,
        "reviews": json.dumps(reviews_raw, ensure_ascii=False) if reviews_raw else None,
        "types": json.dumps(types_raw, ensure_ascii=False) if types_raw else None,
        "google_lat": google_lat,
        "google_lon": google_lon,
    }


def parse_periods(top_place: dict) -> list:
    """regularOpeningHours.periods → [{day, open(분), close(분)}] (브레이크타임 다중 period 처리)."""
    periods_out = []
    regular_hours = top_place.get("regularOpeningHours", {})
    if isinstance(regular_hours, dict) and "periods" in regular_hours:
        for period in regular_hours["periods"]:
            if "open" in period:
                day_num = period["open"].get("day")
                open_mins = int(period["open"].get("hour", 0)) * 60 + int(period["open"].get("minute", 0))
                close_mins = None
                if "close" in period:
                    close_mins = int(period["close"].get("hour", 0)) * 60 + int(period["close"].get("minute", 0))
                periods_out.append({"day": day_num, "open": open_mins, "close": close_mins})
    return periods_out


# FieldMask (searchNearby는 places. 접두어, Place Details는 접두어 없음)
# 이름(displayName)은 제외 — 언어별로 fetch_place_name()에서 3회 별도 조회한다.
# searchNearby(후보 발견)는 lean 유지 — 리뷰까지 20건씩 받으면 낭비.
_FIELDS = "id,formattedAddress,rating,googleMapsUri,location,regularOpeningHours.periods,websiteUri,parkingOptions.freeParkingLot,priceLevel,priceRange"

# Place Details(적재 확정 대상)용 rich FieldMask = _FIELDS + 전화/설명/리뷰/평점수/타입.
# types는 후보 발견(searchNearby)엔 불필요 — 적재 확정건만 저장하면 되므로 여기에만 둔다.
# 주소(addressComponents)는 언어별로 아래 이름 조회에서 함께 받으므로 여기선 제외.
# 이미 rating/priceLevel(최상위 티어)을 받으므로 추가로 SKU 티어가 오르지 않음(추가 과금 ~0).
_DETAIL_FIELDS = _FIELDS + ",nationalPhoneNumber,editorialSummary,reviews,userRatingCount,types"

# 이름 + 주소구성 조회용 FieldMask — languageCode만 바꿔 ko/en/ja 3회 호출.
# addressComponents는 응답 원본 그대로 저장한다(가공은 validate.py가 함).
_NAME_FIELDS = "displayName.text,addressComponents"


def _normalize_name(name: str) -> str:
    """이름 비교용 정규화: 공백/기호 제거 후 소문자화."""
    if not name:
        return ""
    return re.sub(r"[\s\-_/·,()\[\]{}]", "", name).casefold()


def name_matches(source_name: str, google_name: str) -> bool:
    """source 이름과 google 이름이 같은 장소로 볼 만한지 판별합니다.

    정규화 후 완전일치 또는 한쪽이 다른 쪽을 포함하면 매칭으로 봅니다.
    """
    a = _normalize_name(source_name)
    b = _normalize_name(google_name)
    if not a or not b:
        return False
    return a == b or a in b or b in a


# --- Google API 호출 (DB 접근 없음) ---
class PlaceIdExpired(Exception):
    """Place Details가 404 + 본문 "no longer valid"로 응답 — 저장된 Place ID가 만료됨."""
    def __init__(self, place_id: str, message: str):
        super().__init__(message)
        self.place_id = place_id
        self.message = message


def _expired_message(response) -> Optional[str]:
    """404 응답 본문이 Place ID 만료면 error.message를, 아니면 None을 반환합니다.

    상태 코드만으로 판정하지 않는다 — 원인 모를 404를 만료로 조용히 버리지 않기 위해
    본문의 error.status == NOT_FOUND 이고 message에 "no longer valid"가 있을 때만 만료로 본다.
    """
    if response.status_code != 404:
        return None
    try:
        err = (response.json() or {}).get("error") or {}
    except ValueError:
        return None
    message = err.get("message") or ""
    if err.get("status") == "NOT_FOUND" and "no longer valid" in message.lower():
        return message
    return None


async def fetch_place_details(place_id: str, language: str = "ko"):
    """google_id(place id)로 Place Details를 직접 조회합니다. (단건 반환)

    Place ID가 만료됐으면(404 + "no longer valid") PlaceIdExpired를 던진다 — 호출측이
    google-expired에 기록하고 다음 후보로 넘어간다. 그 외 오류는 지금처럼 raise_for_status.
    """
    url = f"https://places.googleapis.com/v1/places/{place_id}"
    headers = {
        "X-Goog-Api-Key": GOOGLE_API_KEY,
        "X-Goog-FieldMask": _DETAIL_FIELDS,   # 검증 앵커(리뷰/전화/설명/주소구성) 포함
    }
    params = {"languageCode": language}

    async with httpx.AsyncClient() as client:
        logger.info(f"Google Place Details Request: place_id={place_id}")
        response = await client.get(url, headers=headers, params=params)
        response_data = response.json()
        logger.info(f"Google Place Details Response: Status={response.status_code}, Body={response_data}")
        expired = _expired_message(response)
        if expired is not None:
            raise PlaceIdExpired(place_id, expired)
        response.raise_for_status()
        return response_data


async def fetch_place_name(place_id: str, language: str) -> dict:
    """place id로 displayName + addressComponents를 언어별로 조회합니다.

    반환: {"name": 이름, "components": addressComponents 원본 리스트}
    (components는 가공하지 않습니다 — 지역 토큰 가중치는 validate.py가 매깁니다.)
    """
    url = f"https://places.googleapis.com/v1/places/{place_id}"
    headers = {
        "X-Goog-Api-Key": GOOGLE_API_KEY,
        "X-Goog-FieldMask": _NAME_FIELDS,
    }
    params = {"languageCode": language}

    async with httpx.AsyncClient() as client:
        logger.info(f"Google Place Name Request: place_id={place_id}, lang={language}")
        response = await client.get(url, headers=headers, params=params)
        response_data = response.json()
        logger.info(f"Google Place Name Response: Status={response.status_code}, Body={response_data}")
        response.raise_for_status()
        return {
            "name": (response_data.get("displayName", {}) or {}).get("text", ""),
            "components": response_data.get("addressComponents") or [],
        }


async def fetch_place_names(place_id: str) -> dict:
    """place id로 ko/en/ja 이름 + addressComponents 원본을 조회해 dict로 반환합니다. (3회 호출)

    address_components는 {"ko": [...], "en": [...], "ja": [...]} 형태의 API 응답 원본 JSON입니다.
    """
    ko = await fetch_place_name(place_id, "ko")
    en = await fetch_place_name(place_id, "en")
    ja = await fetch_place_name(place_id, "ja")
    components = {"ko": ko["components"], "en": en["components"], "ja": ja["components"]}
    return {
        "name_ko": ko["name"],
        "name_en": en["name"],
        "name_jp": ja["name"],
        "address_components": json.dumps(components, ensure_ascii=False),
    }


async def fetch_nearby_places(lat: float, lon: float, radius: float = 10.0, language: str = "ko"):
    url = "https://places.googleapis.com/v1/places:searchNearby"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": GOOGLE_API_KEY,
        "X-Goog-FieldMask": ",".join(f"places.{f}" for f in _FIELDS.split(","))
    }
    payload = {
        "maxResultCount": 20,
        "includedTypes": ["art_gallery","museum","zoo","park","plaza","garden","tourist_attraction","aquarium","cafe","restaurant","bakery","bar","cafeteria","pub","bed_and_breakfast","budget_japanese_inn","campground","camping_cabin","cottage","farmstay","guest_house","hostel","hotel","inn","japanese_inn","lodging","motel","private_guest_room","resort_hotel","market","store","supermarket","ski_resort","fishing_pond","golf_course","airport"],
        "locationRestriction": {
            "circle": {
                "center": {"latitude": lat, "longitude": lon},
                "radius": radius
            }
        },
        "languageCode": language
    }

    async with httpx.AsyncClient() as client:
        logger.info(f"Google API Request: Body={payload}")
        response = await client.post(url, headers=headers, json=payload)
        response_data = response.json()
        logger.info(f"Google API Response: Status={response.status_code}, Body={response_data}")
        response.raise_for_status()
        return response_data


# --- Endpoints ---
@app.get("/")
def read_root():
    return {"Hello": "World"}


@app.get("/status")
def get_status(region: str = TARGET_REGION):
    """현재 Google 적재 진행 상황을 반환합니다."""
    status = repo.getGoogleStatus(region)
    if status is None:
        raise HTTPException(status_code=500, detail="Failed to fetch status")
    return status


@app.get("/google/user")
def list_google_users(region: str = TARGET_REGION):
    """사용자 판단 대기 중인(-user) 후보 목록을 반환합니다.

    배치를 넘겼거나 새로고침해도 밀린 수동 선택건을 다시 불러올 수 있게 합니다.
    각 항목의 results(JSON 문자열)를 파싱해 places 배열로 함께 내려줍니다.
    """
    rows = repo.getSourceUsers(region)
    items = []
    for r in rows:
        try:
            places = json.loads(r.get("results") or "[]")
        except Exception:
            places = []
        items.append({
            "source_id": r["id"],
            "source_name": r.get("name"),
            "found_count": r.get("found_count"),
            "places": places,
        })
    return {"region": region, "count": len(items), "items": items}


@app.post("/google/skip/{source_id}")
async def skip_google_data(source_id: int, region: str = TARGET_REGION):
    """해당 후보를 스킵 목록에 추가하여 다음 검색에서 제외합니다."""
    if repo.saveSourceSkip(region, source_id):
        return {"status": "success", "message": f"source_id {source_id} 스킵 완료"}
    raise HTTPException(status_code=500, detail="스킵 등록 실패")


def _finalize_place(region: str, source_id: int, place_raw: dict, names: dict) -> dict:
    """rich place_raw(+3개국어 이름) → google에 저장. 응답 dict 반환.

    여기서 장소를 걸러내지 않습니다. Google이 응답한 장소는 그대로 적재하고,
    쓸만한 장소인지(유명도·검증)의 판단은 전부 validate.py가 담당합니다.
    """
    place = parse_place(place_raw)
    periods = parse_periods(place_raw)
    place.update(names)  # 3개국어 이름 병합
    place_id = repo.saveGooglePlace(region, source_id, place, periods)
    if place_id is None:
        raise HTTPException(status_code=500, detail="데이터 저장 실패")
    return {"status": "success", "place_id": place_id, "google_id": place["google_id"]}


@app.post("/google")
async def process_google_data(region: str = TARGET_REGION, radius: float = DEFAULT_RADIUS):
    """
    1. source-{region} 중 아직 google-{region}에 없는 후보 1건 조회
    2-A. google_id가 있으면 Place Details로 직접 조회 → 이름 비교 후 처리
    2-B. 없으면 좌표(lat/lon)로 searchNearby
    3. 결과 1건(또는 이름일치)이면 저장, 0/2건 이상·이름불일치면 -user 등록
    """
    # 1. 미처리 후보 조회
    src = repo.findNextSource(region)
    if not src:
        return {"status": "done", "message": f"모든 {region} 지역 후보가 처리되었습니다."}

    source_id = src["id"]
    source_name = src.get("name")
    google_id = src.get("google_id")
    lat, lon = src.get("lat"), src.get("lon")

    # 2-A. google_id가 있으면 Place Details로 직접 조회 (좌표 불필요)
    if google_id:
        try:
            place_raw = await fetch_place_details(google_id)
        except PlaceIdExpired as e:
            # 만료 ID는 기록하고 넘어간다 — 기록하지 않으면 findNextSource가 같은 후보를 계속 꺼낸다.
            if not repo.saveSourceExpired(region, source_id, google_id, e.message):
                raise HTTPException(status_code=500, detail=f"google-expired 저장 실패 (source_id={source_id})")
            logger.info(f"[expired] source_id={source_id} google_id={google_id}: {e.message}")
            return {
                "status": "expired",
                "message": f"source_id {source_id} Place ID 만료 → google-expired 등록",
                "source_id": source_id,
                "source_name": source_name,
                "google_id": google_id,
            }
        except Exception as e:
            logger.error(f"Google Place Details call failed (google_id={google_id}): {e}")
            raise HTTPException(status_code=502, detail=f"Google Place Details 호출 실패: {str(e)}")

        # 이름은 _FIELDS에서 제외됐으므로 place_raw에 없음 → 3개국어 이름을 먼저 조회
        try:
            names = await fetch_place_names(google_id)
        except Exception as e:
            logger.error(f"Google Place Name call failed (google_id={google_id}): {e}")
            raise HTTPException(status_code=502, detail=f"Google 이름 조회 실패: {str(e)}")

        # 이름 비교(임시): name_ko 기준. 일치하면 바로 저장, 불일치면 사람이 확인하도록 -user 등록.
        # TODO(이름 매칭 작업): 어느 언어/퍼지 기준으로 비교할지 재설계 예정.
        google_name = names.get("name_ko", "")
        if not name_matches(source_name, google_name):
            results_json = json.dumps([place_raw], ensure_ascii=False)
            repo.saveSourceUser(region, source_id, 1, results_json)
            logger.info(f"[google_id] name mismatch: source='{source_name}' vs google='{google_name}'. Saved to -user.")
            return {
                "status": "ambiguous",
                "message": f"google_id 조회 이름 불일치: source='{source_name}' vs google='{google_name}'. 수동 검토 등록.",
                "source_id": source_id,
                "source_name": source_name,
                "found_count": 1,
                "places": [place_raw],
            }

        result = _finalize_place(region, source_id, place_raw, names)
        result["message"] = f"source_id {source_id} google_id 직접 조회 → {result['status']}"
        return result

    # 2-B. 좌표 없는 후보는 findNextSource가 조회 단계에서 제외하므로 정상적으로는 여기 오지 않는다.
    # 데이터 정합성이 깨진 경우를 대비한 안전장치로 에러 처리한다.
    if lat is None or lon is None:
        logger.error(f"[Coordless] source_id {source_id} google_id·좌표 모두 없음 — 조회 대상이 아님(안전장치).")
        raise HTTPException(status_code=422, detail=f"source_id {source_id} google_id·좌표 없음: 조회 대상 아님(findNextSource가 제외)")

    # 2-B. Google API 호출 (searchNearby)
    try:
        google_data = await fetch_nearby_places(lat=lat, lon=lon, radius=radius)
    except Exception as e:
        logger.error(f"Google API call failed: {e}")
        raise HTTPException(status_code=502, detail=f"Google API 호출 실패: {str(e)}")

    places = google_data.get("places", [])

    # 3-a. 결과가 1개가 아니면 -user(사용자 판단)로. 후보 목록도 함께 반환해 프론트에서 즉시 선택 가능.
    if len(places) != 1:
        results_json = json.dumps(places, ensure_ascii=False)
        repo.saveSourceUser(region, source_id, len(places), results_json)
        logger.info(f"Ambiguous result ({len(places)}) for source_id {source_id}. Saved to -user.")
        return {
            "status": "ambiguous",
            "message": f"결과 {len(places)}개 발견. 수동 검토 대상 등록. (source_id: {source_id})",
            "source_id": source_id,
            "source_name": src.get("name"),
            "found_count": len(places),
            "places": places
        }

    # 3-b. 정확히 1개 → searchNearby 결과는 lean(전화/리뷰 없음)이라, 채택 대상만 Details로
    #      rich 필드 + 이름을 다시 조회한 뒤 저장.
    adopted_google_id = places[0].get("id")
    try:
        place_raw = await fetch_place_details(adopted_google_id)
        names = await fetch_place_names(adopted_google_id)
    except Exception as e:
        logger.error(f"Google Details/Name call failed (google_id={adopted_google_id}): {e}")
        raise HTTPException(status_code=502, detail=f"Google 상세/이름 조회 실패: {str(e)}")

    result = _finalize_place(region, source_id, place_raw, names)
    result["message"] = f"source_id {source_id} searchNearby 단건 → {result['status']}"
    return result


@app.put("/google/{source_id}")
async def manual_process_google_data(source_id: int, place_data: dict, region: str = TARGET_REGION):
    """사용자가 직접 선택한 google place 데이터를 사용하여 저장합니다."""
    place = parse_place(place_data)
    periods = parse_periods(place_data)
    # 이름 3개국어(ko/en/ja) 별도 조회 후 병합
    try:
        place.update(await fetch_place_names(place["google_id"]))
    except Exception as e:
        logger.error(f"Google Place Name call failed (google_id={place['google_id']}): {e}")
        raise HTTPException(status_code=502, detail=f"Google 이름 조회 실패: {str(e)}")
    place_id = repo.saveGooglePlace(region, source_id, place, periods)
    if place_id is None:
        raise HTTPException(status_code=500, detail="데이터 저장 실패")
    # 사용자 판단이 끝났으므로 -user 대기열에서 제거
    repo.deleteSourceUser(region, source_id)
    return {
        "status": "success",
        "message": f"source_id {source_id} 데이터 수동 처리 완료",
        "place_id": place_id,
        "google_id": place["google_id"]
    }


if __name__ == "__main__":
    uvicorn.run("google:app", host="0.0.0.0", port=int(os.getenv("GOOGLE_PORT", "8000")), reload=True)
