"""A web search that needs no key, for a local brain (the engine's own web search is a service of Anthropic's).

DuckDuckGo's plain HTML page is asked and read: titles, addresses and extracts. The query leaves the machine,
nothing else does.
"""

import html
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import httpx

URL = "https://html.duckduckgo.com/html/"
AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
LINK = re.compile(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
EXTRACT = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.S)


@dataclass
class Result:
    title: str
    url: str
    extract: str


def _plain(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", markup)).split())


def _address(href: str) -> str:
    """The result's own address: the page sometimes wraps it in a redirection of its own."""
    href = html.unescape(href)
    if "duckduckgo.com/l/" in href:
        return parse_qs(urlsplit(href).query).get("uddg", [href])[0]
    return href


def parse(page: str) -> list[Result]:
    extracts = [_plain(e) for e in EXTRACT.findall(page)]
    return [Result(_plain(title), _address(href), extracts[i] if i < len(extracts) else "")
            for i, (href, title) in enumerate(LINK.findall(page))]


async def search(query: str, limit: int = 6) -> list[Result]:
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": AGENT}) as http:
        page = await http.get(URL, params={"q": query})
        page.raise_for_status()
    return parse(page.text)[:limit]
