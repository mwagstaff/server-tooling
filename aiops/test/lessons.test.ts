import {test} from 'node:test';
import assert from 'node:assert/strict';
import {Store} from '../lib/store.ts';
import {Engine} from '../lib/engine.ts';
import {alertsFromWebhook,alertFromEmail} from '../lib/alerts.ts';
import {relayApplication,receiveRelay} from '../lib/routing.ts';
import {selectRunbook} from '../lib/runbooks.ts';
import {enqueueSummary} from '../lib/notifications.ts';
import {createApp,reconcileAlerts} from '../server.ts';
import type {Config} from '../lib/types.ts';
const config={host:'mini',services:[{name:'top-scores',host:'sky',owner:'mini',autoActions:['restart'],approvalActions:['restart']}],peers:{sky:'http://sky'},peerToken:'peer-secret',webhookToken:'webhook-secret',
 alertmanagerUrl:'http://am',prometheusUrl:'http://prom',publicUrl:'http://mini',notification:{},ssh:{},providers:[],budgetUsd:2,staleAfterMs:86400000} as unknown as Config;
const raw=()=>({labels:{alertname:'TopScoresEloImportFailed',host:'sky',service:'top-scores'},annotations:{summary:'Import failed',description:'HTTP 403. Last dataset update: '+new Date(Date.now()-7200000).toISOString()+'.'},
 startsAt:new Date(Date.now()-1000).toISOString(),endsAt:new Date(Date.now()+3600000).toISOString(),status:'firing'});
function incident(s:Store) {return s.ingest(alertsFromWebhook({alerts:[raw()]},config)[0]).incident;}

