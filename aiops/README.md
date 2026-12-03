# Private AIOps responder

For new service checks and alert producers, follow the
[alerting and AIOps integration guide](../monitoring/ALERTING.md), including
registration, delivery verification and recovery-policy review.

A small Node service for investigating alerts, running registered recovery procedures,
and recording the evidence, actions, final checks and notifications. Mini and Sky run
independently using the existing Node deployment script.

## Access and current rollout

| Responder | Private dashboard | Default inference |
| --- | --- | --- |
| Mini | http://mikes-mac-mini.dog-rattlesnake.ts.net:19444 | Haiku 4.5 → Sonnet 5.5 (medium) |
| Sky | http://sky.dog-rattlesnake.ts.net:19444 | Haiku 4.5 → Sonnet 5.5 (medium) |

Connect to Tailscale first. Each dashboard has its own password in
`~/.local/share/aiops/secrets.env` on that host, named `AIOPS_DASHBOARD_PASSWORD`.
Do not copy that file into the repository. Sessions last eight hours and expire
on responder restart. The dashboard listens on loopback and the host's Tailscale
address, not its public interface. HTTP traffic between tailnet devices is carried
by Tailscale's encrypted connection; the existing public Mini Funnel is not used.

Open the live URL above, not `public/index.html` from disk. The console is optional:
investigation and recovery continue when you are signed out or have closed it.
Its password is separate from Cloudflare. To display only Mini's console password
in your own terminal:

```sh
ssh mini '/opt/homebrew/bin/node --env-file=$HOME/.local/share/aiops/secrets.env -p process.env.AIOPS_DASHBOARD_PASSWORD'
```

Mini owns incidents for Sky services. Sky owns incidents for Mini services.
Both dashboards show incident lists from both responders; selecting a peer incident
opens its owning dashboard for details and approvals. Pause and policy controls
apply to the current responder. Pause a service to suspend just its investigations.
Incoming alerts continue to be recorded while paused.

Both homepages show live status for all registered services on Mini and Sky,
with unhealthy services first and explicit unknown/stale states. Each host runs
read-only process, local endpoint and configured public endpoint checks every
30 seconds, independently of recovery and AI providers. Public checks use the
existing monitoring User-Agent. Each row shows its check time and failed checks;
samples older than 65 seconds are marked stale, including when a browser loses
contact. An unreachable peer is shown as unknown. The dashboard refreshes every
30 seconds by default, offers one- and two-minute intervals, and refreshes when
you return to its tab. The opposite host's Prometheus reads these same results
through the authenticated metrics gateway. Failures sustained for three minutes
create alerts; stale results also alert. Recovery remains subject to the existing
ownership, approval and safety rules. The registry now includes Bromley Bins and
the Kidsplorers events worker (18 applications). The worker additionally checks
its daily ingestion result, a 28-hour freshness limit and a four-hour running-job
limit. Its last observed run is retained across process restarts.

The pilot permits automatic restart and verified code restoration for six Sky
services: `top-scores`, `top-scores-web`, `top-scores-scraper`,
`top-scores-monitor`, `top-scores-audit`, and `top-scores-bsd`.
Other registered services require approval for a restart. Unknown or ambiguous
alerts receive manual triage. Shared infrastructure, host reboots, package changes,
database repairs and arbitrary shell commands are not exposed as model tools.
The initial Top Scores pilot is enabled; use the dashboard to pause it at any time.

The active two-stage policy uses Anthropic only. OpenAI credits are not required.
Both stages use `ANTHROPIC_API_KEY_AIOPS`; their incident allowances are tracked
separately by model, even though they share a provider and credential.

## Alert and notification flow

```text
Existing Alertmanager ── authenticated webhook ── owning responder
        │                                            │
        └── existing Pushover notifications           ├── restricted SSH runner
                                                     ├── local incident SQLite
alerts@skynolimit.dev ── Email Worker ── host queue ────┤
        └── Gmail copy                               └── Pushover + email summary
```

The monitoring integration adds a receiver while preserving existing Pushover,
watchdog and inhibition settings. A minute-by-minute reconciliation catches active
alerts missed during responder restarts. Silenced/inhibited alerts cannot authorize
automatic recovery. The monitoring renderer preserves the optional `aiops.json`
marker on later monitoring deployments.

Pushover is the notification destination. AIOps receives the same monitoring event
directly from Alertmanager; it does not read the Pushover app's inbox. For a new
custom alert producer, send an authenticated Alertmanager-shaped event to
`/webhooks/alertmanager`, or send an alert email after Worker intake is activated.
Existing Pushover-only scripts must be connected at their producer; installing
AIOps does not automatically intercept their pushes.

