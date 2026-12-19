#!/usr/bin/env bash
# Smoke-test the Docker Compose stack as it would run in production: build the images, start
# postgres + redis + api + worker + web, then check the real containers do their jobs.
# Run from the repository root. Creates .env with throwaway secrets (CI only).
set -euo pipefail

rand() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }
fernet() { python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"; }
BOOTSTRAP_TOKEN="$(rand)"

# Start from the documented template, minus the keys set below (no duplicate keys).
grep -vE '^(POSTGRES_PASSWORD|NEXUS_ENVIRONMENT|NEXUS_COOKIE_SECURE|NEXUS_JWT_SECRET|NEXUS_SECRETS_KEY|NEXUS_BOOTSTRAP_TOKEN|NEXUS_METRICS_TOKEN)='   .env.example > .env
cat >> .env <<EOF
POSTGRES_PASSWORD=$(rand)
NEXUS_ENVIRONMENT=production
NEXUS_COOKIE_SECURE=true
NEXUS_JWT_SECRET=$(rand)
NEXUS_SECRETS_KEY=$(fernet)
NEXUS_BOOTSTRAP_TOKEN=$BOOTSTRAP_TOKEN
NEXUS_METRICS_TOKEN=smoke-metrics-token-0123456789
EOF

fail() { echo "SMOKE TEST FAILED: $*" >&2; docker compose ps >&2 || true; exit 1; }

docker compose up -d --build --wait --wait-timeout 300 || fail "the stack did not become healthy"
docker compose ps

echo "== API readiness (database and Redis)"
ready="$(curl -fsS http://127.0.0.1:8000/health/ready)" || fail "/health/ready"
echo "$ready"
echo "$ready" | jq -e '.environment == "production" and .components.database.status == "ok" and .components.redis.status == "ok"' \
  >/dev/null || fail "API not ready in production mode with database and Redis"

echo "== Web serves pages and proxies the API"
curl -fsS -o /dev/null http://127.0.0.1:3000/login || fail "web /login"
curl -fsS http://127.0.0.1:3000/api/v1/auth/status | jq -e '.initialised == false' >/dev/null \
  || fail "web -> api proxy (/api/v1/auth/status)"

echo "== Production guardrails: bootstrap needs the token"
code="$(curl -s -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:8000/api/v1/auth/bootstrap \
  -H 'Content-Type: application/json' -H 'X-Requested-With: nexus' \
  -d '{"workspace_name":"Smoke","email":"owner@smoke.example","display_name":"Owner","password":"Smoke-Test-Password-42"}')"
[ "$code" = "403" ] || fail "bootstrap without token returned $code, expected 403"

TOKEN="$(curl -fsS -X POST http://127.0.0.1:8000/api/v1/auth/bootstrap \
  -H 'Content-Type: application/json' -H 'X-Requested-With: nexus' \
  -d "{\"workspace_name\":\"Smoke\",\"email\":\"owner@smoke.example\",\"display_name\":\"Owner\",\"password\":\"Smoke-Test-Password-42\",\"bootstrap_token\":\"$BOOTSTRAP_TOKEN\"}" \
  | jq -r .access_token)" || fail "bootstrap with token"
[ -n "$TOKEN" ] && [ "$TOKEN" != "null" ] || fail "no access token"
AUTH=(-H "Authorization: Bearer $TOKEN")

echo "== The separate worker container picks up work"
# No AI provider is configured, so planning must fail with a clear reason, and only the worker
# container (the API runs with NEXUS_EMBEDDED_WORKER=false) can have processed it.
GOAL="$(curl -fsS -X POST http://127.0.0.1:8000/api/v1/goals "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d '{"title":"Smoke goal","objective":"Check the worker runs"}' | jq -r .id)" || fail "create goal"
for _ in $(seq 1 60); do
  g="$(curl -fsS "http://127.0.0.1:8000/api/v1/goals/$GOAL" "${AUTH[@]}")"
  status="$(echo "$g" | jq -r .status)"
  [ "$status" = "failed" ] && break
  sleep 2
done
echo "$g" | jq '{status, status_reason}'
[ "$status" = "failed" ] || fail "worker did not process the goal (status: $status)"
echo "$g" | jq -e '.status_reason | test("No AI provider")' >/dev/null || fail "unexpected failure reason"

echo "== Metrics need the token"
[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/metrics)" = "401" ] || fail "metrics without token"
curl -fsS -H "Authorization: Bearer smoke-metrics-token-0123456789" http://127.0.0.1:8000/metrics \
  | grep -q '^nexus_metrics_database_up 1.0' || fail "metrics"

echo "== Containers run as non-root"
for svc in api worker web; do
  uid="$(docker compose exec -T "$svc" id -u)"
  [ "$uid" != "0" ] || fail "$svc runs as root"
  echo "$svc uid=$uid"
done

echo "SMOKE TEST PASSED"
