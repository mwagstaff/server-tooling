import {incidentBudget} from './budget.ts';
import nodemailer from 'nodemailer';
import type {Config, Incident} from './types.ts';
import type {Store} from './store.ts';
import {boundedBody, redact} from './security.ts';
import {incidentRef} from './alerts.ts';
import {incidentGuide,updaterFailureEvidence} from './investigation.ts';

// Explicit block elements survive mail gateways that collapse plain-text newlines.
export function summaryHtml(text: string): string {
  const escape = (value:string) => value.replaceAll('&','&amp;').replaceAll('<','&lt;')
    .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
  // Indented "  - " lines become a nested list under the preceding item.
  const rows: {line:string;children:string[]}[] = [];
  for (const line of text.split(/\r?\n/).filter(line=>line.trim())) {
    if (/^\s+- /.test(line) && rows.length) rows.at(-1)!.children.push(line.trim().slice(2));
    else rows.push({line,children:[]});
  }
  const items = rows.map(({line,children})=>{
    const content=line.replace(/^- /,'');
    const colon=content.indexOf(':');
    const label=colon<0 ? '' : `<strong>${escape(content.slice(0,colon+1))}</strong> `;
    const value=colon<0 ? content : content.slice(colon+1).trim();
    const linked = ['Incident','Failure evidence','Worker request logs','Service metrics','Host metrics','Logs'].includes(content.slice(0,colon));
    const body=linked && /^https?:\/\//.test(value)
      ? `<a href="${escape(value)}">${content.startsWith('Incident:') ? 'Open incident console' : content.startsWith('Failure evidence:') ? 'View recorded updater failure' : 'Open dashboard'}</a>` : escape(value);
    const nested=children.length ? `<ul style="margin:4px 0 0;padding-left:20px;">${children.map(child=>`<li style="margin:0 0 4px;">${escape(child)}</li>`).join('')}</ul>` : '';
    return `<li style="margin:0 0 12px;padding-left:4px;">${label}${body}${nested}</li>`;
  }).join('\n');
  return `<html><body><div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.6;max-width:720px;">` +
    `<ul style="margin:0;padding-left:24px;">${items}</ul></div></body></html>`;
}

