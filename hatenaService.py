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
SERVICE_PORT = int(os.getenv("HATENA_PORT", "8112"))
MAX_ARTICLES = 5
SITE_NAME = "hatena"
DEFAULT_RETRY = 2  # 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 서버 시작 시 브라우저 자동 실행
    logger.info("[Startup] Automatically opening browser for Hatena crawler...")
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

app = FastAPI(title="Hatena Crawling Service", lifespan=lifespan)

class HatenaService:
    def __init__(self):
        self.analysis_path = os.path.join(os.path.dirname(__file__), "mcp", "hatena_analysis.json")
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
            logger.error(f"Failed to load hatena_analysis.json: {e}")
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
        logger.info(f"[Hatena] Browser opened (GUI={self.gui}, headless={not self.gui}).")

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        # 불필요한 연속 공백 및 줄바꿈 정리
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    async def _submit_search(self, display_name: str) -> bool:
        """
        검색 폼에 질의를 입력하고 결과 렌더를 기다립니다.

        はてな 통합검색은 Google CSE 오버레이라서 검색 URL 직접 진입이 불가능합니다.
        (해시 #gsc.q= 는 cold load에서 실행되지 않고, cse.google.com 직접 진입도 빈 셸)
        따라서 입력창 fill + Enter 후 CSE가 카드를 렌더할 때까지 폴링합니다.
        """
        top_url = self.config.get("search_top_url", "https://www.hatena.ne.jp/o/search/top")
        input_selector = self.config.get("search_input_selector", "input[name=search]")
        submit_key = self.config.get("submit_key", "Enter")
        list_item_selector = self.config.get("list_item_selector")

        logger.info(f"[Hatena] Navigating to search top: {top_url}")
        await self.page.goto(top_url, wait_until="domcontentloaded", timeout=30000)

        await self.page.wait_for_selector(input_selector, timeout=15000)
        await self.page.fill(input_selector, display_name)
        await self.page.press(input_selector, submit_key)

        # CSE는 XHR로 결과를 채우므로 셀렉터 등장까지 대기 (URL은 바뀌지 않음)
        try:
            await self.page.wait_for_selector(list_item_selector, timeout=15000)
            return True
        except Exception:
            logger.info(f"[Hatena] No search results rendered for {display_name}")
            return False

    async def _collect_links(self) -> list:
        """검색 결과에서 기사 링크를 수집합니다. (중복 제거 + 광고/비기사 배제)"""
        list_item_selector = self.config.get("list_item_selector")
        link_selector = self.config.get("link_selector", "a.gs-title[href]")
        href_pattern = self.config.get("link_href_pattern")
        ad_selectors = self.config.get("ad_container_selectors", [])

        items = await self.page.query_selector_all(list_item_selector)
        links = []
        seen = set()

        for item in items:
            # CSE 광고 블록 내부 카드는 배제
            if ad_selectors:
                in_ad = await item.evaluate(
                    "(el, sels) => sels.some(s => !!el.closest(s))", ad_selectors
                )
                if in_ad:
                    continue

            link_el = await item.query_selector(link_selector)
            if not link_el:
                continue

            href = await link_el.get_attribute("href")
            if not href:
                continue

            # 상대 경로 처리
            full_link = href if href.startswith("http") else f"https://www.hatena.ne.jp{href}"
            # 블로그 기사만 통과 (b.hatena.ne.jp 북마크 페이지 등 배제)
            if href_pattern and not re.match(href_pattern, full_link):
                logger.debug(f"[Hatena] skip non-entry link: {full_link}")
                continue
            # a.gs-title이 제목/표시URL로 2번 나오므로 중복 제거
            if full_link in seen:
                continue

            seen.add(full_link)
            links.append(full_link)
            if len(links) >= MAX_ARTICLES:
                break

        return links

    async def _extract_content(self) -> str:
        """
        노이즈를 제거하고 본문 텍스트를 추출합니다.

        はてなブログ는 테마/광고에 따라 .entry-content가 2개 존재할 수 있고
        (첫 번째가 광고 슬롯인 경우가 있음) 첫 매치가 빈 요소일 수 있어,
        content_pick=longest면 매치 중 가장 긴 텍스트를 선택합니다.
        """
        # Remove noise (셀렉터에 따옴표가 포함될 수 있으므로 인자로 전달)
        for noise in self.config.get("noise_selectors", []):
            try:
                await self.page.evaluate(
                    "(selector) => document.querySelectorAll(selector).forEach(el => el.remove())", noise
                )
            except Exception as e:
                logger.debug(f"[Hatena] noise selector skipped ({noise}): {e}")

        pick_longest = self.config.get("content_pick") == "longest"
        selectors = [self.config.get("content_selector")]
        selectors += self.config.get("content_fallback_selectors", [])

        body = ""
        for selector in selectors:
            if not selector:
                continue
            try:
                if pick_longest:
                    els = await self.page.query_selector_all(selector)
                else:
                    el = await self.page.query_selector(selector)
                    els = [el] if el else []
            except Exception:
                continue

            best = ""
            for el in els:
                text = self._clean_text(await el.inner_text())
                if len(text) > len(best):
                    best = text
            if best:
                body = best
                break

        if not body:
            return ""

        # 제목/날짜는 .entry-content 밖이라 별도 수집해 앞에 붙인다 (장소명이 제목에만 있는 경우가 많음)
        head = []
        for key in ("title_selector", "date_selector"):
            selector = self.config.get(key)
            if not selector:
                continue
            try:
                el = await self.page.query_selector(selector)
            except Exception:
                continue
            if el:
                value = self._clean_text(await el.inner_text())
                if value:
                    head.append(value)

        return " ".join(head + [body]) if head else body

    async def get_raw_text(self, display_name: str) -> str:
        if not self.page:
            logger.error("Browser not opened. Call /open first.")
            return ""

        all_contents = []
        try:
            # 1. Search Phase (폼 입력 방식)
            if not await self._submit_search(display_name):
                return ""

            links = await self._collect_links()
            logger.info(f"[Hatena] Found {len(links)} links for {display_name}")
            if not links:
                return ""

            # 2. Scraping Phase
            content_selector = self.config.get("content_selector")

            for link in links:
                try:
                    logger.info(f"[Hatena] Scraping article: {link}")
                    await self.page.goto(link, wait_until="domcontentloaded", timeout=20000)

                    try:
                        await self.page.wait_for_selector(content_selector, timeout=10000)
                    except Exception:
                        # 테마에 따라 주 셀렉터가 없을 수 있으므로 폴백 추출을 그대로 시도
                        logger.warning(f"[Hatena] Content selector not found in {link}, trying fallbacks")

                    text = await self._extract_content()
                    if text:
                        all_contents.append(text)
                    else:
                        logger.warning(f"[Hatena] Empty content for {link}")
                except Exception as e:
                    logger.warning(f"[Hatena] Failed to scrape {link}: {e}")
                    continue

        except Exception as e:
            logger.error(f"[Hatena] Error during crawling {display_name}: {e}")
            raise e

        return "\n\n---\n\n".join(all_contents) if all_contents else ""

service = HatenaService()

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
    logger.info(f"[Hatena] Browser restarted. GUI={service.gui}")
    return {"status": "success", "gui": service.gui}

@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """
    해당 지역의 다음 대상을 찾아 はてな 크롤링을 1건 수행합니다. (통일 계약)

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
            logger.warning(f"[hatena] attempt {attempt}/{attempts} error: {e}")
            raw_text = ""
        if raw_text:
            break
        if attempt < attempts:
            logger.info(f"[hatena] no data, retry {attempt + 1}/{attempts} for {display_name}")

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
        "service": "hatena-crawler",
        "port": SERVICE_PORT,
        "status": "running",
        "browser_open": service.page is not None,
        "gui_mode": service.gui,
    }

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVICE_PORT)
