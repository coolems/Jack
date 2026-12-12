"""Fetch URL function - extracts content from a webpage with SSRF protection."""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "fetch_url",
        "description": "Fetch readable text (title + article, ~8000 chars) from one URL. Not for JS-heavy sites - use browser tools.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Direct link to a webpage."
                }
            },
            "required": ["url"]
        }
    }
}

import asyncio
import logging
import random
import re
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

# Single source of truth for SSRF validation + transport-level pinning (2026-09).
# ensure_url_not_ssrff: fast logged pre-check on the initial URL.
# safe_session: every connection -- including ALL redirect hops and IP-literal targets --
# is resolved once, validated against private/reserved ranges, and pinned to those exact
# IPs inside the connector. No global state, no monkeypatching, asyncio-only.
from tools.ssrf_guard import ensure_url_not_ssrff, safe_session, SSRFError

logger = logging.getLogger("COOLEMS.Tools.Web")

# (2026-11 review fix A6) HARD CAP on the response body. `await response.read()`
# buffers the WHOLE body in RAM with no limit, so a 300 MB "webpage" (or a
# malicious/compressed bomb) used to land entirely in the process. fetch_url only ever
# returns 8000 chars of extracted text, so anything past this cap is useless anyway.
MAX_FETCH_BYTES = 4 * 1024 * 1024


async def _read_capped(response, cap: int) -> bytes:
    """Stream the body in chunks and stop at *cap* bytes.

    Returns at most *cap* bytes; a longer body is truncated (never buffered whole).
    Declared Content-Length above the cap is refused BEFORE any byte is read.
    """
    declared = response.headers.get("Content-Length")
    if declared:
        try:
            if int(declared) > cap:
                logger.warning(
                    f"fetch_url: refusing {response.url} - declared Content-Length "
                    f"{int(declared):,} bytes exceeds the {cap:,} byte cap"
                )
                return b""
        except (TypeError, ValueError):
            pass  # bogus header -> fall through to the streamed cap

    chunks = []
    total = 0
    async for chunk in response.content.iter_chunked(64 * 1024):
        remaining = cap - total
        if remaining <= 0:
            logger.warning(f"fetch_url: body of {response.url} truncated at {cap:,} bytes")
            break
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
        chunks.append(chunk)
        total += len(chunk)
        if total >= cap:
            logger.warning(f"fetch_url: body of {response.url} truncated at {cap:,} bytes")
            break
    return b"".join(chunks)


# --- Payload kind: XML must never reach the HTML parser ------------------------
# fetch_url receives ARBITRARY bodies. An XML document (RSS/Atom feed, sitemap,
# SOAP/WSDL reply, XML API response) fed to bs4's "html.parser" produces
# XMLParsedAsHTMLWarning on stderr and nonsense afterwards: there is no <article>/
# <main> to extract and usually no <title>. Detect that exact case up front and
# return the decoded document as readable text - no HTML parser involved, so the
# warning cannot occur.
_XML_DECL = re.compile(r"^\s*<\?xml", re.I)
_HTML_START = re.compile(r"<\s*(?:!doctype\s+html|html|head|body)\b", re.I)
_TITLE_TAG = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _looks_like_xml(content: bytes) -> bool:
    """True for genuinely XML payloads (not XHTML, which parses as HTML fine).

    Mirrors bs4's own check: an XML declaration with no HTML tag near the start.
    """
    head = content[:2000].decode("utf-8-sig", "ignore")
    if not _XML_DECL.match(head):
        return False
    return _HTML_START.search(head[:500]) is None


def _xml_title(text: str) -> str:
    """First <title> element of an XML document, tag-free ('' when absent)."""
    match = _TITLE_TAG.search(text)
    if not match:
        return ""
    title = match.group(1).replace("<![CDATA[", "").replace("]]>", "")
    return re.sub(r"<[^>]+>", "", title).strip()[:300]


def _xml_text_result(content: bytes, final_url: str, content_type: str) -> str:
    """Readable-text result for an XML payload: title + the document text itself."""
    text = content.decode("utf-8", "replace")
    body = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    kind = (content_type or "unknown").split(";")[0].strip()
    result = f"Title: {_xml_title(text) or 'No title'}\nURL: {final_url}\n\n"
    result += f"=== DOCUMENT CONTENT (XML, {kind}) ===\n"
    result += body[:8000]
    if len(body) > 8000:
        result += "\n\n[Content truncated...]"
    return result


