/* Real browser + HTTP + CLI integration. Fixtures and browser scratch use ~/.tmp. */
'use strict';
const assert = require('node:assert/strict');
const {execFile, spawn} = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const {promisify} = require('node:util');
const {chromium} = require(process.env.XPF_PLAYWRIGHT || 'playwright');
const exec = promisify(execFile);
const root = path.resolve(__dirname, '..');
const scratch = path.join(os.homedir(), '.tmp', 'xs-paper-flow-browser');
fs.mkdirSync(scratch, {recursive:true});
const args = process.argv.slice(2);
const option = name => args.includes(name) ? args[args.indexOf(name)+1] : null;
const isolated = !option('--home');
const home = option('--home') || fs.mkdtempSync(path.join(scratch, 'ledger-'));
const output = option('--out') || fs.mkdtempSync(path.join(scratch, 'evidence-'));
fs.mkdirSync(output, {recursive:true});
const env = {...process.env, TMPDIR:scratch, PYTHONDONTWRITEBYTECODE:'1', PYTHONPATH:path.join(root,'src')};
const flags = ['--home',home,'--db',path.join(home,'exploration.sqlite3')];
const entry = path.join(root,'scripts','xpf');
async function cli(...tail) { return JSON.parse((await exec(entry,[...flags,...tail],{env})).stdout); }
const tag = 'live-check-' + crypto.randomUUID();
const ids = [tag,tag+'-paper',tag+'-a',tag+'-b'];
async function fingerprint(cleanup=false, sequence=0) {
  const program = `import hashlib,json,sys
from xs_paper_flow.store import Store,TABLES,encode
with Store(sys.argv[1],sys.argv[1]+'/exploration.sqlite3').connect() as c:
 if sys.argv[2]=='cleanup':
  ids=json.loads(sys.argv[3])
  c.execute('DELETE FROM iterations WHERE run_id=?',(ids[0],))
  c.execute('DELETE FROM runs WHERE id=?',(ids[0],))
  c.execute('DELETE FROM papers WHERE id=?',(ids[1],))
  c.execute('DELETE FROM events WHERE entity_id IN (?,?,?,?)',ids)
  if c.execute('SELECT coalesce(max(seq),0) FROM events').fetchone()[0] <= int(sys.argv[4]):
   c.execute('UPDATE sqlite_sequence SET seq=? WHERE name=?',(int(sys.argv[4]),'events'))
 rows={t:[dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY '+('seq' if t=='events' else 'id'))] for t in TABLES}
 sequence=c.execute('SELECT seq FROM sqlite_sequence WHERE name=?',('events',)).fetchone()
 print(encode(dict(digest=hashlib.sha256(encode(rows).encode()).hexdigest(),sequence=sequence[0] if sequence else 0)))`;
  return JSON.parse((await exec('python3',['-c',program,home,cleanup?'cleanup':'read',JSON.stringify(ids),String(sequence)],{env})).stdout);
}
async function stop(process) {
  if (!process || process.exitCode !== null) return;
  await new Promise(resolve => {const timer=setTimeout(()=>process.kill('SIGKILL'),5000);process.once('exit',()=>{clearTimeout(timer);resolve();});process.kill('SIGTERM');});
}
(async()=>{
  let service, browser, page, before, baseline, url, cleaned=false;
  const report={home,checks:[]};
  try {
    if(isolated){
      await cli('init');
      await exec('python3',['-c',`import sys
from xs_paper_flow.store import Store
store=Store(sys.argv[1],sys.argv[1]+'/exploration.sqlite3')
with store.connect() as conn:
 for i in range(101):
  store.put('runs',dict(id=f'R{i:03}',title=f'R{i:03}'),conn)`,home],{env});
    }
    before=await cli('stats'); baseline=await fingerprint();
    service=spawn(entry,[...flags,'dashboard','--port','0'],{env,stdio:['ignore','pipe','pipe']});
    let stderr='';service.stderr.on('data',chunk=>stderr+=chunk);
    url=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('Dashboard startup timeout: '+stderr)),10000);
      readline.createInterface({input:service.stdout}).once('line',line=>{clearTimeout(timer);resolve(JSON.parse(line).url);});
      service.once('error',e=>{clearTimeout(timer);reject(e);});
      service.once('exit',code=>{clearTimeout(timer);reject(Error('Dashboard exited '+code+': '+stderr));});
    });
    report.url=url;
    const errors=[];
    browser=await chromium.launch({headless:true,args:['--no-sandbox'],env});
    page=await browser.newPage({viewport:{width:1600,height:1100}});
    page.on('pageerror',e=>errors.push(String(e)));
    await page.goto(url);
    await page.waitForFunction(()=>document.getElementById('live').textContent.includes('已同步'));
    if(isolated){
      assert.match(await page.locator('#runRange').innerText(),/共 101 条/);
      await page.click('#nextRuns');
      await page.getByRole('button',{name:'R000',exact:true}).waitFor();
      assert(await page.locator('#nextRuns').isDisabled());
      await page.click('#prevRuns');
      await page.getByRole('button',{name:'R100',exact:true}).waitFor();
      report.checks.push('Run pagination exposes R000 beyond the first 100 records');
    }
    let start=performance.now();
    await cli('paper','--id',ids[1],'--title',ids[1],'--subsystem','live-test');
    const title=tag+' <script>window.xpfInjected=1</script>';
    await cli('start','--id',tag,'--title',title,'--goal','temporary live integration','--paper-id',ids[1]);
    const response=await fetch(url+'/api/snapshot');
    assert.equal(response.headers.get('cache-control'),'no-store');
    let snapshot=await response.json();
    assert(snapshot.runs.some(r=>r.id===tag));
    report.create_api_ms=performance.now()-start;
    await page.waitForFunction(id=>document.getElementById('runs').textContent.includes(id),tag,{timeout:7000});
    report.create_page_ms=performance.now()-start;
    assert.equal(await page.evaluate(()=>window.xpfInjected),undefined);
    report.checks.push('CLI create is visible through API and automatic page polling; literal HTML is escaped');
    start=performance.now();
    await cli('update','run',tag,'--data',JSON.stringify({status:'promising',root_cause:tag+' root cause',lessons:tag+' lesson'}));
    snapshot=await (await fetch(url+'/api/snapshot')).json();
    assert.equal(snapshot.runs.find(r=>r.id===tag).status,'promising');
    report.update_api_ms=performance.now()-start;
    await page.waitForFunction(id=>document.getElementById('runs').textContent.includes(id+' root cause'),tag,{timeout:7000});
    report.update_page_ms=performance.now()-start;
    await cli('iterate','--id',ids[2],'--run',tag,'--variant',ids[2],'--hypothesis','first mechanism','--expect','CPI improves');
    await cli('iterate','--id',ids[3],'--run',tag,'--parent',ids[2],'--variant',ids[3],'--hypothesis','controlled evolution','--expect','tail recovers',
      '--data',JSON.stringify({status:'completed',root_cause:'age timing',lessons:'dirty reuse',metrics:{gain:.0075,unit:'ratio',scope:'temporary integration'}}));
    await page.selectOption('#paperFilter',ids[1]);
    await page.getByRole('button',{name:title,exact:true}).click();
    await page.waitForFunction(id=>document.getElementById('lineage').textContent.includes(id),ids[3],{timeout:7000});
    assert((await page.locator('#lineage').innerText()).includes('+0.750%'));
    await page.waitForFunction(id=>document.getElementById('runSummary').textContent.includes(id+' lesson'),tag,{timeout:7000});
    assert(await page.locator('#lineage ul ul li').count()>=1);
    const filtered=await (await fetch(url+'/api/snapshot?paper='+encodeURIComponent(ids[1]))).json();
    assert.equal(filtered.runs.length,1);
    assert.equal(filtered.iterations.length,2);
    report.checks.push('Paper filter, iteration ancestry, gain, root causes and lessons render in a real browser');
    await cli('update','run',tag,'--data',JSON.stringify({lessons:tag+' revised lesson'}));
    await page.waitForFunction(id=>document.getElementById('detail').textContent.includes(id+' revised lesson'),tag,{timeout:7000});
    report.checks.push('Open record details automatically refresh after an external CLI update');
    await page.fill('#query',tag+' root cause');
    await page.locator('#searchForm button').first().click();
    await page.waitForFunction(id=>document.getElementById('searchResults').textContent.includes(id),tag,{timeout:7000});
    assert.equal(errors.length,0,errors.join('\n'));
    report.checks.push('Search refreshes and browser reports no JavaScript errors');
    const afterCleanup=await fingerprint(true,baseline.sequence);
    fs.rmSync(path.join(home,'runs',tag),{recursive:true,force:true});
    cleaned=true;
    await page.waitForFunction(id=>!document.getElementById('runs').textContent.includes(id),tag,{timeout:7000});
    await page.waitForFunction(()=>document.getElementById('details').hidden,null,{timeout:7000});
    await page.locator('#reset').click();
    const finalSnapshot=await (await fetch(url+'/api/snapshot')).json();
    assert(!finalSnapshot.runs.some(r=>r.id===tag));
    assert.equal(afterCleanup.digest,baseline.digest,'Database rows changed after scoped test cleanup');
    assert.deepEqual((await cli('stats')).counts,before.counts);
    await page.screenshot({path:path.join(output,'dashboard-clean.png'),fullPage:true});
    report.before=before;report.after=await cli('stats');report.database_digest_before=baseline.digest;report.database_digest_after=afterCleanup.digest;
    report.checks.push('Temporary paper/run/iterations/events/task directory removed; all database rows match baseline');
    await browser.close();browser=null;
    await stop(service);
    let closed=false;try{await fetch(url,{signal:AbortSignal.timeout(1500)});}catch{closed=true;}
    assert(closed,'Temporary HTTP service still responds');
    report.service_stopped=true;report.passed=true;
  } catch(e) {report.error=String(e.stack||e);report.passed=false;process.exitCode=1;}
  finally {
    if (baseline && !cleaned) {
      try{await fingerprint(true,baseline.sequence);fs.rmSync(path.join(home,'runs',tag),{recursive:true,force:true});report.cleanup_after_failure=true;}
      catch(e){report.cleanup_error=String(e);process.exitCode=1;}
    }
    if(browser)await browser.close();
    await stop(service);
    fs.writeFileSync(path.join(output,'dashboard-live.json'),JSON.stringify(report,null,2)+'\n');
    if(isolated)fs.rmSync(home,{recursive:true,force:true});
    console.log(JSON.stringify({report:path.join(output,'dashboard-live.json'),...report}));
  }
})();
