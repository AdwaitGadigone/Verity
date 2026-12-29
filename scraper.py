"""
scraper.py — Article Content Extractor
========================================

WHAT DOES THIS FILE DO?
When a user gives us a URL, we need to actually go TO that website, download
the page, and pull out the useful parts: the headline, the article text,
the author's name, the publish date, and the domain name.

Think of it like copy-pasting an article, but automated.

LIBRARIES WE USE:
  - requests: A Python library for downloading web pages (like a browser
    but without the visual part — it just gets the raw HTML code)
  - BeautifulSoup (bs4): A library that reads HTML code and lets us search
    through it. HTML is the language web pages are written in.
  - newspaper4k: A smart library that can automatically find and extract
    article content from news websites. It knows where the title, author,
    and body text usually are on a news page.

HOW IT WORKS:
  1. Try newspaper4k first (it's the smartest — handles most news sites)
  2. If that fails, fall back to BeautifulSoup (simpler but more reliable)
  3. Also fetch the homepage HTML (used by other criteria to check for
     About Us / Contact pages)
"""

import ipaddress
import re
import socket
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, UnicodeDammit

# newspaper4k is a library that specializes in extracting article content
# from news websites. It knows where to find the title, author, text, etc.
# We wrap the import in try/except in case it's not installed
try:
    from newspaper import Article
    NEWSPAPER_AVAILABLE = True
except ImportError:
    NEWSPAPER_AVAILABLE = False


# Look like a normal browser, since a lot of news sites block scripts
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_PAGE_BYTES = 5_000_000
MAX_REDIRECTS = 5
MAX_TEXT_CHARS = 8000


class BadLink(ValueError):
    """The link can't be opened. The message is safe to show the user."""


def get_domain(url: str) -> str:
    """'https://www.cbc.ca/news/some-article' -> 'cbc.ca'"""
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _check_link(url: str) -> None:
    """Only public websites. Stops people using Verity to reach private networks."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BadLink("That doesn't look like a web link. It should start with https://")
    try:
        found = socket.getaddrinfo(parsed.hostname, None)
    except (OSError, UnicodeError):
        raise BadLink("Couldn't find that website. Check the link for typos.")
    if not all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in found):
        raise BadLink("Verity can only read public websites.")


def fetch(url: str, timeout: int = 10) -> tuple:
    """Downloads a page. Returns (final url, status code, html)."""
    for _ in range(MAX_REDIRECTS + 1):
        _check_link(url)
        with requests.get(url, timeout=timeout, headers=HEADERS,
                          allow_redirects=False, stream=True) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                continue
            body = b""
            for chunk in response.iter_content(65536):
                body += chunk
                if len(body) >= MAX_PAGE_BYTES:
                    break
            stated = response.encoding if "charset" in response.headers.get("Content-Type", "") else None
            html = UnicodeDammit(body, [stated] if stated else [], is_html=True).unicode_markup
            return url, response.status_code, html or ""
    raise BadLink("That link redirects too many times.")


def _title_from_link(url: str) -> str:
    """'/news/some-article-12345678.html' -> 'Some Article'"""
    slug = urlparse(url).path.rstrip("/").split("/")[-1]
    slug = re.sub(r"\.(html|php|aspx|jsp)$", "", slug, flags=re.IGNORECASE)
    slug = re.sub(r"-\d{6,}", "", slug)
    title = unquote(slug).replace("-", " ").title()
    return title if len(title) > 3 else ""


def _text_from_html(soup) -> str:
    """Pulls the article text out by hand when newspaper4k can't."""
    blocks = [p.get_text().strip() for p in soup.find_all("p") if p.get_text().strip()]

    # Some sites (like Hindustan Times) keep the story in divs instead of <p> tags
    names = ("detail", "story", "article-body", "content")
    for div in soup.find_all("div", class_=lambda c: c and any(n in c.lower() for n in names)):
        text = div.get_text(separator=" ", strip=True)
        # Skip the huge wrappers that hold the whole page
        if 50 < len(text) < 5000 and text not in blocks:
            blocks.append(text)
    return " ".join(blocks)


