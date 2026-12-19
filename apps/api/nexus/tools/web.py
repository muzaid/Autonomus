"""web_fetch (T0): read a public web page as text, with SSRF protection.

Only http/https on ports 80/443; every hop (including redirects) must resolve exclusively to public
IP addresses; response size and time are capped. Fetched content is returned to the agent wrapped
as untrusted data by the executor.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, Field

from nexus.tools.base import ToolContext, ToolError

MAX_BYTES = 2_000_000
MAX_CHARS = 20_000
MAX_REDIRECTS = 3
ALLOWED_TYPES = ("text/", "application/json", "application/xhtml", "application/xml")


class WebFetchInput(BaseModel):
    url: str = Field(min_length=8, max_length=2000, description="Absolute http(s) URL of a public page")


class WebFetchOutput(BaseModel):
    url: str
    status: int
    title: str | None
    content_type: str
    text: str
    truncated: bool


class BlockedURL(ToolError):
    pass


def _resolve(host: str) -> list[str]:
    try:
        return list({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    except socket.gaierror as exc:
        raise ToolError(f"Could not resolve host {host!r}") from exc


def check_url(url: str, resolver=_resolve) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedURL("Only http and https URLs are allowed")
    if parts.username or parts.password:
        raise BlockedURL("URLs with embedded credentials are not allowed")
    host = parts.hostname
    if not host:
        raise BlockedURL("URL has no host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise BlockedURL("Only ports 80 and 443 are allowed")
    if host.lower() in ("localhost",) or host.lower().endswith((".localhost", ".local", ".internal")):
        raise BlockedURL("Local hostnames are not allowed")
    for ip in resolver(host):
        addr = ipaddress.ip_address(ip.split("%")[0])
        if not addr.is_global or addr.is_multicast:
            raise BlockedURL("URL resolves to a private or reserved address")


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title: str | None = None
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title and self.title is None:
            self.title = data.strip()[:300]
        elif not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str | None, str]:
    p = _TextExtractor()
    p.feed(html)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return p.title, text


def fetch(url: str, *, client: httpx.Client | None = None, resolver=_resolve) -> WebFetchOutput:
    owns = client is None
    client = client or httpx.Client(timeout=15.0, follow_redirects=False, headers={"User-Agent": "NEXUS-AI/0.1"})
    try:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            check_url(current, resolver)
            with client.stream("GET", current) as r:
                if r.is_redirect:
                    current = urljoin(current, r.headers.get("location", ""))
                    continue
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if not ctype.startswith(ALLOWED_TYPES):
                    raise ToolError(f"Unsupported content type {ctype or 'unknown'}")
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
                raw = body[:MAX_BYTES].decode(r.encoding or "utf-8", errors="replace")
                title, text = html_to_text(raw) if "html" in ctype else (None, raw)
                return WebFetchOutput(
                    url=current, status=r.status_code, title=title, content_type=ctype,
                    text=text[:MAX_CHARS], truncated=len(text) > MAX_CHARS or len(body) > MAX_BYTES,
                )
        raise ToolError("Too many redirects")
    except httpx.HTTPError as exc:
        raise ToolError(f"Fetch failed: {type(exc).__name__}") from exc
    finally:
        if owns:
            client.close()


def handle(ctx: ToolContext, args: WebFetchInput) -> WebFetchOutput:
    return fetch(args.url)
