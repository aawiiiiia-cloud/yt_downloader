'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const { YouTubeProvider } = require('../youtube-provider.cjs');

// Exercise the real parsing flow with a controlled clock and no user session.
const clock = { ms: 0, wall: 0 };
const mainPath = path.resolve(__dirname, '../main.cjs');
const localRequire = createRequire(mainPath), exported = { exports: {} };
vm.runInNewContext(fs.readFileSync(mainPath, 'utf8'), {
  require: name => name === 'electron' ? { app: {
    setName() {}, setPath() {}, on() {}, quit() {}, requestSingleInstanceLock: () => true,
    whenReady: () => new Promise(() => {}),
  } } : name === 'node:perf_hooks' ? { performance: { now: () => clock.ms } } : localRequire(name),
  module: exported, __dirname: path.dirname(mainPath), process, console, URL, Buffer,
  Date: class extends Date { static now() { return clock.wall; } },
  AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
}, { filename: mainPath });
const { CollectorApp } = exported.exports;
const completed = '[\u89e3\u6790] \u5b8c\u6210 \u00b7 \u603b\u8017\u65f6 ';
const failed = '[\u89e3\u6790] \u5931\u8d25 \u00b7 \u603b\u8017\u65f6 ';
const seconds = ' \u79d2';
const providerWait = '[\u89e3\u6790\u8017\u65f6] \u672c\u5730\u670d\u52a1\u7b49\u5f85\uff1a';
const preparation = '[\u89e3\u6790\u8017\u65f6] \u4efb\u52a1\u51c6\u5907\uff1a';
const summaries = tab => Array.from(tab.state.logs).filter(text => text.startsWith('[\u89e3\u6790]'));
const tick = () => new Promise(resolve => setImmediate(resolve));

function fixture(overrides = {}) {
  clock.ms = 1000; clock.wall = 50000;
  const url = 'https://www.youtube.com/watch?v=pNJqECkz9l0';
  const tab = { state: {}, sequence: 0, closed: false, assetsAbort: new AbortController(),
    view: { webContents: { getURL: () => url } } };
  const requests = [], snapshots = [], result = { site: 'youtube', items: [] };
  const app = Object.assign(Object.create(CollectorApp.prototype), {
    tabs: { active: tab }, cache: new Map(), settings: {}, closing: false,
    publish() { snapshots.push({ parsing: tab.state.parsing, logs: [...tab.state.logs] }); },
    withCookies(request, emit) {
      requests.push(request); emit('log', 'extractor progress'); clock.ms += 2350;
      return { promise: Promise.resolve(result), cancel() {} };
    }, ...overrides,
  });
  return { app, tab, requests, snapshots, result };
}

test('every successful parse appends a total duration after extractor logs and publishes it', async () => {
  const { app, tab, snapshots, result } = fixture();
  await app.inspect(tab);
  assert.deepEqual(Array.from(tab.state.logs), ['extractor progress', completed + '2.35' + seconds]);
  assert.equal(tab.state.result, result); assert.equal(tab.state.parsing, false);
  assert.equal(snapshots.at(-1).parsing, false);
  assert.deepEqual(snapshots.at(-1).logs, Array.from(tab.state.logs));
});

test('successive parses reset their timer instead of accumulating the previous task duration', async () => {
  const { app, tab } = fixture();
  await app.inspect(tab);
  clock.ms += 60000;
  app.withCookies = () => { clock.ms += 720; return { promise: Promise.resolve({}), cancel() {} }; };
  await app.inspect(tab);
  assert.deepEqual(summaries(tab), [completed + '0.72' + seconds]);
});

test('failed parsing reports duration without reporting success or copying error secrets', async () => {
  const { app, tab } = fixture({ withCookies() {
    clock.ms += 3400;
    return { promise: Promise.reject(new Error('fixture failure token=private-value')), cancel() {} };
  } });
  await app.inspect(tab);
  assert.deepEqual(summaries(tab), [failed + '3.40' + seconds]);
  assert.equal(tab.state.result, null); assert.equal(tab.state.parsing, false);
  assert.match(tab.state.error, /fixture failure/);
  assert.ok(!tab.state.logs.join('\n').includes('private-value'));
});

