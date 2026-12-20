const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const {JSDOM} = require('jsdom');
const base = path.join(__dirname, '../MissionHelper2/static');
const html = fs.readFileSync(path.join(base, 'index.html'), 'utf8');
function ui() {
  const dom = new JSDOM(html, {url: 'http://localhost:8008', runScripts: 'outside-only'});
  dom.window.TextDecoder = TextDecoder;
  dom.window.eval(fs.readFileSync(path.join(base,'marked.umd.js'),'utf8'));
  dom.window.eval(fs.readFileSync(path.join(base,'purify.min.js'),'utf8'));
  const inline = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1];
  dom.window.eval(inline);
  return dom;
}
function stream(parts, status=200) {
  let i=0, released=false;
  const reader = {async read(){return i<parts.length ? {done:false,value:parts[i++]} : {done:true};}, async cancel(){}, releaseLock(){released=true;}};
  return {ok:status===200, status, body:{getReader:()=>reader}, async json(){return {detail:'refused'};}, get released(){return released;}};
}
const bytes = s=>new TextEncoder().encode(s);

test('AI Markdown keeps formatting without scripts, handlers, remote images or javascript URLs', t=>{
  const dom=ui();t.after(()=>dom.window.close());
  const result=dom.window.safeMarkdown('**bold** <img src="https://example.invalid/private" onerror="window.pwned=1"><script>window.pwned=1</script>[bad](javascript:alert(1))');
  const el=dom.window.document.createElement('div');el.innerHTML=result;
  assert.ok(el.querySelector('strong'));
  assert.equal(el.querySelector('img,script,iframe,[onerror]'),null);
  assert.ok(!result.includes('javascript:'));
});
test('search query is rendered as text, not markup', async t=>{
  const dom=ui();t.after(()=>dom.window.close());
  dom.window.fetch=async()=>({json:async()=>({results:[]})});
  await dom.window.searchValues('<img src=x onerror=alert(1)>');
  const panel=dom.window.document.getElementById('vals-panel');
  assert.equal(panel.querySelector('img'),null);
  assert.ok(panel.textContent.includes('<img'));
});
test('SSE handles fragmented UTF8, CRLF and final event without newline', async t=>{
  const dom=ui();t.after(()=>dom.window.close());
  const payload='data: {"type":"start"}\r\n\r\ndata: {"type":"text","content":"Привет **мир**"}\r\n\r\ndata: {"type":"done"}';
  const b=bytes(payload);const response=stream(Array.from(b,x=>Uint8Array.of(x)));
  assert.equal(await dom.window.readSSE(response,true),true);
  assert.equal(dom.window.document.getElementById('msg-count').textContent,'1');
  assert.equal(dom.window.document.querySelector('.msg-bubble strong').textContent,'мир');
  assert.ok(response.released);
});
test('truncated stream does not increment counter and removes streaming state', async t=>{
  const dom=ui();t.after(()=>dom.window.close());
  const response=stream([bytes('data: {"type":"start"}\n\ndata: {"type":"text","content":"partial"}\n\n')]);
  await assert.rejects(dom.window.readSSE(response,true),/прерван/);
  assert.equal(dom.window.document.getElementById('msg-count').textContent,'0');
  assert.equal(dom.window.document.querySelector('.streaming'),null);
  assert.ok(response.released);
});
test('HTTP and upstream SSE errors are failures, not successful summaries', async t=>{
  const dom=ui();t.after(()=>dom.window.close());
  await assert.rejects(dom.window.readSSE(stream([],409),true),/refused/);
  await assert.rejects(dom.window.readSSE(stream([bytes('data: {"type":"error","message":"failed"}\n')]),true),/failed/);
  assert.equal(dom.window.document.getElementById('msg-count').textContent,'0');
});
test('older search response cannot overwrite a newer query', async t=>{
  const dom=ui();t.after(()=>dom.window.close());
  let resolveFirst;
  dom.window.fetch=()=>new Promise(resolve=>{resolveFirst=resolve;});
  const old=dom.window.searchValues('old');
  dom.window.fetch=async()=>({json:async()=>({results:[]})});
  await dom.window.searchValues('new');
  resolveFirst({json:async()=>({results:[]})});await old;
  assert.ok(dom.window.document.getElementById('vals-panel').textContent.includes('new'));
});
test('vendored assets match recorded hashes; no remote script dependency', ()=>{
  const manifest=JSON.parse(fs.readFileSync(path.join(base,'VENDOR.json')));
  for(const entry of Object.values(manifest)){
    const hash=crypto.createHash('sha256').update(fs.readFileSync(path.join(base,entry.browser_file))).digest('hex');
    assert.equal(hash,entry.sha256);
    const upstream=entry.browser_file==='marked.umd.js' ? '../node_modules/marked/lib/marked.umd.js' : '../node_modules/dompurify/dist/purify.min.js';
    assert.deepEqual(fs.readFileSync(path.join(base,entry.browser_file)),fs.readFileSync(path.join(__dirname,upstream)));
  }
  assert.ok(!/<script[^>]+src=["']https?:/i.test(html));
});

test('AI HTML cannot retain CSS or auto-load URL attributes', t=>{
  const dom=ui();t.after(()=>dom.window.close());
  const cleaned=dom.window.safeMarkdown('<div style="background-image:url(https://example.invalid/x)">text</div><table background="https://example.invalid/y"><tr><td>t</td></tr></table><a href="https://example.invalid" ping="https://example.invalid/p">link</a>');
  const el=dom.window.document.createElement('div');el.innerHTML=cleaned;
  assert.equal(el.querySelector('[style],[background],[srcset],[ping]'),null);
  assert.ok(el.textContent.includes('text'));
});
