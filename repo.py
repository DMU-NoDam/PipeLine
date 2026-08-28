import os
import mysql.connector
from mysql.connector import Error
import logging
from dotenv import load_dotenv

# .env 로드 — repo는 모든 프로세스(google/crawl/서비스/llm/nearby)가 import하므로
# 여기서 한 번 로드하면 각 파일의 os.getenv 설정이 모두 채워진다.
load_dotenv()

# --- DB Connection Configuration (.env: DB_*) ---
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "3306")),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", "root"),
    "database": os.getenv("DB_NAME", "NoDam"),
    "charset": "utf8mb4"
}

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 테이블은 더 이상 지역별로 분리되지 않는다(하이픈 접미사 제거).
# 지역 구분은 각 테이블의 `region` 컬럼(back region 테이블의 code 문자열, 예: 'jp-tokyo')으로 한다.
# id / source_id 는 단일 테이블 안에서 전역 유일(AUTO_INCREMENT)이다.
# 모든 테이블은 이미 존재한다고 가정한다 — 생성/DDL은 schema.sql이 일괄 처리하며,
# repo.py는 CREATE TABLE을 하지 않는다.

def get_db_connection():
    try:
        return mysql.connector.connect(**DB_CONFIG)
    except Error as e:
        logger.error(f"Error connecting to MySQL: {e}")
        return None

# --- 1. 크롤링 서비스용 (Crawling Services) ---

# 크롤 언어 코드 → google 이름 컬럼 (SQL 인젝션 방지용 화이트리스트)
# 언어 코드는 Google languageCode(ja) 기준으로 통일. (name_jp 컬럼명은 유지)
_NAME_COL = {"ko": "name_ko", "en": "name_en", "ja": "name_jp"}

def getSiteLang(site_name: str) -> str:
    """crawl-site.lang을 조회합니다. (크롤 검색/검증 언어의 단일 출처. 없으면 ko)"""
    conn = get_db_connection()
    if not conn: return "ko"
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT lang FROM `crawl-site` WHERE name = %s", (site_name,))
        row = cursor.fetchone()
        return (row.get("lang") if row and row.get("lang") else "ko")
    except Error as e:
        logger.error(f"Error in getSiteLang: {e}")
        return "ko"
    finally:
        cursor.close()
        conn.close()

def getSiteLangs() -> dict:
    """crawl-site 전체의 {name: lang} 맵을 반환합니다. (validate 등에서 사용)"""
    conn = get_db_connection()
    if not conn: return {}
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT name, lang FROM `crawl-site`")
        return {r["name"]: (r.get("lang") or "ko") for r in cursor.fetchall()}
    except Error as e:
        logger.error(f"Error in getSiteLangs: {e}")
        return {}
    finally:
        cursor.close()
        conn.close()

def findNextPlace(region: str, site_name: str):
    """특정 사이트(site_name)에서 아직 크롤링하지 않은 대상의 상세 정보를 반환합니다.

    skip / user는 source.id 기준이므로 google.from_id로 연결해 제외합니다.
    식별자는 google.id (place_id) 기준입니다.
    검색에 쓸 이름 언어는 **crawl-site.lang**(단일 출처)에서 결정 → 해당 언어 이름을 displayName 별칭으로 반환.
    """
    lang = getSiteLang(site_name)
    logger.info(f"[findNextPlace] region: {region}, site_name: {site_name}, lang: {lang}")
    conn = get_db_connection()
    if not conn: return None

    # lang 검증 후 컬럼 결정 (미허용 값은 ko로 폴백)
    name_col = _NAME_COL.get(lang, "name_ko")

    cursor = conn.cursor(dictionary=True)
    try:
        # google에는 있지만 crawl-data에 해당 site_name 기록이 없고,
        # 원본 후보(from_id)가 skip / user 판정도 받지 않은 대상 조회
        # displayName은 crawl-site.lang에 맞는 이름 컬럼의 별칭 → crawler 서비스는 무수정.
        query = f"""
            SELECT g.id, g.name_ko, g.name_en, g.name_jp, g.{name_col} AS displayName,
                   g.webSiteUri, g.googleMapUri, g.priceLevel
            FROM `google` g
            LEFT JOIN `crawl-data` cd
                ON g.id = cd.id AND cd.site_name = %s
            LEFT JOIN `google-skip` s ON g.from_id = s.id
            LEFT JOIN `google-user` u ON g.from_id = u.id
            WHERE g.region = %s AND cd.id IS NULL AND s.id IS NULL AND u.id IS NULL
            ORDER BY g.id ASC
            LIMIT 1
        """
        cursor.execute(query, (site_name, region))
        result = cursor.fetchone()
        logger.info(f"[findNextPlace] fetched: {result}")
        return result
    except Error as e:
        logger.error(f"Error in findNextPlace: {e}")
        return None
    finally:
        cursor.close()
        conn.close()

