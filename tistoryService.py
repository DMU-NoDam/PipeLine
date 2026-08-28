import logging
import json
import os
import re
from urllib.parse import quote
from fastapi import FastAPI, HTTPException
import uvicorn
from playwright.async_api import async_playwright
from contextlib import asynccontextmanager

# repo.py 임포트
import repo

# --- Configuration (.env) ---
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
SERVICE_PORT = int(os.getenv("TISTORY_PORT", "8113"))
MAX_ARTICLES = 5
SITE_NAME = "tistory"
DEFAULT_RETRY = 2  # 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)

# Logging Setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 서버 시작 시 브라우저 자동 실행 (티스토리는 로그인 불필요)
    logger.info("[Startup] Automatically opening browser for Tistory crawler...")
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


app = FastAPI(title="Tistory Crawling Service", lifespan=lifespan)


class TistoryService:
    def __init__(self):
        self.analysis_path = os.path.join(os.path.dirname(__file__), "mcp", "tistory_analysis.json")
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
            logger.error(f"Failed to load tistory_analysis.json: {e}")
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
        logger.info(f"[Tistory] Browser opened (GUI={self.gui}, headless={not self.gui}).")

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        # 불필요한 연속 공백 및 줄바꿈 정리
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    def _query_variants(self, display_name: str) -> list:
        """검색어 폴백 목록을 만듭니다. (project.md 'TODO 검색 실패 시 쿼리 폴백' 구현)

        장소명 전체 → 띄어쓰기 단위로 뒤에서부터 토큰을 하나씩 떼며 단계적으로 넓힙니다.
        예: 'MEGA돈키호테 카미츠루마점' → ['MEGA돈키호테 카미츠루마점', 'MEGA돈키호테']
        지점 접미사(~점)까지 포함하면 그 지점을 콕 집은 글이 적어 결과가 빈약하기 때문입니다.

        두 가지로 광검색을 막습니다(둘 중 먼저 걸리는 쪽이 적용).
        - max_query_drops: 떼어낼 수 있는 토큰 수 상한(기본 1 = 지점명 하나만 제거)
        - min_query_tokens: 남길 최소 토큰 수(기본 1)

        max_query_drops가 필요한 이유(실측): 티스토리 검색은 토큰 AND라 로마자 지점명이
        들어가면 쉽게 0건이 되어 폴백이 자주 발동한다. 이때 상한이 없으면
        'MEGA Don Quijote' → 'MEGA Don' → 'MEGA'까지 내려가는데, 'MEGA' 단독은 564건이
        잡히지만 내용은 MEGA 파일 동기화 프로그램·MegaETH 코인 글이다.
        브랜드명이 조각나면 장소와 무관한 글이 대량으로 들어온다.
        """
        tokens = (display_name or "").split()
        if not tokens:
            return []

        min_tokens = max(1, int(self.config.get("min_query_tokens", 1)))
        max_drops = max(0, int(self.config.get("max_query_drops", 1)))
        floor = max(min_tokens, len(tokens) - max_drops)

        variants = []
        for end in range(len(tokens), floor - 1, -1):
            q = " ".join(tokens[:end])
            if q and q not in variants:
                variants.append(q)
        return variants

    async def _collect_links(self) -> list:
        """검색 결과에서 게시글 링크를 수집합니다.

        list_item_selector가 카드가 아니라 <a> 자체를 가리키는 flat 모드를 지원합니다
        (link_selector가 비어있으면 flat 모드). 카드 안에 링크가 중첩된 nested 모드도 동작합니다.
        검색 결과에는 커스텀 도메인 블로그가 섞여 나오므로 host를 제한하지 않고
        link_href_pattern(경로 형태)으로 게시글만 골라냅니다.
        """
        list_item_selector = self.config.get("list_item_selector")
        link_selector = self.config.get("link_selector") or ""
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

                # 검색 결과의 블로그는 host가 제각각(커스텀 도메인 포함)이라
                # 문자열 결합으로 절대경로를 만들 수 없다 → DOM이 해석한 el.href를 그대로 쓴다.
                try:
                    full_link = await link_el.evaluate("el => el.href")
                except Exception:
                    full_link = None
                if not full_link:
                    continue

                # 서비스 페이지(www/notice)·게시글이 아닌 링크 배제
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
        """노이즈를 제거하고 본문 텍스트를 추출합니다.

        폴백은 '첫 매치 채택'(순차)입니다. 길이 기준(longest)으로 고르면
        태그·댓글까지 포함하는 잉여 래퍼(.entry-content 등)가 항상 이겨 노이즈가 늘어납니다.
        """
        # 애드센스가 .contents_style 내부에 삽입되므로 추출 전에 제거
        for noise in self.config.get("noise_selectors", []):
            try:
                await self.page.evaluate(
                    "sel => document.querySelectorAll(sel).forEach(el => el.remove())", noise
                )
            except Exception as e:
                logger.debug(f"[Tistory] noise selector skipped ({noise}): {e}")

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

    async def _search(self, query: str) -> list:
        """검색어로 게시글 링크 목록을 얻습니다. 0건이면 빈 리스트."""
        pattern = self.config.get("search_url_pattern", "")
        if not pattern:
            return []

        # 한글 + 공백이 들어가므로 반드시 URL 인코딩
        search_url = pattern.replace("{query}", quote(query))
        logger.info(f"[Tistory] Navigating to search: {search_url}")
        await self.page.goto(search_url, wait_until="domcontentloaded", timeout=30000)

        # 검색 결과는 클라이언트 XHR로 렌더된다. 이동 직후 DOM을 읽으면 빈 결과로 보이므로
        # 결과 셀렉터를 명시적으로 기다린다. 이 타임아웃이 곧 '0건' 판정이다.
        # (0건이면 .list_tistory_top 자체가 없고 .empty_area가 뜬다)
        list_item_selector = self.config.get("list_item_selector")
        try:
            await self.page.wait_for_selector(list_item_selector, timeout=10000)
        except Exception:
            logger.info(f"[Tistory] No search results for query: {query}")
            return []

        links = await self._collect_links()
        logger.info(f"[Tistory] Found {len(links)} links for query: {query}")
        return links

    async def _scrape(self, links: list) -> list:
        """게시글들을 순회하며 본문을 수집합니다. 개별 실패는 건너뜁니다."""
        contents = []
        content_selector = self.config.get("content_selector")

        for link in links:
            try:
                logger.info(f"[Tistory] Scraping article: {link}")
                await self.page.goto(link, wait_until="domcontentloaded", timeout=20000)

                try:
                    await self.page.wait_for_selector(content_selector, timeout=10000)
                except Exception:
                    # 스킨에 따라 주 셀렉터가 없을 수 있다 → 폴백에 맡기고 계속 진행
                    logger.warning(f"[Tistory] Primary content selector not found in {link}, trying fallbacks")

                text = await self._extract_content()
                if text:
                    contents.append(text)
                else:
                    logger.warning(f"[Tistory] Empty content for {link}")
            except Exception as e:
                logger.warning(f"[Tistory] Failed to scrape {link}: {e}")
                continue

        return contents

    async def get_raw_text(self, display_name: str) -> str:
        if not self.page:
            logger.error("Browser not opened. Call /open first.")
            return ""

        try:
            for query in self._query_variants(display_name):
                links = await self._search(query)
                if not links:
                    continue

                contents = await self._scrape(links)
                if contents:
                    # 글 경계 보존: validate.py가 글 단위로 쪼개 검증하므로 공용 구분자로 join
                    return "\n\n---\n\n".join(contents)

                logger.info(f"[Tistory] All articles empty for query '{query}', falling back")
        except Exception as e:
            logger.error(f"[Tistory] Error during crawling {display_name}: {e}")
            raise e

        return ""


