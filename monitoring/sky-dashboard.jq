# Sky application dashboards now query a shared Prometheus through Mini.
walk(
  if type == "object" and .datasource?.type? == "prometheus" and (.datasource.uid // "") == ""
  then .datasource.uid = $ds_uid
  else . end
)
| if .uid == "tt-request-overview" then
    .panels[].targets[].expr |= (
      if contains("service=") then .
      else
        gsub("http_requests_total\\{"; "http_requests_total{service=\"train-track-api\",")
        | gsub("(?<metric>http_request_duration_ms_bucket|unique_devices_[0-9]+[mh])"; "\(.metric){service=\"train-track-api\"}")
      end
    )
  elif .uid == "healthcheck-system-health" then
    (.templating.list[] | select(.name == "job")) |=
      walk(if . == "healthcheck" then "app-healthcheck" else . end)
  elif ((.uid // "") | startswith("tube-track-api-")) then
    .panels[].targets[].expr |= gsub("job=\"tube-track-api\""; "job=\"app-tube-track-api\"")
  else . end