Email Routing now sends `alerts@skynolimit.dev` to `aiops-alert-email`. The Worker
preserves forwarding to `mike.wagstaff@gmail.com`. A Queues Read/Write account token
is installed in each host's private environment, and both hosts authenticate to
their assigned queue. The token is account-scoped to queues, has no expiration,
and is named `AIOps alert queue consumers` in Cloudflare.

End-to-end email verification passed on 20 October 2026: a real email reached
Mini's queue, mapped to `top-scores` on Sky, and was assessed by local
`qwen3.5:9b`. The service was healthy, no recovery action was taken, cloud spend
was zero, and Pushover and SMTP accepted the summary. The original email also
arrived in Gmail. The synthetic incident retains `needs_review` because an
email-only alert has no structured source-resolution signal.

The Worker accepts only configured sender addresses for automation,
forwards other mail to Gmail, and excludes AIOps summaries to prevent loops.
It requires Cloudflare's receiving authentication result to report DMARC success
for the visible sender's domain. This supports Plunk/SES return addresses without
trusting an unauthenticated From header.
Set `ALLOWED_SENDERS` in `cloudflare/wrangler.jsonc` when onboarding a producer;
approved senders are `alerts@skynolimit.dev` and `healthchecks.io@healthchecks.io`. Use the exact registered service ID
in the subject/body. Messages naming multiple services require manual triage.
The text is untrusted evidence, never an executable instruction.

Email queues are polled every 30 seconds, persisted before acknowledgement, and
retain unconsumed messages for 24 hours. Expired mail is not automatically acted
upon. A host's queue remains assigned to that responder during an outage; this
pilot does not implement automatic leader election or move recovery ownership.

## Recovery policy and spending

The model may choose `none`, `restart`, `retry`, or `redeploy`. The runner accepts
only procedures explicitly registered by the operator. It never executes a model
supplied command, path or URL.

Automatic recovery requires an owned service, high confidence, fresh observed
failure, an allowed procedure, no pause, and a currently active source alert for
Alertmanager incidents. Restart-loop, disk, memory, certificate and shared-outage
alerts require review. The target also checks dependencies, maintenance activity,
per-project locking and a 15-minute per-service cooldown. A durable action journal
prevents replay after duplicate deliveries or uncertain crashes.

After an action, three independent health observations are made 15 seconds apart.
Local health, configured public health and source-alert state determine the result.
An action exiting successfully is not sufficient to label an incident recovered.
Summaries include attempted actions, verification, remaining problems and model
cost/reservation. Delivery failures are retained and retried up to eight times.

`redeploy` currently means **restore the verified application code snapshot and
restart the named service**. It does not fetch a new Git revision, install packages,
restore databases, remove files, or run migrations. Dependency-manifest hashes must
still match. Snapshots are created only from healthy services and checksum-verified
before writes. Refresh snapshots after an intentional application deployment.

The `retry` mechanism accepts an operator-defined argument list, but no Top Scores
job has been enabled for retries yet: a reviewed, idempotent retry entry point is
required. Normal worker restarts are available.

The default cloud allowance is $2 per incident, configurable in each dashboard.
Requests reserve a conservative input/output allowance before transmission;
successful responses reconcile against reported usage. Timeouts and unknown
billing keep their reservation. Correlated email/webhook deliveries share one
incident budget. No new model request is made after the cap would be exceeded.
Keep provider prices current when changing models. This is an application limit
for model requests, not an account-wide billing cap or a cap on hosting costs.
Investigation also limits model activity during an alert flood (20 incidents/hour).

Email summaries include an HTML list with bold labels and spacing for Gmail,
plus a plain-text fallback. Pushover retains plain text. Alert and model content
is HTML-escaped before delivery.

Summaries use a short bulleted format, led by observed status and service-check
results. Subjects distinguish source cleared, healthy, still failing, approval
needed and review needed. Source resolution alone does not prove service recovery;
workflow status and any unverified health remain explicit. Full evidence and action
outcomes remain in the linked incident console.

Investigations collect bounded, read-only Prometheus queries for recent process
restarts, HTTP error ratio and response codes alongside the existing inspection.
Missing metrics are unknown, never zero. Historical startup log lines alone are
not evidence of a current restart loop. Low/medium-confidence model assessments
continue to the next configured provider for an independent assessment; high
confidence stops escalation only when no evidence quality gaps remain. Each provider is attempted at most once per
investigation, using the same incident budget and reservation rules. Resolution,
pause or maintenance stops further provider calls. Exhaustion retains the last
valid assessment for review. This is bounded diagnostic escalation, not an
open-ended agent with shell access, and does not expand recovery permissions.