export function enqueueSummary(config: Config, store: Store, i: Incident) {
  const current = store.get(i.id) || i;
  const updater=current.runbook?.id==='ollama-updater';
  i=current; // Titles and bodies must use the same latest persisted incident.
  const publicRecovered=current.runbook?.id==='shared-public-outage' && current.status==='healthy' &&
    current.verification?.healthy===true && current.verification?.alertFiring===false;
  const healthRecovered=(current.alert.name==='ServiceHealthFailing' || updater) && current.status==='healthy' &&
    current.verification?.healthy===true && current.verification?.alertFiring===false;
  if(healthRecovered && store.setting('summary:health-verified:'+i.id,false))return;
  if(publicRecovered && store.setting('summary:public-healthy:'+i.id,false))return;
  if(!publicRecovered && !healthRecovered && current.resolvedAt && (store.setting('summary:resolved:'+i.id,false) || store.events(i.id).some(e=>e.kind==='summary' && e.data.title?.startsWith('[AIOps SOURCE CLEARED]')))) {
    store.set('summary:resolved:'+i.id,true);return;
  }
  const v = current.verification;
  const samples = v?.samples;
  const healthy = samples?.length ? samples.every((s:any)=>s.healthy && s.public?.ok !== false) : v?.healthy;
  const sourceResolved=Boolean(current.resolvedAt) || v?.alertFiring===false;
  // An explicit failed health check still needs attention even after the source resolves.
  const resolved=healthy!==false && (sourceResolved ||
    (['healthy','recovered'].includes(current.status) && v?.alertFiring!==true));
  const status=resolved?'RESOLVED':current.status==='needs_approval'?'APPROVAL NEEDED':'ACTION REQUIRED';
  const action=resolved?'No immediate action required.':
    current.status==='needs_approval'?'Approval required before recovery can proceed.':
    v?.alertFiring===true?'The incident is still active. Action required.':
    healthy===false?'Health checks still show a problem. Action required.':
    'Recovery is not verified. Review required.';
  const compact = (value: string, max = 600) => {
    const text=redact(value).replace(/\s+/g,' ').trim();
    if(text.length<=max) return text;
    const sentences=text.slice(0,max).match(/^.*[.!?](?=\s)/);
    return (sentences?.[0] || text.slice(0,max).replace(/\s+\S*$/, '')+'…') + ' See incident for details.';
  };
  const ref = i.alert.ref || incidentRef(i.key,i.alert.startsAt);
  const title = `[AIOps ${status}] ${resolved?'Resolved':status==='APPROVAL NEEDED'?'Approval needed':'Action required'}: ${updater?'Ollama updater (Kidsplorers)':i.service} · ${i.host} · ${i.alert.name} · ${ref}`;
  const events = store.events(i.id);
  const updaterFailure=updaterFailureEvidence(i,events);
  const actions = events.filter(e=>e.kind === 'action_requested');
  const infrastructure=i.evidence?.infrastructure;
  const logging=i.evidence?.logging || infrastructure;
  const checks = updater ? (healthy===true?'Updater maintenance checks passed':healthy===false?'Updater maintenance checks need attention':'Updater state not verified') : healthy === true ? 'Last service checks passed' : healthy === false ? 'Last service checks failed' : 'Service health not verified';
  const source = current.resolvedAt ? `resolved at ${current.resolvedAt}` :
    v?.alertFiring === false ? 'resolved' : v?.alertFiring === true ? 'firing at last check' : 'unknown';
  const metrics=i.evidence?.metrics;
  const scalar=(name:string) => { const v=metrics?.[name]?.samples?.[0]?.value?.[1]; return v!==undefined && Number.isFinite(Number(v)) ? Number(v) : undefined; };
  const ratio=scalar('errors5m');
  const responses=metrics?.responses5m?.samples;
  const counts=Array.isArray(responses) && responses.length ? responses.filter((s:any)=>Number(s.value?.[1])>0).map((s:any)=>`${s.metric.status}: approximately ${Math.round(Number(s.value[1]))}`).join(', ') : 'unavailable';
  const bsdCounts=(key:string) => { const rows=metrics?.[key]?.samples; return !rows?.length ? 'unavailable' : rows.map((s:any)=>`${s.metric.source || 'unknown'}/HTTP ${s.metric.status_code || 'unknown'}: approximately ${Math.round(Number(s.value?.[1]))}`).join('; '); };
  const grafana=new URL(config.publicUrl);grafana.port='13000';grafana.pathname='/';grafana.search='';
  const from=Date.parse(i.alert.startsAt)-15*60000;
  const to=Math.max(Date.parse(current.resolvedAt || current.updated),Date.parse(i.alert.startsAt))+5*60000;
  const dashboard=(uid:string)=>`${grafana.origin}/d/${uid}?${new URLSearchParams({'var-host':i.host,'var-service':i.service,from:String(from),to:String(to)})}`;
  const nested=(items:string[]) => items.map(item=>`  - ${compact(item,300)}`);
  const guide=incidentGuide(i);
  const findings=guide.failures.length ? [guide.summary,guide.context].filter(Boolean) : (i.diagnosis || '').split('\n').filter(line=>line.trim());
  const maintenance=i.runbook?.id==='upgrade-review';
  const text = [
    `- Summary: ${status}. ${action} ${logging ? checks.replace('Service',infrastructure?'Infrastructure':'Logging').replace('service',infrastructure?'infrastructure':'logging') : maintenance ? checks.replace('Last service','Current host').replace('Service health','Host state') : checks}; ${i.alert.source==='email' ? 'source: email report' : 'source alert '+source}. Workflow: ${current.status.replaceAll('_',' ')}.`,
    `- Alert: ${i.alert.name} — ${compact(i.alert.source==='email' ? i.alert.summary.split('\n')[0] : i.alert.summary,200)}`,
    `- Ref: ${ref}`,
    ...(updater ? [`- Kidsplorers impact: ${i.verification?.workerHealthy===true?'No failure detected in worker process and ingestion checks.':i.verification?.workerHealthy===false?'Worker checks also show a problem; investigate separately.':'Worker health is unverified.'}`,`- Automation: ${i.evidence?.workerHealth?.ollamaUpdate?.aiopsRequest?.status || 'No update requested'}. ${i.evidence?.workerHealth?.ollamaUpdate?.aiopsRequest?.reason || 'Only eligible overdue patches may be installed automatically; major/minor upgrades and failed versions require review.'}`] : []),
    ...(logging ? [`- Evidence: ${logging.summary}`] : []),
    ...(i.runbook?.id==='bsd-upstream' ? [`- Evidence: BSD upstream ten-minute responses by source/status: ${bsdCounts('bsdResponses10m')}; incident-time responses: ${bsdCounts('bsdResponses10mAtIncident')}. Inbound API health is not upstream health; inspect retained URL evidence in the incident.`] : []),
    ...(metrics?.responses5m && i.runbook?.id!=='bsd-upstream' ? [`- Evidence: Five-minute window at ${metrics.responses5m?.observedAt || 'unknown time'}; combined 5xx/abort ratio ${ratio===undefined ? 'unavailable' : (ratio*100).toFixed(2)+'%'}; responses ${counts}; restarts in 15 minutes: ${scalar('restarts15m') ?? 'unknown'}.`] : []),
    ...(i.evidence?.qualityIssues?.length ? [`- Evidence gaps: ${i.evidence.qualityIssues.join(' ')}`] : []),
    ...(i.runbook ? [`- Runbook: ${i.runbook.id} v${i.runbook.version}`] : []),
    ...(i.related?.length ? [`- Related incidents: Possible shared cause; ${i.related.map(r=>r.name+' '+r.url).join('; ')}`] : []),
    ...(findings.length>1 ? ['- Assessment:',...nested(findings)] : [`- Assessment: ${compact(findings[0] || 'Evidence gathering incomplete.')}`]),
    `- Actions: ${actions.length ? actions.map(e=>compact(String(e.data.action),40)).join(', ') + '; see incident for outcomes.' : 'No recovery action taken.'}`,
    ...(guide.nextSteps.length ? ['- Next steps:',...nested(guide.nextSteps)] : [`- Next step: ${logging ? (healthy===true && source.startsWith('resolved') ? 'Infrastructure checks passed and the source resolved; retain the incident evidence for review.' : logging.nextStep) : current.status === 'needs_approval' && !current.resolvedAt ? 'Review the proposed action in the console.' : healthy === true && source.startsWith('resolved') ? 'No immediate recovery needed; review any remaining cause uncertainty.' : 'Review the evidence and unresolved cause in the console.'}`]),
    maintenance && i.spent===0 ? '- Validation: Automated checks only; no AI models or AI budget required ($0.0000).' :
      `- AI cost/reservation: $${i.spent.toFixed(4)} of $${incidentBudget(config,store).toFixed(2)} incident allowance.`,
    `- Incident: ${config.publicUrl}/?incident=${i.id}`,
    ...(updaterFailure ? [`- Failure evidence: ${config.publicUrl}/?incident=${i.id}#failure-evidence`,
      '- Log scope: Worker request logs show HTTP requests, not the updater state that triggered this alert. The original failed check and updater timestamps are retained under Failure evidence.'] : []),
    `- Service metrics: ${dashboard(infrastructure?.dashboard || (logging?'monitoring-logging':'monitoring-service'))}`,
    `- Host metrics: ${dashboard('monitoring-host')}`,
    `- ${i.service==='kidsplorers-events-worker'?'Worker request logs':'Logs'}: ${logging ? dashboard('monitoring-logs').replace(/var-service=[^&]*/, 'var-service=.%2A') : dashboard('monitoring-logs')}`
  ].join('\n');
  for (const channel of ['pushover','email']) {
    const n = config.notification;
    if (channel === 'pushover' && !(n.pushoverToken && n.pushoverUser) ||
        channel === 'email' && !(n.smtpHost && n.emailTo)) continue;
    store.db.prepare('INSERT INTO notifications(incident,channel,data) VALUES(?,?,?)').run(i.id,channel,JSON.stringify({title,text,queuedAt:Date.now()}));
  }
  store.event(i.id,'summary',{title,text});
  if(publicRecovered)store.set('summary:public-healthy:'+i.id,true);
  if(healthRecovered)store.set('summary:health-verified:'+i.id,true);
  if(current.resolvedAt)store.set('summary:resolved:'+i.id,true);
}

