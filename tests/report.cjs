const fs = require('node:fs'), assert = require('node:assert');
const html=fs.readFileSync("wakeframe/report.html","utf8");
assert.equal(html.split('__REPORT_JSON__').length,2);
assert(!/innerHTML|outerHTML|<svg|http:|https:/.test(html));
const code=html.split("<script>")[1].split("</script>")[0];
const noop=()=>{};
const els=new Map();
function element(){
  return {classList:{toggle:noop},setAttribute:noop,style:{},children:[],
    append(...items){this.children.push(...items)},
    replaceChildren(...items){this.children=items},
    clientWidth:450,clientHeight:210,
    getContext:()=>new Proxy({},{get:()=>noop})};
}
for(const [,id] of html.matchAll(/id="([^"]+)"/g)) els.set(id,element());
const get=id=>els.get(id);
get("data").textContent=fs.readFileSync("examples/storm.json","utf8");
const api=new Function("window","document","devicePixelRatio",code+"return {parse,show,selectRun,pick,comparePeaks,timeline}")({addEventListener:noop},{getElementById:get,createElement:element},1);
assert.match(get("probe").textContent,/62/);
for(const id of ["prev","next","zoom","out","fit","all","single","peak"]) get(id).onclick();
api.selectRun(1);
assert.match(get("probe").textContent,/78/);
const first=api.parse(get("data").textContent)[0];
api.show([]);
api.show([{...first,probes:[]}]);
assert(get("analysis").hidden);
api.show([{...first,name:"<img onerror=foo>",probes_only:true,probes:[first.probes[0]]}]);
assert.match(get("coverage").textContent,/disabled/);
assert.match(get("caption").textContent,/^<img/);
api.show([{...first,probes:Array(50000).fill(first.probes[0])}]);
// The chart keeps the longest wait per pixel, but stepping still reaches every probe.
const dense=Array.from({length:50000},(_,i)=>{
  const lag=i===3?2:i===101?4:0.25;
  return {deadline_ms:i*5,fired_ms:i*5+lag,resumed_ms:i*5+lag,lag_ms:lag,
    timer_lag_ms:lag,resume_lag_ms:0,unattributed_ms:lag,spans:[]};
});
const preview=api.timeline(dense,0,250000,216);
assert.equal(preview.bars.length,216);
assert.equal(preview.bars[0],101);
assert.equal(preview.peak,4);
assert.equal(api.timeline(dense,0,500,216).peak,2);
assert.equal(api.timeline(dense,16,20,216).peak,2); // A wait crosses the left edge.
assert.equal(api.timeline(dense,17,20,216).peak,.25);
const statsForRun=[];
get('runStats').replaceChildren=(...items)=>statsForRun.splice(0,statsForRun.length,...items.map(x=>x.textContent));
get('plot').clientWidth=270;
api.show([{...first,interval_ms:5,duration_ms:250000,probes:dense},first]);
assert.deepEqual(statsForRun,['Duration 250000.00 ms','531 callbacks','P50 0.25','P99 0.25']);
get('prev').onclick();
assert.equal(get('probe').textContent,'Probe 101 / 50,000');
get('plot').onclick({offsetX:44});
assert.equal(get('probe').textContent,'Probe 102 / 50,000');
assert.match(get('hint').textContent,/4.00 ms lag/);
api.selectRun(1);
assert.equal(statsForRun.at(-1),'P99 —');
api.show([]);
assert.deepEqual(statsForRun,[]);
api.show(api.parse(fs.readFileSync("benchmarks/pickup.json","utf8")));
assert.equal(statsForRun[1], 'Callbacks off');
assert.match(get('coverage').textContent,/disabled/);
assert(!get('rerun').hidden);
assert.match(get('command').textContent,/--interval-ms [\d.]+ --html diagnostic.html service.py/);
assert(get('fragments').hidden);
assert.equal(get('phaseTimes').children.length,0);
get('plot').clientWidth=450;
for(const body of ["{}", "null", "bad", '{"version":1,"runs":[{}]}',JSON.stringify({version:1,runs:[{...first,probes:[{...first.probes[0],lag_ms:-1}]}]})]) assert.throws(()=>api.parse(body));
const probe = first.probes.reduce((a,b)=>a.lag_ms>b.lag_ms?a:b);
assert(probe.spans.length);
for (const bad of [{...probe, spans: [...probe.spans, ...probe.spans]}, {...probe, lag_ms: 10000}]) {
  assert.throws(() => api.parse(JSON.stringify({version:1,runs:[{...first,probes:[bad]}]})));
}
assert(get("stacks").hidden);
const sample={at_ms:probe.deadline_ms,stack:["gzip.py:629","pack.py:12"]};
const sampled=hit=>JSON.stringify({version:1,runs:[{...first,sample_ms:5,dropped_samples:0,sampling_failed:false,
  probes:first.probes.map(p=>({...p,samples:p===probe?[hit]:[]}))}]});
