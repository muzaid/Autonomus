"""Business Hub logic: profile, KPIs, the deal pipeline, and the weekly operating report.

Nothing here is estimated or invented. KPI status compares recorded values with targets people set;
pipeline totals add up recorded deal values per currency (no win probabilities); the weekly report
lists what the database shows happened, with links to the evidence.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nexus.core.errors import AppError, NotFound
from nexus.db.base import utcnow
from nexus.models import (
    Approval,
    Automation,
    AutomationRun,
    BusinessProfile,
    Deal,
    DealStageChange,
    Goal,
    KnowledgeDocument,
    Kpi,
    KpiValue,
    User,
)
from nexus.models.business import DEAL_STAGES, OPEN_STAGES
from nexus.services import audit
from nexus.services.knowledge import check_no_secrets
from nexus.tasks.engine import aware

ACTIVE_GOALS = ("planning", "blocked", "planned", "running", "paused")


class BusinessInvalid(AppError):
    status_code, code = 422, "business_invalid"


# ----------------------------------------------------------------- profile

PROFILE_FIELDS = ("business_name", "description", "customers", "offerings", "operating_cadence", "currency")


def get_profile(db: Session, workspace_id: uuid.UUID) -> BusinessProfile | None:
    return db.scalar(select(BusinessProfile).where(BusinessProfile.workspace_id == workspace_id))


def profile_out(p: BusinessProfile | None) -> dict[str, Any]:
    if p is None:
        return {f: ("USD" if f == "currency" else "") for f in PROFILE_FIELDS} | {"updated_at": None, "set": False}
    return {f: getattr(p, f) for f in PROFILE_FIELDS} | {"updated_at": p.updated_at, "set": True}


def save_profile(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, data: dict[str, Any]) -> BusinessProfile:
    check_no_secrets(*(str(v) for v in data.values()))
    p = get_profile(db, workspace_id) or BusinessProfile(workspace_id=workspace_id)
    for f in PROFILE_FIELDS:
        if f in data and data[f] is not None:
            setattr(p, f, data[f])
    p.updated_by = user_id
    db.add(p)
    db.flush()
    audit.record(db, action="business.profile_saved", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="business_profile", resource_id=p.id,
                 details={"fields": sorted(k for k, v in data.items() if v is not None)})
    return p


# ----------------------------------------------------------------- KPIs

def get_kpi(db: Session, workspace_id: uuid.UUID, kpi_id: uuid.UUID) -> Kpi:
    k = db.scalar(select(Kpi).where(Kpi.id == kpi_id, Kpi.workspace_id == workspace_id))
    if k is None:
        raise NotFound("KPI not found")
    return k


def kpi_status(k: Kpi, latest: float | None) -> str:
    """on_track / off_track against the target in the KPI's direction; no_target / no_data otherwise."""
    if latest is None:
        return "no_data"
    if k.target is None:
        return "no_target"
    ok = latest >= k.target if k.direction == "up" else latest <= k.target
    return "on_track" if ok else "off_track"


def kpi_out(db: Session, k: Kpi, *, history: int = 12) -> dict[str, Any]:
    vals = list(db.scalars(select(KpiValue).where(KpiValue.kpi_id == k.id)
                           .order_by(KpiValue.period_end.desc(), KpiValue.created_at.desc()).limit(history)))
    latest = vals[0] if vals else None
    prev = vals[1] if len(vals) > 1 else None
    return {
        "id": str(k.id), "name": k.name, "description": k.description, "unit": k.unit, "direction": k.direction,
        "target": k.target, "cadence": k.cadence, "archived": k.archived,
        "latest": {"value": latest.value, "period_end": latest.period_end, "note": latest.note} if latest else None,
        "previous": {"value": prev.value, "period_end": prev.period_end} if prev else None,
        "change": (latest.value - prev.value) if latest and prev else None,
        "status": kpi_status(k, latest.value if latest else None),
        "history": [{"id": str(v.id), "value": v.value, "period_end": v.period_end, "note": v.note,
                     "source": v.source} for v in reversed(vals)],
    }


