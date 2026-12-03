import type {Config, Incident, Service} from './types.ts';
import {Store} from './store.ts';
import {diagnose} from './providers.ts';
import {runTarget} from './runner.ts';
import {enqueueSummary} from './notifications.ts';
import {boundedBody, redact} from './security.ts';
import {incidentGuide} from './investigation.ts';

import {selectRunbook,assessMaintenance} from './runbooks.ts';
import {isLoggingIncident,inspectLogging} from './logging.ts';
import {identityLabels,canonicalHost} from './alerts.ts';
import {infrastructureSpec,infrastructureOwner,inspectInfrastructure,publicTunnelIncident,failedTunnels} from './infrastructure.ts';

const delay = (ms:number) => new Promise(r=>setTimeout(r,ms));
export class Engine {
  config: Config; store: Store; busy = false;
  run: typeof runTarget; model: typeof diagnose;
  constructor(config: Config, store: Store, run = runTarget, model = diagnose) {
    this.config=config; this.store=store; this.run=run; this.model=model;
  }
  paused(service: string) {
    const host=this.config.services.find(s=>s.name===service)?.host;
    return this.store.setting('paused',false) || this.store.setting(`paused:${service}`,false) || Boolean(host && this.store.maintenance(host,service));
  }
  async collect(s: Service, incident?: Incident) {
    const extra = incident?.alert.name==='ServiceHealthFailing' ? {probeAlertStart:incident.alert.startsAt} : {};
    const local = await this.run(this.config,s,'inspect',extra);
    if (local.error || !local.status) throw new Error(local.error || 'Host inspection unavailable');
    const evidence: any = {...local, logs:redact(local.logs)};
    if (s.publicUrl) {
      try {
        const r=await fetch(s.publicUrl,{signal:AbortSignal.timeout(8000),redirect:'error'});
        await boundedBody(r,8*1024*1024);
        evidence.public={ok:r.ok,status:r.status};
      } catch { evidence.public={ok:false,error:'Public probe failed'}; }
    }
    return evidence;
  }
  async alertStillFiring(i: Incident): Promise<boolean | null> {
    if (i.alert.source !== 'alertmanager') return null;
    try {
      const response=await fetch(`${this.config.alertmanagerUrl}/api/v2/alerts`,{signal:AbortSignal.timeout(5000)});
      if (!response.ok) return null;
      const alerts=JSON.parse(await boundedBody(response,1024*1024));
      const matching=alerts.filter((a:any) => a.labels.alertname===i.alert.name &&
        (!i.alert.labels.service || a.labels.service === i.alert.labels.service) &&
        (!i.alert.labels.host || canonicalHost(a.labels.host) === canonicalHost(i.alert.labels.host)) &&
        identityLabels.every(k=>!i.alert.labels[k] || a.labels[k]===i.alert.labels[k]) &&
        a.startsAt && Math.abs(Date.parse(a.startsAt)-Date.parse(i.alert.startsAt))<1000);
      return matching.some((a:any)=>a.status?.state==='active') ? true : matching.length ? null : false;
    } catch {return null;}
  }
  finish(i: Incident, status:string) {
    if(this.store.maintenance(i.host,i.service)) {
      i.status='queued';this.store.put(i);this.store.set(`maintenance:deferred:${i.id}`,true);return;
    }
    i.status=status; this.store.put(i); enqueueSummary(this.config,this.store,i);
  }
  async recheckHealth(id:string) {
    const i=this.store.get(id);
    const s=i && this.config.services.find(s=>s.name===i.service && s.host===i.host && s.owner===this.config.host);
    if(!i || !s || i.alert.name!=='ServiceHealthFailing' ||
      ['queued','investigating','acting','verifying','needs_approval'].includes(i.status)) throw new Error('Health recheck is not available for this incident');
    if(this.busy)throw new Error('Another investigation is running; retry shortly');
    this.busy=true;
    try {
      const fresh=await this.collect(s,i);
      if(i.evidence?.originalProbeFailures?.length) fresh.originalProbeFailures=i.evidence.originalProbeFailures;
      const firing=await this.alertStillFiring(i);
      i.evidence=fresh;
      i.verification={healthy:fresh.healthy,public:fresh.public,alertFiring:firing};
      const guide=incidentGuide(i);
      i.evidence.actionItems=guide.nextSteps;
      i.diagnosis=[guide.summary,guide.context].filter(Boolean).join('\n') ||
        (fresh.healthy===true?'Service checks passed; source resolution must also be confirmed.':'Health is not verified; inspect the collected evidence.');
      i.action='none';
      this.store.event(i.id,'health_recheck',{evidence:fresh,verification:i.verification});
      if(fresh.healthy===true && fresh.public?.ok!==false && firing===false) {
        i.diagnosis='Fresh service checks passed and the source alert has cleared. No recovery action is needed.';
        this.finish(i,'healthy');
      } else {i.status='needs_review';this.store.put(i);}
    } finally {this.busy=false;}
  }
  async investigateUpdater(i:Incident,s:Service) {
    const evidence=await this.collect(s),worker=evidence.workerHealth,u=worker?.ollamaUpdate;
    i.evidence=evidence;
    const checks=u?.checks || {}, entries=Object.values(checks);
    const fresh=Number.isFinite(Date.parse(worker?.checkedAt)) && Date.now()-Date.parse(worker.checkedAt)>=-5000 && Date.now()-Date.parse(worker.checkedAt)<65000;
    const healthy=fresh && entries.length>=5 && entries.every(v=>v===true);
    const firing=await this.alertStillFiring(i);
    i.verification={healthy,alertFiring:firing,workerHealthy:evidence.healthy};
    const guide=incidentGuide(i);
    i.diagnosis=['Ollama updater maintenance; worker health is assessed separately.',guide.summary,
      `Worker impact: ${evidence.healthy===true?'no failure detected in process and ingestion checks':'worker checks also need attention'}.`].filter(Boolean).join('\n');
    i.evidence.actionItems=guide.nextSteps;
    this.store.event(i.id,'evidence',evidence);
    const latest=this.store.get(i.id);if(latest?.resolvedAt)i.resolvedAt=latest.resolvedAt;
    if(healthy && firing===false)return this.finish(i,'healthy');
    const req=u?.aiopsRequest;
    const requestId=this.store.setting<string>('updater:request:'+i.id,'');
    const wait=()=>{
      i.status='waiting_update';
      i.evidence.actionItems=[healthy?'Updater checks passed; AIOps is waiting for the source alert to clear. No action required.':
        req?.status==='deferred'?'Active work deferred the update. AIOps will check again and may retry after 30 minutes. No action required unless retries are exhausted.':
        'AIOps requested a safe patch update and is monitoring the updater. No action required while it is queued or running.'];
      this.store.put(i);
    };
    if(Date.now()-Date.parse(i.created)>24*3600000) {
      i.diagnosis+='\nAutomatic update verification exceeded 24 hours; review required.';return this.finish(i,'needs_review');
    }
    if(requestId) {
      if(req?.id!==requestId) {i.diagnosis+='\nThe recorded update request cannot be verified.';return this.finish(i,'needs_review');}
      i.diagnosis+=`\nAutomation: ${req.status}. ${req.reason || ''}`;
      if(['queued','running'].includes(req.status)) {
        if(req.status==='queued' && Date.now()/1000>req.expiresAt || req.status==='running' && Date.now()/1000-req.requestedAt>3600)
          return this.finish(i,'needs_review');
        return wait();
      }
      if(req.status==='failed')return this.finish(i,'needs_review');
      if(req.status==='succeeded') {
        if(healthy)return wait(); // Allow Prometheus/Alertmanager to observe recovery.
        return this.finish(i,'needs_review');
      }
      if(req.status!=='deferred')return this.finish(i,'needs_review');
      if(Date.now()/1000-req.finishedAt<1800)return wait();
    }
    if(healthy)return wait();
    const safe=fresh && checks.ollamaUpdateTimely===false &&
      ['ollamaUpdateStateReadable','ollamaUpdateCheckFresh','ollamaUpdateHealthy','ollamaUpdateNotStuck'].every(k=>checks[k]===true) &&
      u?.phase==='idle' && u?.reviewRequired===false;
    if(i.alert.name!=='OllamaUpdateOverdue' || !safe || i.attempts>=3 ||
      !this.store.setting('automatic',this.config.automatic) || !s.autoActions.includes('update_ollama') ||
      i.alert.source!=='alertmanager' || firing!==true || i.resolvedAt) return this.finish(i,'needs_review');
    if(this.paused(s.name))return wait();
    i.action='update_ollama';i.attempts++;i.status='acting';this.store.put(i);
    const actionId=`${i.id}_ollama_${i.attempts}`;
    this.store.event(i.id,'action_requested',{action:i.action,actionId,service:s.name});
    const result=await this.run(this.config,s,'update_ollama',{actionId});
    this.store.event(i.id,'action_result',result);
    if(!result.ok){i.diagnosis+='\nUpdater request was not accepted; inspect action result.';return this.finish(i,'needs_review');}
    this.store.set('updater:request:'+i.id,actionId);
    i.diagnosis+='\nAutomatic patch update requested. The updater will recheck eligibility and drain active work; no operator action is needed while it waits.';
    wait();
  }
  async recoverTunnel(i:Incident) {
    if(!publicTunnelIncident(i) || infrastructureOwner(i)!==this.config.host ||
      i.verification?.healthy!==false || i.verification.alertFiring!==true || i.resolvedAt)return;
    const enabled=()=>this.store.setting('automatic',this.config.automatic) && !this.paused(i.service) &&
      !this.store.maintenance(i.host,i.service) && !this.store.get(i.id)?.resolvedAt;
    for(const name of failedTunnels(i,i.evidence.infrastructure.samples.current)) {
      const attempted='tunnel:attempt:'+i.id+':'+name;
      if(!enabled() || this.store.setting(attempted,false))continue;
      const target={host:i.host,name};
      try {
        const evidence=await this.run(this.config,target,'inspect_tunnel');
        this.store.event(i.id,'tunnel_inspection',{name,...evidence});
        if(evidence.eligible!==true || await this.alertStillFiring(i)!==true || !enabled())continue;
        this.store.set(attempted,true);
        i.action='restart_cloudflared';i.status='acting';i.attempts++;this.store.put(i);
        const actionId=i.id+'_'+name;
        this.store.event(i.id,'action_requested',{action:i.action,actionId,service:name});
        const result=await this.run(this.config,target,'restart_cloudflared',{actionId});
        this.store.event(i.id,'action_result',{name,...result});
        i.diagnosis+='\n'+name+': '+(result.ok?'Restart requested. Awaiting fresh public checks.':result.reason || result.error || 'Restart failed; review the action journal.');
      } catch(e) {
        i.diagnosis+='\n'+name+': '+redact(String(e)).slice(0,250);
        this.store.event(i.id,'tunnel_error',{name,error:redact(String(e)).slice(0,250)});
      }
    }
  }
  async tick() {
    if (this.busy) return;
    for(const incident of this.store.list().filter(i=>i.status==='queued' && this.store.maintenance(i.host,i.service)))
      this.store.set(`maintenance:deferred:${incident.id}`,true);
    const i=this.store.list().reverse().find(i=>i.status==='queued' && !this.paused(i.service) && !this.store.maintenance(i.host,i.service));
    if (!i) {
      const update=this.store.list().find(x=>(x.status==='waiting_update' || x.runbook?.id==='ollama-updater' && x.status==='needs_review' && x.resolvedAt && Date.now()-Date.parse(x.resolvedAt)<24*3600000) && !this.paused(x.service) &&
        Date.now()-this.store.setting('updater:poll:'+x.id,0)>=60000);
      if(update) {
        const service=this.config.services.find(s=>s.name===update.service && s.host===update.host && s.owner===this.config.host);
        if(service) {
          this.store.set('updater:poll:'+update.id,Date.now());this.busy=true;
          try {await this.investigateUpdater(update,service);} catch(e){update.diagnosis+='\n'+redact(String(e));this.finish(update,'needs_review');}
          finally {this.busy=false;}
        }
        return;
      }
      const cleared=this.store.list().find(x=>x.alert.name==='ServiceHealthFailing' && x.resolvedAt &&
        x.status==='needs_review' && !this.paused(x.service) &&
        this.config.services.some(s=>s.name===x.service && s.host===x.host && s.owner===this.config.host) &&
        Date.now()-Date.parse(x.resolvedAt)<this.config.staleAfterMs &&
        Date.now()-this.store.setting('health:recheck:'+x.id,0)>=60000);
      if(cleared) {
        this.store.set('health:recheck:'+cleared.id,Date.now());
        try {await this.recheckHealth(cleared.id);} catch(e) {this.store.event(cleared.id,'health_recheck_failed',{error:redact(String(e))});}
        return;
      }
      const pending=this.store.list().find(x=>publicTunnelIncident(x) && x.status==='needs_review' &&
        infrastructureOwner(x)===this.config.host && !this.paused(x.service) && !this.store.maintenance(x.host,x.service) &&
        Date.now()-Date.parse(x.alert.receivedAt)<this.config.staleAfterMs &&
        Date.now()-this.store.setting('public:recheck:'+x.id,0)>=60000);
      if(!pending)return;
      this.busy=true;
      this.store.set('public:recheck:'+pending.id,Date.now());
      try {
        const evidence=await inspectInfrastructure(this.config,pending);
        const runbook=selectRunbook(pending);pending.runbook={id:runbook.id,version:runbook.version};
        pending.evidence={infrastructure:evidence};pending.diagnosis=evidence.diagnosis;
        pending.verification={healthy:evidence.healthy,alertFiring:await this.alertStillFiring(pending)};
        const latest=this.store.get(pending.id);if(latest?.resolvedAt)pending.resolvedAt=latest.resolvedAt;
        this.store.event(pending.id,'recovery_check',pending.verification);
        const attempts=pending.attempts;
        await this.recoverTunnel(pending);
        if(pending.attempts>attempts)this.finish(pending,'needs_review');
        else if(evidence.healthy===true && pending.verification.alertFiring===false)this.finish(pending,'healthy');
        else this.store.put(pending);
      } finally {this.busy=false;}
      return;
    }
    this.busy=true;
    try { await this.investigate(i); }
    catch(e) { i.diagnosis += '\n' + redact(String(e)).slice(0,1000); this.finish(i,'needs_review'); }
    finally { this.busy=false; }
  }
  async investigate(i: Incident) {
    const runbook=selectRunbook(i);i.runbook={id:runbook.id,version:runbook.version};
    this.store.event(i.id,'runbook',runbook);this.store.put(i);
    if(['MonitoringNotificationFailures','AIOpsReconciliationStalled'].includes(i.alert.name)) {
      const candidates=this.store.list().map(x=>({id:x.id,host:x.host,name:x.alert.name,startsAt:x.alert.startsAt,url:this.config.publicUrl+'/?incident='+x.id}));
      if(this.config.peerToken)for(const base of Object.values(this.config.peers))try {
        const r=await fetch(base+'/api/related-incidents',{headers:{Authorization:'Bearer '+this.config.peerToken},signal:AbortSignal.timeout(5000),redirect:'error'});
        if(r.ok)candidates.push(...JSON.parse(await boundedBody(r,100000)).incidents);
      }catch{}
      i.related=candidates.filter(x=>x.id!==i.id && x.host===i.host && ['MonitoringNotificationFailures','AIOpsReconciliationStalled'].includes(x.name) && Math.abs(Date.parse(x.startsAt)-Date.parse(i.alert.startsAt))<=600000).slice(0,10).map(({id,name,url})=>({id,name,url}));
      this.store.put(i);
    }
    if(i.alert.name==='WeeklyUpgradeReview') {
      // Fixed, zero-model runbook: return before service diagnosis, model calls or budget reservations.
      // Inspection failures and unknown findings require review, never AI escalation.
      i.action='none';i.status='investigating';this.store.put(i);
      let host:any;
      try {host=(await this.run(this.config,{host:i.host,name:'__host__'},'inspect')).maintenance;}
      catch(e) {host={error:'Host inspection unavailable: '+redact(String(e)).slice(0,200)};}
      const review=assessMaintenance(i.alert.summary,i.host,i.alert.startsAt,host);
      i.evidence={reportedWarnings:review.warnings,host,checks:review.checks,actionItems:review.actionItems};
      i.diagnosis=review.findings.join('\n');i.verification={healthy:review.healthy,alertFiring:null};
      this.store.event(i.id,'evidence',i.evidence);
      return this.finish(i,review.healthy===true?'healthy':'needs_review');
    }
    if(i.alert.name==='TopScoresEloImportFailed') {
      const service=this.config.services.find(s=>s.name===i.service && s.host===i.host);
      if(!service || service.owner!==this.config.host)return this.finish(i,'other_host');
      i.action='none';i.evidence=await this.collect(service);
      const reported=/Last dataset update: (\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d\d:\d\d))/.exec(i.alert.summary)?.[1];
      const age=reported?Date.now()-Date.parse(reported):NaN;
      i.evidence.reportedDatasetAgeHours=Number.isFinite(age)&&age>=0?Math.round(age/360000)/10:null;
      i.diagnosis='Upstream import failure. '+i.alert.summary+' '+(i.evidence.reportedDatasetAgeHours!==null?'Reported dataset age: '+i.evidence.reportedDatasetAgeHours+' hours. ':'Dataset age unavailable. ')+
        'Retain the last validated dataset. Leave retries to the bounded importer schedule; do not restart the application or bypass upstream access controls.';
      i.verification={healthy:i.evidence.healthy,alertFiring:await this.alertStillFiring(i)};
      this.store.event(i.id,'evidence',i.evidence);
      return this.finish(i,i.verification.alertFiring===false?'source_resolved':'needs_review');
    }
    if(isLoggingIncident(i) || infrastructureSpec(i)) {
      const isLogging=isLoggingIncident(i);
      const owner=isLogging ? (i.host==='sky'?'mini':'sky') : infrastructureOwner(i);
      if(owner!==this.config.host) {i.diagnosis=`Infrastructure incident belongs to ${owner}.`;return this.finish(i,'other_host');}
      if(Date.now()-Date.parse(i.alert.receivedAt)>this.config.staleAfterMs) {
        i.diagnosis='Infrastructure alert is stale; fresh evidence is required.';return this.finish(i,'stale');
      }
      i.status='investigating';this.store.put(i);
      const logging=isLogging ? await inspectLogging(this.config,i) : await inspectInfrastructure(this.config,i);
      i.evidence=isLogging ? {logging} : {infrastructure:logging};i.diagnosis=logging.diagnosis;i.action='none';
      i.verification={healthy:logging.healthy,alertFiring:await this.alertStillFiring(i)};
      this.store.event(i.id,'evidence',i.evidence);
      const latest=this.store.get(i.id);if(latest?.resolvedAt)i.resolvedAt=latest.resolvedAt;
      await this.recoverTunnel(i);
      return this.finish(i,logging.healthy===true && i.verification.alertFiring===false?'healthy':'needs_review');
    }
    const s=this.config.services.find(s=>s.name===i.service && s.host===i.host);
    if (!s) {
      i.diagnosis='No registered application or supported infrastructure investigation matches this alert. Source state is checked; the underlying cause still requires review.';
      i.verification={alertFiring:await this.alertStillFiring(i)};
      if (this.config.ssh[i.host]) {
        try {i.evidence=await this.run(this.config,{host:i.host,name:'__host__'},'inspect');} catch {}
      }
      return this.finish(i,'needs_review');
    }
    if (s.owner!==this.config.host) {
      i.diagnosis=`Incident belongs to ${s.owner}; no recovery is permitted from this host.`;
      return this.finish(i,'other_host');
    }
    if (Date.now()-Date.parse(i.alert.receivedAt)>this.config.staleAfterMs) {
      i.diagnosis='Alert was queued too long. Fresh alert evidence is required.';
      return this.finish(i,'stale');
    }
    i.status='investigating';this.store.put(i);
    if(runbook.id==='ollama-updater')return this.investigateUpdater(i,s);
    try {i.evidence=await this.collect(s,i);}
    catch(e) {i.diagnosis='Cannot reach the host or inspect this service. '+redact(String(e));return this.finish(i,'unreachable');}
    // Fixed, read-only queries: model output never controls a query or URL.
    const selector = `service=${JSON.stringify(s.name)},host=${JSON.stringify(s.host)}`;
    const queries: Record<string,string> = {
      restarts15m:`changes(monitoring_process_start_time_seconds{${selector}}[15m])`,
      errors5m:`monitoring:http_error_ratio5m{${selector}}`,
      responses5m:`sum by(status) (increase(monitoring_http_requests_total{${selector}}[5m]))`
    };
    const bsdIncident=runbook.id==='bsd-upstream';
    if(bsdIncident) {
      delete queries.errors5m;delete queries.responses5m;
      const bsd=`host=${JSON.stringify(s.host)},service=${JSON.stringify(s.name)}`;
      const requests=`top_scores_bsd_http_requests_total{${bsd}}`;
      const bad=`top_scores_bsd_http_requests_total{${bsd},status_code=~"0|5.."}`;
      Object.assign(queries,{
        bsdResponses10m:`sum by(source,status_code) (increase(${requests}[10m]))`,
        bsdFailureRatio10m:`sum(increase(${bad}[10m])) / clamp_min(sum(increase(${requests}[10m])),1)`,
        bsdSuccessfulRequests5m:`sum(increase(top_scores_bsd_http_requests_total{${bsd},status_code=~"[123].."}[5m]))`,
        bsdBadUrls:`topk(20,top_scores_bsd_http_bad_url_requests{${bsd}})`,
        bsdPollAge:`time() - top_scores_bsd_poll_last_success_timestamp_seconds{${bsd}}`
      });
      for(const [key,query] of Object.entries({...queries})) {
        if(key.startsWith('bsd'))queries[key+'AtIncident']=query;
      }
    }
    if(s.name==='kidsplorers-events-worker') {delete queries.errors5m;delete queries.responses5m;}
    if(s.name==='train-loading-service') Object.assign(queries,{darwinConnected:`train_loading_stomp_connected{${selector}}`,darwinMessageAge:`time() - train_loading_stomp_last_message_timestamp_seconds{${selector}}`});
    i.evidence.metrics = Object.fromEntries(await Promise.all(Object.entries(queries).map(async ([name,query])=>{
      try {
        const url=new URL('/api/v1/query',this.config.prometheusUrl);url.searchParams.set('query',query);
        if(name.endsWith('AtIncident'))url.searchParams.set('time',String(Date.parse(i.alert.startsAt)/1000));
        const response=await fetch(url,{signal:AbortSignal.timeout(5000),redirect:'error'});
        if(!response.ok) throw new Error('Metrics unavailable');
        const body=JSON.parse(await boundedBody(response,100000));
        if(body.status!=='success' || !Array.isArray(body.data?.result)) throw new Error('Invalid metrics');
        return [name,{observedAt:new Date().toISOString(),samples:body.data.result}];
      } catch { return [name,{error:'Metrics unavailable; do not infer zero'}]; }
    })));
    if(this.config.logs) {
      try {
        const url=new URL('/loki/api/v1/query_range',this.config.logs.url);
        url.search=new URLSearchParams({query:`{host=${JSON.stringify(i.host)},service=${JSON.stringify(i.service)}}`,
          start:String((Date.parse(i.alert.startsAt)-15*60000)*1e6),end:String(Date.now()*1e6),limit:'100',direction:'backward'}).toString();
        const response=await fetch(url,{headers:{Authorization:'Basic '+Buffer.from('logs:'+this.config.logs.token).toString('base64')},
          signal:AbortSignal.timeout(8000),redirect:'error'});
        if(!response.ok) throw new Error('Log query unavailable');
        const body=JSON.parse(await boundedBody(response,256*1024));
        i.evidence.recentLogs=(body.data?.result || []).flatMap((stream:any)=>stream.values.map((v:any)=>({
          at:new Date(Number(v[0])/1e6).toISOString(),source:stream.stream.source,
          timestampSource:stream.stream.timestamp_source,line:redact(v[1]).slice(0,500)}))).sort((a:any,b:any)=>b.at.localeCompare(a.at)).slice(0,30);
      } catch { i.evidence.logQueryError='Time-filtered logs unavailable.'; }
    }
    const metadata=Object.values(i.evidence.logMetadata || {}) as any[];
    i.evidence.qualityIssues=[];
    i.evidence.eventLogs=(i.evidence.eventLogs || []).filter((l:any)=>Date.parse(l.at)>=Date.parse(i.alert.startsAt)-15*60000 && Date.parse(l.at)<=Date.now());
    const readiness=i.evidence.loadingHealth;
    const timedReadiness=s.name==='train-loading-service' && typeof readiness?.ready==='boolean' && typeof readiness?.feed?.healthy==='boolean' && typeof readiness?.mongo?.healthy==='boolean' && Date.parse(readiness.checkedAt)>=Date.parse(i.alert.startsAt)-15*60000 && Date.parse(readiness.checkedAt)<=Date.now();
    const worker=i.evidence.workerHealth;
    const timedWorker=s.name==='kidsplorers-events-worker' && typeof worker?.checks?.dailyJobSucceeded==='boolean' && Date.parse(worker.checkedAt)>=Date.parse(i.alert.startsAt)-15*60000 && Date.parse(worker.checkedAt)<=Date.now();
    if(!timedWorker && !timedReadiness && !i.evidence.eventLogs.length && !i.evidence.recentLogs?.some((l:any)=>l.timestampSource==='journal') && (!metadata.length || metadata.every(m=>!m.timestamped)))
      i.evidence.qualityIssues.push('Application log lines lack verified event timestamps; they cannot establish the current cause.');
    for(const [name,m] of Object.entries(i.evidence.logMetadata || {}) as [string,any][]) {
      if(Date.parse(m.modifiedAt)<Date.parse(i.alert.startsAt)-15*60000) {
        // collect() serializes/redacts the tail; drop it when any component is stale.
        i.evidence.logs='Historical log tails omitted; use time-filtered recentLogs.';
      }
    }
    if(!timedWorker && !timedReadiness && metadata.some(m=>Date.parse(m.modifiedAt)<Date.parse(i.alert.startsAt)-15*60000))
      i.evidence.qualityIssues.push('Some log files predate the incident window.');
    if(Object.values(i.evidence.metrics).some((m:any)=>m.error || !m.samples?.length))
      i.evidence.qualityIssues.push('Some current metrics are missing.');
    this.store.event(i.id,'evidence',i.evidence);
    const firing=await this.alertStillFiring(i);
    const guide=incidentGuide(i);
    if(timedWorker && guide.failures.some(f=>f.key.startsWith('ollamaUpdate'))) {
      i.action='none';
      i.diagnosis=[guide.summary,guide.context].filter(Boolean).join('\n');
      i.evidence.actionItems=guide.nextSteps;
      i.verification={healthy:false,alertFiring:firing};
      return this.finish(i,'needs_review');
    }
    if(bsdIncident) {
      const successes=i.evidence.metrics.bsdSuccessfulRequests5m?.samples;
      const recovered=firing===false && successes?.some((sample:any)=>Number(sample.value?.[1])>0);
      i.action='none';
      i.diagnosis='BSD upstream request incident. See BSD counts by source/status, ratios, retained URLs and incident-time samples. Inbound API health does not establish upstream health. Missing URL rows cannot reconstruct earlier failures. No application restart or redeploy is appropriate for upstream errors.';
      i.verification={healthy:recovered?true:undefined,alertFiring:firing};
      this.store.event(i.id,'evidence',i.evidence);
      return this.finish(i,recovered?'source_resolved':'needs_review');
    }
    if (i.evidence.healthy && i.evidence.public?.ok !== false && firing===false) {
      i.verification={...i.evidence,logs:undefined,alertFiring:false};
      i.diagnosis='Service and public checks are healthy; source alert has cleared without intervention.';
      if(this.store.setting(`maintenance:deferred:${i.id}`,false) && !i.attempts) {i.status='healthy';this.store.put(i);return;}
      return this.finish(i,i.attempts>0?'recovered':'healthy');
    }
    if(this.store.maintenance(i.host,i.service)) return this.finish(i,'queued');
    if(this.store.setting(`maintenance:deferred:${i.id}`,false) && i.evidence.healthy && i.evidence.public?.ok!==false &&
       (i.alert.source==='email'||firing===false)) {
      i.diagnosis='Healthy after planned maintenance; no investigation or recovery needed.';
      i.status='healthy';this.store.put(i);this.store.event(i.id,'maintenance_cleared',{});return;
    }
    const actions=[...new Set([...s.autoActions,...s.approvalActions])].filter(a=>
      a!=='retry'||i.evidence.retryAvailable).filter(a=>a!=='redeploy'||i.evidence.releaseAvailable).filter(a=>runbook.allowedActions.includes(a));
    if(this.store.list().filter(other=>Date.parse(other.created)>Date.now()-3600000).length>20) {
      i.diagnosis='Incident rate limit reached (20 per hour). Evidence retained; manual review required.';
      return this.finish(i,'needs_review');
    }
    const decision=await this.model(this.config,this.store,i,i.evidence,actions);
    i.diagnosis=decision.diagnosis+'\n'+decision.reason;
    i.action=decision.action;
    const finalFiring=await this.alertStillFiring(i);
    i.verification={healthy:i.evidence.healthy,public:i.evidence.public,alertFiring:finalFiring};
    const latest=this.store.get(i.id);
    if(latest?.resolvedAt) {i.resolvedAt=latest.resolvedAt;return this.finish(i,'source_resolved');}
    if (decision.action==='none') {
      i.verification={healthy:i.evidence.healthy,public:i.evidence.public,alertFiring:finalFiring};
      return this.finish(i,'needs_review');
    }
    if (!actions.includes(decision.action)) {
      i.diagnosis+='\nProposed action is not registered for this service.';
      return this.finish(i,'needs_review');
    }
    // Even a valid tool selection needs observed failure and independent policy.
    const auto=this.store.setting('automatic',this.config.automatic) &&
      s.autoActions.includes(decision.action) && decision.confidence==='high' &&
      !i.evidence.healthy && (i.alert.source!=='alertmanager'||firing===true) &&
      !/RestartLoop|Disk|Oom|MemoryPressure|SharedPublicOutage|Certificate/.test(i.alert.name);
    if (!auto) {
      i.approvalExpires=new Date(Date.now()+30*60000).toISOString();
      return this.finish(i,'needs_approval');
    }
    await this.execute(i,s,false);
  }
  async approve(id:string, action:string) {
    if(this.busy) throw new Error('Another investigation is running; retry shortly');
    const i=this.store.get(id);
    if(!i || i.status!=='needs_approval' || i.action!==action || Date.parse(i.approvalExpires||'')<Date.now())
      throw new Error('Approval is unavailable or expired');
    const s=this.config.services.find(s=>s.name===i.service && s.host===i.host);
    if(!s || s.owner!==this.config.host || this.paused(s.name)) throw new Error('Service unavailable or paused');
    this.busy=true;
    this.store.event(i.id,'approved',{action,service:s.name});
    try {await this.execute(i,s,true);}
    catch(e) {i.diagnosis+='\n'+redact(String(e));this.finish(i,'needs_review');}
    finally {this.busy=false;}
  }
  async execute(i:Incident,s:Service,approved:boolean) {
    if(this.paused(s.name)) {i.diagnosis+='\nRecovery paused before execution.';return this.finish(i,'paused');}
    if(i.attempts>=this.config.maxActions) {i.diagnosis+='\nAction limit reached.';return this.finish(i,'needs_review');}
    const fresh=await this.collect(s);
    const firing=await this.alertStillFiring(i);
    if(!approved && (fresh.healthy || i.alert.source==='alertmanager' && firing!==true))
      return this.finish(i,'needs_review');
    // Re-read control state after network calls and before any mutation.
    if(this.paused(s.name)) return this.finish(i,'paused');
    if(this.store.get(i.id)?.resolvedAt) return this.finish(i,'source_resolved');
    i.status='acting';i.attempts++;this.store.put(i);
    const actionId=`${i.id}_${i.attempts}`;
    this.store.event(i.id,'action_requested',{action:i.action,actionId,approved,service:s.name});
    const result=await this.run(this.config,s,i.action!,{actionId,approved,allowHealthy:approved});
    this.store.event(i.id,'action_result',result);
    i.status='verifying';this.store.put(i);
    const samples=[];
    for(let n=0;n<3;n++) {
      await delay(this.config.verifyDelayMs);
      try {
        const sample=await this.collect(s);
        samples.push({at:new Date().toISOString(),healthy:sample.healthy,public:sample.public});
      } catch {samples.push({at:new Date().toISOString(),healthy:false,unreachable:true});}
    }
    const stillFiring=await this.alertStillFiring(i);
    i.verification={samples,alertFiring:stillFiring,actionSucceeded:result.ok===true};
    this.store.event(i.id,'verification',i.verification);
    const healthy=samples.every(s=>s.healthy && s.public?.ok!==false);
    this.finish(i,healthy ? (stillFiring===true ? 'improved' : stillFiring===null && i.alert.source==='alertmanager' ? 'verification_incomplete' :
      result.ok ? 'recovered' : 'healthy') : 'still_failing');
  }
}
