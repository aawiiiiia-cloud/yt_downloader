'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const { openFolder, taskOutputFiles } = require('../task-history.cjs');
const { DownloadQueue } = require('../model.cjs');
const tick = () => new Promise(resolve => setImmediate(resolve));

function outputFixture(t) {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'media-dl-reveal-'));
  const final = path.join(folder, '\u5408\u5e76\u6210\u54c1 [BVfixture].mp4');
  const partial = path.join(folder, 'fixture.f100029.mp4');
  fs.writeFileSync(final, 'merged media'); fs.writeFileSync(partial, 'video only');
  t.after(() => { fs.unlinkSync(final); fs.unlinkSync(partial); fs.rmdirSync(folder); });
  return { folder, final, partial };
}

test('a task reveals its recorded final file instead of merely opening the folder', async t => {
  const { folder, final, partial } = outputFixture(t); const opened = [], revealed = [];
  const task = { result: { folder, files: [final] }, logs: [`[download] Destination: ${partial}`] };
  await openFolder(folder, value => opened.push(value), true,
    { files: taskOutputFiles(task), showItemInFolder: value => revealed.push(value) });
  assert.deepEqual(revealed, [final]); assert.deepEqual(opened, []);
  assert.equal(fs.readFileSync(partial, 'utf8'), 'video only');
});

test('legacy merge and audio extraction logs reveal the final output, not intermediate streams', async t => {
  const { folder, final, partial } = outputFixture(t);
  for (const log of [`[Merger] Merging formats into "${final}"`, `[ExtractAudio] Destination: ${final}`]) {
    const task = { result: { folder }, logs: [`[download] Destination: ${partial}`, log,
      `Deleting original file ${partial} (pass -k to keep)`] };
    const revealed = [];
    await openFolder(folder, () => assert.fail('must select the final file'), true,
      { files: taskOutputFiles(task), showItemInFolder: value => revealed.push(value) });
    assert.deepEqual(revealed, [final]);
  }
  assert.deepEqual(taskOutputFiles({ logs: [`[download] Destination: ${partial}`] }), []);
  assert.deepEqual(taskOutputFiles({ result: { files: [] }, logs: [`[Merger] Merging formats into "${final}"`] }), []);
});

test('a collection selects the first remaining recorded file and never an unrelated directory entry', async t => {
  const { folder, final } = outputFixture(t); let revealed;
  await openFolder(folder, () => assert.fail('an existing output should be selected'), true,
    { files: [path.join(folder, 'deleted.png'), final], showItemInFolder: value => { revealed = value; } });
  assert.equal(revealed, final);
});

test('missing outputs and paths outside the task directory fall back to opening its directory', async t => {
  const { folder } = outputFixture(t); let opened = 0;
  for (const files of [[], [path.join(folder, 'missing.mp4')], [folder], ['relative.mp4'],
    [path.join(folder, '..', 'other-task.mp4')], [null, {}]]) {
    await openFolder(folder, value => { assert.equal(value, folder); opened++; return ''; }, true,
      { files, showItemInFolder: () => assert.fail('must not reveal an unrelated or missing file') });
  }
  assert.equal(opened, 6);
});

test('the global save-directory button still opens only the directory', async t => {
  const { folder, final } = outputFixture(t); let opened;
  await openFolder(folder, value => { opened = value; return ''; }, false,
    { files: [final], showItemInFolder: () => assert.fail('global opener must not select a file') });
  assert.equal(opened, folder);
});

test('reveal failures retain safe inline errors without exposing OS diagnostics', async t => {
  const { folder, final } = outputFixture(t);
  await assert.rejects(openFolder(folder, () => '', true,
    { files: [final], showItemInFolder: () => { throw new Error('private OS diagnostic'); } }),
    error => /\u65e0\u6cd5\u6253\u5f00\u76ee\u5f55/.test(error.message) && !error.message.includes('diagnostic'));
});

test('the actual task button route selects legacy and new outputs while the global route only opens the folder', async t => {
  const { folder, final, partial } = outputFixture(t);
  const mainPath = path.resolve(__dirname, '../main.cjs');
  const localRequire = require('node:module').createRequire(mainPath);
  const opened = [], revealed = [], moduleObject = { exports: {} };
  const app = { setName() {}, setPath() {}, on() {}, quit() {},
    requestSingleInstanceLock() { return true; }, whenReady() { return new Promise(() => {}); } };
  const shell = { openPath(file) { opened.push(file); return ''; },
    showItemInFolder(file) { revealed.push(file); } };
  require('node:vm').runInNewContext(fs.readFileSync(mainPath, 'utf8'), {
    require: name => name === 'electron' ? { app, shell } : localRequire(name),
    module: moduleObject, __dirname: path.dirname(mainPath), process, console, URL,
    AbortController, setTimeout, clearTimeout, setInterval, clearInterval, Buffer,
  }, { filename: mainPath });
  const collector = Object.assign(Object.create(moduleObject.exports.CollectorApp.prototype), {
    queue: { tasks: [
      { id: 'new', result: { folder, files: [final] }, logs: [] },
      { id: 'old', result: { folder }, logs: [`[download] Destination: ${partial}`,
        `[Merger] Merging formats into "${final}"`] },
    ] }, settings: { saveDir: folder },
  });
  await collector.invoke('open-folder', { id: 'new' });
  await collector.invoke('open-folder', { id: 'old' });
  assert.deepEqual(revealed, [final, final]); assert.deepEqual(opened, []);
  await collector.invoke('open-folder');
  assert.deepEqual(opened, [folder]); assert.deepEqual(revealed, [final, final]);
  await assert.rejects(collector.invoke('open-folder', { id: 'gone' }));
  assert.deepEqual(opened, [folder]);
});