service = TistoryService()


@app.get("/open")
async def open_browser():
    """브라우저 창을 수동으로 여는 엔드포인트 (티스토리는 로그인 불필요)"""
    await service.start_browser()
    return {"status": "success", "message": "Browser opened."}


@app.post("/restart")
async def restart_browser(gui: bool = None):
    """GUI 모드를 바꿔 브라우저를 재시작합니다. gui=false면 headless(창 안 뜸)."""
    if gui is not None:
        service.gui = gui
    await service.start_browser()
    logger.info(f"[Tistory] Browser restarted. GUI={service.gui}")
    return {"status": "success", "gui": service.gui}


@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """
    해당 지역의 다음 대상을 찾아 tistory.com 크롤링을 1건 수행합니다. (통일 계약)

    입력: region, retry(총 시도 횟수)
    출력: {status: done|success|fail, place_id, site_name, display_name, length}
    재시도까지 실패하면 status=false로 DB에 기록합니다.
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
    #    retry는 네트워크/렌더 실패용. '0건'은 get_raw_text 내부의 쿼리 폴백이 담당한다.
    raw_text = ""
    attempts = max(1, retry)
    for attempt in range(1, attempts + 1):
        try:
            raw_text = await service.get_raw_text(display_name)
        except Exception as e:
            logger.warning(f"[tistory] attempt {attempt}/{attempts} error: {e}")
            raw_text = ""
        if raw_text:
            break
        if attempt < attempts:
            logger.info(f"[tistory] no data, retry {attempt + 1}/{attempts} for {display_name}")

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
    return {
        "service": "tistory-crawler",
        "port": SERVICE_PORT,
        "status": "running",
        "browser_open": service.page is not None,
        "gui_mode": service.gui,
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVICE_PORT)
