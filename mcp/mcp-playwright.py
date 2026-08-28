import asyncio
import base64
import os
import sys
import traceback
from typing import Optional, Any
from mcp.server.fastmcp import FastMCP
import playwright.async_api as playwright_api
# MCP Server Initialization
note_analyst_app = FastMCP("note-analyst")

class BrowserManager:
    def __init__(self):
        self.browser: Optional[playwright_api.Browser] = None
        self.context: Optional[playwright_api.BrowserContext] = None
        self.page: Optional[playwright_api.Page] = None
        self._playwright_context_manager = None
        self._playwright = None

    async def get_page(self) -> playwright_api.Page:
        if not self.browser:
            try:
                self._playwright_context_manager = playwright_api.async_playwright()
                self._playwright = await self._playwright_context_manager.start()
                
                # Launch browser (Headless mode based on environment variable)
                headless_env = os.environ.get("MCP_PLAYWRIGHT_HEADLESS", "false").lower()
                is_headless = headless_env == "true"
                
                logger_name = "playwright-mcp"
                print(f"[{logger_name}] Launching browser: headless={is_headless}", file=sys.stderr)

                self.browser = await self._playwright.chromium.launch(
                    headless=is_headless, 
                    slow_mo=500 if not is_headless else 0,
                    args=["--no-sandbox", "--disable-setuid-sandbox"]
                )
                self.context = await self.browser.new_context(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                )
                self.page = await self.context.new_page()
                
                # Stealth 적용
                try:
                    from playwright_stealth import Stealth
                    await Stealth().apply_stealth_async(self.page)
                except Exception as stealth_error:
                    print(f"Stealth application failed: {stealth_error}", file=sys.stderr)
                
            except Exception as e:
                error_msg = f"Browser launch failed: {str(e)}\n{traceback.format_exc()}"
                print(error_msg, file=sys.stderr)
                raise Exception(error_msg)
        return self.page

    async def close(self):
        try:
            if self.browser:
                await self.browser.close()
                self.browser = None
            if self._playwright:
                await self._playwright_context_manager.__aexit__(None, None, None)
                self._playwright = None
                self._playwright_context_manager = None
            self.page = None
            self.context = None
        except Exception as e:
            print(f"Close error: {str(e)}", file=sys.stderr)

browser_manager = BrowserManager()

@note_analyst_app.tool()
async def close_browser() -> str:
    """Closes the current browser window."""
    try:
        await browser_manager.close()
        return "Browser window closed."
    except Exception as e:
        return f"Close failed: {str(e)}"

@note_analyst_app.tool()
async def restart_browser() -> str:
    """Closes the current browser and restarts it."""
    try:
        await browser_manager.close()
        await browser_manager.get_page()
        return "Browser restarted with GUI (headless=False)."
    except Exception as e:
        return f"Restart failed: {str(e)}"

@note_analyst_app.tool()
async def navigate(url: str) -> str:
    """Navigates to the specified website URL."""
    try:
        page = await browser_manager.get_page()
        response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        return f"Successfully navigated to {url} (Status: {response.status if response else 'N/A'})"
    except Exception as e:
        return f"Navigate failed: {str(e)}"

@note_analyst_app.tool()
async def click(selector: str) -> str:
    """Clicks on a specific element identified by a CSS selector."""
    try:
        page = await browser_manager.get_page()
        await page.wait_for_selector(selector, state="visible", timeout=5000)
        await page.click(selector)
        return f"Clicked element: {selector}"
    except Exception as e:
        return f"Click failed for {selector}: {str(e)}"

@note_analyst_app.tool()
async def fill(selector: str, text: str) -> str:
    """Fills an input field with the provided text."""
    try:
        page = await browser_manager.get_page()
        await page.wait_for_selector(selector, state="visible", timeout=5000)
        await page.fill(selector, text)
        return f"Filled '{text}' into {selector}"
    except Exception as e:
        return f"Fill failed for {selector}: {str(e)}"

@note_analyst_app.tool()
async def wait_for(selector: str, timeout: int = 5000) -> str:
    """Waits for a specific element to appear in the DOM."""
    try:
        page = await browser_manager.get_page()
        await page.wait_for_selector(selector, state="attached", timeout=timeout)
        return f"Element {selector} is now present."
    except Exception as e:
        return f"Wait failed or timed out for {selector}: {str(e)}"

@note_analyst_app.tool()
async def get_html() -> str:
    """Returns the full DOM structure of the current page for analysis."""
    try:
        page = await browser_manager.get_page()
        content = await page.content()
        return content
    except Exception as e:
        return f"Failed to get HTML: {str(e)}"

@note_analyst_app.tool()
async def screenshot() -> str:
    """Captures a screenshot of the current page and returns it as a Base64 string."""
    try:
        page = await browser_manager.get_page()
        screenshot_bytes = await page.screenshot(full_page=False)
        base64_image = base64.b64encode(screenshot_bytes).decode('utf-8')
        return f"data:image/png;base64,{base64_image}"
    except Exception as e:
        return f"Failed to take screenshot: {str(e)}"

@note_analyst_app.tool()
async def evaluate(script: str) -> Any:
    """Executes custom JavaScript on the current page."""
    try:
        page = await browser_manager.get_page()
        result = await page.evaluate(script)
        return str(result)
    except Exception as e:
        return f"JS evaluation failed: {str(e)}"

@note_analyst_app.tool()
async def press(key: str) -> str:
    """Simulates a key press."""
    try:
        page = await browser_manager.get_page()
        await page.keyboard.press(key)
        return f"Pressed key: {key}"
    except Exception as e:
        return f"Key press failed: {str(e)}"

if __name__ == "__main__":
    note_analyst_app.run()