def _authors_from_html(soup) -> list:
    """Finds author names in the page's tags when newspaper4k misses them."""
    found = [t.get("content") for name in ("author", "byl", "dc.creator")
             for t in soup.find_all("meta", {"name": name})]
    if not any(found):
        found = [t.get("content") for t in soup.find_all("meta", {"property": "article:author"})]
    if not any(found):
        tags = soup.find_all("a", {"rel": "author"}) + \
               soup.find_all(class_=lambda c: c and "author" in c.lower())
        found = [t.get_text() for t in tags]

    authors = []
    for names in found:
        for name in re.split(r",| and ", names or ""):
            name = re.sub(r"^by\s+", "", name.strip(), flags=re.IGNORECASE)
            # Skip links to author pages and whole bios
            if name and not name.startswith("http") and len(name) < 60 and name not in authors:
                authors.append(name)
    return authors


def scrape_url(url: str) -> dict:
    """
    Downloads an article and pulls out the parts the six checks need.
    Raises BadLink if the page can't be opened.
    """
    try:
        final_url, status, html = fetch(url)
    except requests.RequestException as e:
        print(f"[Scraper] {type(e).__name__}: {e}")
        raise BadLink("That website didn't respond. Try pasting the article text instead.")

    # Otherwise the error page gets scored as if it were the article
    if status in (404, 410):
        raise BadLink("That page doesn't exist. Check the link.")
    if status >= 400:
        raise BadLink("That website wouldn't let Verity read the page. Try pasting the article text instead.")

    result = {
        "title": "",
        "text": "",
        "authors": [],
        "publish_date": None,
        "domain": get_domain(final_url),  # after redirects, so short links work
        "url": final_url,
        "homepage_html": "",
        "error": None,
    }

    # newspaper4k handles most news sites on its own
    if NEWSPAPER_AVAILABLE and html:
        try:
            article = Article(final_url)
            article.download(input_html=html)
            article.parse()
            result["title"] = article.title or ""
            result["text"] = article.text or ""
            result["authors"] = article.authors or []
            result["publish_date"] = str(article.publish_date) if article.publish_date else None
        except Exception as e:
            print(f"[Scraper] newspaper4k failed: {e}")

    soup = BeautifulSoup(html, "html.parser")

    if len(result["text"]) < 250:
        by_hand = _text_from_html(soup)
        if len(by_hand) > len(result["text"]):
            result["text"] = by_hand

    if len(result["text"]) < 200:
        summary = soup.find("meta", property="og:description")
        summary = (summary.get("content") or "").strip() if summary else ""
        if summary and summary not in result["text"]:
            result["text"] = f"{summary} {result['text']}".strip()

    if not result["title"]:
        og_title = soup.find("meta", property="og:title")
        result["title"] = (og_title.get("content") if og_title else "") \
            or (soup.title.get_text(strip=True) if soup.title else "")
    blocked = ("access denied", "cloudflare", "just a moment")
    if not result["title"] or any(b in result["title"].lower() for b in blocked):
        result["title"] = _title_from_link(final_url)

    if not result["authors"]:
        result["authors"] = _authors_from_html(soup)

    # The homepage is used to look for About, Contact and Privacy pages
    try:
        parsed = urlparse(final_url)
        result["homepage_html"] = fetch(f"{parsed.scheme}://{parsed.netloc}", timeout=8)[2]
    except (BadLink, requests.RequestException):
        pass

    result["text"] = result["text"][:MAX_TEXT_CHARS]
    result["title"] = result["title"][:300]
    return result


def scrape_text(text: str, title: str = "") -> dict:
    """
    When the user pastes raw text instead of a URL, we wrap it in the
    same dictionary format that scrape_url() returns.

    This way, all 6 criterion modules work the same way regardless of
    whether the input was a URL or pasted text.

    For pasted text, we don't have a domain, authors, or date — those
    criteria will just return neutral (middle) scores.
    """
    return {
        "title": title,
        "text": text[:MAX_TEXT_CHARS],
        "authors": [],
        "publish_date": None,
        "domain": "",         # No domain when text is pasted directly
        "url": "",
        "homepage_html": "",
        "error": None
    }