Both hosts use the dedicated `ANTHROPIC_API_KEY_AIOPS` for both stages in
`config/model-policy.json`: Haiku 4.5 first (maximum $0.20),
then `claude-sonnet-5-5` with medium reasoning (maximum $0.80). Sonnet receives the same
evidence plus Haiku's prior assessment as untrusted context. Provider failure,
low/medium confidence, or evidence quality gaps trigger escalation. Deterministic
runbooks still finish without LLM calls. Ollama is not in this policy.

The incident ceiling is $1, including all prior spend and outstanding reservations.
Per-model accounting is reconstructed from the persisted event journal across
re-investigations/restarts. Failed requests retain their reservation. Successful
usage includes Anthropic thinking tokens in output tokens. Stage allowances
cannot borrow from each other. An existing incident already above a cap receives
no further requests against that cap. Dashboard controls can reduce the total
(to zero to disable model calls), but cannot raise it above $1. Historical spend
is preserved. Limits are ceilings, not spending targets.

Sonnet uses standard-tier pricing ($2 input/$10 output per million tokens), a 120s
timeout, and 8,192 maximum completion tokens including reasoning. Haiku uses
$1 input/$5 output per million, a 45s timeout, and 1,500 output tokens. Requests
reserve a conservative byte-based input bound and maximum output cost before
transmission. The shipped policy overrides old host model lists and caps.

## Deployment and configuration

From the repository root:

```sh
python3 aiops/provision.py --apply
zsh deploy/node_project.zsh aiops mini --full --no-tail
zsh deploy/node_project.zsh aiops sky --full --no-tail
python3 aiops/configure-alerts.py
python3 aiops/snapshot.py
```

Provisioning creates private host state, scoped runner keys and pinned peer host
identities. It reuses existing monitoring notification credentials and available
cloud keys without printing them. Existing host configuration is preserved.
Reprovisioning rotates the shared peer token, so deploy/restart both responders
afterwards. Generated configuration initially disables automatic recovery.

OpenAI uses only `OPENAI_API_KEY_AIOPS`, stored in the AIOps Bitwarden folder.
The deployment wrapper loads the synced `.bw-secrets.env.sh` before starting
AIOps; its value takes precedence over the private `secrets.env`. Legacy
`OPENAI_API_KEY` provider settings are migrated in memory to the dedicated name;
there is no fallback to a shared application key. Anthropic uses only
`ANTHROPIC_API_KEY_AIOPS` from the same folder. Both hosts load the versioned
model policy above instead of their legacy provider lists. To refresh Bitwarden credentials and deploy explicitly to each host:

```sh
d aiops mini -b --no-tail
d aiops sky -b --no-tail
# Without the shell alias:
zsh deploy/node_project.zsh aiops sky -b --full --no-tail
```

For SSH changes alone, run `python3 aiops/provision.py --apply --ssh-only`.
This leaves service configuration and peer tokens untouched. Provision before
deploying the responder. Each host creates its own RSA-4096 key under
`ssh/id_rsa`. The opposite host authorises only the restricted runner.
The client requires RSA SHA-2 signatures and the hybrid SNTRUP exchange supported
by both hosts. It checks the dedicated `ssh/known_hosts_rsa` pin. Verify changed
host fingerprints independently before updating a pin. Run `node verify.ts`
on both hosts after deployment. Legacy keys and pins remain available for rollback.

Routine application updates:

```sh
zsh deploy/node_project.zsh aiops mini --quick --no-tail
zsh deploy/node_project.zsh aiops sky --quick --no-tail
```

The deploy configuration selects `/opt/homebrew/bin/node` on Mini and the private
Node 24 runtime on Sky. The application uses built-in SQLite and native TypeScript
support. `server.mjs` can bootstrap the private runtime when the system Node is
older. Mini runs as user LaunchAgent `com.aiops.api`; Sky runs as user systemd
service `com.aiops.api.service`. Mini's GUI-domain service needs that user logged in
after a reboot; it is not a pre-login system daemon.

Persistent host files under `~/.local/share/aiops/`:

| File | Purpose |
| --- | --- |
| `config.json` | Host identity, provider order/models/prices, peers, queue IDs and defaults |
| `secrets.env` | Dashboard password, webhook/peer tokens, cloud and notification credentials |
| `incidents.sqlite` | Incidents, evidence, approvals, notifications and dashboard policy overrides |
| `runner.py`, `runner.json` | Restricted executor and operator-approved procedures |
| `actions.sqlite` | Target-side action journal and cooldown history |
| `ssh/` | Dedicated restricted peer key and pinned host identities |
| `releases/` | Verified code snapshots |
| `PAUSED` or `PAUSED-<service>` | Target-side emergency stop files |