def saveCrawlData(region: str, place_id: int, site_name: str, status: bool, raw_data: str):
    """크롤링 결과를 crawl-data에 저장합니다. (status는 BOOLEAN)"""
    logger.info(f"[saveCrawlData] region: {region}, place_id: {place_id}, site: {site_name}, status: {status}, data_len: {len(raw_data) if raw_data else 0}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        query = """
            INSERT INTO `crawl-data` (id, region, site_name, status, raw_data)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE status = VALUES(status), raw_data = VALUES(raw_data)
        """
        cursor.execute(query, (place_id, region, site_name, status, raw_data))
        conn.commit()
        logger.info(f"[saveCrawlData] success")
        return True
    except Error as e:
        logger.error(f"Error in saveCrawlData: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def getCrawlSites():
    """crawl-site 마스터의 사이트 name 목록을 반환합니다. (관제탑이 돌릴 서비스 목록의 단일 출처)

    findReadyToAnalyze의 완료 판정도 이 테이블 COUNT 기준이므로, 크롤 대상 목록을
    이 함수로 통일하면 '완료 기준'과 '실제 크롤 대상'이 어긋나는 교착을 막는다.
    """
    conn = get_db_connection()
    if not conn: return []

    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT name FROM `crawl-site` ORDER BY name ASC")
        sites = [row['name'] for row in cursor.fetchall()]
        logger.info(f"[getCrawlSites] sites: {sites}")
        return sites
    except Error as e:
        logger.error(f"Error in getCrawlSites: {e}")
        return []
    finally:
        cursor.close()
        conn.close()


# --- 2. LLM 분석 서비스용 (Analysis Service) ---

def findReadyToAnalyze(region: str):
    """검증을 통과(crawl-validate.verified=TRUE)했고 아직 분석되지 않은 place_id 목록을 반환합니다.

    검증 단계 신설에 따라 기준이 crawl-data → crawl-validate(verified)로 바뀜.
    버림(google-discard)된 place는 명시적으로 제외한다.
    (google_review·site는 항상 verified라 그것만으로는 안 걸러짐. 또 discard엔 google.id가 없고
     source_id(=google.from_id)/google_id(문자열)만 있으므로 google을 거쳐 조인한다.)
    """
    logger.info(f"[findReadyToAnalyze] region: {region}")
    conn = get_db_connection()
    if not conn: return []

    cursor = conn.cursor(dictionary=True)
    try:
        query = """
            SELECT DISTINCT v.place_id
            FROM `crawl-validate` v
            LEFT JOIN `crawl-result` c ON v.place_id = c.source_id
            LEFT JOIN `google` g ON g.id = v.place_id AND g.region = v.region
            LEFT JOIN `google-discard` d ON d.google_id = g.google_id
            WHERE v.region = %s AND v.verified = TRUE
              AND c.source_id IS NULL
              AND d.google_id IS NULL
            ORDER BY v.place_id ASC
        """
        cursor.execute(query, (region,))
        results = [row['place_id'] for row in cursor.fetchall()]
        logger.info(f"[findReadyToAnalyze] found {len(results)} IDs: {results}")
        return results
    except Error as e:
        logger.error(f"Error in findReadyToAnalyze: {e}")
        return []
    finally:
        cursor.close()
        conn.close()

def getCrawlStatus(region: str):
    """크롤링 관제탑/대시보드용 진행 상황을 상세히 반환합니다.

    대상(place) 단위:
      - total: 크롤 대상 수 (google)
      - not_started: 크롤 데이터가 하나도 없는 대상
      - in_progress: 일부 site만 시도된 대상
      - fully_crawled: 모든 site 시도가 끝난 대상
    사이트 행(crawl-data 행) 단위:
      - rows_total / rows_success(status=TRUE) / rows_fail(status=FALSE)
    분석 단위:
      - ready: 크롤은 끝났으나 분석 대기 중인 대상
      - analyzed: 최종 LLM 분석 완료 (crawl-result)
    """
    logger.info(f"[getCrawlStatus] region: {region}")
    conn = get_db_connection()
    if not conn: return None

    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM `crawl-site`")
        site_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM `google` WHERE region = %s", (region,))
        total = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM `crawl-result` WHERE region = %s", (region,))
        analyzed = cursor.fetchone()[0]

        # crawl-data 행 단위 집계
        cursor.execute("SELECT COUNT(*) FROM `crawl-data` WHERE region = %s", (region,))
        rows_total = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM `crawl-data` WHERE region = %s AND status = TRUE", (region,))
        rows_success = cursor.fetchone()[0]
        rows_fail = rows_total - rows_success

        # 크롤 데이터가 하나라도 있는 distinct 대상 수
        cursor.execute("SELECT COUNT(DISTINCT id) FROM `crawl-data` WHERE region = %s", (region,))
        started = cursor.fetchone()[0]

        # 모든 site_name에 대해 시도가 끝난(성공/실패 무관) 대상 수
        cursor.execute("""
            SELECT COUNT(*) FROM (
                SELECT id
                FROM `crawl-data`
                WHERE region = %s
                GROUP BY id
                HAVING COUNT(site_name) >= %s
            ) t
        """, (region, site_count))
        fully_crawled = cursor.fetchone()[0]

        in_progress = max(started - fully_crawled, 0)
        not_started = max(total - started, 0)

        # 검증 단계 지표
        cursor.execute("SELECT COUNT(DISTINCT place_id) FROM `crawl-validate` WHERE region = %s", (region,))
        validated = cursor.fetchone()[0]  # 검증 처리(통과/실패 무관)된 place 수

        cursor.execute("""
            SELECT COUNT(*) FROM `google-discard` d
            JOIN `google` g ON g.google_id = d.google_id AND g.region = %s
            WHERE d.stage = 'verify'
        """, (region,))
        verify_discarded = cursor.fetchone()[0]

        # 분석 대기(ready) = 검증 통과(verified) & 미분석
        cursor.execute("""
            SELECT COUNT(*) FROM (
                SELECT v.place_id
                FROM `crawl-validate` v
                LEFT JOIN `crawl-result` c ON v.place_id = c.source_id
                WHERE v.region = %s AND v.verified = TRUE AND c.source_id IS NULL
                GROUP BY v.place_id
            ) t
        """, (region,))
        ready = cursor.fetchone()[0]

        to_validate = max(fully_crawled - validated, 0)  # 크롤 끝났으나 검증 대기

        # 사이트별 지표: crawl-site 전체를 0으로 초기화
        cursor.execute("SELECT name FROM `crawl-site`")
        per_site = {r[0]: {"crawled": 0, "success": 0, "fail": 0, "remaining": 0}
                    for r in cursor.fetchall()}

        # 완료(시도) 개수 = crawl-data 행 (성공/실패 무관)
        cursor.execute(
            "SELECT site_name, COUNT(*), SUM(status = TRUE) FROM `crawl-data` WHERE region = %s GROUP BY site_name",
            (region,)
        )
        for site_name, c, s in cursor.fetchall():
            succ = int(s or 0)
            per_site.setdefault(site_name, {"crawled": 0, "success": 0, "fail": 0, "remaining": 0})
            per_site[site_name]["crawled"] = int(c)
            per_site[site_name]["success"] = succ
            per_site[site_name]["fail"] = int(c) - succ

        # 남은 대상 = findNextPlace와 동일 기준 (미크롤 + skip/user/discard 아님) — site별
        remaining_sql = """
            SELECT COUNT(*)
            FROM `google` g
            LEFT JOIN `crawl-data`    cd ON g.id = cd.id AND cd.site_name = %s
            LEFT JOIN `google-skip`    k ON g.from_id = k.id
            LEFT JOIN `google-user`    u ON g.from_id = u.id
            LEFT JOIN `google-discard` d ON d.google_id = g.google_id
            WHERE g.region = %s
              AND cd.id IS NULL AND k.id IS NULL AND u.id IS NULL AND d.google_id IS NULL
        """
        for name in per_site:
            cursor.execute(remaining_sql, (name, region))
            per_site[name]["remaining"] = int(cursor.fetchone()[0])

        return {
            "region": region,
            "per_site": per_site,
            "site_count": site_count,
            "total": total,
            "not_started": not_started,
            "in_progress": in_progress,
            "fully_crawled": fully_crawled,
            "rows_total": rows_total,
            "rows_success": rows_success,
            "rows_fail": rows_fail,
            "to_validate": to_validate,
            "validated": validated,
            "verify_discarded": verify_discarded,
            "ready": ready,
            "analyzed": analyzed,
        }
    except Error as e:
        logger.error(f"Error in getCrawlStatus: {e}")
        return None
    finally:
        cursor.close()
        conn.close()

def getCombinedRawData(region: str, place_id: int):
    """분석을 위해 해당 장소의 **검증 통과(verified)** 소스별 유력 글을 결합하여 반환합니다.

    크롤 원본(crawl-data)이 아니라 검증 결과(crawl-validate.raw_data = 유력 글만)를 사용한다.
    """
    logger.info(f"[getCombinedRawData] region: {region}, place_id: {place_id}")
    conn = get_db_connection()
    if not conn: return ""

    cursor = conn.cursor(dictionary=True)
    try:
        # 분석 대상 앵커: 이름(ko/jp)을 맨 앞에 명시 → 블로그 잡음 시 LLM이 딴 장소로 새는 것 방지
        # types(Google 원시 타입 태그)도 같이 읽어 place_type 힌트로 넘긴다(적재 전 데이터는 NULL → 줄 자체를 생략).
        cursor.execute(
            "SELECT name_ko, name_jp, types FROM `google` WHERE id = %s AND region = %s",
            (place_id, region))
        anchor = cursor.fetchone()

        # 검증 통과한 사이트의 유력 글만, confidence 높은 순으로 결합 (미통과는 애초에 제외)
        query = """
            SELECT site_name, confidence, raw_data
            FROM `crawl-validate`
            WHERE place_id = %s AND region = %s AND verified = TRUE
            ORDER BY confidence DESC
        """
        cursor.execute(query, (place_id, region))
        rows = cursor.fetchall()

        combined_text = []
        if anchor:
            header = f"=== PLACE UNDER ANALYSIS: {anchor['name_ko']} / {anchor['name_jp']} ==="
            if anchor.get('types'):
                # 저장된 원본 JSON을 그대로 노출한다(파싱/재가공 없음).
                header += f"\ngoogle type : {anchor['types']}"
            combined_text.append(
                f"{header}\n"
                f"(Below sources are about THIS place. Ignore anything about a different place.)")
        for row in rows:
            if row['raw_data']:
                # confidence를 함께 표기 → LLM이 신뢰도 순서를 인지하고 가중
                combined_text.append(f"--- Site: {row['site_name']} (confidence: {row['confidence']}) ---\n{row['raw_data']}")

        result_text = "\n\n".join(combined_text)
        logger.info(f"[getCombinedRawData] verified sources: {len(rows)}, total_len: {len(result_text)}")
        return result_text
    except Error as e:
        logger.error(f"Error in getCombinedRawData: {e}")
        return ""
    finally:
        cursor.close()
        conn.close()

def saveFinalEnrichment(region: str, place_id: int, result: dict):
    """LLM 분석 완료 데이터를 crawl-result에 저장합니다. (source_id = place_id)"""
    logger.info(f"[saveFinalEnrichment] region: {region}, place_id: {place_id}, result: {result}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        # place_type/price_type/enum 값은 LLM이 실서비스 place enum과 동일한 대문자로 산출(가드 통과분).
        query = """
            INSERT INTO `crawl-result`
            (source_id, region, place_type, recommend_weather_type, recommend_season_type,
             recommend_trip_theme_type, price_type, summary, time)
            SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s
            FROM `google` g WHERE g.id = %s AND g.region = %s
            ON DUPLICATE KEY UPDATE
                place_type = VALUES(place_type),
                recommend_weather_type = VALUES(recommend_weather_type),
                recommend_season_type = VALUES(recommend_season_type),
                recommend_trip_theme_type = VALUES(recommend_trip_theme_type),
                price_type = VALUES(price_type),
                summary = VALUES(summary),
                time = VALUES(time)
        """
        cursor.execute(query, (
            place_id,
            region,
            result.get('place_type'),
            result.get('recommend_weather_type'),
            result.get('recommend_season_type'),
            result.get('recommend_trip_theme_type'),
            result.get('price_type'),
            result.get('summary'),
            result.get('time'),
            place_id,
            region,
        ))
        conn.commit()
        logger.info(f"[saveFinalEnrichment] success")
        return True
    except Error as e:
        logger.error(f"Error in saveFinalEnrichment: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

# --- 2-b. 검증 서비스용 (Validation) ---

def findReadyToValidate(region: str):
    """검증 대기 1건을 **앵커(google) 값까지 한 번에** 조회해 반환합니다. (없으면 None)

    대상 조건: 모든 사이트 크롤 시도가 끝났고(성공/실패 무관) 아직 검증되지 않은 place.
    '검증 안 됨' = crawl-validate에 그 place 행이 없음. (검증 시 항상 행을 남기므로 재검증 방지)

    **google은 LEFT JOIN이다 — 의도적이다.** INNER JOIN이면 앵커가 없는 place가 결과에서
    조용히 빠져(=암묵적 스킵) 정합성 파손이 묻힌다. 행은 그대로 가져오되 앵커 컬럼이 NULL이면
    호출자(validate.py)가 error로 **중단**하고 사람이 DB를 직접 확인하게 한다. 폴백을 두지 않는다.
    → 앵커 없음 판정은 `google_id IS NULL`(google.google_id는 NOT NULL이므로 조인 실패를 뜻함).
    """
    logger.info(f"[findReadyToValidate] region: {region}")
    conn = get_db_connection()
    if not conn: return None

    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT COUNT(*) as cnt FROM `crawl-site`")
        total_site_count = cursor.fetchone()['cnt']

        # 대상 1건을 먼저 확정(서브쿼리)한 뒤 앵커를 붙인다.
        # GROUP BY 결과에 다른 테이블 컬럼을 섞지 않아 ONLY_FULL_GROUP_BY에도 안전하다.
        query = """
            SELECT r.place_id,
                   g.from_id AS source_id, g.google_id, g.name_ko, g.name_en, g.name_jp,
                   g.formattedAddress, g.webSiteUri, g.phone, g.editorial_summary,
                   g.reviews, g.address_components, g.rating, g.user_rating_count
            FROM (
                SELECT cd.id AS place_id
                FROM `crawl-data` cd
                LEFT JOIN `crawl-validate` v ON cd.id = v.place_id
                WHERE cd.region = %s AND v.place_id IS NULL
                GROUP BY cd.id
                HAVING COUNT(DISTINCT cd.site_name) >= %s
                ORDER BY cd.id ASC
                LIMIT 1
            ) r
            LEFT JOIN `google` g ON g.id = r.place_id AND g.region = %s
        """
        cursor.execute(query, (region, total_site_count, region))
        row = cursor.fetchone()
        logger.info(f"[findReadyToValidate] {'place_id=%s (anchor=%s)' % (row['place_id'], row['google_id'] is not None) if row else 'no target'}")
        return row
    except Error as e:
        logger.error(f"Error in findReadyToValidate: {e}")
        return None
    finally:
        cursor.close()
        conn.close()

def updatePlaceScores(region: str, place_id: int, score_top3: float, score: float):
    """validate가 산출한 통합 유명도 점수 2종(score=대표, score_top3)을 google에 기록합니다."""
    conn = get_db_connection()
    if not conn: return False
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE `google` SET score = %s, score_top3 = %s WHERE id = %s AND region = %s",
            (score, score_top3, place_id, region))
        conn.commit()
        return True
    except Error as e:
        logger.error(f"Error in updatePlaceScores: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def getCrawlDataRows(region: str, place_id: int):
    """place의 사이트별 크롤 원본을 반환합니다. (검증 대상)"""
    conn = get_db_connection()
    if not conn: return []

    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT site_name, status, raw_data FROM `crawl-data` WHERE id = %s AND region = %s",
            (place_id, region)
        )
        return cursor.fetchall()
    except Error as e:
        logger.error(f"Error in getCrawlDataRows: {e}")
        return []
    finally:
        cursor.close()
        conn.close()

def saveValidateResult(region: str, place_id: int, site_name: str, verified: bool, confidence: int, raw_data: str):
    """사이트별 검증 결과를 crawl-validate에 저장합니다. (통과·실패 모두 기록 → 재검증 방지)"""
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        cursor.execute(
            """INSERT INTO `crawl-validate` (region, place_id, site_name, verified, confidence, raw_data)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (region, place_id, site_name, bool(verified), int(confidence), raw_data)
        )
        conn.commit()
        return True
    except Error as e:
        conn.rollback()
        logger.error(f"Error in saveValidateResult: {e}")
        return False
    finally:
        cursor.close()
        conn.close()