export async function flushNotifications(config: Config, store: Store) {
  for (const channel of ['pushover','email']) {
    const gate = 'notification:next-send:'+channel;
    if (Date.now() < store.setting(gate,0)) continue;
    // Select the newest pending state before checking retry time. An older firing
    // must never jump ahead of its queued resolution during a provider outage.
    const rows = store.db.prepare(`SELECT id,incident,data,attempts FROM notifications
      WHERE id IN (SELECT max(id) FROM notifications WHERE delivered=0 AND channel=? GROUP BY incident)
      AND attempts<8 AND next<=? ORDER BY id LIMIT 50`).all(channel,Date.now());
    if (!rows.length) continue;
    const summaries = rows.map(row => JSON.parse(String(row.data)) as {title:string;text:string});
    const data = summaries.length===1 ? summaries[0] : {
      title:`[AIOps] ${config.host} responder · ${rows.length} incident updates`,
      text:summaries.map((summary,index) => `${summary.title}\n- Incident: ${config.publicUrl}/?incident=${rows[index].incident}`).join('\n\n')
    };
    const n = config.notification;
    try {
      if (channel === 'pushover') {
        const response = await fetch('https://api.pushover.net/1/messages.json',{
          method:'POST',body:new URLSearchParams({token:n.pushoverToken!,user:n.pushoverUser!,
            title:data.title.slice(0,250),message:data.text.slice(0,1000),url:config.publicUrl,
            url_title:'Open incident console',priority:'0'}),signal:AbortSignal.timeout(15000)
        });
        const result = JSON.parse(await boundedBody(response,10000));
        if (!response.ok || result.status !== 1) throw new Error(`Pushover HTTP ${response.status}`);
      } else {
        const transport = nodemailer.createTransport({host:n.smtpHost,port:n.smtpPort || 587,
          secure:n.smtpPort === 465,requireTLS:true,
          auth:{user:n.smtpUser,pass:n.smtpPassword},connectionTimeout:10000,socketTimeout:15000});
        try { await transport.sendMail({from:n.emailFrom,to:n.emailTo,subject:data.title,text:data.text,html:summaryHtml(data.text),
          headers:{'X-AIOps-Summary':'true','Auto-Submitted':'auto-generated'}}); }
        finally { transport.close(); }
      }
    } catch(e) {
      const retryAt = Date.now()+30000;
      store.set(gate,retryAt);
      for (const row of rows) {
        store.db.prepare('UPDATE notifications SET attempts=attempts+1,next=? WHERE id=?')
          .run(Date.now()+Math.min(3600000,30000*2**Number(row.attempts)),row.id);
        store.event(String(row.incident),'notification_failed',{channel,error:redact(String(e)).slice(0,200)});
      }
      continue;
    }
    store.db.exec('BEGIN');
    try {
      store.set(gate,Date.now()+15*60000);
      for (const row of rows) {
        store.db.prepare('UPDATE notifications SET delivered=1 WHERE delivered=0 AND channel=? AND incident=? AND id<=?')
          .run(channel,row.incident,row.id);
        store.event(String(row.incident),'notification_delivered',{channel,batchSize:rows.length});
      }
      store.db.exec('COMMIT');
    } catch(e) { store.db.exec('ROLLBACK');throw e; }
  }
}