def save_kpi(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, data: dict[str, Any],
             kpi: Kpi | None = None) -> Kpi:
    check_no_secrets(data.get("name"), data.get("description"))
    created = kpi is None
    if created:
        if db.scalar(select(func.count()).select_from(Kpi).where(Kpi.workspace_id == workspace_id)) >= 100:
            raise BusinessInvalid("A workspace can define at most 100 KPIs")
        kpi = Kpi(workspace_id=workspace_id, created_by=user_id)
    for f in ("name", "description", "unit", "direction", "target", "cadence", "archived"):
        if f in data and (data[f] is not None or f == "target"):
            setattr(kpi, f, data[f])
    db.add(kpi)
    db.flush()
    audit.record(db, action="business.kpi_created" if created else "business.kpi_updated", outcome="success",
                 actor_type="user", actor_id=user_id, workspace_id=workspace_id, resource_type="kpi",
                 resource_id=kpi.id, details={"name": kpi.name, "target": kpi.target})
    return kpi


def record_value(db: Session, *, kpi: Kpi, user_id: uuid.UUID, value: float, period_end: datetime,
                 note: str) -> KpiValue:
    check_no_secrets(note)
    if aware(period_end) > utcnow() + timedelta(days=1):
        raise BusinessInvalid("A KPI value can't describe a future period")
    v = KpiValue(kpi_id=kpi.id, workspace_id=kpi.workspace_id, value=value, period_end=period_end, note=note,
                 source="manual", recorded_by=user_id)
    db.add(v)
    db.flush()
    audit.record(db, action="business.kpi_value_recorded", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=kpi.workspace_id, resource_type="kpi", resource_id=kpi.id,
                 details={"value": value, "period_end": period_end.isoformat()})
    return v


# ----------------------------------------------------------------- pipeline

def get_deal(db: Session, workspace_id: uuid.UUID, deal_id: uuid.UUID) -> Deal:
    d = db.scalar(select(Deal).where(Deal.id == deal_id, Deal.workspace_id == workspace_id))
    if d is None:
        raise NotFound("Deal not found")
    return d


def deal_out(db: Session, d: Deal) -> dict[str, Any]:
    owner = db.get(User, d.owner_id) if d.owner_id else None
    due = aware(d.next_step_due)
    return {
        "id": str(d.id), "title": d.title, "company": d.company, "contact_name": d.contact_name,
        "contact_email": d.contact_email, "stage": d.stage, "value": d.value, "currency": d.currency,
        "owner": {"id": str(owner.id), "display_name": owner.display_name} if owner else None,
        "next_step": d.next_step, "next_step_due": d.next_step_due,
        "overdue": bool(due and d.stage in OPEN_STAGES and due < utcnow()),
        "notes": d.notes, "closed_at": d.closed_at, "created_at": d.created_at, "updated_at": d.updated_at,
    }


def _set_stage(db: Session, d: Deal, stage: str, user_id: uuid.UUID) -> None:
    if stage not in DEAL_STAGES:
        raise BusinessInvalid(f"Unknown stage {stage!r}")
    if stage == d.stage:
        return
    db.add(DealStageChange(deal_id=d.id, workspace_id=d.workspace_id, from_stage=d.stage, to_stage=stage,
                           changed_by=user_id))
    d.stage = stage
    d.closed_at = utcnow() if stage in ("won", "lost") else None