# --- 3. Google 적재 서비스용 (Google Place Populating) ---

def findNextSource(region: str):
    """아직 Google 적재/스킵/사용자판단 되지 않은 source 후보 1건을 반환합니다.

    완료 여부는 별도 status 없이 google.from_id 존재로 판단합니다.
    """
    logger.info(f"[findNextSource] region: {region}")
    conn = get_db_connection()
    if not conn: return None

    cursor = conn.cursor(dictionary=True)
    try:
        # 조회 가능한 후보만 대상으로 한다:
        #   - google_id가 있으면 Place Details로 직접 조회 (좌표 불필요)
        #   - 없으면 좌표(lat/lon)로 searchNearby
        # → google_id도 좌표도 없는 후보는 조회 불가이므로 제외한다.
        query = """
            SELECT s.id, s.name, s.google_id, s.lat, s.lon
            FROM `source` s
            LEFT JOIN `google` g ON s.id = g.from_id
            LEFT JOIN `google-skip` k ON s.id = k.id
            LEFT JOIN `google-user` u ON s.id = u.id
            WHERE s.region = %s
              AND g.from_id IS NULL AND k.id IS NULL AND u.id IS NULL
              AND (
                    s.google_id IS NOT NULL
                 OR (s.lat IS NOT NULL AND s.lon IS NOT NULL)
              )
            ORDER BY s.id ASC
            LIMIT 1
        """
        cursor.execute(query, (region,))
        result = cursor.fetchone()
        logger.info(f"[findNextSource] fetched: {result}")
        return result
    except Error as e:
        logger.error(f"Error in findNextSource: {e}")
        return None
    finally:
        cursor.close()
        conn.close()

