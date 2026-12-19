"""The tool registry: the only tools any agent can ever request."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.models import Tool
from nexus.tools import email_tool, web, workspace_tools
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
            configured=email_tool.configured,
        ),
        ToolSpec(
            name="delete_document",
            description="Permanently delete a document from the workspace knowledge base.",
            input_model=workspace_tools.DeleteDocumentInput, output_model=workspace_tools.DeleteDocumentOutput,
            risk_tier="T3", required_permissions=("tools:destructive",), handler=workspace_tools.delete_document,
            uses_db=True,
            consequence="Permanently delete document {document_id}. This cannot be undone.",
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
