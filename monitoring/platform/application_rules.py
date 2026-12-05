"""Application checks in the active cross-host monitoring stack."""


def application_rules(services, host, alert):
    names = {s['name'] for s in services}
    rules = [
        alert('AppCheckFailing', 'app_check_ok == 0', '5m', '{{ $labels.service }} check {{ $labels.check }} failing'),
        alert('AppCheckFailingLong', 'app_check_ok == 0', '30m', '{{ $labels.service }} check {{ $labels.check }} failing for 30 minutes', 'critical'),
    ]

    if host == 'mini':
        rules.append(alert('HighLoad', 'node_load5{host="mini"} > 8', '15m', 'Mini sustained load average exceeds 8'))

    def add(service, name, expr, duration, summary, severity='warning'):
        if service in names:
            rule = alert(name, expr, duration, summary, severity)
            # Aggregation can remove input labels; always retain the recovery target.
            rule['labels'].update(service=service, host=host)
            rules.append(rule)

    # Both processes independently recheck FPL. Send a single incident to Mini.
    add('top-scores-web', 'FplMaintenanceProlonged',
        'max by(host) (monitoring_fpl_updating{host="sky",service=~"top-scores|top-scores-web"}) == 1',
        '90m', 'FPL has reported maintenance for 90 minutes. Check upstream availability and cached scores.')

    if 'top-scores-web' in names:
        rules[-1]['annotations']['description'] = 'Check the public FPL update message. A Top Scores restart cannot clear upstream maintenance.'

    worker = 'service="kidsplorers-events-worker"'
    for name, expr, summary in [
        ('OllamaUpdateOverdue', f'aiops_ollama_update_overdue{{{worker}}} == 1', 'Ollama updater: patch maintenance overdue; worker ingestion health is checked separately'),
        ('OllamaUpdaterUnhealthy', f'aiops_ollama_updater_healthy{{{worker}}} == 0', 'Ollama updater requires review; this does not by itself indicate a Kidsplorers outage'),
        ('OllamaUpdaterTelemetryMissing', f'(up{{kind="aiops",host="{host}"}} == 1 unless on(host) aiops_ollama_updater_healthy{{{worker}}}) or (up{{kind="aiops",host="{host}"}} == 1 unless on(host) aiops_ollama_update_overdue{{{worker}}})', 'Ollama updater monitoring evidence is unavailable; worker impact is unverified'),
    ]:
        if name == 'OllamaUpdaterTelemetryMissing': expr = f'max by(host) ({expr})'
        add('kidsplorers-events-worker', name, expr, '3m', summary)
        if 'kidsplorers-events-worker' in names:
            rules[-1]['labels']['component'] = 'ollama-updater'
            rules[-1]['annotations']['description'] = host + ' / kidsplorers-events-worker: {{ printf "%.3g" $value }}'

    bins = 'service="bromley-bins",kind="app"'
    stamp = 'bins_council_last_success_timestamp_seconds'
    for feed, name, interval, duration, summary in [
        ('collections', 'BromleyCalendarProbeOverdue', 15 * 60, '30m',
         'Regular bin schedule check overdue: inspect the uncached reference calendar and calendar_probe_failed on Sky'),
        ('holidays', 'BromleyHolidayRefreshOverdue', 6 * 3600 + 900, '6h45m',
         'Holiday timetable refresh overdue: inspect the council page, parser and saved snapshot on Sky'),
    ]:
        series = f'{stamp}{{{bins},feed="{feed}"}}'
        add('bromley-bins', name, f'time() - max({series}) > {interval}', duration, summary)

    lookups = f'bins_cache_requests_total{{{bins},cache="collections",result=~"miss|stale|error"}}'
    failed = lookups.replace('miss|stale|error', 'stale|error')
    bad = f'sum(increase({failed}[30m]))'
    add('bromley-bins', 'BromleyCalendarFetchFailures',
        f'({bad} >= 5) and ({bad} / clamp_min(sum(increase({lookups}[30m])), 1) >= 0.5) '
        f'and (sum(increase({failed}[10m])) > 0)', '90m',
        'Property calendar refresh failures have persisted for 90 minutes. Check council responses and stale cache use on Sky')
    missing = [f'(up{{{bins}}} == 1 unless on(service,host) {stamp}{{{bins},feed="{f}"}})'
               for f in ('collections', 'holidays')]
    missing += [f'(up{{{bins}}} == 1 unless on(service,host) bins_cache_requests_total{{{bins},cache="collections",result="{r}"}})'
                for r in ('miss', 'stale', 'error')]
    add('bromley-bins', 'BromleyCouncilTelemetryMissing', 'max(' + ' or '.join(missing) + ')', '15m',
        'Bromley API is being scraped but council feed monitoring evidence is missing')

    planner = 'service="train-track-planner"'
    for name, expr, duration, summary in [
        ('PlannerTimetableUpdateFailed', f'timetable_ingestion_last_result{{{planner},result=~"error|gap"}} == 1', '1m', 'Planner timetable update failed'),
        ('PlannerTimetableCheckOverdue', f'time() - timetable_ingestion_last_check_timestamp_seconds{{{planner}}} > 7200', '10m', 'Planner has not checked for timetable updates in two hours'),
        ('PlannerTimetableStateUnreadable', f'timetable_ingestion_state_readable{{{planner}}} == 0', '3m', 'Planner ingestion state cannot be read'),
        ('PlannerTimetableIngestionDisabled', f'timetable_ingestion_enabled{{{planner}}} == 0', '3m', 'Planner ingestion is disabled'),
        ('PlannerTimetableRunAbandoned', f'timetable_ingestion_abandoned_run{{{planner}}} == 1', '3m', 'Planner worker died during an update'),
    ]:
        add('train-track-planner', name, expr, duration, summary, 'critical')

    tube = 'service="tube-track-api"'
    for name, expr, duration, summary, severity in [
        ('TubeTrackLiveCacheStale', f'tube_track_live_cache_age_seconds{{{tube}}} > 300', '5m', 'TubeTrack arrivals cache is over five minutes old', 'warning'),
        ('TubeTrackLiveCacheStaleCritical', f'tube_track_live_cache_age_seconds{{{tube}}} > 1800', '5m', 'TubeTrack arrivals cache is over thirty minutes old', 'critical'),
        ('TubeTrackLiveRefreshFailing', f'sum(increase(tube_track_live_refreshes_total{{{tube},status=~"failure|timeout|partial"}}[15m])) / clamp_min(sum(increase(tube_track_live_refreshes_total{{{tube}}}[15m])), 1) > 0.5', '15m', 'Over half of TubeTrack live refreshes are incomplete', 'warning'),
        ('TubeTrackPushSendFailing', f'sum(increase(tube_track_push_sent_total{{{tube},result!="ok"}}[15m])) / clamp_min(sum(increase(tube_track_push_sent_total{{{tube}}}[15m])), 1) > 0.25', '15m', 'Over a quarter of TubeTrack pushes are failing', 'warning'),
        ('TubeTrackPushStoreWriteFailing', f'increase(tube_track_push_store_write_failures_total{{{tube}}}[30m]) > 0', '5m', 'TubeTrack cannot persist its push token store', 'warning'),
        ('TubeTrackPushBudgetExhausted', f'sum(increase(tube_track_push_suppressed_total{{{tube}}}[1h])) > 20', '30m', 'TubeTrack is withholding pushes to stay within its budget', 'warning'),
        ('TubeTrackPushRegistrationFlood', f'sum(increase(tube_track_push_rate_limited_total{{{tube}}}[15m])) > 100', '15m', 'TubeTrack push registrations are being heavily rate-limited', 'warning'),
    ]:
        add('tube-track-api', name, expr, duration, summary, severity)

    # Keep API and poller separate so healthy traffic cannot mask either outage.
    for service in ('top-scores', 'top-scores-bsd'):
        metric = f'top_scores_bsd_http_requests_total{{service="{service}",host="{host}"}}'
        bad = metric[:-1] + ',status_code=~"0|5.."}'
        for name, window, recent, ratio, duration, severity in (
            ('TopScoresBSDUpstreamErrors', '10m', '2m', 0.05, '3m', 'warning'),
            ('TopScoresBSDUpstreamErrorsCritical', '5m', '1m', 0.5, '2m', 'critical'),
        ):
            failures = f'sum(increase({bad}[{window}]))'
            total = f'sum(increase({metric}[{window}]))'
            expression = (f'({failures} >= 10) and ({failures} / clamp_min({total}, 1) >= {ratio}) '
                          f'and (sum(increase({bad}[{recent}])) > 0)')
            add(service, name, expression, duration,
                f'BSD sustained upstream failures: >=10 transport/5xx failures and >={ratio:.0%} over {window}', severity)
    return rules
