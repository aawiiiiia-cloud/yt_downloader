'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {createRequire}=require('node:module');
const {YouTubeProvider,warmupScript}=require('../youtube-provider.cjs');
const tick=()=>new Promise(resolve=>setImmediate(resolve));

function fixture(args=[]) {
  const file=path.resolve(__dirname,'../main.cjs'),localRequire=createRequire(file),module={exports:{}};
  const timers=[];
  vm.runInNewContext(fs.readFileSync(file,'utf8'),{
    require:name=>name==='electron'?{crashReporter:{start(){}},app:{setName(){},setPath(){},on(){},whenReady:()=>new Promise(()=>{}),
      requestSingleInstanceLock:()=>true}}:localRequire(name),
    module,__dirname:path.dirname(file),process:{...process,on(){},argv:['node','fixture',...args]},URL,Buffer,AbortController,
    setTimeout:fn=>{const timer={fn,unref(){}};timers.push(timer);return timer;},clearTimeout:timer=>{if(timer)timer.cleared=true;},
  },{filename:file});
  const {CollectorApp}=module.exports,calls=[];
  const tab={state:{site:'youtube',loading:false},view:{webContents:{mainFrame:{executeJavaScript:async script=>{
    assert.equal(script,warmupScript); return '203.0.113.1';
  }}}}};
  const app=Object.assign(Object.create(CollectorApp.prototype),{
    tabs:{active:tab},youtubeAuth:{key:'private-fingerprint',status:'unverified'},settings:{proxy:''},closing:false,
    youtubeProvider:{users:0,warmup:async options=>calls.push(options)},effectiveProxy:async()=> 'http://127.0.0.1:7890',
  });
  return {app,tab,calls,timers};
}
test('background minter prewarm reads only public route context after page and credentials are ready',async()=>{
  const {app,calls,timers}=fixture(); app.scheduleYouTubeWarmup();
  assert.equal(calls.length,0); await timers.at(-1).fn();
  assert.deepEqual({...calls[0]},{proxy:'http://127.0.0.1:7890',remoteHost:'203.0.113.1',credentialKey:'private-fingerprint'});
});
test('other sites, missing credentials, expired login and fixture sessions do not warm real tokens',async()=>{
  for(const mode of ['other-site','signed-out','expired','closing','--collector-smoke','--collector-live-check','--collector-persistence-check']) {
    const {app,calls,timers}=fixture(mode.startsWith('--')?[mode]:[]);
    if(mode==='other-site')app.tabs.active.state.site='bilibili';
    if(mode==='signed-out')app.youtubeAuth.key='';
    if(mode==='expired')app.youtubeAuth.status='expired';
    if(mode==='closing')app.closing=true;
    app.scheduleYouTubeWarmup(); assert.equal(timers.length,0,mode); assert.equal(calls.length,0);
  }
});
test('navigation, login or proxy changes while routing resolves discard stale prewarm',async()=>{
  for(const mode of ['navigation','credentials','proxy','closing']) {
    const {app,calls,timers}=fixture();let resolve;app.effectiveProxy=()=>new Promise(yes=>resolve=yes);
    app.scheduleYouTubeWarmup();const pending=timers.at(-1).fn();await tick();
    if(mode==='navigation')app.tabs.active={};
    if(mode==='credentials')app.youtubeAuth.key='changed';
    if(mode==='proxy')app.settings.proxy='http://127.0.0.1:1234';
    if(mode==='closing')app.closing=true;
    resolve('');await pending;assert.equal(calls.length,0,mode);
  }
});
test('real parsing reserves the provider through extraction and releases it on failure or cancellation',async()=>{
  for(const mode of ['success','failure','cancel']) {
    const {app}=fixture();const provider=app.youtubeProvider=new YouTubeProvider();let resolve,reject;
    provider.ensure=async()=> 'http://127.0.0.1:1234'; app.cookieSnapshot=async()=> 'fixture-cookie';
    app.credentials={remove(){}};app.track=handle=>handle; app.externalTasks=new WeakMap();
    app.runTask=()=>({promise:new Promise((yes,no)=>{resolve=yes;reject=no;}),cancel:()=>reject(Object.assign(new Error('cancel'),{cancelled:true}))});
    const task=app.withCookies({command:'inspect',url:'https://www.youtube.com/watch?v=abcdefghijk',settings:{}},()=>{});
    await tick();assert.equal(provider.users,1);
    assert.equal(await provider.warmup({credentialKey:'x'}),false);
    if(mode==='success'){resolve({ok:true});assert.equal((await task.promise).ok,true);}
    else {if(mode==='cancel')task.cancel();else reject(new Error('failed'));await assert.rejects(task.promise);}
    assert.equal(provider.users,0);provider.close();
  }
});
