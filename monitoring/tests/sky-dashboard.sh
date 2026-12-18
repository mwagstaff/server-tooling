#!/usr/bin/env bash
set -euo pipefail
export GRAFANA_PASSWORD=fixture PROJECT_SLUG=train-track-api PROM_DS_URL=
source "$(dirname "$0")/../import-dashboards.sh"

# An ordinary application deploy must never overwrite the private Viewer proxy.
grafana_curl() {
  echo '{"id":1,"name":"train-track-api-prometheus","uid":"train-track-api-prometheus","type":"prometheus","url":"http://mini:13000/api/datasources/proxy/uid/monitoring-prometheus"}'
}
curl_json() { echo "Unexpected data source write" >&2; return 1; }
ensure_prometheus_datasource

file=$(mktemp)
trap 'rm -f "$file"' EXIT
cat > "$file" <<'JSON'
{"uid":"tt-request-overview","panels":[{"targets":[
  {"expr":"sum(rate(http_requests_total{status=~\"[1-3]..\"}[5m]))"},
  {"expr":"unique_devices_24h"},
  {"expr":"rate(http_request_duration_ms_bucket[5m])"}
]}],"templating":{"list":[{"datasource":{"type":"prometheus","uid":""}}]}}
JSON
inject_datasource_in_dashboard "$file"
jq -e '
  .templating.list[0].datasource.uid == "train-track-api-prometheus" and
  all(.panels[].targets[].expr; contains("service=\"train-track-api\"")) and
  (.panels[0].targets[0].expr | contains("status=~"))
' "$file"
first=$(cat "$file")
inject_datasource_in_dashboard "$file"
[[ "$first" == "$(cat "$file")" ]]
