"""Every connector NEXUS knows about. Adding a connector means adding it here and nowhere else."""

from __future__ import annotations

from nexus.integrations import email_smtp, github, slack, web_search
from nexus.integrations.base import Connector, Scope

_OAUTH = ("Needs an OAuth app registered with the provider, which this build doesn't include yet. "
          "Nothing here pretends to connect.")

CONNECTORS: dict[str, Connector] = {
    c.key: c
    for c in [
        email_smtp.CONNECTOR,
        web_search.CONNECTOR,
        github.CONNECTOR,
        slack.CONNECTOR,
        Connector(key="google_calendar", name="Google Calendar", category="calendar",
                  description="Read availability and propose events.", config_model=None, secret_fields=(),
                  scopes=(Scope("calendar.read", "Read calendars", "T0", ""),), test=None,
                  unavailable_reason=_OAUTH),
        Connector(key="google_drive", name="Google Drive", category="file_storage",
                  description="Search and read files you share with NEXUS.", config_model=None, secret_fields=(),
                  scopes=(Scope("files.read", "Read files", "T0", ""),), test=None, unavailable_reason=_OAUTH),
        Connector(key="microsoft_365", name="Microsoft 365", category="business",
                  description="Outlook mail and calendar, OneDrive files.", config_model=None, secret_fields=(),
                  scopes=(Scope("mail.read", "Read mail", "T0", ""),), test=None, unavailable_reason=_OAUTH),
    ]
}


def get_connector(key: str) -> Connector | None:
    return CONNECTORS.get(key)