test('relay goes to the owning peer, canonicalizes labels and retains source expiry',async t=>{
 const source={...config,host:'sky',peers:{mini:'http://mini'}};
 const r=raw();r.labels.host='ubuntu-4gb-hel1-2';
 let calls:any[]=[];
 t.mock.method(globalThis,'fetch',async(url:any,options:any)=>{calls.push({url,body:JSON.parse(options.body),headers:options.headers});return Response.json({});});
 assert.equal(await relayApplication(source,r,alertsFromWebhook({alerts:[r]},source)[0]),true);
 assert.equal(calls[0].url,'http://mini/api/relay-alerts');
 assert.equal(calls[0].body.alerts[0].labels.host,'sky');
 await receiveRelay(config,calls[0].body);
 assert.equal(calls[1].url,'http://am/api/v2/alerts');
 assert.equal(calls[1].body[0].endsAt,r.endsAt);
 assert.equal(await relayApplication(config,r,alertsFromWebhook({alerts:[r]},config)[0]),false);
});
test('relay failures remain retryable and unknown or wrong-owner inputs cannot be injected',async t=>{
 t.mock.method(globalThis,'fetch',async()=>Response.json({}, {status:503}));
 const r=raw();const a=alertsFromWebhook({alerts:[r]},config)[0];
 await assert.rejects(relayApplication({...config,host:'sky',peers:{mini:'http://mini'}},r,a),/relay failed/);
 await assert.rejects(receiveRelay({...config,host:'sky'},{alerts:[r]}),/owned/);
 await assert.rejects(receiveRelay(config,{alerts:[{...r,labels:{...r.labels,service:'unknown'}}]}),/owned/);
 await assert.rejects(receiveRelay(config,{alerts:[{...r,endsAt:'bad'}]}),/expiry/);
});
test('relay endpoint requires peer credentials, not dashboard or webhook credentials',async t=>{
 const s=new Store(':memory:');const server=createApp(config,s,new Engine(config,s));
 await new Promise<void>(r=>server.listen(0,'127.0.0.1',r));
 t.after(()=>{server.close();s.db.close();});
 for(const token of ['',config.webhookToken]) {
  const r=await fetch(`http://127.0.0.1:${(server.address() as any).port}/api/relay-alerts`,{method:'POST',headers:{Authorization:'Bearer '+token},body:JSON.stringify({alerts:[raw()]})});
  assert.equal(r.status,401);
 }
});
test('reconciliation relays misdirected applications without creating a second local incident',async t=>{
 const s=new Store(':memory:');t.after(()=>s.db.close());let relays=0;
 t.mock.method(globalThis,'fetch',async(url:any)=>{
  if(String(url).includes('/api/relay-alerts')){relays++;return Response.json({});}
  return Response.json([{...raw(),status:{state:'active'}}]);
 });
 await reconcileAlerts({...config,host:'sky',peers:{mini:'http://mini'}},s);
 assert.equal(relays,1);assert.equal(s.list().length,0);
});
test('two full snapshots close a missing source and deliver resolution once after maintenance',async t=>{
 const s=new Store(':memory:');t.after(()=>s.db.close());const i=incident(s);enqueueSummary(config,s,i);
 s.set('maintenance:windows',[{host:'sky',services:['top-scores'],endsAt:Date.now()+60000}]);
 t.mock.method(globalThis,'fetch',async(url:any)=>{assert.match(String(url),/silenced=true&inhibited=true/);return Response.json([]);});
 await reconcileAlerts(config,s);assert.equal(s.get(i.id)!.resolvedAt,undefined);
 s.set('source:absent:'+i.id,Date.now()-61000);
 await reconcileAlerts(config,s);assert.ok(s.get(i.id)!.resolvedAt);
 assert.equal(s.events(i.id).filter(e=>e.kind==='summary').length,1);
 s.set('maintenance:windows',[]);
 await reconcileAlerts(config,s);await reconcileAlerts(config,s);
 assert.equal(s.events(i.id).filter(e=>e.kind==='summary').length,2);
 assert.match(s.events(i.id).filter(e=>e.kind==='summary')[1].data.title,/RESOLVED/);
});
test('suppressed or unprocessed sources prevent false resolution; failed snapshots cannot clear',async t=>{
 const s=new Store(':memory:');t.after(()=>s.db.close());const r=raw();const i=s.ingest(alertsFromWebhook({alerts:[r]},config)[0]).incident;
 let state='suppressed';
 t.mock.method(globalThis,'fetch',async()=>state==='failure'?Response.json({}, {status:503}):Response.json([{...r,status:{state}}]));
 for(state of ['suppressed','unprocessed','failure']) {
  s.set('source:absent:'+i.id,Date.now()-61000);
  if(state==='failure')await assert.rejects(reconcileAlerts(config,s));else await reconcileAlerts(config,s);
  assert.equal(s.get(i.id)!.resolvedAt,undefined);
 }
});
test('invalid snapshot entry cannot falsely close an incident',async t=>{
 const s=new Store(':memory:');t.after(()=>s.db.close());const i=incident(s);s.set('source:absent:'+i.id,Date.now()-61000);
 t.mock.method(globalThis,'fetch',async()=>Response.json([{...raw(),startsAt:'bad',status:{state:'active'}}]));
 await reconcileAlerts(config,s);assert.equal(s.get(i.id)!.resolvedAt,undefined);
});
test('upstream 403 follows recorded read-only runbook, reports age and never calls model or recovery',async t=>{
 const s=new Store(':memory:');t.after(()=>s.db.close());const i=incident(s);
 const inspect=async(_c:any,_s:any,action:any)=>{assert.equal(action,'inspect');return {healthy:true,status:{active:true},logs:{}};};
 t.mock.method(globalThis,'fetch',async()=>Response.json([{...raw(),startsAt:i.alert.startsAt,status:{state:'active'}}]));
 const model=async()=>{throw new Error('must not invoke model');};
 await new Engine(config,s,inspect as any,model as any).investigate(i);
 const saved=s.get(i.id)!;
 assert.deepEqual(saved.runbook,{id:'upstream-import',version:1});
 assert.equal(saved.action,'none');assert.equal(saved.spent,0);assert.equal(saved.evidence.reportedDatasetAgeHours,2);
 assert.equal(saved.status,'needs_review');assert.match(saved.diagnosis,/Retain the last validated dataset/);
 assert.equal(s.events(i.id).filter(e=>e.kind==='runbook').length,1);
});
// Text as relayed by the email worker for the 8 November 2026 report (HTML converted by the SMTP relay).
const relayedReport='REVIEW\n\n\nWeekly upgrade\n\nsky · weekly maintenance\n\nService result\n\nsuccess\n\n\nNeeds attention\n\n * Host reboot required to finish applying updates\n * Running kernel status needs review\n\n\n'+
 'Package changes (9)\n\nlinux-image-6.8.0-149-generic\n\n(new)\n\n6.8.0-149.149\n\nSecurity and system checks\n\nFailed system services\n\nNone\n\nRestart required\n\nNone reported\n\nRemaining upgrades\n\nNone\n\ncloudflared\n\nactive';
