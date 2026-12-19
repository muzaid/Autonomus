"""GitHub issues. `issues.read` unlocks `github_list_issues` (T0); `issues.write` unlocks
`github_create_issue` (T2, approval-gated). Calls are limited to an administrator-chosen list of
repositories, checked by the policy engine before anything runs.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from nexus.integrations.base import Connector, Scope, SecretField, TestResult, check_base_url, request
from nexus.tools.base import ToolContext, ToolError, ToolNotConfigured

REPO = r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$"
_REPO = re.compile(REPO)
API_VERSION = "2022-11-28"


class GitHubConfig(BaseModel):
    repositories: list[str] = Field(min_length=1, max_length=50, title="Repositories",
                                    description="owner/name, one per line. Agents can reach only these.")
    api_base_url: str = Field(default="https://api.github.com", max_length=300, title="API address",
                              description="Change only for GitHub Enterprise Server, e.g. https://github.example.com/api/v3")

    @field_validator("repositories")
    @classmethod
    def _repos(cls, v: list[str]) -> list[str]:
        out = []
        for r in v:
            r = r.strip()
            if not _REPO.match(r) or ".." in r:
                raise ValueError(f"{r!r} is not in owner/name form")
            if r.lower() not in (x.lower() for x in out):
                out.append(r)
        return out

    @field_validator("api_base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        return check_base_url(v)


def _headers(secrets: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {secrets.get('token', '')}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION}


def _allowed(config: dict[str, Any], repo: str) -> str | None:
    """The configured spelling of `repo`, or None if it isn't allowlisted (GitHub names are case-insensitive)."""
    return next((r for r in config.get("repositories", []) if r.lower() == repo.lower()), None)


def check_args(config: dict[str, Any], tool: str, args: dict[str, Any]) -> str | None:
    repo = str(args.get("repository", ""))
    if _allowed(config, repo) is None:
        return f"Repository {repo!r} is not in the GitHub integration's allowed list"
    return None


def test(config: dict[str, Any], secrets: dict[str, Any]) -> TestResult:
    cfg = GitHubConfig.model_validate(config)
    try:
        me = request("GitHub", "GET", f"{cfg.api_base_url}/user", headers=_headers(secrets)).json()
        missing, read_only = [], []
        for repo in cfg.repositories:
            try:
                info = request("GitHub", "GET", f"{cfg.api_base_url}/repos/{repo}", headers=_headers(secrets)).json()
            except ToolError:
                missing.append(repo)
                continue
            perms = info.get("permissions") or {}
            if perms and not (perms.get("push") or perms.get("triage") or perms.get("maintain") or perms.get("admin")):
                read_only.append(repo)
    except ToolError as exc:
        return TestResult(False, str(exc))
    except ValueError:
        return TestResult(False, "GitHub answered with something that isn't JSON")
    if missing:
        return TestResult(False, f"Signed in as {me.get('login')}, but can't see: {', '.join(missing)}")
    note = f" Read-only on {', '.join(read_only)}: creating issues there will fail." if read_only else ""
    return TestResult(True, f"Signed in as {me.get('login')}; {len(cfg.repositories)} repositories reachable.{note}")


# ---------------------------------------------------------------- tools

class ListIssuesInput(BaseModel):
    repository: str = Field(pattern=REPO, description="owner/name; must be in the integration's allowed list")
    state: Literal["open", "closed", "all"] = "open"
    labels: list[str] = Field(default_factory=list, max_length=5)
    limit: int = Field(default=20, ge=1, le=50)


class Issue(BaseModel):
    number: int
    title: str
    state: str
    url: str
    author: str | None
    labels: list[str]
    created_at: str | None
    body: str


class ListIssuesOutput(BaseModel):
    repository: str
    issues: list[Issue]


class CreateIssueInput(BaseModel):
    repository: str = Field(pattern=REPO, description="owner/name; must be in the integration's allowed list")
    title: str = Field(min_length=1, max_length=256)
    body: str = Field(default="", max_length=20_000)
    labels: list[str] = Field(default_factory=list, max_length=10)


class CreateIssueOutput(BaseModel):
    repository: str
    number: int
    url: str


def _resolved(ctx: ToolContext, repo: str) -> tuple[GitHubConfig, dict[str, Any], str]:
    if ctx.integration is None:
        raise ToolNotConfigured("GitHub is not set up in this workspace. Nothing was done.")
    cfg = GitHubConfig.model_validate(ctx.integration.config)
    allowed = _allowed(ctx.integration.config, repo)
    if allowed is None:  # defence in depth; policy already checked this
        raise ToolError(f"Repository {repo!r} is not in the allowed list")
    return cfg, ctx.integration.secrets, allowed


def list_issues(ctx: ToolContext, args: ListIssuesInput) -> ListIssuesOutput:
    cfg, secrets, repo = _resolved(ctx, args.repository)
    params: dict[str, Any] = {"state": args.state, "per_page": min(100, args.limit * 2)}
    if args.labels:
        params["labels"] = ",".join(args.labels)
    data = request("GitHub", "GET", f"{cfg.api_base_url}/repos/{repo}/issues", params=params,
                   headers=_headers(secrets)).json()
    issues = []
    for i in data if isinstance(data, list) else []:
        if "pull_request" in i:
            continue  # the issues endpoint also returns pull requests
        issues.append(Issue(
            number=int(i.get("number", 0)), title=str(i.get("title", ""))[:300], state=str(i.get("state", "")),
            url=str(i.get("html_url", "")), author=(i.get("user") or {}).get("login"),
            labels=[str(lb.get("name", "")) for lb in i.get("labels") or [] if isinstance(lb, dict)],
            created_at=i.get("created_at"), body=str(i.get("body") or "")[:2000],
        ))
        if len(issues) >= args.limit:
            break
    return ListIssuesOutput(repository=repo, issues=issues)


def create_issue(ctx: ToolContext, args: CreateIssueInput) -> CreateIssueOutput:
    cfg, secrets, repo = _resolved(ctx, args.repository)
    payload: dict[str, Any] = {"title": args.title, "body": args.body}
    if args.labels:
        payload["labels"] = args.labels
    data = request("GitHub", "POST", f"{cfg.api_base_url}/repos/{repo}/issues", json=payload,
                   headers=_headers(secrets)).json()
    return CreateIssueOutput(repository=repo, number=int(data.get("number", 0)), url=str(data.get("html_url", "")))


CONNECTOR = Connector(
    key="github",
    name="GitHub",
    category="developer",
    description="Read and create issues in repositories you choose. Creating an issue needs approval.",
    config_model=GitHubConfig,
    secret_fields=(SecretField("token", "Access token",
                               help="A fine-grained personal access token limited to the repositories below, "
                                    "with Issues: read (and write, to create issues)"),),
    scopes=(Scope("issues.read", "Read issues", "T0", "Agents may list issues in the allowed repositories"),
            Scope("issues.write", "Create issues", "T2", "Agents may ask to open issues; each one needs approval")),
    test=test,
    check_args=check_args,
    test_note="Signs in and checks that each listed repository is reachable. Nothing is changed.",
    setup_steps=("On GitHub, open Settings → Developer settings → Fine-grained tokens.",
                 "Limit the token to the repositories NEXUS should reach, with Issues permission only.",
                 "Paste the token, list the same repositories, save and test."),
    docs_url="https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens",
    tools=("github_list_issues", "github_create_issue"),
)
