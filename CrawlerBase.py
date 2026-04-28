import asyncio
import json
import logging
from pathlib import Path
import time
from time import time
from typing import Any, Dict, List, Optional, Set, Callable, Awaitable
from logging.handlers import RotatingFileHandler
from playwright.async_api import (
    async_playwright,
    TimeoutError as PlaywrightTimeoutError,
)
from dataclasses import dataclass, field, asdict


@dataclass
class CrawlerConfig:
    extract_item_from_page: Callable[..., Awaitable[Dict]]
    folder_path: Optional[str]
    input_file: str
    output_file: str
    headless: bool = True
    slow_mo: int = 0
    nav_retries: int = 2
    goto_timeout: int = 30_000
    default_timeout: int = 10_000
    reset_page_batch: int = 50
    block_types: Set[str] = field(default_factory=lambda: {"image", "media", "font"})
    log_level: int = logging.INFO
    error_log_file: str = "errors.jsonl"
    log_file: str = "crawler.log"


class CrawlerBase:
    def __init__(self, **kwargs):
        self.cfg = CrawlerConfig(**kwargs)
        self.current_errors: Optional[Dict[str, Any]] = None
        self._setup_logging()

    def _setup_logging(self):
        logger = logging.getLogger()
        logger.setLevel(self.cfg.log_level)

        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )

        file_handler = RotatingFileHandler(
            self.cfg.log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)

        logger.handlers.clear()
        logger.addHandler(file_handler)
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        logger.addHandler(console)

    def _resolve_path(self, filename: str) -> str:
        if self.cfg.folder_path:
            return str(Path(self.cfg.folder_path) / filename)
        return filename

    async def setupPage(self, playwright, blocking: bool = False):
        browser = await playwright.chromium.launch(
            headless=self.cfg.headless, slow_mo=self.cfg.slow_mo
        )
        context = await browser.new_context()
        page = await context.new_page()
        page.set_default_timeout(self.cfg.default_timeout)
        if blocking:
            await page.route("**/*", self.block_resources)
        return browser, context, page

    def save_jsonl(self, item: Dict, filename: Optional[str] = None):
        target = filename or self.cfg.output_file
        target_path = self._resolve_path(target)

        Path(target_path).parent.mkdir(parents=True, exist_ok=True)

        try:
            with open(target_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        except Exception as e:
            logging.error(f"Failed to save item to {target_path}: {e}")

    def log_error(self, field_name, source, err):
        msg = f"{source}: {type(err).__name__}: {str(err)}"

        if self.current_errors is not None:
            self.current_errors.setdefault("errors", {})
            self.current_errors["errors"].setdefault(field_name, []).append(msg)

    async def block_resources(self, route, request):
        try:
            if request.resource_type in self.cfg.block_types:
                await route.abort()
            else:
                await route.continue_()
        except Exception as e:
            logging.debug(f"block_resources error: {e}")

    def load_links(self) -> Optional[List[str]]:
        file_path = Path(self._resolve_path(self.cfg.input_file))

        if not file_path.exists():
            logging.error("File not found: %s", file_path)
            return None

        try:
            lines = []
            with open(file_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        lines.append(json.loads(line))
        except Exception as e:
            logging.exception("Failed to load JSON: %s", e)
            return None

        return lines

    async def navigate_with_retry(self, page, url: str) -> bool:
        for attempt in range(1, self.cfg.nav_retries + 1):
            try:
                await page.goto(
                    url, wait_until="domcontentloaded", timeout=self.cfg.goto_timeout
                )
                return True
            except PlaywrightTimeoutError:
                logging.warning(
                    "Timeout navigating %s (%d/%d)", url, attempt, self.cfg.nav_retries
                )
                await asyncio.sleep(attempt)
            except Exception as e:
                logging.warning(
                    "Error navigating %s (%d/%d): %s",
                    url,
                    attempt,
                    self.cfg.nav_retries,
                    e,
                )
                await asyncio.sleep(0.5)
        return False

    async def process_one_url(self, page, url: str) -> bool:
        self.current_errors = {"url": url}

        nav_ok = await self.navigate_with_retry(page, url)
        if not nav_ok:
            self.log_error("navigation", "goto", Exception("nav_failed"))
            return False

        try:
            data = await self.cfg.extract_item_from_page(self, page, url)
            if not data:
                self.log_error(
                    "extract", "extract_item_from_page", Exception("no_data")
                )
                return False

            if isinstance(data, list):
                for item in data:
                    self.save_jsonl(item)

            elif isinstance(data, dict):
                self.save_jsonl(data)

        except Exception as e:
            self.log_error("extract", "extract_item_from_page", e)
            return False

        if self.current_errors and self.current_errors.get("errors"):
            self.save_jsonl(self.current_errors, self.cfg.error_log_file)

        self.current_errors = None
        return True

    async def reset_page_if_needed(self, processed, page, context):
        if processed > 0 and processed % self.cfg.reset_page_batch == 0:
            try:
                await page.close()
            except Exception:
                pass

            page = await context.new_page()
            page.set_default_timeout(self.cfg.default_timeout)
        return page

    async def get_text(
        self, locator, field_name: str, strip: bool = True
    ) -> Optional[str]:
        try:
            txt = await locator.text_content()
            if txt is None:
                return None
            return txt.strip() if strip else txt
        except Exception as e:
            self.log_error(field_name, "get_text", e)
            return None

    async def get_all_texts(self, locator, field_name: str) -> List[str]:
        try:
            texts = await locator.all_inner_texts()
            return [t.strip() for t in texts if t and t.strip()]
        except Exception as e:
            self.log_error(field_name, "get_all_texts", e)
            return []

    async def get_attribute(self, locator, name: str, field_name: str) -> Optional[str]:
        try:
            val = await locator.get_attribute(name)
            return val.strip() if isinstance(val, str) else val
        except Exception as e:
            self.log_error(field_name, "get_attribute", e)
            return None

    async def get_inner_html(self, locator, field_name: str) -> Optional[str]:
        try:
            html = await locator.inner_html()
            return html.strip() if isinstance(html, str) else html
        except Exception as e:
            self.log_error(field_name, "get_inner_html", e)
            return None

    async def count(self, locator, field_name: str) -> int:
        try:
            return await locator.count()
        except Exception as e:
            self.log_error(field_name, "count", e)
            return 0

    async def close_if_appears(self, page, selector, timeout=3000):
        try:
            element = await page.wait_for_selector(
                selector, state="visible", timeout=timeout
            )
            if element:
                await element.click()
                logging.info(f"Đã đóng popup: {selector}")
                await page.wait_for_timeout(500)
        except:
            pass

    async def cleanup(self, page, context, browser, start_time, processed):
        # 1. Đóng page
        if page:
            try:
                await page.close()
            except Exception as e:
                logging.debug("Error closing page: %s", e)

        # 2. Đóng context (cookie, session...)
        if context:
            try:
                await context.close()
            except Exception as e:
                logging.debug("Error closing context: %s", e)

        # 3. Đóng browser (tiến trình chromium)
        if browser:
            try:
                await browser.close()
            except Exception as e:
                logging.error("Error closing browser: %s", e)

        # 4. Tính toán và log thời gian
        elapsed = time() - start_time
        # Tránh lỗi chia cho 0 nếu crawl quá nhanh hoặc không có link
        speed = processed / elapsed if elapsed > 0 else 0

        logging.info("-" * 30)
        logging.info("CRAWL COMPLETED")
        logging.info("Total processed: %d links", processed)
        logging.info("Time elapsed:    %.1fs", elapsed)
        logging.info("Average speed:   %.2f links/s", speed)
        logging.info("-" * 30)

    async def execute(self):
        all_links = self.load_links()
        if not all_links:
            return

        total = len(all_links)
        logging.info("Starting crawl: %d links", total)

        MAX_RETRIES = 3
        start_time = time()
        processed = 0

        async with async_playwright() as pw:
            browser, context, page = await self.setupPage(pw)

            try:
                for attempt in range(MAX_RETRIES):
                    if not all_links:
                        break

                    if attempt > 0:
                        logging.info(
                            "Retry attempt %d with %d failed links",
                            attempt,
                            len(all_links),
                        )

                    failed_links = []

                    for line in all_links:
                        url = line if isinstance(line, str) else line.get("url")
                        if not url:
                            continue

                        page = await self.reset_page_if_needed(processed, page, context)
                        processed += 1
                        logging.info("[%d/%d] %s", processed, total, url)

                        try:
                            result = await self.process_one_url(page, url)
                            if not result:
                                failed_links.append(line)
                        except Exception as e:
                            logging.error("Error crawling %s: %s", url, e)
                            failed_links.append(line)

                        await asyncio.sleep(0.05)

                    all_links = failed_links
                    if all_links:
                        logging.warning(
                            "Attempt %d completed with %d failed links, retrying...",
                            attempt,
                            len(all_links),
                        )

                if all_links:
                    logging.warning(
                        "Failed to crawl %d links after %d attempts",
                        len(all_links),
                        MAX_RETRIES,
                    )

            except KeyboardInterrupt:
                logging.warning("Stopped by user")
            finally:
                await self.cleanup(page, context, browser, start_time, processed)