const weeklyReport=(text=relayedReport)=>alertFromEmail({id:'report-'+text.length,subject:'[REVIEW] sky weekly upgrade report',text,receivedAt:new Date(Date.now()-60000).toISOString()},config);
const skyHost=(maintenance:any)=>async(_c:any,target:any,operation:any)=>{
 assert.deepEqual([target.host,target.name,operation],['sky','__host__','inspect']);
 return {host:'sky',healthy:null,maintenance:{bootedAt:new Date(Date.now()-30000).toISOString(),runningKernel:'6.8.0-149-generic',newestKernel:'6.8.0-149-generic',
  rebootRequired:false,rebootPackages:[],failedUnits:[],units:{cloudflared:'active'},nextRebootCheck:'Mon 2026-11-09 04:00:00 UTC',...maintenance}};
};
const noModel=async()=>{throw new Error('must not invoke model');};
test('weekly report checks only reported warnings against the host and closes when all are resolved',async t=>{
 const a=weeklyReport();
 assert.equal(a.service,'maintenance');assert.equal(a.name,'WeeklyUpgradeReview');assert.equal(a.host,'sky');
 const s=new Store(':memory:');t.after(()=>s.db.close());const i=s.ingest(a).incident;
 await new Engine(config,s,skyHost({}) as any,noModel as any).investigate(i);
 const saved=s.get(i.id)!;
 assert.deepEqual(saved.runbook,{id:'upgrade-review',version:3});assert.equal(selectRunbook(i).id,'upgrade-review');
 assert.equal(saved.status,'healthy');assert.equal(saved.verification.healthy,true);assert.equal(saved.action,'none');assert.equal(saved.spent,0);
 assert.deepEqual(saved.evidence.reportedWarnings,['Host reboot required to finish applying updates','Running kernel status needs review']);
 // Table labels ("Failed system services / None", "Remaining upgrades", "cloudflared") are not warnings.
 assert.deepEqual(saved.evidence.checks.map((c:any)=>c.label),['Reboot/kernel']);
 assert.match(saved.diagnosis,/^Reboot\/kernel — resolved: sky booted \S+ \S+ UTC, after this report; running 6\.8\.0-149-generic, the newest installed kernel; no reboot pending\.$/);
 const summary=s.events(i.id).find(e=>e.kind==='summary')!.data;
 assert.match(summary.title,/^\[AIOps RESOLVED\] Resolved: maintenance · sky · WeeklyUpgradeReview/);
 assert.match(summary.text,/^- Summary: RESOLVED\. No immediate action required\. Current host checks passed; source: email report\./m);
 assert.match(summary.text,/^- Alert: WeeklyUpgradeReview — \[REVIEW\] sky weekly upgrade report$/m);
 assert.match(summary.text,/^- Next steps:\n  - None — all 2 reported warnings are resolved on sky now\.$/m);
});
test('weekly report gives a specific next step for each pending or unverifiable warning',async t=>{
 const report='Weekly upgrade — sky — REVIEW\n\nATTENTION\n- Host reboot required to finish applying updates\n- Failed system services detected\n- Services or user sessions still use old binaries; review restart list\n'+
  '- 3 packages still have upgrades available (may include held packages)\n- Cloudflare Tunnel encountered a shutdown timeout or service failure during the upgrade\n- com.top-scores.api is not active\n\nPACKAGES CHANGED\nNo package changes detected.';
 const s=new Store(':memory:');t.after(()=>s.db.close());const i=s.ingest(weeklyReport(report)).incident;
 await new Engine(config,s,skyHost({bootedAt:new Date(Date.now()-2*86400000).toISOString(),runningKernel:'6.8.0-147-generic',newestKernel:'6.8.0-149-generic',
  rebootRequired:true,rebootPackages:['linux-image-6.8.0-149-generic'],failedUnits:['caddy.service']}) as any,noModel as any).investigate(i);
 const saved=s.get(i.id)!;
 assert.equal(saved.status,'needs_review');assert.equal(saved.verification.healthy,false);
 assert.deepEqual(saved.evidence.checks.map((c:any)=>c.label+':'+c.state),['Reboot/kernel:pending','Failed units:pending','Old binaries:unverified','Package updates:unverified','Tunnel:resolved','com.top-scores.api:unverified']);
 const actions=saved.evidence.actionItems.join('\n');
 assert.match(actions,/^Reboot sky to load 6\.8\.0-149-generic: the automatic reboot check at Mon 2026-11-09 04:00:00 UTC does this/m);
 assert.match(actions,/^Run `systemctl status caddy\.service` on sky and `journalctl -u caddy\.service -b`\.$/m);
 assert.match(actions,/^Run `sudo needrestart -b -r l` on sky/m);
 assert.match(actions,/^Run `apt list --upgradable` on sky; check held packages and APT phasing before taking action\.$/m);
 assert.match(actions,/^Run `systemctl status com\.top-scores\.api` on sky\.$/m);
 assert.equal(saved.evidence.actionItems.length,5);
 const text=s.events(i.id).find(e=>e.kind==='summary')!.data.text;
 assert.match(text,/^- Assessment:\n  - Reboot\/kernel — pending: reboot pending for linux-image-6\.8\.0-149-generic; running 6\.8\.0-147-generic, newest installed 6\.8\.0-149-generic\.$/m);
 assert.match(text,/^  - Tunnel — resolved: cloudflared is active now\.$/m);
 assert.match(text,/^- Next steps:\n  - Reboot sky/m);
});
test('weekly report without host evidence never claims recovery',async t=>{
 for(const run of [async()=>{throw new Error('ssh refused');},async()=>({host:'sky',healthy:null})]) {
  const s=new Store(':memory:');t.after(()=>s.db.close());const i=s.ingest(weeklyReport()).incident;
  await new Engine(config,s,run as any,noModel as any).investigate(i);
  const saved=s.get(i.id)!;
  assert.equal(saved.status,'needs_review');assert.equal(saved.verification.healthy,null);
  assert.match(saved.diagnosis,/Reboot\/kernel — unverified: host state unavailable\.\nHost evidence unavailable: /);
  assert.deepEqual(saved.evidence.actionItems,['Run `cat /run/reboot-required.pkgs; uname -r` on sky.']);
 }
});
test('incident correlation links same-host intake symptoms across peers without merging identity',async t=>{
 const s=new Store(':memory:');t.after(()=>s.db.close());const a=alertsFromWebhook({alerts:[{...raw(),labels:{host:'sky',service:'aiops',alertname:'AIOpsReconciliationStalled'}}]},config)[0];
 const i=s.ingest(a).incident;
 t.mock.method(globalThis,'fetch',async(url:any)=>{
  if(String(url).includes('related-incidents'))return Response.json({incidents:[{id:'related',host:'sky',name:'MonitoringNotificationFailures',startsAt:i.alert.startsAt,url:'http://sky/?incident=related'},{id:'unrelated',host:'mini',name:'MonitoringNotificationFailures',startsAt:i.alert.startsAt,url:'http://sky/?incident=unrelated'}]});
  if(String(url).includes('/api/v2/alerts'))return Response.json([]);
  return Response.json({status:'success',data:{result:[]}});
 });
 await new Engine(config,s).investigate(i);
 assert.deepEqual(s.get(i.id)!.related?.map(x=>x.id),['related']);assert.equal(s.list().length,1);
 assert.match(s.events(i.id).find(e=>e.kind==='summary')!.data.text,/Possible shared cause/);
});