Dashboard settings override their corresponding configuration defaults. Provider
order is the order of entries in `config.json.providers`; restart the responder
after editing it. Secrets are read from the private environment file on startup.
After changing the repository's service registry, reprovision the hosts as well
as deploying the application. For a runner-only fix, atomically replace the reviewed
`runner.py` in both `~/dev/aiops/` and `~/.local/share/aiops/` on the affected hosts,
keeping the private copy mode `0700`. Each check/action starts a fresh runner, so
this needs no application restart, credential rotation or full reprovisioning.

### Dashboard HTTP probe history

For a `ServiceHealthFailing` incident, open **Collected evidence** and look for
`originalProbeFailures`. These are failed scheduled HTTP checks on the affected
host, with the probe start time in UTC, local or public endpoint, HTTP status
when available, original error class and failure phase. Times are milliseconds
spent in DNS, TCP, TLS (including proxy tunnel setup if applicable), request
send, waiting for response headers, and body read, plus total elapsed time.
Only reached phases are recorded. IP family identifies the connected or last
attempted socket. DNS failures have no family. Failed TCP attempts also record
their family and duration. Address selection follows the OS resolver order.

The private runner retains failures for seven days in `probe-failures.sqlite`.
The responder copies the service's samples from five minutes before through one
minute after the alert start into incident evidence. This covers the three-minute
pending period. A later successful recheck preserves the original evidence.
Older incidents can lack this field, and an empty list means no matching HTTP
failure was recorded. Process-only failures do not generate HTTP error records.

### Kidsplorers events worker: process check on a headless Mini

`kidsplorers-events-worker` runs on Mini as `com.kidsplorers.events-worker`,
with Sky owning its incidents. It crawls nightly at 01:00 London time and polls
the inbox every five minutes. Health is at `http://127.0.0.1:3310/healthcheck`;
logs are `~/Library/Logs/kidsplorers-events-worker/worker{,.error}.log`.
Dashboard checks require a running process, a responding endpoint, a daily run
started within 28 hours, completion within four hours and successful source results.
`ServiceHealthFailing` fires after three minutes of failing dashboard health.
These checks do not verify every published event or downstream discovery task.

For job failures, the `events-worker-job` runbook reads `workerHealth` from the
restricted inspection, including the same checks as the dashboard, the full run
counts and timestamped failed sources. `healthy` is false when any job check
fails, even when HTTP returns 200. JSON `time` and `ts` fields are event timestamps;
file modification and collector timestamps are not. The worker retries malformed
or incomplete model output up to three times (four attempts total) within its serialized model queue. A persistent
failure remains visible and retains the previous source data. A listing page
fetch that times out or fails is retried once inside the worker. The registered
retry procedure (approval required) POSTs `/retry-failed` on loopback: it reruns
only the last nightly run's failed sources and counts each that now succeeds in
that run, so a transient failure clears without waiting for the next night.
AIOps must not substitute restart/redeploy for a failed source import. Full
operator rerun: confirm `/status` is idle and the logs show post-run
detail/discovery/audit work complete, then POST `/run` on loopback.
Verify a completed full run with zero failed sources, all dashboard checks,
Prometheus health 1, Alertmanager resolution and the owning incident lifecycle.

Incident `INC-4943ca0a-20261029T0153Z` (29 October 2026): 26 sources succeeded,
one source (Barking and Dagenham) returned invalid model JSON at 01:46:08Z.
The full run finished at 01:49:25Z. Inspection previously omitted job results and
ignored JSON `time`, so AIOps saw HTTP 200 and no usable event timestamps. Ollama's `~/Library/Logs/ollama/serve.log` records an MLX subprocess panic
at 01:46:08Z: `cache: offset 5631 exceeds 5630 stored keys`, followed by a
replacement subprocess at 01:46:09Z. HTTP 200 did not guarantee a completed
stream. Require the final `done` chunk, reject streamed error records, and retry
up to three times (four attempts total). This contains the dependency crash; it does not patch Ollama's MLX cache.
The bounded worker retry fixes the missing transient recovery path without
expanding AIOps recovery permissions or weakening success checks.

Verification on 29 October 2026: deployed the worker on Mini and AIOps on both
hosts. The operator-triggered full run finished at 09:06:25Z with 27 successful
sources and zero failures, including Barking and Dagenham. All five dashboard
checks passed; Sky Prometheus reported health 1 and Alertmanager had no worker
alert. The owning incident recorded source resolution and delivered email and
Pushover resolution summaries. Its historical needs-review assessment is retained.
Malformed/incomplete response recovery was regression-tested without crashing
production Ollama. Validation: 48 worker tests, 62 focused AIOps Node tests,
25 Python tests, TypeScript checks and the production worker build passed.
The broader AIOps Node suite has an unrelated infrastructure-coverage failure
for MongoBackupStale/MongoRestoreTestStale.

