import os
import httpx
import asyncio
import re
import html
import logging
from fastapi import FastAPI, HTTPException
import uvicorn

# repo.py 임포트
import repo

# --- Configuration (.env) ---
NAVER_CLIENT_ID = os.getenv("NAVER_CLIENT_ID", "")
NAVER_CLIENT_SECRET = os.getenv("NAVER_CLIENT_SECRET", "")
NAVER_DISPLAY_COUNT = 20
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
SERVICE_PORT = int(os.getenv("NAVER_PORT", "8105"))
SITE_NAME = "naver"
DEFAULT_RETRY = 2  # 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Naver Blog Crawling Service")

class NaverBlogService:
    def __init__(self):
        self.client_id = NAVER_CLIENT_ID
        self.client_secret = NAVER_CLIENT_SECRET
        self.endpoint = "https://openapi.naver.com/v1/search/blog.json"

    def _clean_html(self, text: str) -> str:
        if not text:
            return ""
        # Remove <b> and </b> tags
        text = re.sub(r'</?b>', '', text)
        # Decode HTML entities
        text = html.unescape(text)
        # Space Cleanup
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    async def get_raw_text(self, display_name: str) -> str:
        headers = {
            "X-Naver-Client-Id": self.client_id,
            "X-Naver-Client-Secret": self.client_secret
        }
        params = {
            "query": display_name,
            "display": NAVER_DISPLAY_COUNT,
            "sort": "sim"
        }

        logger.info(f"[Naver API Request] URL: {self.endpoint}, Params: {params}")

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(self.endpoint, headers=headers, params=params, timeout=10.0)
                logger.info(f"[Naver API Response] Status: {response.status_code}")
                response.raise_for_status()
                data = response.json()
                logger.info(f"[Naver API Raw Data] {data}")
                
                items = data.get("items", [])
                logger.info(f"[Naver API Data] Items found: {len(items)}")
                
                if not items:
                    return ""

                cleaned_texts = [self._clean_html(item.get("description", "")) for item in items]
                valid_texts = [t for t in cleaned_texts if t]

                # 글 경계 보존: validate.py가 글 단위로 쪼개 검증하므로 공용 구분자로 join
                return "\n\n---\n\n".join(valid_texts) if valid_texts else ""

        except Exception as e:
            logger.error(f"[Naver] Error fetching data for {display_name}: {e}")
            return ""

service = NaverBlogService()

@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """
    해당 지역의 다음 대상을 찾아 크롤링을 1건 수행합니다. (통일 계약)

    입력: region, retry(총 시도 횟수)
    출력: {status: done|success|fail, place_id, site_name, display_name, length}
    재시도까지 실패하면 status=false로 DB에 기록합니다.
    """
    # 1. 대상 찾기
    place = repo.findNextPlace(region, SITE_NAME)  # 검색 언어는 crawl-site.lang

    if not place:
        return {"status": "done", "message": f"No more places to crawl in region: {region}"}

    place_id = place['id']
    display_name = place['displayName']
    logger.info(f"[*] Processing place_id: {place_id}, name: {display_name}")

    # 2. 크롤링 수행 (retry 총 시도)
    raw_text = ""
    attempts = max(1, retry)
    for attempt in range(1, attempts + 1):
        try:
            raw_text = await service.get_raw_text(display_name)
        except Exception as e:
            logger.warning(f"[naver] attempt {attempt}/{attempts} error: {e}")
            raw_text = ""
        if raw_text:
            break
        if attempt < attempts:
            logger.info(f"[naver] no data, retry {attempt + 1}/{attempts} for {display_name}")

    # 3. 결과 판별 (status는 BOOLEAN) + DB 저장 (실패도 기록)
    status = bool(raw_text)
    saved = repo.saveCrawlData(region, place_id, SITE_NAME, status, raw_text or "")
    if not saved:
        logger.error(f"[!] Failed to save crawl data for place_id: {place_id}")
        raise HTTPException(status_code=500, detail="Database save failed")

    return {
        "status": "success" if status else "fail",
        "place_id": place_id,
        "site_name": SITE_NAME,
        "display_name": display_name,
        "length": len(raw_text or ""),
    }

@app.get("/status")
def get_status():
    return {"service": "naver-crawler", "port": SERVICE_PORT, "status": "running"}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVICE_PORT)