test('existing source-cleared summaries survive deduplication migration without resending',()=>{
 const s=new Store(':memory:');const i=incident(s);i.resolvedAt=new Date().toISOString();s.put(i);
 s.event(i.id,'summary',{title:'[AIOps SOURCE CLEARED] old summary'});
 enqueueSummary(config,s,i);
 assert.equal(s.events(i.id).filter(e=>e.kind==='summary').length,1);s.db.close();
});
test('relay preserves explicit source resolution',async t=>{
 const r={...raw(),status:'resolved',endsAt:new Date().toISOString()};let payload:any;
 t.mock.method(globalThis,'fetch',async(_u:any,o:any)=>{payload=JSON.parse(o.body);return Response.json({});});
 await receiveRelay(config,{alerts:[r]});
 assert.ok(Date.parse(payload[0].endsAt)<=Date.now());assert.equal(payload[0].startsAt,r.startsAt);
});

test('zero-time firing expiry is obtained from the authoritative source snapshot',async t=>{
 const r=raw();const a=alertsFromWebhook({alerts:[r]},config)[0];let forwarded:any;
 t.mock.method(globalThis,'fetch',async(url:any,o:any)=>{
  if(String(url).endsWith('/api/v2/alerts'))return Response.json([r]);
  forwarded=JSON.parse(o.body);return Response.json({});
 });
 await relayApplication({...config,host:'sky',peers:{mini:'http://mini'}},{...r,endsAt:'0001-01-01T00:00:00Z'},a);
 assert.equal(forwarded.alerts[0].endsAt,r.endsAt);
});

