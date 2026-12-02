'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const { YouTubeProvider, providerUrl } = require('../youtube-provider.cjs');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
function fixture(options = {}) {
  const calls = [];
  const provider = new YouTubeProvider({ ...options, task(request, emit) {
    let resolve, reject;
    const row = { request, emit, promise: new Promise((yes, no) => { resolve = yes; reject = no; }),
      controls: [], send(control) { row.controls.push(control); return true; },
      end() { resolve({}); }, cancel() { row.cancelled = true; reject(new Error('cancelled')); } };
    calls.push(row); return row;
  } });
  return { provider, calls };
}
test('only a plain IPv4 loopback provider endpoint is accepted', () => {
  assert.equal(providerUrl('http://127.0.0.1:45001'), 'http://127.0.0.1:45001');
  for (const url of ['https://127.0.0.1:45001', 'http://localhost:45001', 'http://user@127.0.0.1:45001',
    'http://127.0.0.1:45001/path', 'http://127.0.0.1:0', 'http://127.0.0.1:65536', null]) assert.equal(providerUrl(url), null);
});
test('concurrent and successive tasks reuse one application-owned provider', async t => {
  const { provider, calls } = fixture(); t.after(() => provider.close());
  const a = provider.ensure(), b = provider.ensure();
  assert.equal(calls.length, 1); assert.equal(calls[0].request.command, 'provider');
  calls[0].emit('provider-ready', { url: 'http://127.0.0.1:45001' });
  assert.deepEqual(await Promise.all([a, b]), ['http://127.0.0.1:45001', 'http://127.0.0.1:45001']);
  assert.equal(await provider.ensure(), 'http://127.0.0.1:45001'); assert.equal(calls.length, 1);
});
test('cancelling one waiting parse releases its listener without cancelling another task', async t => {
  const { provider, calls } = fixture(); t.after(() => provider.close());
  const controller = new AbortController(), logs = [];
  const a = provider.ensure(() => logs.push('cancelled'), controller.signal);
  const b = provider.ensure(() => logs.push('active'));
  controller.abort(); assert.equal(await a, null); assert.ok(!calls[0].cancelled);
  calls[0].emit('log', 'startup'); assert.deepEqual(logs, ['active']);
  calls[0].emit('provider-ready', { url: 'http://127.0.0.1:45001' }); assert.ok(await b);
});
test('an exited service restarts on the next request', async t => {
  const { provider, calls } = fixture(); t.after(() => provider.close());
  const first = provider.ensure(); calls[0].emit('provider-ready', { url: 'http://127.0.0.1:45001' }); await first;
  calls[0].end(); await wait(0);
  const second = provider.ensure(); assert.equal(calls.length, 2);
  calls[1].emit('provider-ready', { url: 'http://127.0.0.1:45002' }); assert.equal(await second, 'http://127.0.0.1:45002');
});
test('default startup window accommodates a cold provider module scan', () => {
  const { provider } = fixture();
  assert.ok(provider.startupTimeout >= 80000); provider.close();
});
test('startup timeout releases callers and stops the failed child', async () => {
  const { provider, calls } = fixture({ startupTimeout: 10 });
  const [url] = await Promise.all([provider.ensure(), wait(25)]);
  assert.equal(url, null); assert.ok(calls[0].cancelled); provider.close();
});
test('application close cancels startup and prevents late ready events or restarts', async () => {
  const { provider, calls } = fixture(); const ready = provider.ensure(); provider.close();
  calls[0].emit('provider-ready', { url: 'http://127.0.0.1:45001' });
  assert.equal(await ready, null); assert.equal(await provider.ensure(), null); assert.ok(calls[0].cancelled); assert.equal(calls.length, 1);
});
test('a spawn error degrades to ordinary extraction without leaving waiters', async () => {
  const provider = new YouTubeProvider({ task() { throw new Error('spawn failed'); } });
  assert.equal(await provider.ensure(), null); assert.equal(provider.instance, null); provider.close();
});