def save_deal(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, data: dict[str, Any],
              deal: Deal | None = None) -> Deal:
    check_no_secrets(data.get("title"), data.get("notes"), data.get("next_step"))
    if data.get("owner_id"):
        owner = db.get(User, data["owner_id"])
        if owner is None or owner.workspace_id != workspace_id:
            raise BusinessInvalid("The owner must be a member of this workspace")
    created = deal is None
    if created:
        if db.scalar(select(func.count()).select_from(Deal).where(Deal.workspace_id == workspace_id)) >= 5000:
            raise BusinessInvalid("A workspace can hold at most 5000 deals")
        deal = Deal(workspace_id=workspace_id, created_by=user_id, stage=data.get("stage") or "lead")
    nullable = ("value", "next_step_due", "owner_id")
    for f in ("title", "company", "contact_name", "contact_email", "value", "currency", "owner_id", "next_step",
              "next_step_due", "notes"):
        if f in data and (data[f] is not None or f in nullable):
            setattr(deal, f, data[f])
    if created:
        if deal.stage in ("won", "lost"):
            deal.closed_at = utcnow()
        db.add(deal)
        db.flush()
        db.add(DealStageChange(deal_id=deal.id, workspace_id=workspace_id, from_stage=None, to_stage=deal.stage,
                               changed_by=user_id))
    elif data.get("stage"):
        _set_stage(db, deal, data["stage"], user_id)
    db.flush()
    audit.record(db, action="business.deal_created" if created else "business.deal_updated", outcome="success",
                 actor_type="user", actor_id=user_id, workspace_id=workspace_id, resource_type="deal",
                 resource_id=deal.id, details={"stage": deal.stage, "fields": sorted(data)})
    return deal


def pipeline_summary(db: Session, workspace_id: uuid.UUID) -> dict[str, Any]:
    rows = db.execute(select(Deal.stage, Deal.currency, func.count(), func.coalesce(func.sum(Deal.value), 0.0))
                      .where(Deal.workspace_id == workspace_id).group_by(Deal.stage, Deal.currency)).all()
    stages = {s: {"count": 0, "value": {}} for s in DEAL_STAGES}
    open_value: dict[str, float] = {}
    for stage, cur, n, total in rows:
        stages[stage]["count"] += n
        stages[stage]["value"][cur] = stages[stage]["value"].get(cur, 0.0) + float(total)
        if stage in OPEN_STAGES:
            open_value[cur] = open_value.get(cur, 0.0) + float(total)
    overdue = db.scalar(select(func.count()).select_from(Deal).where(
        Deal.workspace_id == workspace_id, Deal.stage.in_(OPEN_STAGES), Deal.next_step_due.is_not(None),
        Deal.next_step_due < utcnow()))
    return {"stages": stages, "open_count": sum(stages[s]["count"] for s in OPEN_STAGES),
            "open_value": open_value, "overdue_next_steps": overdue}


# ----------------------------------------------------------------- weekly operating report

def _goal_link(g: Goal) -> dict[str, Any]:
    return {"id": str(g.id), "title": g.title, "status": g.status, "updated_at": g.updated_at,
            "reason": g.status_reason}