test('webhook returns retryable 503 when the owning responder cannot accept a relay',async t=>{
 const source={...config,host:'sky',peers:{mini:'http://mini'}};const s=new Store(':memory:');
 const server=createApp(source,s,new Engine(source,s));await new Promise<void>(r=>server.listen(0,'127.0.0.1',r));
 t.after(()=>{server.close();s.db.close();});
 const client=globalThis.fetch;
 t.mock.method(globalThis,'fetch',async()=>Response.json({}, {status:503}));
 const r=await client(`http://127.0.0.1:${(server.address() as any).port}/webhooks/alertmanager`,{method:'POST',headers:{Authorization:'Bearer '+source.webhookToken,'Content-Type':'application/json'},body:JSON.stringify({alerts:[raw()]})});
 assert.equal(r.status,503);assert.equal(s.list().length,0);
});

for (const fresh of [true,false]) test(`planner evidence uses event time and importer runbook (fresh=${fresh})`, async t=>{
 const c={...config,host:'sky',services:[{name:'train-track-planner',host:'mini',owner:'sky',autoActions:[],approvalActions:[]}] } as unknown as Config;
 const store=new Store(':memory:');t.after(()=>store.db.close());
 const alert={...raw(),labels:{host:'mini',service:'train-track-planner',alertname:'PlannerTimetableUpdateFailed'}};
 const i=store.ingest(alertsFromWebhook({alerts:[alert]},c)[0]).incident;
 const at=new Date(Date.parse(i.alert.startsAt)-(fresh?0:3600000)).toISOString();
 const inspect=async()=>({healthy:true,status:{active:true},logs:{},logMetadata:{'service.log':{modifiedAt:i.alert.startsAt,timestamped:false}},
   eventLogs:[{at,timestampSource:'application',line:'Timetable check failed'}],plannerIngestion:{lastCheckAt:at,lastErrorCode:'INVALID_DELIVERY'}});
 t.mock.method(globalThis,'fetch',async(url:any)=>String(url).includes('/api/v2/alerts')?Response.json([{...alert,startsAt:i.alert.startsAt,status:{state:'active'}}]):Response.json({status:'success',data:{result:[{value:[0,'0']}]}}));
 const model=async(_c:any,_s:any,_i:any,e:any)=>{
   assert.equal(e.eventLogs.length,fresh?1:0);
   assert.equal(e.qualityIssues.some((x:string)=>x.includes('lack verified')), !fresh);
   assert.equal(e.plannerIngestion.lastErrorCode,'INVALID_DELIVERY');
   return {action:'none',confidence:'medium',diagnosis:'Importer evidence received',reason:'Review feed'};
 };
 await new Engine(c,store,inspect as any,model as any).investigate(i);
 assert.deepEqual(store.get(i.id)!.runbook,{id:'planner-ingestion',version:1});
 assert.equal(store.get(i.id)!.action,'none');
});