def saveDiscard(google_id, stage: str, reason: str, detail: str = None):
    """검증에서 버린 대상을 google-discard에 격리합니다. (validate.md §4)

    stage: verify (버림 판단은 validate.py만 한다), reason: low_score 등.
    식별자는 google_id 하나이며, region은 google을 조인해 얻습니다.
    """
    logger.info(f"[saveDiscard] google_id={google_id}, stage={stage}, reason={reason}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        cursor.execute(
            """INSERT INTO `google-discard` (google_id, stage, reason, detail)
               VALUES (%s, %s, %s, %s)""",
            (google_id, stage, reason, detail)
        )
        conn.commit()
        return True
    except Error as e:
        conn.rollback()
        logger.error(f"Error in saveDiscard: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def saveGooglePlace(region: str, source_id: int, place: dict, periods: list = None):
    """Google 적재 결과를 google에 저장하고, 영업시간을 google-open에 저장합니다.

    place: {google_id, name_ko, name_en, name_jp, formattedAddress, rating, user_rating_count,
            googleMapUri, webSiteUri, priceLevel, startPrice, endPrice, parking,
            phone, editorial_summary, reviews, address_components, types, google_lat, google_lon}
    (전부 Google API 응답 원본값. 판정/가공 결과는 여기서 저장하지 않는다 — validate의 몫)
    periods: [{day, open, close}, ...] (분 단위, 없으면 생략)
    반환: 새로 생성된 google.id (실패 시 None)
    """
    logger.info(f"[saveGooglePlace] region: {region}, source_id: {source_id}, google_id: {place.get('google_id')}")
    conn = get_db_connection()
    if not conn: return None

    cursor = conn.cursor()
    try:
        insert_query = """
            INSERT INTO `google`
            (region, google_id, name_ko, name_en, name_jp, formattedAddress, rating, user_rating_count, googleMapUri, webSiteUri,
             priceLevel, startPrice, endPrice, parking,
             phone, editorial_summary, reviews, address_components, types,
             google_lat, google_lon, from_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        cursor.execute(insert_query, (
            region,
            place.get('google_id'),
            place.get('name_ko'),
            place.get('name_en'),
            place.get('name_jp'),
            place.get('formattedAddress'),
            place.get('rating'),
            place.get('user_rating_count'),
            place.get('googleMapUri'),
            place.get('webSiteUri'),
            place.get('priceLevel'),
            place.get('startPrice'),
            place.get('endPrice'),
            place.get('parking'),
            place.get('phone'),
            place.get('editorial_summary'),
            place.get('reviews'),
            place.get('address_components'),
            place.get('types'),
            place.get('google_lat'),
            place.get('google_lon'),
            source_id
        ))
        place_id = cursor.lastrowid

        # 영업시간 (id = 방금 생성된 google.id = place_id)
        if periods:
            open_query = """
                INSERT INTO `google-open` (place_id, region, day, `open`, `close`)
                VALUES (%s, %s, %s, %s, %s)
            """
            cursor.executemany(open_query, [
                (place_id, region, p.get('day'), p.get('open'), p.get('close')) for p in periods
            ])

        conn.commit()
        logger.info(f"[saveGooglePlace] success. place_id: {place_id}, open periods: {len(periods) if periods else 0}")
        return place_id
    except Error as e:
        conn.rollback()
        logger.exception(f"Error in saveGooglePlace (region={region}, source_id={source_id}): {e}")
        return None
    finally:
        cursor.close()
        conn.close()

def saveSourceSkip(region: str, source_id: int):
    """해당 후보를 google-skip에 등록합니다."""
    logger.info(f"[saveSourceSkip] region: {region}, source_id: {source_id}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        query = "INSERT INTO `google-skip` (id, region) VALUES (%s, %s)"
        cursor.execute(query, (source_id, region))
        conn.commit()
        return True
    except Error as e:
        logger.error(f"Error in saveSourceSkip: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def saveSourceUser(region: str, source_id: int, found_count: int, results: str):
    """매칭이 애매한(0 또는 2건 이상) 후보를 google-user에 등록합니다.

    found_count: Google 검색 결과 개수, results: 후보 전체 JSON 문자열 (사람이 보고 선택)
    """
    logger.info(f"[saveSourceUser] region: {region}, source_id: {source_id}, found_count: {found_count}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        query = """
            INSERT INTO `google-user` (id, region, found_count, results)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE found_count = VALUES(found_count), results = VALUES(results)
        """
        cursor.execute(query, (source_id, region, found_count, results))
        conn.commit()
        return True
    except Error as e:
        logger.error(f"Error in saveSourceUser: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def deleteSourceUser(region: str, source_id: int):
    """사용자 판단이 끝난 후보를 google-user에서 제거합니다."""
    logger.info(f"[deleteSourceUser] region: {region}, source_id: {source_id}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM `google-user` WHERE id = %s AND region = %s", (source_id, region))
        conn.commit()
        return True
    except Error as e:
        logger.error(f"Error in deleteSourceUser: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def getSourceUsers(region: str):
    """사용자 판단 대기 중인(google-user) 후보 목록을 반환합니다.

    각 항목: {id(source_id), name, found_count, results(JSON 문자열)}
    프론트가 밀린 수동 선택건을 다시 불러올 때 사용합니다.
    """
    logger.info(f"[getSourceUsers] region: {region}")
    conn = get_db_connection()
    if not conn: return []

    cursor = conn.cursor(dictionary=True)
    try:
        query = """
            SELECT u.id, s.name, u.found_count, u.results
            FROM `google-user` u
            LEFT JOIN `source` s ON u.id = s.id
            WHERE u.region = %s
            ORDER BY u.id ASC
        """
        cursor.execute(query, (region,))
        rows = cursor.fetchall()
        logger.info(f"[getSourceUsers] pending: {len(rows)}")
        return rows
    except Error as e:
        logger.error(f"Error in getSourceUsers: {e}")
        return []
    finally:
        cursor.close()
        conn.close()

def getGoogleStatus(region: str):
    """Google 적재 진행 상황(전체/완료/스킵/사용자판단/남음)을 반환합니다."""
    logger.info(f"[getGoogleStatus] region: {region}")
    conn = get_db_connection()
    if not conn: return None

    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM `source` WHERE region = %s", (region,))
        total = cursor.fetchone()[0]
        # 조회 불가(= google_id도 없고 좌표도 없는) 후보는 findNextSource가 영구 제외
        # → 별도 집계(진행률 분모에서 제외). (google_id가 있으면 좌표 없어도 처리 가능)
        cursor.execute("""
            SELECT COUNT(*) FROM `source`
            WHERE region = %s AND google_id IS NULL AND (lat IS NULL OR lon IS NULL)
        """, (region,))
        coordless = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM `google` WHERE region = %s", (region,))
        processed = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM `google-skip` WHERE region = %s", (region,))
        skipped = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM `google-user` WHERE region = %s", (region,))
        user = cursor.fetchone()[0]

        # 진행률은 처리 가능한(좌표 있는) 후보 기준으로 계산해 100%에 도달할 수 있게 함
        processable = total - coordless
        done = processed + skipped + user
        remaining = max(processable - done, 0)
        percentage = round((done / processable * 100), 2) if processable > 0 else 0
        return {
            "region": region,
            "total": total,
            "coordless": coordless,
            "processable": processable,
            "processed": processed,
            "skipped": skipped,
            "user": user,
            "remaining": remaining,
            "percentage": f"{percentage}%"
        }
    except Error as e:
        logger.error(f"Error in getGoogleStatus: {e}")
        return None
    finally:
        cursor.close()
        conn.close()

# --- 4. Seed 도구용 (nearby.py 격자 스캔) ---
# 모든 테이블은 이미 존재한다고 가정합니다(생성은 schema.sql이 일괄 처리).

def loadScannedCenters(region: str, level: int):
    """이미 스캔 완료(에러 아님)한 셀 중심 목록 [(center_lat, center_lng), ...]을 반환합니다.

    재개(resume)용. 좌표 반올림/집합화는 호출측(nearby.py)이 담당합니다.
    """
    logger.info(f"[loadScannedCenters] region: {region}, level: {level}")
    conn = get_db_connection()
    if not conn: return []

    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT center_lat, center_lng FROM `scanned_cells` "
            "WHERE region = %s AND level = %s AND status <> 'error'",
            (region, level),
        )
        return [(r[0], r[1]) for r in cursor.fetchall()]
    except Error as e:
        logger.error(f"Error in loadScannedCenters: {e}")
        return []
    finally:
        cursor.close()
        conn.close()

def upsertSourcePlaces(region: str, places: list):
    """수집한 장소들을 source에 UPSERT합니다.

    places: [(google_id, name, lat, lon), ...] → region을 붙여 (region, google_id, name, lat, lon)로 적재.
    UNIQUE(region, google_id) 기준으로 중복 셀 재수집 시 덮어쓰기.
    """
    if not places:
        return True
    logger.info(f"[upsertSourcePlaces] region: {region}, count: {len(places)}")
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        rows = [(region, pid, name, lat, lon) for (pid, name, lat, lon) in places]
        cursor.executemany("""
            INSERT INTO `source` (region, google_id, name, lat, lon)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                name = VALUES(name), lat = VALUES(lat), lon = VALUES(lon)
        """, rows)
        # 스캔 유입분을 google-source로 마킹(출처=SCAN). source는 그대로, 마커만 멤버십.
        gids = [pid for (pid, _, _, _) in places if pid]
        if gids:
            ph = ",".join(["%s"] * len(gids))
            cursor.execute(f"""
                INSERT IGNORE INTO `google-source` (source_id)
                SELECT id FROM `source` WHERE region = %s AND google_id IN ({ph})
            """, [region] + gids)
        conn.commit()
        return True
    except Error as e:
        logger.error(f"Error in upsertSourcePlaces: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def recordScannedCell(region: str, center_lat: float, center_lng: float,
                      radius_m: float, level: int, result_count: int, status: str):
    """격자 스캔 1개 셀의 결과를 scanned_cells에 기록합니다(재개용)."""
    conn = get_db_connection()
    if not conn: return False

    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO `scanned_cells`
                (region, center_lat, center_lng, radius_m, level, result_count, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (region, center_lat, center_lng, radius_m, level, result_count, status))
        conn.commit()
        return True
    except Error as e:
        logger.error(f"Error in recordScannedCell: {e}")
        return False
    finally:
        cursor.close()
        conn.close()


# --- 4. 실서비스 place로 export (crawl-result → place) ---

# place 스키마에 있을 수도/없을 수도 있는(back 미수정 대비) 선택 컬럼 → 존재할 때만 채운다.
_PLACE_OPTIONAL = ["name_en", "name_jp", "time", "score", "score_top3", "summary"]

def _existingColumns(cursor, table: str, candidates: list) -> list:
    """table에 실제 존재하는 컬럼만 candidates 순서대로 반환."""
    if not candidates: return []
    ph = ",".join(["%s"] * len(candidates))
    cursor.execute(
        f"""SELECT COLUMN_NAME FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME IN ({ph})""",
        [table] + candidates)
    have = {row["COLUMN_NAME"] for row in cursor.fetchall()}
    return [c for c in candidates if c in have]

def _tableExists(cursor, table: str) -> bool:
    cursor.execute(
        """SELECT 1 FROM information_schema.TABLES
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s LIMIT 1""", (table,))
    return cursor.fetchone() is not None

def exportRegionToPlace(region: str):
    """crawl-result(⋈ google)를 실서비스 `place`로 UPSERT(google_id 기준 덮어쓰기)한다.

    - region(=back region.code) → place.region_id 해석. **없으면 중단**(status=error).
    - name_en/name_jp/time/score/score_top3/summary, `place-open`은 스키마에 존재할 때만 채운다(back 미수정 대비).
    - created_at/updated_at/is_deleted는 JPA @PrePersist를 우회하므로 쿼리에 직접 넣는다.
    - place + place-open은 한 트랜잭션(실패 시 롤백).
    반환: {"status": "success"|"error", "exported": n, ...}
    """
    logger.info(f"[exportRegionToPlace] region={region}")
    conn = get_db_connection()
    if not conn: return {"status": "error", "message": "DB 연결 실패"}
    cursor = conn.cursor(dictionary=True)
    try:
        # region.code → region_id (없으면 중단: 사용자 크롤 책임, 조용히 skip 금지)
        cursor.execute("SELECT id FROM `region` WHERE code = %s", (region,))
        reg = cursor.fetchone()
        if not reg:
            return {"status": "error", "message": f"region code '{region}' 없음 — export 중단"}
        region_id = reg["id"]

        opt_cols = _existingColumns(cursor, "place", _PLACE_OPTIONAL)
        has_status = bool(_existingColumns(cursor, "place", ["status"]))
        has_open = _tableExists(cursor, "place-open")

        # 대상: crawl-result(검증통과·미discard·분석완료) ⋈ google(원본 앵커)
        cursor.execute("""
            SELECT g.id AS google_pk, g.google_id, g.name_ko, g.name_en, g.name_jp,
                   g.formattedAddress, g.google_lat, g.google_lon, g.score, g.score_top3,
                   r.place_type, r.price_type, r.recommend_trip_theme_type,
                   r.recommend_season_type, r.recommend_weather_type, r.time, r.summary
            FROM `crawl-result` r
            JOIN `google` g ON g.id = r.source_id AND g.region = r.region
            WHERE r.region = %s
        """, (region,))
        rows = cursor.fetchall()

        wcur = conn.cursor()
        exported = 0
        for row in rows:
            # 필수/enum 컬럼 (place 현행 스키마)
            base = {
                "region_id": region_id,
                "place_type": row["place_type"],
                "google_id": row["google_id"],
                "name": row["name_ko"],
                "address": row["formattedAddress"],
                "lon": row["google_lon"],
                "lat": row["google_lat"],
                "recommend_weather_type": row["recommend_weather_type"],
                "recommend_trip_theme_type": row["recommend_trip_theme_type"],
                "recommend_season_type": row["recommend_season_type"],
                "price_type": row["price_type"],
                "is_deleted": 0,
            }
            if has_status:
                base["status"] = "CRAWLED"  # 크롤 export 보강 완료 (앱 lazy 생성=CREATED와 구분)
            # 존재하는 선택 컬럼만 추가
            for c in opt_cols:
                base[c] = row[c]

            cols = list(base.keys()) + ["created_at", "updated_at"]
            value_ph = ["%s"] * len(base) + ["NOW(6)", "NOW(6)"]
            # 갱신: google_id(키)·created_at 제외 전부 + updated_at
            upd = [c for c in base.keys() if c != "google_id"]
            set_clause = ", ".join(f"`{c}` = VALUES(`{c}`)" for c in upd) + ", `updated_at` = NOW(6)"
            sql = (f"INSERT INTO `place` (" + ", ".join(f"`{c}`" for c in cols) + ") "
                   f"VALUES (" + ", ".join(value_ph) + ") "
                   f"ON DUPLICATE KEY UPDATE " + set_clause)
            wcur.execute(sql, list(base.values()))

            if has_open:
                # 대체키라 UPSERT 불가 → place.id 확보 후 선삭제 + google-open 복사(재실행 idempotent)
                wcur.execute("SELECT id FROM `place` WHERE google_id = %s", (row["google_id"],))
                pid = wcur.fetchone()[0]
                wcur.execute("DELETE FROM `place-open` WHERE place_id = %s", (pid,))
                wcur.execute("""
                    INSERT INTO `place-open` (place_id, day, `open`, `close`)
                    SELECT %s, day, `open`, `close` FROM `google-open` WHERE place_id = %s
                """, (pid, row["google_pk"]))
            exported += 1

        conn.commit()
        wcur.close()
        logger.info(f"[exportRegionToPlace] region={region} region_id={region_id} "
                    f"exported={exported} opt_cols={opt_cols} place_open={has_open}")
        return {"status": "success", "region": region, "region_id": region_id,
                "exported": exported, "optional_columns": opt_cols, "place_open": has_open}
    except Error as e:
        conn.rollback()
        logger.exception(f"Error in exportRegionToPlace (region={region}): {e}")
        return {"status": "error", "message": str(e)}
    finally:
        cursor.close()
        conn.close()


# --- 5. back source (앱 생성 place → 크롤 대상 편입) ---

def ingestBackSource(region: str):
    """앱이 만든 place(status=CREATED)를 크롤 대상 `source`로 편입한다. (INSERT IGNORE, 멱등)

    place.region_id → region.code(=region) 조인. source UNIQUE(region, google_id)로 중복 무시.
    이후 정상 파이프라인(source→google→…→export)이 돌면 export가 google_id UPSERT로
    그 place를 CRAWLED로 갱신한다. 반환: 새로 편입된 건수.
    """
    logger.info(f"[ingestBackSource] region={region}")
    conn = get_db_connection()
    if not conn: return {"status": "error", "message": "DB 연결 실패"}
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id FROM `region` WHERE code = %s", (region,))
        if not cursor.fetchone():
            return {"status": "error", "message": f"region code '{region}' 없음 — 중단"}
        # 1) source에 편입 (단일 source 유지, INSERT IGNORE로 UNIQUE(region,google_id) 중복 무시)
        cursor.execute("""
            INSERT IGNORE INTO `source` (region, google_id, name, lat, lon)
            SELECT r.code, p.google_id, p.name, p.lat, p.lon
            FROM `place` p
            JOIN `region` r ON r.id = p.region_id
            WHERE r.code = %s AND p.status = 'CREATED' AND p.is_deleted = 0
        """, (region,))
        n = cursor.rowcount
        # 2) 그 source 행을 back-source로 마킹(출처=BACK). 이미 스캔 출처(google-source)여도 함께 등록됨.
        cursor.execute("""
            INSERT IGNORE INTO `back-source` (source_id)
            SELECT s.id
            FROM `source` s
            JOIN `place` p ON p.google_id = s.google_id
            JOIN `region` r ON r.id = p.region_id AND r.code = s.region
            WHERE r.code = %s AND p.status = 'CREATED' AND p.is_deleted = 0
        """, (region,))
        conn.commit()
        logger.info(f"[ingestBackSource] region={region} ingested={n}")
        return {"status": "success", "region": region, "ingested": n}
    except Error as e:
        logger.exception(f"Error in ingestBackSource (region={region}): {e}")
        return {"status": "error", "message": str(e)}
    finally:
        cursor.close()
        conn.close()

def getBackSourceStatus(region: str):
    """back source 편입 현황: CREATED 총수/편입됨/대기, CRAWLED 총수."""
    conn = get_db_connection()
    if not conn: return {"status": "error", "message": "DB 연결 실패"}
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("""
            SELECT
              SUM(p.status = 'CREATED')                                AS created_total,
              SUM(p.status = 'CRAWLED')                                AS crawled_total,
              SUM(p.status = 'CREATED' AND bs.source_id IS NOT NULL)   AS ingested,
              SUM(p.status = 'CREATED' AND bs.source_id IS NULL)       AS pending
            FROM `place` p
            JOIN `region` r ON r.id = p.region_id
            LEFT JOIN `source` s ON s.google_id = p.google_id AND s.region = r.code
            LEFT JOIN `back-source` bs ON bs.source_id = s.id
            WHERE r.code = %s AND p.is_deleted = 0
        """, (region,))
        row = cursor.fetchone() or {}
        return {k: int(row.get(k) or 0) for k in ("created_total", "crawled_total", "ingested", "pending")}
    except Error as e:
        logger.error(f"Error in getBackSourceStatus: {e}")
        return {"status": "error", "message": str(e)}
    finally:
        cursor.close()
        conn.close()
