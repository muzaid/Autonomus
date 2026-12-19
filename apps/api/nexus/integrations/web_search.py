"""Web search through Brave Search, Tavily or a self-hosted SearXNG. Scope `web.search` unlocks
`web_search` (T0, read-only). Results are returned to agents as untrusted data.
"""

from __future__ import annotations

import html
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from nexus.integrations.base import Connector, Scope, SecretField, TestResult, check_base_url, request
from nexus.tools.base import ToolContext, ToolError, ToolNotConfigured

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
TAVILY_URL = "https://api.tavily.com/search"
_TAG = re.compile(r"<[^>]+>")


class WebSearchConfig(BaseModel):
    provider: Literal["brave", "tavily", "searxng"] = Field(title="Search provider")
    base_url: str | None = Field(default=None, max_length=300, title="SearXNG address",
                                 description="Only for SearXNG, e.g. https://search.example.com")
    safe_search: bool = Field(default=True, title="Safe search")

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return check_base_url(v) if v else None


def validate(config: dict[str, Any], secrets: dict[str, Any]) -> str | None:
    cfg = WebSearchConfig.model_validate(config)
    if cfg.provider == "searxng" and not cfg.base_url:
        return "Enter the address of your SearXNG server"
    if cfg.provider in ("brave", "tavily") and not secrets.get("api_key"):
        return f"An API key is required for {cfg.provider.title()}"
    return None


class WebSearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=400, description="What to search the web for")
    count: int = Field(default=5, ge=1, le=10, description="Number of results (1-10)")


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str


class WebSearchOutput(BaseModel):
    provider: str
    query: str
    results: list[SearchResult]


def _clean(text: Any, limit: int) -> str:
    return html.unescape(_TAG.sub("", str(text or ""))).strip()[:limit]


def _result(title: Any, url: Any, snippet: Any) -> SearchResult | None:
    url = str(url or "")
    if urlsplit(url).scheme not in ("http", "https"):
        return None  # never hand agents javascript:, data: or file: links
    return SearchResult(title=_clean(title, 300) or url[:300], url=url[:2000], snippet=_clean(snippet, 600))


def search(config: dict[str, Any], secrets: dict[str, Any], query: str, count: int) -> WebSearchOutput:
    cfg = WebSearchConfig.model_validate(config)
    if cfg.provider == "brave":
        resp = request("Brave Search", "GET", BRAVE_URL,
                       params={"q": query, "count": count, "safesearch": "moderate" if cfg.safe_search else "off"},
                       headers={"X-Subscription-Token": secrets.get("api_key", ""), "Accept": "application/json"})
        items = (resp.json().get("web") or {}).get("results") or []
        rows = [_result(i.get("title"), i.get("url"), i.get("description")) for i in items]
    elif cfg.provider == "tavily":
        resp = request("Tavily", "POST", TAVILY_URL,
                       json={"query": query, "max_results": count, "search_depth": "basic"},
                       headers={"Authorization": f"Bearer {secrets.get('api_key', '')}"})
        rows = [_result(i.get("title"), i.get("url"), i.get("content")) for i in resp.json().get("results") or []]
    else:
        resp = request("SearXNG", "GET", f"{cfg.base_url}/search",
                       params={"q": query, "format": "json", "safesearch": 1 if cfg.safe_search else 0})
        rows = [_result(i.get("title"), i.get("url"), i.get("content")) for i in resp.json().get("results") or []]
    return WebSearchOutput(provider=cfg.provider, query=query, results=[r for r in rows if r][:count])


def test(config: dict[str, Any], secrets: dict[str, Any]) -> TestResult:
    problem = validate(config, secrets)
    if problem:
        return TestResult(False, problem)
    try:
        out = search(config, secrets, "NEXUS connection test", 1)
    except ToolError as exc:
        return TestResult(False, str(exc))
    except ValueError:
        return TestResult(False, "The search service answered with something that isn't JSON")
    return TestResult(True, f"{out.provider} answered a test search ({len(out.results)} result)")


def handle(ctx: ToolContext, args: WebSearchInput) -> WebSearchOutput:
    if ctx.integration is None:
        raise ToolNotConfigured("Web search is not set up in this workspace. Nothing was searched.")
    try:
        return search(ctx.integration.config, ctx.integration.secrets, args.query, args.count)
    except ValueError as exc:
        raise ToolError("The search service answered with something that isn't JSON") from exc


CONNECTOR = Connector(
    key="web_search",
    name="Web search",
    category="web_research",
    description="Let research agents search the web. Results are treated as untrusted content.",
    config_model=WebSearchConfig,
    secret_fields=(SecretField("api_key", "API key", required=False,
                               help="Needed for Brave Search and Tavily; not for SearXNG"),),
    scopes=(Scope("web.search", "Search the web", "T0", "Agents may run web searches (read-only)"),),
    test=test,
    validate=validate,
    test_note="Runs one search for 'NEXUS connection test' (counts against your provider's quota).",
    setup_steps=("Choose a provider: Brave Search or Tavily (API key) or your own SearXNG server.",
                 "For SearXNG, enable the JSON output format in its settings.",
                 "Save, then test the connection."),
    docs_url="https://api-dashboard.search.brave.com/app/documentation/web-search/get-started",
    tools=("web_search",),
)