for(const fresh of [true,false]) test(`Darwin readiness evidence distinguishes a stale feed from a crashed process (fresh=${fresh})`,async t=>{
 const c={...config,services:[{name:'train-loading-service',host:'sky',owner:'mini',autoActions:[],approvalActions:['restart']}] } as unknown as Config;
 const store=new Store(':memory:');t.after(()=>store.db.close());
 const alert={...raw(),labels:{host:'sky',service:'train-loading-service',alertname:'PublicEndpointUnavailable'}};
 const i=store.ingest(alertsFromWebhook({alerts:[alert]},c)[0]).incident;
 const at=new Date(Date.parse(i.alert.startsAt)-(fresh?0:3600000)).toISOString();
 const inspect=async()=>({healthy:false,status:{active:true},health:{ok:false,status:503},liveness:{ok:true},logs:{},
   logMetadata:{'service.log':{modifiedAt:at,timestamped:false}},eventLogs:[],
   loadingHealth:{status:503,checkedAt:at,ready:false,mongo:{healthy:true},feed:{healthy:false,state:'subscribed',messageAgeSeconds:450}}});
 t.mock.method(globalThis,'fetch',async(url:any)=>String(url).includes('/api/v2/alerts')?Response.json([{...alert,startsAt:i.alert.startsAt,status:{state:'active'}}]):Response.json({status:'success',data:{result:[{value:[0,'0']}]}}));
 let assessed=false;
 const model=async(_c:any,_s:any,_i:any,e:any,actions:any)=>{
   assessed=true;assert.equal(e.qualityIssues.some((x:string)=>x.includes('lack verified')), !fresh);
   assert.equal(e.loadingHealth.feed.messageAgeSeconds,450);assert.equal(e.liveness.ok,true);
   assert.ok(e.metrics.darwinMessageAge);assert.ok(!actions.includes('restart'));
   return {action:'none',confidence:'high',diagnosis:'Darwin messages stale while process and Mongo are healthy',reason:'Upstream feed'};
 };
 await new Engine(c,store,inspect as any,model as any).investigate(i);
 assert.equal(assessed,true);assert.deepEqual(store.get(i.id)!.runbook,{id:'darwin-feed',version:1});
 assert.equal(store.get(i.id)!.action,'none');
});

 test('events worker job failures use a source-aware runbook that allows only a retry',()=>{
   const book=selectRunbook({service:'kidsplorers-events-worker',alert:{name:'ServiceHealthFailing'}} as any);
   assert.equal(book.id,'events-worker-job');
   assert.deepEqual(book.allowedActions,['none','retry']);
   assert.match(book.steps.join(' '),/workerHealth/);
   assert.match(book.recovery,/zero failed sources/);
 });