const hits=[];
get("hits").append=el=>hits.push(el.textContent);
api.show(api.parse(sampled(sample)));
assert(!get("stacks").hidden);
assert.deepEqual(hits,["1 × gzip.py:629 ← pack.py:12"]);
assert.throws(()=>api.parse(sampled({...sample,at_ms:probe.resumed_ms+1})));
assert.throws(()=>api.parse(sampled({...sample,stack:[42]})));
api.show([first]);
assert(get("stacks").hidden);
api.show([{...first,next_deadline_ms:first.duration_ms-123}]);
assert.match(get("warn").textContent,/unfinished probe was at least 123.00 ms/);
api.show([first]);
assert(!get("warn").textContent.includes("unfinished"));
const pair=api.parse(get('data').textContent);
const delta=api.comparePeaks(...pair);
assert.deepEqual(pair.map(r=>[r.probes.length,Math.max(...r.probes.map(p=>p.lag_ms))]),[[62,328.060928],[78,37.856884]]);
assert.equal(delta.peak.toFixed(2),'-290.20');
assert.equal(delta.sites[0].site,'demo.py:14');
assert(delta.sites[0].change < -300);
const stats=[], notes=[];
get('diffStats').append=x=>stats.push(x.textContent);
get('diffSites').append=x=>notes.push(x.textContent);
api.show(pair,['inline.json','thread.json']);
get('pin').onclick();
api.selectRun(1);
assert.match(get('refLabel').textContent,/thread.json.*inline.json/);
assert.equal(stats[0],'Peak −290.20 ms');
assert(!stats.some(x=>x.includes('P99')));
get('clearRef').onclick();
assert(get('clearRef').hidden);
for (const fields of [{dropped_probes:1},{sample_ms:5,probes:first.probes.map(p=>({...p,samples:[]}))},{interval_ms:7},{probes_only:true}]) {
  api.show([first,{...first,...fields}]);
  get('pin').onclick();
  api.selectRun(1);
  assert.match(notes.at(-1),/matching intervals/);
}
api.show([first]);
assert(get('compare').hidden);
api.show([first,{...first,dropped_callbacks:1,duration_ms:10000}]);
get('pin').onclick();
stats.length=0;
api.selectRun(1);
assert.match(get('warn').textContent,/older recording/);
assert.match(notes.at(-1),/incomplete/);
assert(!stats.some(x=>x.includes('Unattributed')));
api.show([{...first,loop_impl:'uvloop.Loop'},{...first,loop_impl:'asyncio.SelectorEventLoop'}]);
get('pin').onclick();
stats.length=0;
api.selectRun(1);
assert.equal(stats.length,0);
assert.match(notes.at(-1),/Different event loops/);
api.show([first,{...first,loop_impl:'uvloop.Loop'}]);
get('pin').onclick();
notes.length=0;
api.selectRun(1);
assert(notes.some(x=>x.includes('lacks event loop details')));
assert.throws(()=>api.parse(JSON.stringify({version:1,runs:[{...first,loop_impl:5}]})));
const fixture=JSON.parse(fs.readFileSync('tests/fixtures/import.json','utf8'));
// A fragment crossing timer firing contributes to both phases but counts once.
const fragment=(start_ms,end_ms,site,callback)=>({start_ms,end_ms,site,callback});
const windowRun=fields=>api.parse(JSON.stringify({version:1,runs:[{...fixture.run,
  probes:[{...fixture.probe,spans:[
    fragment(10,10.125,'a.py:1','job'),
    fragment(10.25,10.75,'b.py:2','other'),
    fragment(10.875,11,'a.py:1','job')
  ],unattributed_ms:.25,...fields}]}]}));
const labels=el=>el.children.map(x=>x.textContent);
get('fragments').open=true;
api.show(windowRun({}));
assert(get('rerun').hidden);
assert(!get('fragments').hidden);
assert(get('early').hidden);
assert.match(get('coverage').textContent,/Probe 1 .*3 callback fragments .*0.25 ms unattributed \(25.0%, striped\)/);
assert.deepEqual(labels(get('phaseTimes')).slice(1),['0.38 ms before firing','0.38 ms after firing']);
assert.deepEqual(labels(get('sites').children[1]),['b.py:2','other','1','0.50 ms','50.0%']);
assert.deepEqual(labels(get('sites').children[2]),['a.py:1','job','2','0.25 ms','25.0%']);
assert.deepEqual(get('order').children.map(item=>labels(item)[1].split(' · ')[0]),
  ['Before firing','Across firing','After firing']);
