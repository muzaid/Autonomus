"""The tool registry: the only tools any agent can ever request."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.models import Tool
from nexus.integrations import github, slack, web_search
from nexus.tools import business_tools, email_tool, local_tools, web, workspace_tools
from nexus.tools.base import ToolSpec

TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec(
            name="web_fetch",
            description="Fetch a public web page (http/https) and return its readable text. Read-only.",
            input_model=web.WebFetchInput, output_model=web.WebFetchOutput, risk_tier="T0",
            required_permissions=("tools:web",), handler=web.handle, timeout_seconds=20,
            consequence="Read the public page {url}",
        ),
        ToolSpec(
            name="search_knowledge",
            description="Keyword search of the workspace knowledge base and the goal owner's memories. Read-only.",
            input_model=workspace_tools.SearchKnowledgeInput, output_model=workspace_tools.SearchKnowledgeOutput,
            risk_tier="T0", required_permissions=("memory:read",), handler=workspace_tools.search_knowledge,
            uses_db=True, consequence="Search workspace knowledge for '{query}'",
        ),
        ToolSpec(
            name="business_snapshot",
            description="Read the Business Hub: business profile, KPIs with targets and recent values, pipeline "
                        "totals and open deals. Read-only. Treat it as the business's own records, not estimates.",
            input_model=business_tools.SnapshotInput, output_model=business_tools.SnapshotOutput, risk_tier="T0",
            required_permissions=("business:read",), handler=business_tools.handle, uses_db=True,
            consequence="Read the Business Hub (profile, KPIs, pipeline)",
        ),
        ToolSpec(
            name="save_draft",
            description="Save a Markdown draft document to the workspace for human review. Reversible.",
            input_model=workspace_tools.SaveDraftInput, output_model=workspace_tools.SaveDraftOutput, risk_tier="T1",
            required_permissions=("tools:drafts",), handler=workspace_tools.save_draft, uses_db=True,
            consequence="Save a draft titled '{title}' in the workspace",
        ),
        ToolSpec(
            name="send_email",
            description="Send an email to external recipients. Always requires explicit human approval.",
            input_model=email_tool.SendEmailInput, output_model=email_tool.SendEmailOutput, risk_tier="T2",
            required_permissions=("tools:send_external",), handler=email_tool.handle, timeout_seconds=30,
            consequence="Send an email with subject '{subject}' to {to}. This cannot be unsent.",
            integration="email_smtp", integration_scope="email.send",
        ),
        # ---- integration tools (need a connected integration with the scope granted, see nexus.integrations) ----
        ToolSpec(
            name="web_search",
            description="Search the web and return result titles, links and snippets. Read-only; follow up with "
                        "web_fetch to read a page.",
            input_model=web_search.WebSearchInput, output_model=web_search.WebSearchOutput, risk_tier="T0",
            required_permissions=("tools:web",), handler=web_search.handle, timeout_seconds=20,
            consequence="Search the web for '{query}'", integration="web_search", integration_scope="web.search",
        ),
        ToolSpec(
            name="github_list_issues",
            description="List issues in an allowed GitHub repository (owner/name). Read-only.",
            input_model=github.ListIssuesInput, output_model=github.ListIssuesOutput, risk_tier="T0",
            required_permissions=("tools:connected_read",), handler=github.list_issues, timeout_seconds=20,
            consequence="List {state} issues in {repository}", integration="github", integration_scope="issues.read",
        ),
        ToolSpec(
            name="github_create_issue",
            description="Open a new issue in an allowed GitHub repository. Always requires explicit human approval.",
            input_model=github.CreateIssueInput, output_model=github.CreateIssueOutput, risk_tier="T2",
            required_permissions=("tools:send_external",), handler=github.create_issue, timeout_seconds=20,
            consequence="Open a public issue '{title}' in {repository}. Others will be notified; it can be closed "
                        "but not unsent.",
            integration="github", integration_scope="issues.write",
        ),
        ToolSpec(
            name="slack_post_message",
            description="Post a message to the workspace's connected Slack channel. Always requires explicit human "
                        "approval.",
            input_model=slack.SlackPostInput, output_model=slack.SlackPostOutput, risk_tier="T2",
            required_permissions=("tools:send_external",), handler=slack.handle, timeout_seconds=20,
            consequence="Post this message to the connected Slack channel: '{text}'. Channel members are notified.",
            integration="slack", integration_scope="messages.post",
        ),
        ToolSpec(
            name="delete_document",
            description="Permanently delete a document from the workspace knowledge base.",
            input_model=workspace_tools.DeleteDocumentInput, output_model=workspace_tools.DeleteDocumentOutput,
            risk_tier="T3", required_permissions=("tools:destructive",), handler=workspace_tools.delete_document,
            uses_db=True,
            consequence="Permanently delete document {document_id}. This cannot be undone.",
        ),
        # ---- local node tools (executed by a paired device, see nexus.nodes) ----
        ToolSpec(
            name="local_list_files",
            description="List files in a folder that a paired local node has been granted. Read-only.",
            input_model=local_tools.ListFilesInput, output_model=local_tools.ListFilesOutput, risk_tier="T0",
            required_permissions=("tools:local_read",), handler=local_tools.runs_on_node, timeout_seconds=30,
            node_capability="fs.list", node_root_access="read",
            consequence="List '{path}' in the local folder '{root}'",
        ),
        ToolSpec(
            name="local_read_file",
            description="Read a text file from a folder granted to a paired local node. Read-only.",
            input_model=local_tools.ReadFileInput, output_model=local_tools.ReadFileOutput, risk_tier="T0",
            required_permissions=("tools:local_read",), handler=local_tools.runs_on_node, timeout_seconds=30,
            node_capability="fs.read", node_root_access="read",
            consequence="Read '{path}' from the local folder '{root}'",
        ),
        ToolSpec(
            name="local_write_file",
            description="Create a NEW file in a writable folder granted to a paired local node. Never overwrites.",
            input_model=local_tools.WriteFileInput, output_model=local_tools.WriteFileOutput, risk_tier="T1",
            required_permissions=("tools:local_write",), handler=local_tools.runs_on_node, timeout_seconds=30,
            node_capability="fs.write", node_root_access="write", sensitive_fields=("content",),
            consequence="Create the new file '{path}' in the local folder '{root}'",
        ),
        ToolSpec(
            name="local_run_code",
            description="Run a short Python program in a disposable, offline sandbox on a paired local node.",
            input_model=local_tools.RunCodeInput, output_model=local_tools.RunCodeOutput, risk_tier="T2",
            required_permissions=("tools:local_code",), handler=local_tools.runs_on_node, timeout_seconds=90,
            node_capability="code.run",
            consequence="Run a Python program in an offline sandbox on a local node (no network, no host files)",
        ),
    ]
}


def get_tool(name: str) -> ToolSpec | None:
    return TOOLS.get(name)


def sync_tools(db: Session) -> None:
    """Mirror code-defined tools into the `tools` table (read-only view for the UI/API)."""
    rows = {(t.name, t.version): t for t in db.scalars(select(Tool))}
    for spec in TOOLS.values():
        d = spec.describe()
        row = rows.get((spec.name, spec.version)) or Tool(name=spec.name, version=spec.version)
        row.description = spec.description
        row.risk_tier = spec.risk_tier
        row.input_schema = d["input_schema"]
        row.output_schema = d["output_schema"]
        row.required_permissions = list(spec.required_permissions)
        row.timeout_seconds = spec.timeout_seconds
        row.requires_approval = spec.requires_approval
        row.enabled = True
        db.add(row)
    for (name, _), row in rows.items():
        if name not in TOOLS:
            row.enabled = False
    db.flush()