test('clearing terminal records preserves running, cancelling and queued jobs and their handles', async () => {
  let changed = 0; const jobs = [];
  const queue = new DownloadQueue(() => {
    const job = { cancelled: false }; jobs.push(job);
    return { promise: new Promise(resolve => { job.resolve = resolve; }), cancel() { job.cancelled = true; } };
  }, () => changed++, { globalConcurrency: 2, siteConcurrency: 2 });
  const first = queue.add({url:'https://vimeo.com/1'},'first');
  const second = queue.add({url:'https://vimeo.com/2'},'second');
  const waiting = queue.add({url:'https://vimeo.com/3'},'waiting');
  queue.cancel(second);
  for (const status of ['completed','failed','cancelled']) queue.tasks.unshift({id:status,status});
  assert.equal(queue.clearFinished(),3); assert.ok(changed > 0);
  assert.equal(queue.tasks.length,3); assert.equal(queue.active.size,2);
  assert.equal(queue.tasks.find(row=>row.id===first).status,'running');
  assert.equal(queue.tasks.find(row=>row.id===second).status,'cancelling');
  assert.equal(queue.tasks.find(row=>row.id===waiting).status,'queued');
  assert.equal(jobs[0].cancelled,false); assert.equal(jobs[1].cancelled,true);
  jobs[0].resolve({}); await tick(); assert.equal(jobs.length,3);
  assert.equal(queue.tasks.find(row=>row.id===waiting).status,'running');
  queue.close(); for (const job of jobs) job.resolve({}); await tick();
});

test('clearing an empty or live-only history is a no-op and cannot start extra workers', () => {
  let changes=0, starts=0;
  const queue=new DownloadQueue(()=>{starts++;return{promise:new Promise(()=>{}),cancel(){}};},()=>changes++);
  assert.equal(queue.clearFinished(),0); assert.equal(changes,0);
  queue.add({url:'https://vimeo.com/1'},'live');const before=changes;
  assert.equal(queue.clearFinished(),0); assert.equal(changes,before); assert.equal(starts,1);
});

test('clearing also removes older terminal records outside the visible history limit', () => {
  const queue=new DownloadQueue(()=>{},()=>{});
  queue.tasks=Array.from({length:100},(_,i)=>({id:String(i),status:i%2?'completed':'failed'}));
  assert.equal(queue.list().length,60);assert.equal(queue.clearFinished(),100);assert.deepEqual(queue.list(),[]);
});

test('existing directories open successfully without treating an empty shell result as failure', async () => {
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'media-dl-history-'));let opened;
  try { await openFolder(folder,async value=>{opened=value;return '';},true); assert.equal(opened,folder); }
  finally { fs.rmdirSync(folder); }
});

test('missing, moved or non-directory targets never call the system opener', async () => {
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'media-dl-history-'));
  const file=path.join(folder,'file.txt');fs.writeFileSync(file,'test');let calls=0;
  try {
    for(const target of [undefined,'',path.join(folder,'gone'),file])
      await assert.rejects(openFolder(target,async()=>{calls++;return '';},true),/下载目录不存在.*删除或移动/);
    await assert.rejects(openFolder(path.join(folder,'gone'),async()=>{calls++;},false),/保存目录尚不存在/);
    assert.equal(calls,0);
  } finally { fs.unlinkSync(file);fs.rmdirSync(folder); }
});

test('resolved shell errors and rejected opens become visible safe messages', async () => {
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'media-dl-history-'));
  try {
    for(const opener of [async()=>'<unsafe OS diagnostic>',async()=>{throw new Error('secret internal diagnostic');}]) {
      await assert.rejects(openFolder(folder,opener,true),error=>/无法打开目录/.test(error.message)&&!error.message.includes('diagnostic'));
    }
  } finally { fs.rmdirSync(folder); }
});

test('access-denied filesystem errors give a permissions message without calling the opener', async t => {
  t.mock.method(fs,'statSync',()=>{throw Object.assign(new Error('private path'),{code:'EACCES'});});
  let calls=0;
  await assert.rejects(openFolder('restricted-folder',async()=>{calls++;},true),/无法访问目录.*访问权限/);
  assert.equal(calls,0);
});
