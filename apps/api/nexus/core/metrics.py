"""Prometheus metrics at GET /metrics.

Off unless NEXUS_METRICS_TOKEN is set; scrapers then send `Authorization: Bearer <token>`.
Two kinds of metric:
- request metrics counted in this process (labelled by route template, never by raw path, so IDs
  don't explode label cardinality). With several API processes, scrape each one.
- workload metrics read from the database at scrape time (tasks, approvals, nodes, integrations,
  tool calls, model token use), so they are the same whichever process answers.
"""

from __future__ import annotations

import logging

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from sqlalchemy import func, select

log = logging.getLogger("nexus.metrics")

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter("nexus_http_requests_total", "HTTP requests", ["method", "route", "status"],
                        registry=REGISTRY)
HTTP_LATENCY = Histogram("nexus_http_request_duration_seconds", "HTTP request duration", ["method", "route"],
                         buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30), registry=REGISTRY)


def route_label(scope: dict) -> str:
    """The request path with each path parameter replaced by its name ("/api/v1/goals/{goal_id}").
    Unrouted requests (404s, scans) share one label so they can't create unbounded series."""
    if scope.get("route") is None:
        return "unmatched"
    params = {str(v): k for k, v in (scope.get("path_params") or {}).items()}
    return "/".join(f"{{{params[seg]}}}" if seg in params else seg for seg in scope.get("path", "").split("/"))


def observe(method: str, route: str, status: int, seconds: float) -> None:
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_LATENCY.labels(method, route).observe(seconds)


class WorkloadCollector:
    """Reads current workload from the database on each scrape."""

    def collect(self):
        from nexus.db.session import SessionLocal
        from nexus.models import AgentExecution, Approval, Integration, LocalNode, Task, ToolExecution

        tasks = GaugeMetricFamily("nexus_tasks", "Tasks by status", labels=["status"])
        approvals = GaugeMetricFamily("nexus_approvals_pending", "Approvals waiting for a decision")
        nodes = GaugeMetricFamily("nexus_local_nodes", "Local nodes by status", labels=["status"])
        integrations = GaugeMetricFamily("nexus_integrations", "Integrations by status", labels=["connector", "status"])
        tools = CounterMetricFamily("nexus_tool_executions", "Tool executions by tool and outcome",
                                    labels=["tool", "status"])
        tokens = CounterMetricFamily("nexus_llm_tokens", "Model tokens used by agents", labels=["direction"])
        up = GaugeMetricFamily("nexus_metrics_database_up", "1 if the workload query succeeded")
        try:
            with SessionLocal() as db:
                for status, n in db.execute(select(Task.status, func.count()).group_by(Task.status)):
                    tasks.add_metric([status], n)
                approvals.add_metric([], db.scalar(select(func.count()).select_from(Approval)
                                                   .where(Approval.status == "pending")) or 0)
                for status, n in db.execute(select(LocalNode.status, func.count()).group_by(LocalNode.status)):
                    nodes.add_metric([status], n)
                for key, status, enabled, n in db.execute(
                        select(Integration.provider, Integration.status, Integration.enabled, func.count())
                        .group_by(Integration.provider, Integration.status, Integration.enabled)):
                    integrations.add_metric([key, status if enabled else "turned_off"], n)
                for tool, status, n in db.execute(select(ToolExecution.tool_name, ToolExecution.status, func.count())
                                                  .group_by(ToolExecution.tool_name, ToolExecution.status)):
                    tools.add_metric([tool, status], n)
                tin, tout = db.execute(select(func.coalesce(func.sum(AgentExecution.input_tokens), 0),
                                              func.coalesce(func.sum(AgentExecution.output_tokens), 0))).one()
                tokens.add_metric(["input"], tin)
                tokens.add_metric(["output"], tout)
            up.add_metric([], 1)
        except Exception:  # a scrape must still answer; the gauge says the data is missing
            log.exception("metrics_workload_query_failed")
            up.add_metric([], 0)
            yield up
            return
        yield from (tasks, approvals, nodes, integrations, tools, tokens, up)


REGISTRY.register(WorkloadCollector())


def render() -> bytes:
    return generate_latest(REGISTRY)
