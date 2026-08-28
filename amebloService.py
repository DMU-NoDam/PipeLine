import asyncio
import logging
import json
import os
import re
from fastapi import FastAPI, HTTPException
import uvicorn
from playwright.async_api import async_playwright
from contextlib import asynccontextmanager

# repo.py 임포트
import repo

# --- Configuration (.env) ---
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
SERVICE_PORT = int(os.getenv("AMEBLO_PORT", "8108"))
MAX_ARTICLES = 5
SITE_NAME = "ameblo"
DEFAULT_RETRY = 2  # 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 서버 시작 시 브라우저 자동 실행
    logger.info("[Startup] Automatically opening browser for Ameblo crawler...")
    try:
        await service.start_browser()
    except Exception as e:
        logger.error(f"Failed to start browser on startup: {e}")
    yield
    # 서버 종료 시 브라우저 정리
    try:
        if service.browser:
            await service.browser.close()
        if service.pw:
            await service.pw.stop()
    except Exception as e:
        logger.error(f"Error closing browser: {e}")

app = FastAPI(title="Ameblo Crawling Service", lifespan=lifespan)

class AmebloService:
    def __init__(self):
        self.analysis_path = os.path.join(os.path.dirname(__file__), "mcp", "ameblo_analysis.json")
        self.config = self._load_config()
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.gui = False  # 기본 headless. 로그인 불필요. (API로 ON 전환 가능)

    def _load_config(self):
        try:
            with open(self.analysis_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load ameblo_analysis.json: {e}")
            return {}

    async def start_browser(self):
        """브라우저를 실행합니다. self.gui에 따라 headful(GUI)/headless 결정."""
        if not self.pw:
            self.pw = await async_playwright().start()

        if self.browser:
            try:
                await self.browser.close()
            except Exception:
                pass

        self.browser = await self.pw.chromium.launch(headless=not self.gui)
        self.context = await self.browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36"
        )
        self.page = await self.context.new_page()
        logger.info(f"[Ameblo] Browser opened (GUI={self.gui}, headless={not self.gui}).")

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        # 불필요한 연속 공백 및 줄바꿈 정리
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    async def get_raw_text(self, display_name: str) -> str:
        if not self.page:
            logger.error("Browser not opened. Call /open first.")
            return ""

        search_url_pattern = self.config.get("search_url_pattern", "https://search.ameba.jp/search.html?q={query}")
        search_url = search_url_pattern.replace("{query}", display_name)
        if not search_url:
            return ""

        all_contents = []
        try:
            # 1. Search Phase
            logger.info(f"[Ameblo] Navigating to search: {search_url}")
            await self.page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
            
            list_item_selector = self.config.get("list_item_selector", "li.PcEntryListItem")
            link_selector = self.config.get("link_selector", "a.PcEntryListItem_Link")
            
            try:
                await self.page.wait_for_selector(list_item_selector, timeout=8000)
            except Exception:
                logger.info(f"[Ameblo] No search results found for {display_name}")
                return ""
            
            # Get article links
            articles = await self.page.query_selector_all(list_item_selector)
            links = []
            for article in articles[:MAX_ARTICLES]:
                link_el = await article.query_selector(link_selector)
                if link_el:
                    href = await link_el.get_attribute("href")
                    if href:
                        full_link = href if href.startswith('http') else f"https://ameblo.jp{href}"
                        links.append(full_link)

            logger.info(f"[Ameblo] Found {len(links)} links for {display_name}")

            # 2. Scraping Phase
            content_selector = self.config.get("content_selector", "#entryBody, .skin-entryBody")
            noise_selectors = self.config.get("noise_selectors", [])

            for link in links:
                try:
                    logger.info(f"[Ameblo] Scraping article: {link}")
                    await self.page.goto(link, wait_until="domcontentloaded", timeout=20000)
                    
                    try:
                        await self.page.wait_for_selector(content_selector, timeout=10000)
                    except Exception:
                        logger.warning(f"[Ameblo] Content selector not found in {link}")
                        continue

                    # Remove noise
                    for noise in noise_selectors:
                        await self.page.evaluate(
                            '(selector) => document.querySelectorAll(selector).forEach(el => el.remove())', 
                            noise
                        )

                    content_el = await self.page.query_selector(content_selector)
                    if content_el:
                        text = await content_el.inner_text()
                        cleaned = self._clean_text(text)
                        if cleaned:
                            all_contents.append(cleaned)
                except Exception as e:
                    logger.warning(f"[Ameblo] Failed to scrape {link}: {e}")
                    continue

        except Exception as e:
            logger.error(f"[Ameblo] Error during crawling {display_name}: {e}")
            raise e

        return "\n\n---\n\n".join(all_contents) if all_contents else ""

service = AmebloService()

@app.get("/open")
async def open_browser():
    """브라우저 창을 수동으로 여는 엔드포인트"""
    await service.start_browser()
    return {"status": "success", "message": "Browser opened."}

@app.post("/restart")
async def restart_browser(gui: bool = None):
    """GUI 모드를 바꿔 브라우저를 재시작합니다. gui=false면 headless(창 안 뜸)."""
    if gui is not None:
        service.gui = gui
    await service.start_browser()
    logger.info(f"[Ameblo] Browser restarted. GUI={service.gui}")
    return {"status": "success", "gui": service.gui}

@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """
    해당 지역의 다음 대상을 찾아 ameblo.jp 크롤링을 1건 수행합니다.
    """
    if not service.page:
        raise HTTPException(status_code=400, detail="Browser is not open. Call /open first.")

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
            logger.warning(f"[ameblo] attempt {attempt}/{attempts} error: {e}")
            raw_text = ""
        if raw_text:
            break
        if attempt < attempts:
            logger.info(f"[ameblo] no data, retry {attempt + 1}/{attempts} for {display_name}")

    # 3. 결과 판별 + DB 저장
    status = bool(raw_text)
    saved = repo.saveCrawlData(region, place_id, SITE_NAME, status, raw_text or "")
    if not saved:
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
    return {
        "service": "ameblo-crawler",
        "port": SERVICE_PORT,
        "status": "running",
        "browser_open": service.page is not None,
        "gui_mode": service.gui,
    }

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVICE_PORT)
