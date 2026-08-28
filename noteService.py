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
SERVICE_PORT = int(os.getenv("NOTE_PORT", "8107"))
MAX_ARTICLES = 5
SITE_NAME = "note"
DEFAULT_RETRY = 2  # 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 서버 시작 시 브라우저 자동 실행
    logger.info("[Startup] Automatically opening browser for login...")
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
    except:
        pass

app = FastAPI(title="Note.com Interactive Service", lifespan=lifespan)

class NoteService:
    def __init__(self):
        self.analysis_path = os.path.join(os.path.dirname(__file__), "mcp", "note_analysis.json")
        self.config = self._load_config()
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.gui = True   # GUI 모드(headful). 로그인 위해 기본 ON. API로 OFF(headless) 전환 가능.

    def _load_config(self):
        try:
            with open(self.analysis_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load note_analysis.json: {e}")
            return {}

    async def start_browser(self):
        """브라우저를 실행합니다. self.gui에 따라 headful(GUI)/headless 결정."""
        if not self.pw:
            self.pw = await async_playwright().start()

        if self.browser:
            try:
                await self.browser.close()
            except:
                pass

        # GUI 모드면 headless=False(창 보임), 아니면 headless=True
        self.browser = await self.pw.chromium.launch(headless=not self.gui)
        self.context = await self.browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36"
        )
        self.page = await self.context.new_page()
        # 로그인 페이지로 이동
        await self.page.goto("https://note.com/login")
        logger.info(f"[Note] Browser opened (GUI={self.gui}, headless={not self.gui}).")

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        # Remove extra whitespaces
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    async def _collect_links(self, list_item_selector: str, link_selector: str) -> list:
        """
        검색 결과에서 기사 링크를 수집합니다.

        note.com 리뉴얼 이후 검색 결과 카드의 클래스명이 휘발성 Tailwind 유틸리티로
        바뀌었기 때문에, list_item_selector가 카드가 아니라 <a> 자체를 가리키는
        flat 모드를 지원합니다(link_selector가 비어있으면 flat 모드).
        ameblo처럼 카드 안에 링크가 중첩된 nested 모드도 그대로 동작합니다.
        """
        href_pattern = self.config.get("link_href_pattern")
        scroll_rounds = int(self.config.get("scroll_rounds", 0))

        links = []
        seen = set()

        for round_idx in range(scroll_rounds + 1):
            items = await self.page.query_selector_all(list_item_selector)
            for item in items:
                if link_selector:
                    link_el = await item.query_selector(link_selector)
                else:
                    # flat 모드: item이 곧 <a>
                    link_el = item
                if not link_el:
                    continue

                href = await link_el.get_attribute("href")
                if not href:
                    continue

                # 상대 경로 처리
                full_link = href if href.startswith("http") else f"https://note.com{href}"
                # 푸터/광고 등 기사가 아닌 링크 배제
                if href_pattern and not re.match(href_pattern, full_link):
                    continue
                if full_link in seen:
                    continue

                seen.add(full_link)
                links.append(full_link)

            if len(links) >= MAX_ARTICLES or round_idx >= scroll_rounds:
                break
            # 결과가 부족하면 lazy load를 유도
            await self.page.mouse.wheel(0, 4000)
            try:
                await self.page.wait_for_timeout(1200)
            except Exception:
                pass

        return links[:MAX_ARTICLES]

    async def _extract_content(self) -> str:
        """노이즈를 제거하고 본문 텍스트를 추출합니다. 주 셀렉터 실패 시 폴백을 시도."""
        # Remove noise (셀렉터에 따옴표가 포함될 수 있으므로 인자로 전달)
        for noise in self.config.get("noise_selectors", []):
            try:
                await self.page.evaluate(
                    "sel => document.querySelectorAll(sel).forEach(el => el.remove())", noise
                )
            except Exception as e:
                logger.debug(f"[Note] noise selector skipped ({noise}): {e}")

        selectors = [self.config.get("content_selector")]
        selectors += self.config.get("content_fallback_selectors", [])

        for selector in selectors:
            if not selector:
                continue
            try:
                content_el = await self.page.query_selector(selector)
            except Exception:
                continue
            if not content_el:
                continue
            text = self._clean_text(await content_el.inner_text())
            if text:
                return text

        return ""

    async def get_raw_text(self, display_name: str) -> str:
        if not self.page:
            logger.error("Browser not opened. Call /open first.")
            return ""

        search_url = self.config.get("search_url_pattern", "").replace("{query}", display_name)
        if not search_url:
            return ""

        all_contents = []
        try:
            # 1. Search Phase (기존 창에서 수행)
            logger.info(f"[Note] Navigating to search: {search_url}")
            # note.com은 Next.js 기반으로 analytics 요청이 계속 붙어 networkidle이 자주 타임아웃됨.
            # domcontentloaded로 진입하고 결과 셀렉터를 명시적으로 기다린다.
            await self.page.goto(search_url, wait_until="domcontentloaded", timeout=30000)

            list_item_selector = self.config.get("list_item_selector")
            link_selector = self.config.get("link_selector") or ""

            try:
                await self.page.wait_for_selector(list_item_selector, timeout=10000)
            except Exception:
                logger.info(f"[Note] No search results found for {display_name}")
                return ""

            # Get article links
            links = await self._collect_links(list_item_selector, link_selector)
            logger.info(f"[Note] Found {len(links)} links for {display_name}")
            if not links:
                return ""

            # 2. Scraping Phase
            content_selector = self.config.get("content_selector")

            for link in links:
                try:
                    logger.info(f"[Note] Scraping article: {link}")
                    await self.page.goto(link, wait_until="domcontentloaded", timeout=20000)
                    await self.page.wait_for_selector(content_selector, timeout=10000)

                    text = await self._extract_content()
                    if text:
                        all_contents.append(text)
                    else:
                        logger.warning(f"[Note] Empty content for {link}")
                except Exception as e:
                    logger.warning(f"[Note] Failed to scrape {link}: {e}")
                    continue

        except Exception as e:
            logger.error(f"[Note] Error during crawling {display_name}: {e}")
            raise e

        return "\n\n---\n\n".join(all_contents) if all_contents else ""