for(const fresh of [true,false]) test(`worker job evidence avoids HTTP-only diagnosis (fresh=${fresh})`,async t=>{
 const c={...config,host:'sky',services:[{name:'kidsplorers-events-worker',host:'mini',owner:'sky',autoActions:[],approvalActions:['restart']}] } as unknown as Config;
 const store=new Store(':memory:');t.after(()=>store.db.close());
 const alert={...raw(),labels:{host:'mini',service:'kidsplorers-events-worker',alertname:'ServiceHealthFailing'}};
 const i=store.ingest(alertsFromWebhook({alerts:[alert]},c)[0]).incident;
 const at=new Date(Date.parse(i.alert.startsAt)-(fresh?0:3600000)).toISOString();
 const inspect=async()=>({healthy:false,status:{active:true},health:{ok:true,status:200},logs:{},eventLogs:[],
   workerHealth:{checkedAt:at,checks:{dailyJobSucceeded:false},lastRun:{ok:26,failed:1},failedSources:[{source:'barking-dagenham',at,error:'Invalid model JSON'}]}});
 t.mock.method(globalThis,'fetch',async(url:any)=>String(url).includes('/api/v2/alerts')?Response.json([{...alert,startsAt:i.alert.startsAt,status:{state:'active'}}]):Response.json({status:'success',data:{result:[{value:[0,'0']}]}}));
 const model=async(_c:any,_s:any,_i:any,e:any,actions:any)=>{
   assert.equal(e.healthy,false);assert.equal(e.workerHealth.lastRun.failed,1);
   assert.equal(e.qualityIssues.some((x:string)=>x.includes('lack verified')), !fresh);
   assert.deepEqual(Object.keys(e.metrics),['restarts15m']);assert.ok(!actions.includes('restart'));
   return {action:'none',confidence:'high',diagnosis:'Partial import failure',reason:'Retry exhausted'};
 };
 await new Engine(c,store,inspect as any,model as any).investigate(i);
 assert.deepEqual(store.get(i.id)!.runbook,{id:'events-worker-job',version:5});
});

test('updater failure with successful ingestion is deterministic and cannot request recovery',async t=>{
 const c={...config,host:'sky',services:[{name:'kidsplorers-events-worker',host:'mini',owner:'sky',autoActions:[],approvalActions:['retry']}] } as unknown as Config;
 const store=new Store(':memory:');t.after(()=>store.db.close());
 const alert={...raw(),labels:{host:'mini',service:'kidsplorers-events-worker',alertname:'ServiceHealthFailing'}};
 const i=store.ingest(alertsFromWebhook({alerts:[alert]},c)[0]).incident;
 const inspect=async()=>({healthy:false,status:{active:true},health:{ok:true,status:200},logs:{},
   workerHealth:{checkedAt:new Date().toISOString(),checks:{dailyJobSucceeded:true,ollamaUpdateTimely:false},lastRun:{ok:28,failed:0}}});
 t.mock.method(globalThis,'fetch',async(url:any)=>String(url).includes('/api/v2/alerts')?Response.json([{...alert,startsAt:i.alert.startsAt,status:{state:'active'}}]):Response.json({status:'success',data:{result:[]}}));
 await new Engine(c,store,inspect as any,async()=>{throw new Error('Model must not override a measured updater failure');}).investigate(i);
 const saved=store.get(i.id)!;
 assert.equal(saved.status,'needs_review');assert.equal(saved.action,'none');
 assert.equal(saved.verification.healthy,false);assert.match(saved.diagnosis,/ollamaUpdateTimely/);
 assert.match(saved.evidence.actionItems.join(' '),/pendingSince with lastUpgradeAt/);
});

