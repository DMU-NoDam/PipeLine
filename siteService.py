import logging
import os
import sys
import argparse
from fastapi import FastAPI, HTTPException
import uvicorn
import time

# repo.py 임포트
import repo
# LLM CLI 어댑터 — 어떤 CLI를 쓰는지는 .env의 LLM_PROVIDER가 정한다 (llm_cli.py 참고).
import llm_cli

# --- 1. Configuration (.env) ---
DEFAULT_REGION = os.getenv("REGION_CODE", "jp-tokyo")
SITE_SERVICE_PORT = int(os.getenv("SITE_PORT", "8106"))      # siteService 포트
ANALYSIS_SERVICE_PORT = 8107  # site-llm (분석용 llm.py) 포트
SOURCE_NAME = "site"
DEFAULT_RETRY = 2  # 총 시도 횟수 (마지막까지 실패하면 fail로 DB 기록)
SITE_INSTRUCTION_FILE = "site.md"

# Logging Setup
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
)
logger = logging.getLogger("SiteService")

# --- 2. Site-LLM Manager Class ---
class SiteLLMManager:
    def __init__(self, use_gui: bool = False):
        self.use_gui = use_gui
        self.instruction = ""
        self.load_resources()
        logger.info(f"[Manager] Initialized. GUI Mode: {'ON' if self.use_gui else 'OFF (Headless)'}")

    def load_resources(self):
        """site.md 지침을 초기 1회 로드합니다."""
        if os.path.exists(SITE_INSTRUCTION_FILE):
            with open(SITE_INSTRUCTION_FILE, "r", encoding="utf-8") as f:
                self.instruction = f.read()
            logger.info(f"[Manager] Instruction loaded from {SITE_INSTRUCTION_FILE} ({len(self.instruction)} chars)")
        else:
            self.instruction = "Extract core content from the provided website URL."
            logger.warning(f"[Manager] {SITE_INSTRUCTION_FILE} not found. Using default instruction.")

    async def run_crawl(self, url: str) -> str:
        """LLM CLI를 호출하여 동적 크롤링을 수행합니다. (MCP Playwright 사용)"""
        start_time = time.time()
        
        # GUI 모드일 경우 지침 추가하여 MCP 호출 유도
        gui_instruction = ""
        if self.use_gui:
            gui_instruction = "\n\n[NOTICE: GUI MODE ACTIVE] The browser GUI is enabled. You MUST use 'navigate' to open the site and 'screenshot' to show the initial view. Do not just imagine, actually use the tools."

        full_prompt = f"{self.instruction}{gui_instruction}\n\nTARGET URL: {url}"
        
        # 환경 변수 설정
        env = os.environ.copy()
        env["MCP_PLAYWRIGHT_HEADLESS"] = "false" if self.use_gui else "true"
        # 명시적으로 현재 디렉토리를 PATH에 추가하거나 설정
        cwd = os.getcwd()

        logger.info(f"--- [LLM CALL START] ---")
        logger.info(f"Target URL: {url}")
        logger.info(f"Working Directory: {cwd}")
        
        # agentic=True: MCP(Playwright) 도구를 쓰는 에이전트 작업이라 비대화형에서
        # 권한 프롬프트로 멈추지 않도록 llm_cli가 자동 승인 플래그를 붙인다.
        res = await llm_cli.run_async(full_prompt, agentic=True, env=env, cwd=cwd)
        duration = time.time() - start_time

        if res.failed_to_run:
            logger.error(f"--- [LLM CALL EXCEPTION] ---")
            logger.error(f"Exception: {res.error}")
            return f"STATUS: FAIL - Exception: {res.error}"

        # 로그에 stderr 내용 출력 (MCP 서버 시작 로그 등 확인용)
        stderr_text = res.stderr.strip()
        if stderr_text:
            logger.info(f"[{llm_cli.describe()} stderr]\n{stderr_text}")

        if not res.ok:
            logger.error(f"--- [LLM CALL ERROR] ---")
            logger.error(f"Exit Code: {res.returncode}")
            return f"STATUS: FAIL - CLI Error: {stderr_text}"

        result_text = res.stdout.strip()
        logger.info(f"--- [LLM CALL SUCCESS] ---")
        logger.info(f"Duration: {duration:.2f}s")
        logger.info(f"Result Length: {len(result_text)} chars")
        return result_text

# --- 3. FastAPI App Setup ---
app = FastAPI(title="Site Crawling Manager")
manager = None  # Global manager instance

@app.on_event("startup")
async def startup_event():
    global manager
    llm_cli.check()  # CLI가 PATH에 있는지 기동 시 1회 확인
    # 기본값으로 초기화 (실제 실행 시 인자로 덮어씌워짐)
    if manager is None:
        manager = SiteLLMManager(use_gui=False)