def weekly_report(db: Session, workspace_id: uuid.UUID, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    since = now - timedelta(days=days)
    ws = (Goal.workspace_id == workspace_id)
    finished = list(db.scalars(select(Goal).where(ws, Goal.status.in_(("verified", "completed", "failed", "cancelled")),
                                                  Goal.updated_at >= since).order_by(Goal.updated_at.desc())))
    started = db.scalar(select(func.count()).select_from(Goal).where(ws, Goal.created_at >= since)) or 0
    active = list(db.scalars(select(Goal).where(ws, Goal.status.in_(ACTIVE_GOALS)).order_by(Goal.updated_at)))
    decided = dict(db.execute(select(Approval.status, func.count()).where(
        Approval.workspace_id == workspace_id, Approval.decided_at >= since).group_by(Approval.status)).all())
    pending = list(db.scalars(select(Approval).where(Approval.workspace_id == workspace_id,
                                                     Approval.status == "pending").order_by(Approval.created_at)))
    kpis = [kpi_out(db, k, history=24) for k in db.scalars(
        select(Kpi).where(Kpi.workspace_id == workspace_id, Kpi.archived.is_(False)).order_by(Kpi.name))]
    moves = db.execute(select(DealStageChange, Deal).join(Deal, Deal.id == DealStageChange.deal_id).where(
        DealStageChange.workspace_id == workspace_id, DealStageChange.changed_at >= since)
        .order_by(DealStageChange.changed_at)).all()
    new_deals = [deal_out(db, d) for ch, d in moves if ch.from_stage is None]
    won = [deal_out(db, d) for ch, d in moves if ch.to_stage == "won"]
    lost = [deal_out(db, d) for ch, d in moves if ch.to_stage == "lost"]
    overdue = [deal_out(db, d) for d in db.scalars(select(Deal).where(
        Deal.workspace_id == workspace_id, Deal.stage.in_(OPEN_STAGES), Deal.next_step_due.is_not(None),
        Deal.next_step_due < now).order_by(Deal.next_step_due))]
    runs = dict(db.execute(select(AutomationRun.status, func.count()).join(Automation).where(
        Automation.workspace_id == workspace_id, AutomationRun.created_at >= since)
        .group_by(AutomationRun.status)).all())

    def _value_in(entries: list[dict]) -> dict[str, float]:
        out: dict[str, float] = {}
        for e in entries:
            if e["value"] is not None:
                out[e["currency"]] = out.get(e["currency"], 0.0) + e["value"]
        return out

    kpi_rows = []
    for k in kpis:
        in_period = [h for h in k["history"] if aware(h["period_end"]) >= since]
        before = [h for h in k["history"] if aware(h["period_end"]) < since]
        kpi_rows.append({"id": k["id"], "name": k["name"], "unit": k["unit"], "target": k["target"],
                         "direction": k["direction"], "status": k["status"],
                         "latest": k["latest"]["value"] if k["latest"] else None,
                         "updated_this_period": bool(in_period),
                         "change_vs_before": (in_period[-1]["value"] - before[-1]["value"]) if in_period and before
                         else None})

    decisions: list[dict[str, Any]] = []
    for ap in pending:
        decisions.append({"kind": "approval", "text": f"Decide: {ap.action_summary}", "id": str(ap.id),
                          "since": ap.created_at})
    for g in active:
        if g.status == "planned" and g.require_plan_review:
            decisions.append({"kind": "plan_review", "text": f"Review the plan for “{g.title}”", "id": str(g.id),
                              "since": g.updated_at})
        elif g.status == "blocked":
            decisions.append({"kind": "clarification", "text": f"Answer questions for “{g.title}”", "id": str(g.id),
                              "since": g.updated_at})
    for k in kpi_rows:
        if k["status"] == "off_track":
            decisions.append({"kind": "kpi", "text": f"{k['name']} is off target ({_num(k['latest'])} vs "
                                                     f"target {_num(k['target'])})",
                              "id": k["id"], "since": None})
        elif not k["updated_this_period"]:
            decisions.append({"kind": "kpi_stale", "text": f"No {k['name']} value recorded this period", "id": k["id"],
                              "since": None})
    for d in overdue:
        decisions.append({"kind": "deal", "text": f"Overdue next step for {d['title']}: {d['next_step'] or 'none set'}",
                          "id": d["id"], "since": d["next_step_due"]})

    return {
        "period": {"start": since, "end": now, "days": days},
        "goals": {"started": started, "finished": [_goal_link(g) for g in finished],
                  "verified": sum(1 for g in finished if g.status == "verified"),
                  "failed": sum(1 for g in finished if g.status == "failed"),
                  "active": [_goal_link(g) for g in active]},
        "approvals": {"decided": decided, "pending": [{"id": str(a.id), "summary": a.action_summary,
                                                       "risk_tier": a.risk_tier, "created_at": a.created_at,
                                                       "expires_at": a.expires_at} for a in pending]},
        "kpis": kpi_rows,
        "pipeline": {"new": new_deals, "won": won, "lost": lost, "won_value": _value_in(won),
                     "overdue": overdue, "summary": pipeline_summary(db, workspace_id)},
        "automations": runs,
        "decisions": decisions,
    }


def _num(v: float) -> str:
    """12000.0 -> "12,000"; 4.567 -> "4.57"."""
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}".rstrip("0").rstrip(".")


def _money(values: dict[str, float]) -> str:
    return ", ".join(f"{v:,.0f} {c}" for c, v in sorted(values.items())) or "0"