get('all').onclick();
assert(get('fragments').hidden);
assert.match(get('coverage').textContent,/All completed waits/);
get('single').onclick();
assert.equal(get('order').children.length,3);
api.show(windowRun({fired_ms:9,timer_lag_ms:0,resume_lag_ms:2}));
assert(!get('early').hidden);
assert.deepEqual(labels(get('phaseTimes')).slice(1),['0.00 ms before firing','0.75 ms after firing']);
api.show(windowRun({spans:[],unattributed_ms:1}));
assert(get('fragments').hidden);
assert(get('sites').hidden);
assert.deepEqual(labels(get('phaseTimes')).slice(1),['0.00 ms before firing','0.00 ms after firing']);
assert.match(get('coverage').textContent,/100.0%/);
assert.match(get('limits').textContent,/does not prove the loop was idle/);
assert.equal(get('order').children.length,0);
api.show(windowRun({spans:[],unattributed_ms:0,fired_ms:9,resumed_ms:9.5,
  lag_ms:0,timer_lag_ms:0,resume_lag_ms:.5}));
assert.doesNotMatch(get('coverage').textContent,/%|NaN|Infinity/);
assert(get('strip').hidden);
get('fragments').open=false;
for(const test of fixture.cases) {
  const probes=(test.probes??[{}]).map(p=>({...fixture.probe,...p}));
  const run={...fixture.run,...test.run,probes};
  const raw=test.raw??JSON.stringify({version:1,runs:[run]});
  if(test.expect==='reject') {
    assert.throws(()=>api.parse(raw),test.name);
    continue;
  }
  const runs=api.parse(raw);
  if('off' in test) assert.strictEqual(runs[0].probes_only,test.off,test.name);
  api.show(runs);
  assert.equal(/^Partial/.test(get('warn').textContent),test.expect==='partial',test.name);
  if(test.expect==='partial' && probes.length && runs.length) {
    assert(get('pin').disabled,test.name);
    const complete={...runs[0],dropped_probes:0,dropped_callbacks:0,
      duration_ms:runs[0].probes.at(-1).resumed_ms};
    if('sample_ms' in complete) Object.assign(complete,{dropped_samples:0,sampling_failed:false});
    api.show([complete,runs[0]]);
    assert(!get('pin').disabled,test.name);
    get('pin').onclick();
    stats.length=0;
    api.selectRun(1);
    assert.deepEqual(stats,[],test.name);
  }
}

async function imports() {
  const load=(...files)=>get('file').onchange({target:{files}});
  const file=(name,text)=>({name,size:Buffer.byteLength(text),arrayBuffer:async()=>Buffer.from(text)});
  const good=file('legacy.json',get('data').textContent);
  await load(good);
  assert.match(get('status').textContent,/Imported/);
  get('pin').onclick();
  api.selectRun(1);
  get('prev').onclick();
  const state=()=>['probe','caption','refLabel','warn','coverage','limits'].map(id=>get(id).textContent);
  const saved=state();
  assert.match(get('refLabel').textContent,/legacy.json/);
  // Reject the entire batch before allocating any buffers, even for file one.
  const limit=128*1024*1024;
  let reads=0;
  const sized=size=>({...good,size,arrayBuffer:async()=>{reads++;return good.arrayBuffer()}});
  for(const batch of [[sized(limit+1)],[sized(limit),sized(1)]]) {
    await load(...batch);
    assert.equal(reads,0);
    assert.match(get('status').textContent,/128 MiB/);
    assert.deepEqual(state(),saved);
  }
  for(const bad of [
    file('broken.json','{'),
    file('conflict.json',JSON.stringify({version:1,runs:[{...first,probes_only:true}]})),
    file('encoding.json',Buffer.from('{"version":1,"runs":[],"extra":"\xff"}','latin1')),
    {name:'missing.json',size:0,arrayBuffer:async()=>{throw Error('read failed')}}
  ]) {
    await load(good,bad);
    assert.match(get('status').textContent,/Could not import/);
    assert.deepEqual(state(),saved);
  }
  await load();
  assert.deepEqual(state(),saved);
  await load(sized(limit));
  assert.equal(reads,1);
  assert.match(get('status').textContent,/Imported/);
  const pending=load(file('slow.json','{"version":1,"runs":[]}'));
  get('reset').onclick();
  await pending;
  assert.match(get('probe').textContent,/62/);
  assert.equal(get('status').textContent,'');
}
imports().then(()=>console.log('PASS')).catch(error=>{console.error(error);process.exitCode=1});