async function started(t, options = {}) {
  const f = fixture(options); t.after(() => f.provider.close());
  const ready = f.provider.ensure(); f.calls[0].emit('provider-ready', {url:'http://127.0.0.1:45001'}); await ready;
  return f;
}
test('service prestart shares startup with foreground but never requests tokens', async t => {
  const {provider,calls}=fixture();t.after(()=>provider.close());
  const warm=provider.prestart(),second=provider.prestart();
  const release=provider.reserve();t.after(release);const parse=provider.ensure();
  assert.equal(calls.length,1);calls[0].emit('provider-ready',{url:'http://127.0.0.1:45001'});
  assert.deepEqual(await Promise.all([warm,second,parse]),[true,true,'http://127.0.0.1:45001']);
  assert.deepEqual(calls[0].request,{command:'provider'});assert.deepEqual(calls[0].controls,[]);
});
test('a failed legacy second-context warmup cannot delay parsing or restart a ready service', async t => {
  const {provider,calls}=await started(t);
  assert.equal(await provider.prestart(),true);
  calls[0].emit('provider-warmed',{ok:false,seconds:35.2883});
  assert.equal(await provider.ensure(),'http://127.0.0.1:45001');
  assert.equal(calls.length,1);assert.equal(calls[0].cancelled,undefined);assert.deepEqual(calls[0].controls,[]);
});
test('foreground reservations skip background startup and release idempotently', async t => {
  const {provider,calls}=fixture();t.after(()=>provider.close());const release=provider.reserve();
  assert.equal(await provider.prestart(),false);assert.equal(calls.length,0);release();release();assert.equal(provider.users,0);
  const warm=provider.prestart();calls[0].emit('provider-ready',{url:'http://127.0.0.1:45001'});assert.equal(await warm,true);
});
test('failed prestart cools down background retries but never blocks foreground startup', async t => {
  const {provider,calls}=fixture();t.after(()=>provider.close());const warm=provider.prestart();calls[0].end();
  assert.equal(await warm,false);assert.equal(await provider.prestart(),false);assert.equal(calls.length,1);
  const parse=provider.ensure();assert.equal(calls.length,2);
  calls[1].emit('provider-ready',{url:'http://127.0.0.1:45002'});assert.equal(await parse,'http://127.0.0.1:45002');
});
test('close during prestart releases both foreground and background callers', async () => {
  const {provider,calls}=fixture();const warm=provider.prestart(),parse=provider.ensure();provider.close();
  assert.equal(await warm,false);assert.equal(await parse,null);
  calls[0].emit('provider-ready',{url:'http://127.0.0.1:45001'});assert.equal(await provider.prestart(),false);assert.equal(calls.length,1);
});
test('a cancelled foreground waiter cannot interrupt shared service prestart', async t => {
  const {provider,calls}=fixture();t.after(()=>provider.close());const warm=provider.prestart(),controller=new AbortController();
  const parse=provider.ensure(()=>{},controller.signal);controller.abort();assert.equal(await parse,null);
  assert.equal(calls[0].cancelled,undefined);calls[0].emit('provider-ready',{url:'http://127.0.0.1:45001'});assert.equal(await warm,true);
});
test('background service startup is idempotent and close prevents direct restarts', async () => {
  const {provider,calls}=fixture();const instance=provider.start();assert.equal(provider.start(),instance);assert.equal(calls.length,1);
  const waiting=provider.ensure();provider.close();assert.equal(await waiting,null);assert.equal(provider.start(),null);
});
test('a parse joining background startup receives bounded startup progress', async t => {
  const {provider,calls}=fixture();t.after(()=>provider.close());provider.start();
  for(let n=0;n<20;n++)calls[0].emit('log','preparing modules '+n);
  const logs=[],ready=provider.ensure((type,text)=>logs.push([type,text]));calls[0].emit('provider-ready',{url:'http://127.0.0.1:45001'});
  assert.ok(await ready);assert.equal(logs.length,12);assert.deepEqual(logs[0],['log','preparing modules 8']);
});
test('timing diagnostics keep numeric stages without saving tokens or bindings', async t => {
  const timings=[],{provider,calls}=fixture({onTiming:row=>timings.push(row)});t.after(()=>provider.close());provider.start();
  calls[0].emit('provider-timing',{stage:'token',seconds:2,status:200,cookie:'secret',poToken:'secret'});
  calls[0].emit('provider-timing',{stage:'token',seconds:NaN});calls[0].emit('provider-timing',{stage:'private-stage',seconds:1});
  calls[0].emit('provider-warmed',{ok:false,seconds:35.2883});assert.deepEqual(timings,[{stage:'token',seconds:2,status:200}]);
});
test('an already cancelled waiter produces no logs or worker startup', async t => {
  const {provider,calls}=fixture();t.after(()=>provider.close());const controller=new AbortController(),logs=[];controller.abort();
  assert.equal(await provider.ensure((type,text)=>logs.push(text),controller.signal),null);assert.deepEqual(logs,[]);assert.equal(calls.length,0);
});