On a headless Mac the LaunchAgent can be loaded in `user/<uid>` rather than
`gui/<uid>`. The runner checks both service targets, preferring the GUI target
when loaded, and restarts the target it actually finds. A system-scoped daemon
continues to use `system/` and its restricted admin helper for recovery.
If HTTP and job checks pass but the process check fails, inspect both targets
with `launchctl print` before concluding the worker stopped. A genuine restart
still requires approval; this fix adds no automatic recovery permission.
After deploying a runner fix, verify `health_all`, the fresh dashboard checks on
both hosts, `aiops_service_healthy{host="mini",service="kidsplorers-events-worker"}`
on Sky's Prometheus (port 19090), and Alertmanager/AIOps source resolution.

Verified 22 October 2026: deployed the runner alone to Mini and Sky; TypeScript
checking, 39 Node tests and 18 Python tests passed. Both dashboards reported all
five worker checks healthy, Sky scraped health `1` and runtime `up=1`, and the
alert rule was inactive with no active worker alert in Alertmanager. Incident
`0f026e9c-b652-483d-9cc2-08504e9a3798` recorded source resolution at 14:09:49 UTC;
its historical `still_failing` status retains the previous failed action outcome.
Notification queues were empty. The real restricted Sky-to-Mini runner passed;
restart targeting was verified with kickstart intercepted, leaving worker PID 2182
unchanged. No new alert, routing change or recovery permission was introduced.

## Cloudflare email configuration

The account is `e40a4c949b9f4703430256d38ea7f2e3`. Existing resources:

| Queue | ID | Consumer |
| --- | --- | --- |
| `aiops-mini-alerts` | `0bec92640c1e4fd9beb5e3999c48fc21` | Mini, for Sky incidents |
| `aiops-sky-alerts` | `02755e3e0e954e3dac4bbea87d79e90c` | Sky, for Mini incidents |

Both queues have HTTP pull consumers. Worker `aiops-alert-email` has queue producer
bindings and no public HTTP endpoint.

For a fresh installation or credential replacement:

1. Create an account token with **Queues Read and Queues Write only**. Store its
   value as `CF_QUEUE_TOKEN` in each host's private `secrets.env`.
2. Add `queue: {"account": "<account above>", "id": "<host queue ID>"}` to each
   host's `config.json`, then restart the responders and verify authenticated pulls.
3. Change the Email Routing rule for `alerts@skynolimit.dev` to send to
   `aiops-alert-email`. Its Worker preserves the Gmail forward.
4. Send one clearly labelled test message from an allowed sender naming one
   registered service. Confirm Gmail forwarding, one incident, queue acknowledgement
   and the responder summary before relying on mail intake.

To publish a reviewed Worker change:

```sh
cd aiops/cloudflare
npm ci
npm test
npx wrangler deploy
```

