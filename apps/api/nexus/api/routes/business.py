"""Business Hub: profile, KPIs and values, the deal pipeline, and the weekly operating report."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select

from nexus.api.deps import DB, limit, require
from nexus.models import Deal, KnowledgeDocument, Kpi, KpiValue
from nexus.models.business import DEAL_STAGES
from nexus.services import audit
from nexus.services import business as svc
from nexus.services.auth import Principal

router = APIRouter(prefix="/business", tags=["business"])

Read = Annotated[Principal, Depends(require("business:read"))]
Write = Annotated[Principal, Depends(require("business:write"))]
Manage = Annotated[Principal, Depends(require("business:manage"))]

Stage = Literal["lead", "qualified", "proposal", "negotiation", "won", "lost"]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class ProfileIn(BaseModel):
    business_name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    customers: str | None = Field(default=None, max_length=5000)
    offerings: str | None = Field(default=None, max_length=5000)
    operating_cadence: str | None = Field(default=None, max_length=2000)
    currency: Currency | None = None


class KpiIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    unit: str = Field(default="", max_length=20)
    direction: Literal["up", "down"] = "up"
    target: float | None = None
    cadence: Literal["weekly", "monthly"] = "weekly"


class KpiPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    unit: str | None = Field(default=None, max_length=20)
    direction: Literal["up", "down"] | None = None
    target: float | None = None
    cadence: Literal["weekly", "monthly"] | None = None
    archived: bool | None = None


class ValueIn(BaseModel):
    value: float
    period_end: datetime | None = Field(default=None, description="The date the value describes (default: now)")
    note: str = Field(default="", max_length=500)

    @field_validator("value")
    @classmethod
    def _finite(cls, v: float) -> float:
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("must be a finite number")
        return v


class DealIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    company: str = Field(default="", max_length=200)
    contact_name: str = Field(default="", max_length=200)
    contact_email: EmailStr | Literal[""] = ""
    stage: Stage = "lead"
    value: float | None = Field(default=None, ge=0, le=1e12)
    currency: Currency = "USD"
    owner_id: uuid.UUID | None = None
    next_step: str = Field(default="", max_length=300)
    next_step_due: datetime | None = None
    notes: str = Field(default="", max_length=10000)


class DealPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    company: str | None = Field(default=None, max_length=200)
    contact_name: str | None = Field(default=None, max_length=200)
    contact_email: EmailStr | Literal[""] | None = None
    stage: Stage | None = None
    value: float | None = Field(default=None, ge=0, le=1e12)
    currency: Currency | None = None
    owner_id: uuid.UUID | None = None
    next_step: str | None = Field(default=None, max_length=300)
    next_step_due: datetime | None = None
    notes: str | None = Field(default=None, max_length=10000)


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


# ----------------------------------------------------------------- overview

@router.get("/overview", summary="Profile, KPI cards, pipeline totals and what needs a decision")
def overview(db: DB, p: Read) -> dict[str, Any]:
    report = svc.weekly_report(db, p.workspace_id, days=7)
    kpis = [svc.kpi_out(db, k) for k in db.scalars(select(Kpi).where(
        Kpi.workspace_id == p.workspace_id, Kpi.archived.is_(False)).order_by(Kpi.name))]
    drafts = db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.workspace_id == p.workspace_id,
                                                        KnowledgeDocument.status == "draft")
                        .order_by(KnowledgeDocument.updated_at.desc()).limit(10))
    return {
        "profile": svc.profile_out(svc.get_profile(db, p.workspace_id)),
        "kpis": kpis,
        "pipeline": svc.pipeline_summary(db, p.workspace_id),
        "decisions": report["decisions"],
        "goals": {"active": len(report["goals"]["active"]), "finished_this_week": len(report["goals"]["finished"]),
                  "verified_this_week": report["goals"]["verified"]},
        "drafts": [{"id": str(d.id), "title": d.title, "kind": (d.meta or {}).get("kind", "draft"),
                    "agent": (d.meta or {}).get("created_by_agent"), "updated_at": d.updated_at} for d in drafts],
    }


# ----------------------------------------------------------------- profile

@router.get("/profile")
def get_profile(db: DB, p: Read) -> dict[str, Any]:
    return svc.profile_out(svc.get_profile(db, p.workspace_id))


@router.put("/profile", summary="Describe the business (shared with agents as context)")
def put_profile(body: ProfileIn, db: DB, p: Manage) -> dict[str, Any]:
    return svc.profile_out(svc.save_profile(db, workspace_id=p.workspace_id, user_id=p.user_id,
                                            data=body.model_dump(exclude_unset=True)))


# ----------------------------------------------------------------- KPIs

@router.get("/kpis")
def list_kpis(db: DB, p: Read, include_archived: bool = False) -> list[dict[str, Any]]:
    q = select(Kpi).where(Kpi.workspace_id == p.workspace_id)
    if not include_archived:
        q = q.where(Kpi.archived.is_(False))
    return [svc.kpi_out(db, k) for k in db.scalars(q.order_by(Kpi.name))]


@router.post("/kpis", status_code=201)
def create_kpi(body: KpiIn, db: DB, p: Manage) -> dict[str, Any]:
    return svc.kpi_out(db, svc.save_kpi(db, workspace_id=p.workspace_id, user_id=p.user_id, data=body.model_dump()))


@router.patch("/kpis/{kpi_id}")
def update_kpi(kpi_id: uuid.UUID, body: KpiPatch, db: DB, p: Manage) -> dict[str, Any]:
    k = svc.get_kpi(db, p.workspace_id, kpi_id)
    return svc.kpi_out(db, svc.save_kpi(db, workspace_id=p.workspace_id, user_id=p.user_id,
                                        data=body.model_dump(exclude_unset=True), kpi=k))


@router.delete("/kpis/{kpi_id}", status_code=204)
def delete_kpi(kpi_id: uuid.UUID, db: DB, p: Manage) -> Response:
    k = svc.get_kpi(db, p.workspace_id, kpi_id)
    audit.record(db, action="business.kpi_deleted", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="kpi", resource_id=k.id, details={"name": k.name})
    db.delete(k)
    return Response(status_code=204)


@router.post("/kpis/{kpi_id}/values", status_code=201, dependencies=[Depends(limit("business", 120))])
def record_value(kpi_id: uuid.UUID, body: ValueIn, db: DB, p: Write) -> dict[str, Any]:
    k = svc.get_kpi(db, p.workspace_id, kpi_id)
    svc.record_value(db, kpi=k, user_id=p.user_id, value=body.value,
                     period_end=_aware(body.period_end) or datetime.now(UTC), note=body.note)
    return svc.kpi_out(db, k)


@router.delete("/kpis/{kpi_id}/values/{value_id}", status_code=204)
def delete_value(kpi_id: uuid.UUID, value_id: uuid.UUID, db: DB, p: Manage) -> Response:
    k = svc.get_kpi(db, p.workspace_id, kpi_id)
    v = db.scalar(select(KpiValue).where(KpiValue.id == value_id, KpiValue.kpi_id == k.id))
    if v is None:
        from nexus.core.errors import NotFound

        raise NotFound("Value not found")
    audit.record(db, action="business.kpi_value_deleted", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="kpi", resource_id=k.id,
                 details={"value": v.value, "period_end": v.period_end.isoformat()})
    db.delete(v)
    return Response(status_code=204)


# ----------------------------------------------------------------- pipeline

@router.get("/deals")
def list_deals(db: DB, p: Read, stage: Stage | None = None,
               limit_: Annotated[int, Query(alias="limit", ge=1, le=1000)] = 500) -> dict[str, Any]:
    q = select(Deal).where(Deal.workspace_id == p.workspace_id)
    if stage:
        q = q.where(Deal.stage == stage)
    deals = [svc.deal_out(db, d) for d in db.scalars(q.order_by(Deal.updated_at.desc()).limit(limit_))]
    return {"stages": list(DEAL_STAGES), "deals": deals, "summary": svc.pipeline_summary(db, p.workspace_id)}


@router.post("/deals", status_code=201, dependencies=[Depends(limit("business", 120))])
def create_deal(body: DealIn, db: DB, p: Write) -> dict[str, Any]:
    data = body.model_dump()
    data["next_step_due"] = _aware(data["next_step_due"])
    return svc.deal_out(db, svc.save_deal(db, workspace_id=p.workspace_id, user_id=p.user_id, data=data))


@router.patch("/deals/{deal_id}", dependencies=[Depends(limit("business", 120))])
def update_deal(deal_id: uuid.UUID, body: DealPatch, db: DB, p: Write) -> dict[str, Any]:
    d = svc.get_deal(db, p.workspace_id, deal_id)
    data = body.model_dump(exclude_unset=True)
    if "next_step_due" in data:
        data["next_step_due"] = _aware(data["next_step_due"])
    return svc.deal_out(db, svc.save_deal(db, workspace_id=p.workspace_id, user_id=p.user_id, data=data, deal=d))


@router.delete("/deals/{deal_id}", status_code=204)
def delete_deal(deal_id: uuid.UUID, db: DB, p: Manage) -> Response:
    d = svc.get_deal(db, p.workspace_id, deal_id)
    audit.record(db, action="business.deal_deleted", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="deal", resource_id=d.id, details={"title": d.title})
    db.delete(d)
    return Response(status_code=204)


# ----------------------------------------------------------------- weekly report

@router.get("/report", summary="Operating report for the last N days, built only from recorded data")
def report(db: DB, p: Read, days: Annotated[int, Query(ge=1, le=92)] = 7) -> dict[str, Any]:
    r = svc.weekly_report(db, p.workspace_id, days=days)
    prof = svc.get_profile(db, p.workspace_id)
    return {"report": r, "markdown": svc.report_markdown(r, business_name=prof.business_name if prof else "")}


@router.post("/report/save", status_code=201, summary="Save the current report as a draft in the Knowledge Base")
def save_report(db: DB, p: Write, days: Annotated[int, Query(ge=1, le=92)] = 7) -> dict[str, Any]:
    r = svc.weekly_report(db, p.workspace_id, days=days)
    prof = svc.get_profile(db, p.workspace_id)
    md = svc.report_markdown(r, business_name=prof.business_name if prof else "")
    end = r["period"]["end"].strftime("%Y-%m-%d")
    doc = svc.save_report_draft(db, workspace_id=p.workspace_id, user_id=p.user_id, markdown=md,
                                title=f"Operating report ({days} days to {end})")
    return {"document_id": str(doc.id), "title": doc.title}