service = NoteService()

@app.get("/open")
async def open_browser():
    """로그인을 위해 브라우저 창을 띄웁니다."""
    await service.start_browser()
    return {"status": "success", "message": "Browser opened. Please login manually."}

@app.post("/restart")
async def restart_browser(gui: bool = None):
    """GUI 모드를 바꿔 브라우저를 재시작합니다. gui=false면 headless(창 안 뜸)."""
    if gui is not None:
        service.gui = gui
    await service.start_browser()
    logger.info(f"[Note] Browser restarted. GUI={service.gui}")
    return {"status": "success", "gui": service.gui}

@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """
    해당 지역의 다음 대상을 찾아 note.com 크롤링을 1건 수행합니다. (통일 계약, 이미 열린 창 사용)

    입력: region, retry(총 시도 횟수)
    출력: {status: done|success|fail, place_id, site_name, display_name, length}
    브라우저 미오픈은 400(선행 조건), 재시도까지 실패하면 status=false로 DB 기록.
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
            logger.warning(f"[note] attempt {attempt}/{attempts} error: {e}")
            raw_text = ""
        if raw_text:
            break
        if attempt < attempts:
            logger.info(f"[note] no data, retry {attempt + 1}/{attempts} for {display_name}")

    # 3. 결과 판별 (status는 BOOLEAN) + DB 저장 (실패도 기록)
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
        "service": "note-crawler",
        "port": SERVICE_PORT,
        "status": "running",
        "browser_open": service.page is not None,
        "gui_mode": service.gui,
    }

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVICE_PORT)
