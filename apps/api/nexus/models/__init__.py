"""Import every model so Base.metadata is complete (used by Alembic and tests)."""

from sqlalchemy import event
from sqlalchemy.orm import Session

from nexus.models.business import BusinessProfile, Deal, DealStageChange, Kpi, KpiValue
from nexus.models.agents import Agent, AgentExecution, Approval, Tool, ToolExecution
from nexus.models.identity import AuthSession, Permission, Role, User, Workspace, role_permissions
from nexus.models.platform import (
    AuditLog,
    Integration,
    IntegrationSecret,
    JobLease,
    KnowledgeChunk,
    KnowledgeDocument,
    LocalNode,
    NodeRequestNonce,
    Memory,
    VoiceSession,
)
from nexus.models.work import (
    Automation,
    AutomationRun,
    Conversation,
    Goal,
    Message,
    Project,
    Task,
    TaskDependency,
    TaskEvent,
)

IMMUTABLE_MODELS = (AuditLog, TaskEvent)


class ImmutableRecordError(RuntimeError):
    pass


@event.listens_for(Session, "before_flush")
def _block_immutable_mutation(session: Session, *_: object) -> None:
    for obj in list(session.dirty) + list(session.deleted):
        if isinstance(obj, IMMUTABLE_MODELS) and (obj in session.deleted or session.is_modified(obj)):
            raise ImmutableRecordError(f"{type(obj).__name__} records are append-only")


__all__ = [
    "Agent",
    "AgentExecution",
    "Approval",
    "AuditLog",
    "Automation",
    "AutomationRun",
    "BusinessProfile",
    "AuthSession",
    "Conversation",
    "Deal",
    "DealStageChange",
    "Goal",
    "ImmutableRecordError",
    "Integration",
    "IntegrationSecret",
    "JobLease",
    "Kpi",
    "KpiValue",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "LocalNode",
    "NodeRequestNonce",
    "Memory",
    "Message",
    "Permission",
    "Project",
    "Role",
    "Task",
    "TaskDependency",
    "TaskEvent",
    "Tool",
    "ToolExecution",
    "User",
    "VoiceSession",
    "Workspace",
    "role_permissions",
]