test('wall-clock changes cannot produce a negative or inflated parse duration', async () => {
  const { app, tab } = fixture({ withCookies() {
    clock.ms += 1250; clock.wall -= 3600000;
    return { promise: Promise.resolve({}), cancel() {} };
  } });
  await app.inspect(tab);
  assert.deepEqual(summaries(tab), [completed + '1.25' + seconds]);
});

test('total duration includes task preparation even when a prewarmed provider emits no startup logs', async t => {
  let finishProvider, starts = 0;
  const provider = new YouTubeProvider({ task(_request, emit) {
    starts++; emit('log', '[PO Token] startup took 15.66 seconds');
    emit('provider-ready', { url: 'http://127.0.0.1:45001' });
    return { promise: new Promise(resolve => { finishProvider = resolve; }), cancel() { finishProvider({}); } };
  } });
  t.after(() => provider.close()); provider.start();
  const { app, tab } = fixture({
    withCookies: CollectorApp.prototype.withCookies, youtubeProvider: provider,
    externalTasks: new Set(), track: task => task, userAgent: 'FixtureAgent',
    cookieSnapshot: async () => { clock.ms += 400; return null; },
    effectiveProxy: async () => { clock.ms += 600; return ''; },
    runTask(request, emit) {
      assert.equal(request.providerUrl, 'http://127.0.0.1:45001');
      assert.equal(request.command, 'inspect');
      emit('log', 'extractor progress'); clock.ms += 2000;
      return { promise: Promise.resolve({ site: 'youtube', items: [] }), cancel() {} };
    },
  });
  await app.inspect(tab);
  assert.deepEqual(summaries(tab), [completed + '3.00' + seconds]);
  assert.ok(tab.state.logs.some(text => text.startsWith(preparation + '1.00' + seconds)));
  assert.ok(!tab.state.logs.join('\n').includes('15.66'));
  await app.inspect(tab);
  assert.deepEqual(summaries(tab), [completed + '3.00' + seconds]);
  assert.equal(starts, 1);
});

test('cold provider startup logs remain visible alongside the current parse duration', async t => {
  let emitProvider, finishProvider;
  const provider = new YouTubeProvider({ task(_request, emit) {
    emitProvider = emit;
    return { promise: new Promise(resolve => { finishProvider = resolve; }), cancel() { finishProvider({}); } };
  } });
  t.after(() => provider.close());
  const { app, tab } = fixture({
    withCookies: CollectorApp.prototype.withCookies, youtubeProvider: provider,
    externalTasks: new Set(), track: task => task, userAgent: 'FixtureAgent',
    cookieSnapshot: async () => null, effectiveProxy: async () => '',
    runTask() { clock.ms += 2000; return { promise: Promise.resolve({}), cancel() {} }; },
  });
  const pending = app.inspect(tab); await tick();
  clock.ms += 15000; emitProvider('log', '[PO Token] service ready in 15.00 seconds');
  emitProvider('provider-ready', { url: 'http://127.0.0.1:45001' });
  await pending;
  assert.ok(tab.state.logs.includes('[PO Token] service ready in 15.00 seconds'));
  assert.deepEqual(summaries(tab), [completed + '17.00' + seconds]);
  assert.ok(tab.state.logs.includes(providerWait + '15.00' + seconds));
  assert.ok(tab.state.logs.some(text => text.startsWith(preparation + '15.00' + seconds)));
});

