import type {Config} from './types.ts';
import type {Store} from './store.ts';
import {fleetHealth,type HealthMonitor} from './health.ts';

// No logs, alert text, credentials or incident identifiers are exposed here.
export function metrics(config:Config,store:Store,health:HealthMonitor,now=Date.now()) {
  const lines:string[]=[];
  const emit=(name:string,value:number,service='aiops')=>
    lines.push(`${name}{service=${JSON.stringify(service)}} ${value}`);
  for(const report of fleetHealth(config.services.filter(s=>s.host===config.host),health.reports,now)) {
    emit('aiops_service_healthy',report.status==='healthy'?1:0,report.name);
    if(report.ollamaUpdate) {
      const u=report.ollamaUpdate;
      const fresh=report.status!=='stale' && report.status!=='unknown';
      const checks=u.checks || {};
      emit('aiops_ollama_updater_healthy',fresh && ['ollamaUpdateStateReadable','ollamaUpdateCheckFresh','ollamaUpdateHealthy','ollamaUpdateNotStuck'].every(k=>checks[k]===true)?1:0,report.name);
      emit('aiops_ollama_update_overdue',fresh && checks.ollamaUpdateTimely===false?1:0,report.name);
      if(/^\d+\.\d+\.\d+$/.test(u.installedVersion||'') && /^\d+\.\d+\.\d+$/.test(u.latestVersion||''))
        lines.push(`aiops_ollama_update_info{service=${JSON.stringify(report.name)},installed=${JSON.stringify(u.installedVersion)},latest=${JSON.stringify(u.latestVersion)}} 1`);
      emit('aiops_ollama_update_last_check_timestamp_seconds',Number(u.lastCheckAt)||0,report.name);
      emit('aiops_ollama_update_last_success_timestamp_seconds',Number(u.lastUpgradeAt)||0,report.name);
    }
    emit('aiops_service_checked_timestamp_seconds',report.checkedAt?Date.parse(report.checkedAt)/1000:0,report.name);
  }
  for(const task of ['webhook_canary','email_canary','queue_poll','reconcile'])
    emit(`aiops_${task}_timestamp_seconds`,store.setting<number>(`monitor:${task}`,0)/1000);
  emit('aiops_email_enabled',config.queue?1:0);
  const active=store.db.prepare("SELECT data FROM incidents WHERE json_extract(data,'$.status') IN ('queued','investigating','acting','verifying')").all();
  const queue=active.map(r=>JSON.parse(r.data as string)).filter(i=>
    !store.maintenance(i.host,i.service,now) && !store.setting('paused',false) && !store.setting(`paused:${i.service}`,false));
  emit('aiops_incident_oldest_seconds',queue.length?Math.max(...queue.map(i=>(now-Date.parse(i.created))/1000)):0);
  const pending=store.db.prepare('SELECT COUNT(*) AS n FROM notifications WHERE delivered=0').get();
  // Exclude the normal digest window. Legacy queued rows have no timestamp
  // and count immediately so upgrades preserve visibility of an existing backlog.
  const overdue=store.db.prepare(`SELECT COUNT(*) AS n FROM notifications WHERE delivered=0
    AND coalesce(json_extract(data,'$.queuedAt'),0)<=?`).get(now-15*60000);
  emit('aiops_notifications_overdue',Number(overdue?.n||0));
  const failed=store.db.prepare('SELECT COUNT(*) AS n FROM notifications WHERE delivered=0 AND attempts>0').get();
  emit('aiops_notifications_pending',Number(pending?.n||0));
  emit('aiops_notifications_failed',Number(failed?.n||0));
  return lines.join('\n')+'\n';
}
