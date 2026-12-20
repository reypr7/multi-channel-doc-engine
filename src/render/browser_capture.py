import os
import shutil
import struct
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from playwright.sync_api import sync_playwright

ERROR_PHRASES = (
    "500 internal error",
    "internal server error",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway timeout",
    "404 not found",
    "403 forbidden",
    "access denied",
    "verify you are human",
    "just a moment...",
    "enable javascript and cookies",
    "unusual traffic",
)


def find_browser():
    candidates = [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return shutil.which("brave") or shutil.which("chrome") or shutil.which("msedge")


def strip_chrome(page):
    page.evaluate("""() => {
  const junk = [
    "header", "nav", "footer", "aside",
    "[role=banner]", "[role=navigation]", "[role=complementary]",
    "section[data-area=sidebar]", "[data-testid=sidebar]", ".results--sidebar",
    ".js-sidebar-ads", "[data-testid*=promo]", "[class*=BrowserPromo]",
    "#b_header", "#b_context", ".header-wrapper", ".b_scopebar",
    ".AppHeader", ".js-header-wrapper", ".footer", "#header"
  ];
  junk.forEach(sel => document.querySelectorAll(sel).forEach(el => el.remove()));
  const mainCol = document.querySelector("section[data-area=mainline], #links_wrapper, #b_results");
  if (mainCol) { mainCol.style.maxWidth = "1060px"; mainCol.style.width = "1060px"; mainCol.style.margin = "0 auto"; }
  document.documentElement.style.scrollbarWidth = "none";
}""")



def extract_valid_target_url(raw_href: str, target_domain: str) -> str | None:
    if not raw_href:
        return None
    href = raw_href.strip()
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    # Unwrap DuckDuckGo /l/?uddg= redirect links if present
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg", [])
        if uddg:
            href = unquote(uddg[0])
            parsed = urlparse(href)
    if parsed.scheme not in ("http", "https"):
        return None
    host = parsed.netloc.lower()
    if host == target_domain or host.endswith("." + target_domain):
        if "/login" not in parsed.path and "/search" not in parsed.path:
            return href
    return None


def check_png_visual_variance(png_path: Path) -> bool:
    try:
        from PIL import Image
        import numpy as np
        arr = np.asarray(Image.open(png_path).convert("L"), dtype=np.float32)
        return float(arr.std()) > 14.0
    except Exception:
        return png_path.exists() and png_path.stat().st_size > 35000


def verify_page_capture(page, response, png_path: Path, min_text_len: int = 160) -> tuple[bool, str]:
    if response is not None and response.status >= 400:
        return False, f"HTTP {response.status}"

    try:
        title = (page.title() or "").lower()
        body_text = (page.evaluate("() => document.body ? document.body.innerText : ''") or "").strip()
    except Exception as exc:
        return False, f"DOM read error: {exc}"

    lower_blob = (title + "\n" + body_text[:1200]).lower()
    for phrase in ERROR_PHRASES:
        if phrase in lower_blob:
            return False, f"Matched error signature '{phrase}'"

    if len(body_text) < min_text_len:
        return False, f"Insufficient content ({len(body_text)} chars)"

    if not check_png_visual_variance(png_path):
        return False, "Low visual variance (blank/solid error screen)"

    return True, "OK"


def search_and_capture_verified(page, query: str, out_path: Path, target_domain: str = "github.com"):
    encoded = query.replace(" ", "+")
    providers = [
        ("duckduckgo.com", f"https://duckduckgo.com/?q={encoded}&ia=web", "article, [data-testid='result'], .result"),
        ("bing.com", f"https://www.bing.com/search?q={encoded}", "li.b_algo"),
        ("search.brave.com", f"https://search.brave.com/search?q={encoded}", ".snippet[data-type='web']"),
    ]

    for label, url, wait_sel in providers:
        print(f"[AUTO-CAPTURE] Trying {label}: {url}")
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=25000)
            try:
                page.wait_for_selector(wait_sel, timeout=10000)
            except Exception:
                pass
            page.wait_for_timeout(1300)
            strip_chrome(page)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(300)

            page.screenshot(path=str(out_path))
            ok, reason = verify_page_capture(page, resp, out_path)
            if not ok:
                print(f"[AUTO-RECHECK FAILED] {label} rejected ({reason}) -> switching to next fallback...")
                continue

            target_href = None
            box = {"x": 120, "y": 40, "width": 820, "height": 170}
            candidates = page.locator(wait_sel)
            for i in range(min(candidates.count(), 10)):
                card = candidates.nth(i)
                if not card.is_visible():
                    continue
                links = card.locator("a[href]")
                for j in range(min(links.count(), 6)):
                    clean_url = extract_valid_target_url(links.nth(j).get_attribute("href") or "", target_domain)
                    if clean_url:
                        target_href = clean_url
                        cb = card.bounding_box()
                        if cb and cb["width"] > 180 and cb["y"] < 1400:
                            box = {
                                "x": max(0, cb["x"] - 16),
                                "y": max(0, cb["y"] - 12),
                                "width": min(1120, cb["width"] + 48),
                                "height": min(240, cb["height"] + 20),
                            }
                        break
                if target_href:
                    break

            w, h = struct.unpack(">II", out_path.read_bytes()[16:24])
            print(f"[VERIFIED] {label} passed all quality gates ({w}x{h}), target={target_href}")
            return {
                "display_url": f"{label}/search?q={encoded}",
                "target_href": target_href,
                "dims": (w, h),
                "box": box,
            }
        except Exception as exc:
            print(f"[AUTO-RECHECK FAILED] {label} exception ({exc}) -> switching to next fallback...")

    raise RuntimeError(f"All search providers failed auto-recheck for query: {query}")


def open_url_verified(page, url: str, out_path: Path, wait_sel: str, viewport_height: int = 6200, max_retries: int = 2):
    if not url or not url.startswith(("http://", "https://")):
        raise ValueError(f"Refusing invalid URL: {url!r}")

    for attempt in range(1, max_retries + 1):
        print(f"[AUTO-CAPTURE] Loading {url} (attempt {attempt}/{max_retries})...")
        page.set_viewport_size({"width": 1280, "height": 1800})
        resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if wait_sel:
            try:
                page.wait_for_selector(wait_sel, timeout=14000)
            except Exception:
                pass
        page.wait_for_timeout(1200)
        strip_chrome(page)
        page.set_viewport_size({"width": 1280, "height": viewport_height})
        page.wait_for_timeout(1400)
        strip_chrome(page)
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(300)

        page.screenshot(path=str(out_path))
        ok, reason = verify_page_capture(page, resp, out_path)
        if ok:
            w, h = struct.unpack(">II", out_path.read_bytes()[16:24])
            print(f"[VERIFIED] {url} passed all quality gates ({w}x{h}) -> {out_path}")
            return (w, h)
        print(f"[AUTO-RECHECK FAILED] {url} rejected ({reason}), retrying...")

    raise RuntimeError(f"Failed verification after {max_retries} attempts: {url}")