async def fetch_url(url: str) -> str:
    """Fetch and extract content from a URL with SSRF protection (asyncio-native)."""

    # --- SSRF Check on initial URL (shared module, strict + fail-closed) ---
    try:
        ensure_url_not_ssrff(url)
    except Exception as e:  # SSRFError or any validation failure -> hard stop, no fallback
        logger.error(f"SSRF blocked by fetch_url (no fallback): {e!r} — url={url}")
        return "Error: Access blocked for security."

    user_agents = [
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    ]
    headers = {
        'User-Agent': random.choice(user_agents),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
    }

    try:
        # SSRF pinning happens INSIDE safe_session's connector (2026-09 rewrite):
        # each hostname is resolved once, validated, and pinned for the session --
        # redirects are covered by construction because every new connection goes
        # through PinnedConnector._resolve_host. No hooks, no global state.
        async with safe_session(timeout=20) as session:
            async with session.get(url, headers=headers, allow_redirects=True) as response:
                if response.status >= 400:
                    return f"HTTP Error: {response.status} for url: {url}"
                # Capped streaming read (A6) - never buffers an unbounded body.
                content = await _read_capped(response, MAX_FETCH_BYTES)
                final_url = str(response.url)
                content_type = response.headers.get("Content-Type", "")

        # XML/feed/sitemap bodies: return the text as-is instead of HTML-parsing them
        # (an HTML parser on XML is wrong and emits XMLParsedAsHTMLWarning).
        if _looks_like_xml(content):
            return _xml_text_result(content, final_url, content_type)

        soup = BeautifulSoup(content, 'html.parser')

        # Remove unwanted elements
        for script in soup(["script", "style", "nav", "header", "footer", "aside", "iframe", "noscript"]):
            script.decompose()

        title = soup.title.string if soup.title else "No title"
        result = f"Title: {title}\nURL: {final_url}\n\n"

        # Look for articles
        articles = soup.find_all('article')
        if len(articles) > 1:
            result += f"=== NEWS ARTICLES ({len(articles)} found) ===\n\n"
            for i, article in enumerate(articles[:20]):
                h = article.find(['h1', 'h2', 'h3', 'h4'])
                if h:
                    headline = h.get_text(strip=True)
                    if headline and len(headline) > 5:
                        link = article.find('a', href=True)
                        href = link['href'] if link else ''
                        p = article.find('p')
                        summary = p.get_text(strip=True)[:150] if p else ''
                        result += f"{i+1}. {headline}\n"
                        if summary and len(summary) > 20:
                            result += f"   {summary}...\n"
                        if href:
                            if href.startswith('/'):
                                href = urljoin(final_url, href)
                            result += f"   Link: {href}\n"
                        result += "\n"
            if len(articles) > 20:
                result += f"[...and {len(articles) - 20} more articles]\n"
        else:
            # Extract main content
            main_content = soup.find('article') or soup.find('main') or soup.find('div', class_=re.compile(r'(content|article|main|post)', re.I)) or soup.body
            if main_content:
                text = main_content.get_text(separator='\n', strip=True)
            else:
                text = soup.get_text(separator='\n', strip=True)

            lines = [l.strip() for l in text.splitlines() if l.strip() and len(l.strip()) > 3]
            text = '\n'.join(lines)
            result += "=== PAGE CONTENT ===\n"
            result += text[:8000]
            if len(text) > 8000:
                result += "\n\n[Content truncated...]"

        return result

    except SSRFError as e:
        # Pinned-IP contract violation (redirect to private target, DNS rebinding, ...)
        # -> hard stop, no fallback.
        logger.error(f"SSRF protection triggered in fetch_url: {e}")
        return "Error: Access blocked for security."
    except asyncio.TimeoutError:
        return f"Timeout: The website took too long to respond. URL: {url}"
    except aiohttp.ClientError as e:
        msg = str(e) or type(e).__name__
        if 'resolve' in msg.lower() or 'dns' in msg.lower():
            return f"Fetch error: could not resolve host for {url}"
        return f"Fetch error: {msg}"
    except Exception as e:
        return f"Fetch error: {str(e)}"