@app.post("/")
async def crawl_one(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """다음 대상을 찾아 site-llm으로 크롤링을 1건 수행합니다. (통일 계약)

    입력: region, retry(총 시도 횟수)
    출력: {status: done|success|fail|skipped, place_id, site_name, display_name, length}
    URL 없으면 skipped(fail 기록), 재시도까지 실패하면 status=false로 DB 기록.
    """
    place = repo.findNextPlace(region, SOURCE_NAME)  # site=이름 미사용(webSiteUri). 언어는 crawl-site.lang

    if not place:
        logger.info(f"[Task] No more places to crawl in {region}")
        return {"status": "done", "message": "No more places"}

    place_id = place['id']
    display_name = place['displayName']
    url = place.get('webSiteUri')

    if not url or url.lower() == 'none' or url == '':
        logger.info(f"[Task] Skipping place_id {place_id} (No URL)")
        repo.saveCrawlData(region, place_id, SOURCE_NAME, False, "No URL")
        return {"status": "skipped", "place_id": place_id, "site_name": SOURCE_NAME,
                "display_name": display_name, "length": 0}

    # Manager를 통해 크롤링 수행 (retry 총 시도)
    raw_text = ""
    status = False
    attempts = max(1, retry)
    for attempt in range(1, attempts + 1):
        raw_text = await manager.run_crawl(url)
        status = bool(raw_text and not raw_text.startswith("STATUS: FAIL"))
        if status:
            break
        if attempt < attempts:
            logger.info(f"[site] fail, retry {attempt + 1}/{attempts} for {url}")

    repo.saveCrawlData(region, place_id, SOURCE_NAME, status, raw_text or "")

    return {"status": "success" if status else "fail", "place_id": place_id,
            "site_name": SOURCE_NAME, "display_name": display_name, "length": len(raw_text or "")}

@app.post("/restart")
async def restart_manager(gui: bool = None):
    """site-llm 설정을 초기화하고 지침을 다시 읽습니다."""
    global manager
    current_gui = gui if gui is not None else manager.use_gui
    logger.info(f"[Control] Restarting Manager. New GUI Mode: {current_gui}")
    manager = SiteLLMManager(use_gui=current_gui)
    return {"message": "Manager restarted", "gui": current_gui}

@app.post("/gui-open")
async def gui_open_crawl(region: str = DEFAULT_REGION, retry: int = DEFAULT_RETRY):
    """
    agy에게 "gui 창 열어줘"라는 프롬프트만 전달하여 크롤링을 수행합니다. (통일 계약)
    """
    place = repo.findNextPlace(region, SOURCE_NAME)  # site=이름 미사용(webSiteUri). 언어는 crawl-site.lang
    if not place:
        return {"status": "done"}

    place_id = place['id']
    display_name = place['displayName']
    url = place.get('webSiteUri')
    if not url:
        repo.saveCrawlData(region, place_id, SOURCE_NAME, False, "No URL")
        return {"status": "skipped", "place_id": place_id, "site_name": SOURCE_NAME,
                "display_name": display_name, "length": 0}

    # 기존 지침 다 무시하고 "gui 창 열어줘"만 전달
    original_instruction = manager.instruction
    manager.instruction = "gui 창 열어줘"

    # 무조건 GUI 모드 활성화
    original_gui = manager.use_gui
    manager.use_gui = True

    try:
        logger.info(f"[Gui-Open] Sending custom prompt for {url}")
        raw_text = ""
        status = False
        attempts = max(1, retry)
        for attempt in range(1, attempts + 1):
            raw_text = await manager.run_crawl(url)
            status = bool(raw_text and not raw_text.startswith("STATUS: FAIL"))
            if status:
                break

        repo.saveCrawlData(region, place_id, SOURCE_NAME, status, raw_text or "")
        return {"status": "success" if status else "fail", "place_id": place_id,
                "site_name": SOURCE_NAME, "display_name": display_name, "length": len(raw_text or "")}
    finally:
        # 원래 상태로 복구
        manager.instruction = original_instruction
        manager.use_gui = original_gui

@app.get("/status")
def get_status():
    return {
        "service": "site-service",
        "port": SITE_SERVICE_PORT,
        "gui_mode": manager.use_gui,
        "instruction_len": len(manager.instruction)
    }

# --- 4. Main Entry Point ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Site Crawling Service with site-llm")
    parser.add_argument("--gui", action="store_true", help="Show browser GUI (Playwright)")
    args = parser.parse_args()

    # 실행 시 GUI 여부 결정
    manager = SiteLLMManager(use_gui=args.gui)
    
    logger.info(f"Starting SiteService on port {SITE_SERVICE_PORT}...")
    uvicorn.run(app, host="0.0.0.0", port=SITE_SERVICE_PORT)
