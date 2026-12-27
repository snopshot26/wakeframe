const fs = require('node:fs'), assert = require('node:assert');
const html=fs.readFileSync("wakeframe/report.html","utf8");
assert.equal(html.split('__REPORT_JSON__').length,2);
assert(!/innerHTML|outerHTML|<svg|http:|https:/.test(html));
const code=html.split("<script>")[1].split("</script>")[0];
const noop=()=>{};
const els=new Map();
function element(){
  return {classList:{toggle:noop},setAttribute:noop,style:{},append:noop,replaceChildren:noop,clientWidth:450,clientHeight:210,
    getContext:()=>new Proxy({},{get:()=>noop})};
}
for(const [,id] of html.matchAll(/id="([^"]+)"/g)) els.set(id,element());
const get=id=>els.get(id);
get("data").textContent=fs.readFileSync("examples/storm.json","utf8");
const api=new Function("window","document","devicePixelRatio",code+"return {parse,show,selectRun,pick}")({addEventListener:noop},{getElementById:get,createElement:element},1);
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
for(const body of ["{}", "null", "bad", '{"version":1,"runs":[{}]}',JSON.stringify({version:1,runs:[{...first,probes:[{...first.probes[0],lag_ms:-1}]}]})]) assert.throws(()=>api.parse(body));
const probe = first.probes.find(item => item.spans.length);
for (const bad of [{...probe, spans: [...probe.spans, ...probe.spans]}, {...probe, lag_ms: 10000}]) {
  assert.throws(() => api.parse(JSON.stringify({version:1,runs:[{...first,probes:[bad]}]})));
}
assert(get("stacks").hidden);
const sample={at_ms:probe.deadline_ms,stack:["gzip.py:629","pack.py:12"]};
const sampled=hit=>JSON.stringify({version:1,runs:[{...first,sample_ms:5,dropped_samples:0,sampling_failed:false,probes:[{...probe,samples:[hit]}]}]});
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
console.log("PASS");
