"""Business Hub: business profile, KPI definitions and recorded values, and the internal deal pipeline.

Everything here is entered by people (or, later, connected systems). Agents can read it through the
`business_snapshot` tool but never change it.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from nexus.db.base import Base, Timestamps, UTCDateTime, UUIDPk, utcnow

DEAL_STAGES = ("lead", "qualified", "proposal", "negotiation", "won", "lost")
OPEN_STAGES = ("lead", "qualified", "proposal", "negotiation")


class BusinessProfile(UUIDPk, Timestamps, Base):
    __tablename__ = "business_profiles"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), unique=True)
    business_name: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")  # what the business does
    customers: Mapped[str] = mapped_column(Text, default="")  # who it serves
    offerings: Mapped[str] = mapped_column(Text, default="")  # products and services
    operating_cadence: Mapped[str] = mapped_column(Text, default="")  # e.g. weekly review on Mondays
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Kpi(UUIDPk, Timestamps, Base):
    __tablename__ = "kpis"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    unit: Mapped[str] = mapped_column(String(20), default="")  # e.g. "USD", "%", "customers"
    direction: Mapped[str] = mapped_column(String(10), default="up")  # up = higher is better | down
    target: Mapped[float | None] = mapped_column(Float)
    cadence: Mapped[str] = mapped_column(String(10), default="weekly")  # weekly | monthly
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class KpiValue(UUIDPk, Base):
    __tablename__ = "kpi_values"
    __table_args__ = (Index("ix_kpi_values_kpi_period", "kpi_id", "period_end"),)
    kpi_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kpis.id", ondelete="CASCADE"))
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    value: Mapped[float] = mapped_column(Float)
    period_end: Mapped[datetime] = mapped_column(UTCDateTime())  # the date the value describes
    note: Mapped[str] = mapped_column(String(500), default="")
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual | import
    recorded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Deal(UUIDPk, Timestamps, Base):
    __tablename__ = "deals"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    company: Mapped[str] = mapped_column(String(200), default="")
    contact_name: Mapped[str] = mapped_column(String(200), default="")
    contact_email: Mapped[str] = mapped_column(String(320), default="")
    stage: Mapped[str] = mapped_column(String(20), default="lead", index=True)
    value: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    next_step: Mapped[str] = mapped_column(String(300), default="")
    next_step_due: Mapped[datetime | None] = mapped_column(UTCDateTime())
    notes: Mapped[str] = mapped_column(Text, default="")
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class DealStageChange(UUIDPk, Base):
    """Every stage move, so reports can show what actually happened in a period."""

    __tablename__ = "deal_stage_changes"
    __table_args__ = (Index("ix_deal_stage_changes_ws_at", "workspace_id", "changed_at"),)
    deal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deals.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    from_stage: Mapped[str | None] = mapped_column(String(20))
    to_stage: Mapped[str] = mapped_column(String(20))
    changed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