for(const healthy of [true,false]) test(`cleared health alerts are rechecked without recovery (healthy=${healthy})`,async t=>{
 const c={...config,services:[{name:'top-scores',host:'sky',owner:'mini',autoActions:[],approvalActions:[]}] } as unknown as Config;
 const store=new Store(':memory:');t.after(()=>store.db.close());
 const alert={...raw(),labels:{host:'sky',service:'top-scores',alertname:'ServiceHealthFailing'}};
 const i=store.ingest(alertsFromWebhook({alerts:[alert]},c)[0]).incident;
 const original=[{probe:'public',error:'TimeoutError',ipFamily:'IPv6',failedPhase:'headers',timingsMs:{total:8021}}];
 i.evidence={originalProbeFailures:original};
 i.status='needs_review';i.resolvedAt=new Date().toISOString();i.verification={healthy:false,alertFiring:true};store.put(i);
 store.set('summary:resolved:'+i.id,true);
 let inspections=0;
 const inspect=async(_c:any,_s:any,operation:string,extra:any)=>{assert.equal(operation,'inspect');assert.equal(extra.probeAlertStart,i.alert.startsAt);inspections++;return {healthy,originalProbeFailures:[],status:{active:healthy},health:{ok:healthy},logs:{}};};
 t.mock.method(globalThis,'fetch',async()=>Response.json([]));
 const engine=new Engine(c,store,inspect as any,async()=>{throw new Error('No model on read-only recheck');});
 await engine.tick();await engine.tick();
 assert.deepEqual(store.get(i.id)!.evidence.originalProbeFailures,original);
 assert.equal(inspections,1);assert.equal(store.get(i.id)!.status,healthy?'healthy':'needs_review');
 assert.equal(store.get(i.id)!.verification.alertFiring,false);
 assert.equal(store.events(i.id).filter(e=>e.kind==='summary').length,healthy?1:0);
 if(healthy){await engine.recheckHealth(i.id);assert.equal(store.events(i.id).filter(e=>e.kind==='summary').length,1);}
 i.status='needs_approval';store.put(i);
 await assert.rejects(engine.recheckHealth(i.id),/not available/);
});

test('weekly package review automatically verifies deferred updates but flags security and missing evidence',async t=>{
 const report='ATTENTION\n- 2 packages still have upgrades available (may include held packages)\n';
 const base={remaining:['distro-info','held'],phased:['distro-info'],held:['held'],security:[],actionable:[]};
 for(const [packages,expected] of [[base,'resolved'],[{...base,security:['held']},'pending'],
   [{...base,actionable:['distro-info']},'pending'],[{...base,remaining:[],phased:[],held:[]},'resolved'],
   [{error:'unavailable'},'unverified']] as const) {
  const s=new Store(':memory:');t.after(()=>s.db.close());const i=s.ingest(weeklyReport(report)).incident;
  await new Engine(config,s,skyHost({packages}) as any,noModel as any).investigate(i);
  const saved=s.get(i.id)!;
  assert.equal(saved.evidence.checks[0].state,expected);
  assert.equal(saved.verification.healthy,expected==='resolved'?true:expected==='pending'?false:null);
 }
});

test('every weekly report status uses zero-budget automation, including failures and unavailable evidence',async t=>{
 const zeroBudget={...config,budgetUsd:0};
 for(const status of ['OK','REVIEW','FAIL','FAILED'])for(const scenario of ['healthy','failed','unavailable','unknown']) {
  const text=scenario==='failed' ? 'ATTENTION\n- Upgrade service failed: exit-code\n' :
   scenario==='unknown' ? 'ATTENTION\n- Unrecognised maintenance finding\n' : relayedReport;
  const a=alertFromEmail({id:status+scenario,subject:`[${status}] sky weekly upgrade report`,text,receivedAt:new Date().toISOString()},zeroBudget);
  assert.equal(a.name,'WeeklyUpgradeReview');assert.equal(a.service,'maintenance');
  const s=new Store(':memory:');t.after(()=>s.db.close());const i=s.ingest(a).incident;
  let modelCalls=0;
  const model=async()=>{modelCalls++;throw new Error('weekly validation must not call any model');};
  const run=scenario==='unavailable' ? async()=>{throw new Error('SSH unavailable');} : skyHost({});
  await new Engine(zeroBudget,s,run as any,model as any).tick();
  const saved=s.get(i.id)!;
  assert.equal(saved.status,scenario==='healthy'?'healthy':'needs_review');
  assert.equal(saved.spent,0);assert.equal(modelCalls,0);assert.equal(saved.action,'none');
  assert.equal(s.events(i.id).filter(e=>e.kind==='model_request' || e.kind==='model_usage').length,0);
  const summary=s.events(i.id).find(e=>e.kind==='summary')!.data.text;
  assert.match(summary,/Validation: Automated checks only; no AI models or AI budget required \(\$0\.0000\)\./);
  assert.doesNotMatch(summary,/incident allowance/);
 }
});