def report_markdown(r: dict[str, Any], *, business_name: str = "") -> str:
    p = r["period"]
    start, end = aware(p["start"]).strftime("%d %b %Y"), aware(p["end"]).strftime("%d %b %Y")
    lines = [f"# Weekly operating report{' — ' + business_name if business_name else ''}",
             f"_{start} – {end} · every figure comes from records in NEXUS; nothing is estimated._", ""]
    lines += ["## Decisions needed", *(f"- {d['text']}" for d in r["decisions"])] if r["decisions"] else \
        ["## Decisions needed", "- None"]
    g = r["goals"]
    lines += ["", "## Goals", f"- Started: {g['started']} · finished: {len(g['finished'])} "
              f"(verified {g['verified']}, failed {g['failed']}) · still active: {len(g['active'])}"]
    lines += [f"  - {x['title']} — {x['status']}" for x in g["finished"]]
    lines += ["", "## KPIs"]
    if not r["kpis"]:
        lines.append("- No KPIs defined")
    for k in r["kpis"]:
        unit = f" {k['unit']}" if k["unit"] and k["unit"] != "%" else k["unit"]
        target = f" (target {_num(k['target'])}{unit})" if k["target"] is not None else ""
        latest = "no value yet" if k["latest"] is None else f"{_num(k['latest'])}{unit}"
        ch = k["change_vs_before"]
        change = f", {'+' if ch > 0 else ''}{_num(ch)} vs before" if ch is not None else ""
        lines.append(f"- **{k['name']}**: {latest}{target} — {k['status'].replace('_', ' ')}{change}")
    pl = r["pipeline"]
    lines += ["", "## Pipeline",
              f"- New deals: {len(pl['new'])} · won: {len(pl['won'])} ({_money(pl['won_value'])}) · lost: {len(pl['lost'])}",
              f"- Open: {pl['summary']['open_count']} deals worth {_money(pl['summary']['open_value'])} "
              "(recorded values, not weighted)",
              f"- Overdue next steps: {len(pl['overdue'])}"]
    a = r["approvals"]
    lines += ["", "## Approvals and automations",
              f"- Decided this period: " + (", ".join(f"{n} {s}" for s, n in sorted(a["decided"].items())) or "none"),
              f"- Waiting now: {len(a['pending'])}",
              "- Automation runs: " + (", ".join(f"{n} {s}" for s, n in sorted(r["automations"].items())) or "none")]
    return "\n".join(lines) + "\n"


def save_report_draft(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, markdown: str,
                      title: str) -> KnowledgeDocument:
    import hashlib

    doc = KnowledgeDocument(workspace_id=workspace_id, uploaded_by=user_id, title=title, mime_type="text/markdown",
                            size_bytes=len(markdown.encode()), sha256=hashlib.sha256(markdown.encode()).hexdigest(),
                            text_content=markdown, status="draft", meta={"kind": "report", "source": "business_hub"})
    db.add(doc)
    db.flush()
    from nexus.services.knowledge import index_document

    index_document(db, doc)
    audit.record(db, action="business.report_saved", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="document", resource_id=doc.id)
    return doc


# ----------------------------------------------------------------- agents

def snapshot(db: Session, workspace_id: uuid.UUID) -> dict[str, Any]:
    """What agents may read: profile, KPIs and the pipeline without contact details."""
    p = get_profile(db, workspace_id)
    deals = db.scalars(select(Deal).where(Deal.workspace_id == workspace_id, Deal.stage.in_(OPEN_STAGES))
                       .order_by(Deal.updated_at.desc()).limit(50))
    return {
        "profile": {f: getattr(p, f) for f in PROFILE_FIELDS} if p else None,
        "kpis": [{k: v for k, v in kpi_out(db, x, history=6).items() if k != "description"} for x in db.scalars(
            select(Kpi).where(Kpi.workspace_id == workspace_id, Kpi.archived.is_(False)).order_by(Kpi.name))],
        "pipeline": pipeline_summary(db, workspace_id),
        "open_deals": [{"title": d.title, "company": d.company, "stage": d.stage, "value": d.value,
                        "currency": d.currency, "next_step": d.next_step, "next_step_due": d.next_step_due}
                       for d in deals],
    }