Relevant Cloudflare contracts:
[HTTP pull consumers and authentication](https://developers.cloudflare.com/queues/configuration/pull-consumers/),
[queue retention and pricing](https://developers.cloudflare.com/queues/platform/pricing/).

## Verification and emergency controls

```sh
cd aiops
npm ci
npm run check
npm test
python3 -m unittest discover -s test -p 'test_*.py'
python3 test/live_recovery.py
```

The live test temporarily creates one disposable Sky user service, exercises the
real runner, checks recovery/idempotence/cooldown, then removes its own test files
and service. It does not restart a production service.

Initial rollout verification: 25 application tests, eight runner tests, five Worker
tests, the real disposable-service recovery test, and the focused host-runtime
deployment test passed. Monitoring tests passed with one skipped rule-tool test
because `promtool` was unavailable locally. The existing full deployment suite
has an unrelated metrics-output expectation failure in
`test_false_metrics_port_disables_monitoring_for_isolated_project`; its fixture
expects the no-metrics message while the script reports the non-Sky host skip.
Live deployments and explicit health checks succeeded on both hosts. Both hosts'
test summaries were accepted by Pushover and SMTP.

On each host, from its `~/dev/aiops` directory, run `node verify.ts` using its
configured Node binary for read-only cross-host and pilot health checks.
`node verify.ts --models` makes a small synthetic request to each configured
provider; it never executes a recovery action.

Use the dashboard's **Pause recovery** on the owning responder, or create
`~/.local/share/aiops/PAUSED` on the target host to prevent runner mutations.
An action already started cannot be undone by a later pause. Remove that file
only when ready to resume. To disable the responder through the regular deployer:

```sh
zsh deploy/node_project.zsh aiops mini --disable --no-tail
zsh deploy/node_project.zsh aiops sky --disable --no-tail
```

Retain the private state directory when redeploying. Back up SQLite with its backup
API or while the responder is stopped, rather than copying only a live database
file and omitting its WAL. Protect backups as operational data.


## Alert coverage and responder monitoring

The active cross-host platform includes the planner ingestion rules, TubeTrack
cache/push rules, Top Scores BSD upstream rules and generic `app_check_ok` rules.
Update them in `monitoring/platform/application_rules.py`, not the retired Docker
Prometheus. Full Node deploys preserve the active platform instead of rewriting
legacy monitoring. Mini's auxiliary connectivity and sleep checks are preserved
in `monitoring/platform/auxiliary-mini.json`; its legacy blackbox/textfile exporters
remain dependencies of those checks. The old Prometheus services are stopped,
with configuration and history retained.

Alertmanager explicitly sends ordinary alerts to both AIOps and Pushover.
`MonitoringWatchdog` goes only to Healthchecks.io. `AIOpsPipelineCanary` goes only
to AIOps every minute, updating a receipt timestamp without an incident or AI call.
The peer monitors this timestamp, responder availability, health-data freshness,
incident backlog, reconciliation, queue polling and undelivered notifications.
A Cloudflare scheduled Worker sends a queue canary to both responders every five
minutes. This tests Worker-to-queue-to-consumer delivery; it does not test SMTP or
DMARC. Canary metrics are never updated by reconciliation as a substitute for
actual webhook delivery. `/metrics` requires the webhook token and is proxied
through the existing peer-only metrics gateway.

Healthchecks.io sends DOWN notifications for both monitoring hosts to
`alerts@skynolimit.dev`, retaining its independent Gmail integration. Host names
in subjects map these and maintenance reports to the opposite responder for
manual host triage. Sky weekly reports now go through the alert address; successful
reports and validation messages are forwarded to Gmail without creating incidents.

Validation: `npm test` and `npm run check` in `aiops`, `npm test` in
`aiops/cloudflare`, Python runner/platform tests, and `test_rules.py` with `PROMTOOL`
set to the installed Prometheus tool. `coverage.test.json` tests the restored
application rules, AIOps failure alarms, and sustained dashboard failure/recovery.

## Planned downtime alert suppression

See [deployment and reboot maintenance windows](../monitoring/ALERTING.md#planned-deployment-and-reboot-windows)
for automatic expiring silences, duration overrides, failure behaviour and external
watchdog limitations. Deployments default to three minutes; configured Ubuntu
reboot hooks request ten minutes.


### Logging infrastructure investigation

Structured `logging` alerts for Mini/Sky have a dedicated read-only investigation:
LogEntriesDropped, LogCollectorUnavailable, LogPipelineStalled and
LogStorageSpaceLow. The opposite host queries its local Prometheus for collector
scrapes, canary age, disk space and per-reason five-minute drop counts. Drop counts
are also queried at the original alert start so a cleared burst is not misreported
as an unknown cause. Failed/empty required measurements remain unknown.

Summaries distinguish log loss from application failure, show observation time,
source firing/cleared state, and specific troubleshooting steps. Metrics links use
the Log pipeline health dashboard; log links include all services on the affected
host instead of filtering to the synthetic service name `logging`.
This deterministic investigation consumes no AI budget and runs no recovery
commands. Unknown alert names retain manual triage. Current health and the source
alert are checked independently; historical evidence does not prove current failure.


### Infrastructure alert coverage audit (24 October 2026)

All 18 monitored application targets have registry entries. Read-only infrastructure
investigations additionally cover monitoring notification/rule/component failures,
host CPU/memory/I/O/OOM/disk/load, shared public outages, Mini connectivity/power
checks, and AIOps availability/canaries/queues/processing/delivery. Logging retains
its dedicated investigation. Tests enumerate the generated infrastructure rules
and fail on a new unhandled name; application inventory registration is also tested.

Monitor-local alerts are investigated by that monitor; target-host alerts by the
opposite responder. Measurements are host-scoped, bounded queries, with current
and alert-start snapshots and alert-specific next steps. Unknown/missing metrics
remain unknown. No model, restart, redeploy, cleanup or recovery permission is added.
Notification analysis distinguishes integration/reason and only verifies resumed
attempts for the integrations that failed; it does not claim inbox/device receipt.

Incident keys and source-state matching distinguish notification integration/reason,
mountpoint and target/check identity. Legacy incidents migrate by matching their
full labels, avoiding duplicate incidents or cross-channel resolution. Unsupported
external alert names still require manual triage, with source status checked.

MonitoringNotificationFailures and MonitoringRuleFailures now require a positive
two-minute failure increase continuously for five minutes. A brief successful
restart retry no longer generates a delayed critical alert. Sparse intermittent
errors remain in metrics/history; AIOps canary/backlog alerts independently detect
stalled delivery. LogTelemetryMissing and AIOpsTelemetryMissing detect missing
required telemetry even when an endpoint still returns a successful scrape.

Limitations: this does not add a new out-of-band path for simultaneous loss of both
responders; independent Pushover/watchdog delivery remains essential. Current metric
snapshots explain measured symptoms, not always the ultimate cause. Historical
snapshots are limited by Prometheus retention. No destructive recovery is inferred.


Validation: 60 AIOps tests and 30 monitoring tests passed, including promtool
transient/sustained/resolved and missing-telemetry scenarios. Live synthetic rule
incident `767d9714-924b-40c0-81cb-44162ca96722` exercised Prometheus → Alertmanager →
AIOps → email/Pushover for both firing and source resolution, with zero recovery
actions and zero AI spend. Transport acceptance was checked; device/inbox display
was not independently inspected. The temporary rule was removed. Historical
notification incident `ba58942d-68b7-4637-af92-45fffe5c857f` was replayed in memory
against live metrics and correctly identified resumed webhook delivery.

### Legacy host labels and reconciliation isolation

The verified legacy Sky hostname `ubuntu-4gb-hel1-2` is normalized to `sky`
on structured alert intake and source-state verification. Other service/host
mismatches remain rejected. Reconciliation journals malformed individual alerts
as `intake/rejected_alert` and continues with valid entries; storage and upstream
failures still fail the pass. This prevents one bad producer label from stalling
the entire reconciliation stage.

### Runbooks, ownership relay and missed resolution

See [reviewed runbooks](runbooks/README.md). Every new investigation records the
selected ID/version and a runbook event. Model prompts receive the trusted
catalogue entry separately from untrusted incident evidence. The available action
set is intersected with the runbook; registry and approval checks remain in force.
Upstream import and weekly upgrade reviews follow deterministic read-only paths.
Weekly reports identify `maintenance / WeeklyUpgradeReview`. This fixed runbook
uses no AI models, API keys or AI budget, including failed upgrades and inspection
failures; there is no model fallback. AIOps only coordinates checks and delivery. The review reads
the report's Needs attention list, then asks the host's runner (`__host__`
inspect, Linux only) for current boot time, kernels, `/run/reboot-required`,
failed units, core unit states and APT package evidence. Package checks use local repository metadata without refreshing it or installing anything; they are not a vulnerability scan. A review closes as `healthy` only when every
reported warning is verified resolved now. Otherwise the summary lists each
pending or unverified warning with a specific next step. Email text alone never
establishes recovery. Deploy the runner before the application: an older runner
returns no maintenance state, so reviews stay in review with that evidence gap.

Misdirected registered application alerts are relayed over the existing private
peer connection using the peer credential to `POST /api/relay-alerts`. The receiver
validates ownership and posts the original bounded-lifetime alert to its own
Alertmanager. That preserves normal notification routing, source verification and
owner maintenance silences. Expiry and resolved events are retained; credentials
and arbitrary upstream URLs are never accepted from the alert. Relay failures
remain retryable through Alertmanager and reconciliation. No second incident is
created on the wrong responder. Local infrastructure alerts keep their local owner.

Reconciliation reads active, suppressed and unprocessed alerts. Missing sources
are marked source-resolved only after two complete successful snapshots at least
60 seconds apart, with no malformed entries. This is not a claim of service
recovery. A missing resolved webhook during maintenance therefore cannot leave
an incident permanently firing. Resolution summaries wait for maintenance expiry
and are deduplicated against both new markers and existing summary history.
Old resolution messages beyond the stale-alert horizon are not replayed.

Related notification/reconciliation alerts on the same affected host within ten
minutes link across peers via a private, credential-protected compact metadata
endpoint. They retain separate identities and budgets; summaries say possible
shared cause rather than infer causality solely from timing.

Rollout verification (25 October 2026): real Club Elo incident
`69be37f7-108d-44c3-b5d1-bb84568669f4` was relayed to Mini and investigated with
`upstream-import v1`, reporting dataset age with zero actions/model spend.
Synthetic relay incident `81fc9868-846d-4d79-bfef-4965cc3b2ce3` exercised Sky
Alertmanager → authenticated relay → Mini Alertmanager → runbook investigation
→ firing and source-cleared email/Pushover acceptance. Both source copies cleared;
zero actions and zero model spend. The existing weekly report
`0faf4522-47e3-4106-b669-c372c4aff67f` was reclassified with an audit event and
its original ID/budget retained, then processed by `upgrade-review v1`.

### Planner ingestion evidence

For train-track-planner, the restricted runner reads a bounded summary of
~/.local/share/train-track-planner/planner/ingestion-state.json on Mini. It
includes check/completion times, result, safe error detail, phase and active
sequence, but excludes timetable contents and remote credentials. The
planner-ingestion runbook distinguishes importer failure from serving health.
File tails retain their unverified metadata; separately extracted ISO UTC events
are checked against the incident window. Old startup lines and file modification
times never become event timestamps. Deploy runner.py to both its application
and private locations; deploy the responder for runbook/evidence filtering changes.

### Train loading / Darwin readiness

The darwin-feed runbook handles train-loading-service readiness alerts. The runner
preserves allowlisted readiness JSON even on HTTP 503 and probes liveness
separately. Evidence includes Mongo status, feed/message/transport age, state,
lastError and check time. Engine collects Darwin connection and MESSAGE-age
metrics; current structured readiness can establish a dependency failure even
when legacy log tails lack timestamps. Stale readiness cannot do so. ISO-prefixed
and JSON `ts` application events are accepted; collection/file modification times
are never promoted to event times. No restart/retry action is allowed by this
runbook for upstream failure. See train-track-uk/api/train-loading-service/README.md.

### Managed Ollama upgrades

Mini uses the [transactional Ollama updater](../ollama/README.md). The events-worker-job v5 runbook includes updater evidence. Worker service health covers process and ingestion. Missing/stale updater state, failed upgrades, stuck transactions and overdue versions use separate Ollama maintenance warning alerts on Sky. Installed/latest version and last check/success timestamps are exported as `aiops_ollama_update_*` metrics. The registered update_ollama procedure permits bounded overdue patch requests through the transactional updater; it does not permit worker restarts or clearing maintenance gates.

### Shared public outage recovery verification

SharedPublicOutage uses the shared-public-outage runbook. It retains
incident-time HTTP status/duration and verifies current probe success against
registered and observed targets, scrape availability and samples younger than
65 seconds. Missing coverage remains unknown. Recent review incidents are
rechecked at most once per minute while normal queued investigations take priority.
After all checks pass and Alertmanager clears the source, the incident closes
as healthy and emits one verified-health summary, even if a source-cleared
summary was already sent. Pause, maintenance and the stale-alert horizon apply.
With automatic recovery enabled, the owner can request one cloudflared restart
per affected connector per incident. Sky requires two failing public probes.
Mini checks Otter & Mosey and Tab1 separately, including single-endpoint alerts.
The target checks its fixed local origin, public health URL and connector readiness,
and requires recent edge losses with zero connections or repeated registration of
the same connection slot within ten minutes. The runner repeats the evidence
check under its action lock and enforces its persisted cooldown. Sky uses its
systemd unit. Mini signals the affected user-owned KeepAlive launchd process.
Public probe recovery and source clearance verify the outcome.

### Notification status wording

Email and Pushover titles lead with RESOLVED, ACTION REQUIRED or APPROVAL NEEDED.
Resolved means the source condition ended (or recovery was verified); the body
separately states whether service health was verified. Explicit failing health
checks still require action even when the source resolves. The opening summary
states whether immediate action is needed. Status is also included outside the
bracketed prefix so changed-status emails have distinct subject text. No reply
or reference headers link them to an older status. Previously delivered emails
and email-client conversation headings cannot be renamed by the sender.

### Investigating from an alert

Incident links open and focus the selected investigation above the fleet list.
Service rows link to their latest attention-needed incident (including the owning
peer), logs and metrics. Incident details expose failed checks, observation time,
next steps, collected evidence and the service investigation procedure. Grafana
links retain the affected host/service and incident window; fleet links show the
last hour. Updater journal paths are shown separately from worker logs.

Structured failed checks take precedence over model prose in the console and
email. Updater failures use a deterministic assessment and do not propose worker
recovery. A successful nightly import is only one health requirement.

`ServiceHealthFailing` incidents offer a read-only **Recheck health** action.
After source resolution, review-needed health incidents are rechecked at most
once per minute for the configured stale-alert period. Fresh service/public checks
and confirmed source resolution are both required to close the incident. This
uses no model or recovery action; verified recovery sends one final summary even
if an earlier source-cleared notification still reported failing checks.

For Ollama updater failures, **Updater failure evidence** opens the first retained
failing health snapshot, including readable pending/check/upgrade timestamps.
This survives healthy rechecks by reading the incident event journal. The
separate **Worker request logs** link shows HTTP activity and is not presented
as updater diagnostic evidence. New email summaries include the same evidence
anchor and explain this distinction; already-delivered emails are unchanged.

Dedicated `Ollama*` incidents use the `ollama-updater` runbook without model calls.
Their title identifies the updater, their verification describes updater state,
and their impact field describes worker process/ingestion health separately.
`waiting_update` incidents are polled once per minute with no action-required
summary while the updater is working or deferring busy work. Policy and retry
limits are documented in [updater operations](../ollama/README.md#aiops-overdue-patch-recovery).