test('a ready prestarted service adds no synthetic token wait or restart to the reported parse duration', async t => {
  let emitProvider, finishProvider, starts=0;
  const provider = new YouTubeProvider({ task(_request, emit) {
    starts++; emitProvider=emit;
    return { promise:new Promise(resolve=>{finishProvider=resolve;}),cancel(){finishProvider({});} };
  } });
  t.after(()=>provider.close());
  const warm=provider.prestart();emitProvider('provider-ready',{url:'http://127.0.0.1:45001'});assert.equal(await warm,true);
  emitProvider('provider-warmed',{ok:false,seconds:35.2883});
  const {app,tab}=fixture({
    withCookies:CollectorApp.prototype.withCookies,youtubeProvider:provider,externalTasks:new Set(),track:task=>task,
    cookieSnapshot:async()=>null,effectiveProxy:async()=>'',runTask(){
      clock.ms+=34070;return {promise:Promise.resolve({}),cancel(){}};
    },
  });
  await app.inspect(tab);
  assert.deepEqual(summaries(tab),[completed+'34.07'+seconds]);
  assert.ok(tab.state.logs.includes(providerWait+'0.00'+seconds));
  assert.ok(tab.state.logs.some(text=>text.startsWith(preparation+'0.00'+seconds)));
  assert.equal(starts,1);
});

test('cancelling during preparation cannot append late service timing or start extraction', async t => {
  let emitProvider,finishProvider;const provider=new YouTubeProvider({task(_request,emit){
    emitProvider=emit;return {promise:new Promise(resolve=>{finishProvider=resolve;}),cancel(){finishProvider({});}};
  }});t.after(()=>provider.close());
  const {app,tab}=fixture({
    withCookies:CollectorApp.prototype.withCookies,youtubeProvider:provider,externalTasks:new Set(),track:task=>task,
    cookieSnapshot:async()=>null,effectiveProxy:async()=>'',runTask(){assert.fail('cancelled preparation must not start extraction');},
  });
  const pending=app.inspect(tab);await tick();tab.parseTask.cancel();clock.ms+=5000;
  emitProvider('provider-ready',{url:'http://127.0.0.1:45001'});await pending;
  assert.deepEqual(summaries(tab),[]);
  assert.ok(!tab.state.logs.some(text=>text.startsWith(providerWait)||text.startsWith(preparation)));
});

test('cancelled parsing clears its busy state without a misleading completion summary', async () => {
  const { app, tab } = fixture({ withCookies() {
    return { promise: Promise.reject(Object.assign(new Error('cancelled'), { cancelled: true })), cancel() {} };
  } });
  await app.inspect(tab);
  assert.deepEqual(summaries(tab), []); assert.equal(tab.state.error, '');
  assert.equal(tab.state.parsing, false);
});

test('stale parsing cannot append elapsed time to the replacement task log', async () => {
  let finish;
  const { app, tab } = fixture({ withCookies() {
    return { promise: new Promise(resolve => { finish = resolve; }), cancel() {} };
  } });
  const old = app.inspect(tab);
  app.withCookies = () => { clock.ms += 720; return { promise: Promise.resolve({}), cancel() {} }; };
  await app.inspect(tab);
  const logs = [...tab.state.logs]; clock.ms += 5000; finish({}); await old;
  assert.deepEqual(Array.from(tab.state.logs), logs);
  assert.deepEqual(summaries(tab), [completed + '0.72' + seconds]);
});

test('closed tabs and closing applications do not publish late duration summaries', async () => {
  for (const close of [({ tab }) => { tab.closed = true; }, ({ app }) => { app.closing = true; }]) {
    let finish;
    const f = fixture({ withCookies() {
      return { promise: new Promise(resolve => { finish = resolve; }), cancel() {} };
    } });
    const pending = f.app.inspect(f.tab); close(f); clock.ms += 5000; finish({}); await pending;
    assert.deepEqual(summaries(f.tab), []);
  }
});

test('elapsed summary stays visible at the end of the bounded parsing log', async () => {
  const { app, tab } = fixture({ withCookies(_request, emit) {
    for (let index = 0; index < 80; index++) emit('log', 'progress ' + index);
    clock.ms += 2350; return { promise: Promise.resolve({}), cancel() {} };
  } });
  await app.inspect(tab);
  assert.equal(tab.state.logs.length, 35);
  assert.equal(tab.state.logs.at(-1), completed + '2.35' + seconds);
});
