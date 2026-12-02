'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {createRequire}=require('node:module');
const {YouTubeProvider}=require('../youtube-provider.cjs');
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
  const tab={state:{site:'youtube',loading:false},view:{webContents:{mainFrame:{executeJavaScript:()=>{
    throw new Error('Service-only prestart must not read remoteHost or page context');
  }}}}};
  const app=Object.assign(Object.create(CollectorApp.prototype),{
    tabs:{active:tab},youtubeAuth:{key:'private-fingerprint',status:'unverified'},settings:{proxy:''},closing:false,
    youtubeProvider:{users:0,prestart:async(...args)=>calls.push(args)},effectiveProxy:()=>{
      throw new Error('Service-only prestart must not resolve a network route');
    },
  });
  return {app,tab,calls,timers};
}
test('settled YouTube pages prestart only the local service without context or network',async()=>{
  const {app,calls,timers}=fixture();app.scheduleYouTubeWarmup();
  assert.equal(calls.length,0);await timers.at(-1).fn();assert.deepEqual(calls,[[]]);
});
test('other sites, missing credentials, expired login and fixture sessions do not prestart',async()=>{
  for(const mode of ['other-site','signed-out','expired','closing','--collector-smoke','--collector-live-check','--collector-persistence-check']) {
    const {app,calls,timers}=fixture(mode.startsWith('--')?[mode]:[]);
    if(mode==='other-site')app.tabs.active.state.site='bilibili';
    if(mode==='signed-out')app.youtubeAuth.key='';
    if(mode==='expired')app.youtubeAuth.status='expired';
    if(mode==='closing')app.closing=true;
    app.scheduleYouTubeWarmup();assert.equal(timers.length,0,mode);assert.equal(calls.length,0);
  }
});
test('stale navigation, login, closed tab or foreground work discard scheduled prestart',async()=>{
  for(const mode of ['navigation','same-tab-navigation','credentials','expired','closing','closed-tab','loading','foreground']) {
    const {app,tab,calls,timers}=fixture();app.scheduleYouTubeWarmup();
    if(mode==='navigation')app.tabs.active={};
    if(mode==='same-tab-navigation')tab.sequence=1;
    if(mode==='credentials')app.youtubeAuth.key='changed';
    if(mode==='expired')app.youtubeAuth.status='expired';
    if(mode==='closing')app.closing=true;
    if(mode==='closed-tab')tab.closed=true;
    if(mode==='loading')tab.state.loading=true;
    if(mode==='foreground')app.youtubeProvider.users=1;
    await timers.at(-1).fn();assert.equal(calls.length,0,mode);
  }
});
test('proxy changes do not require another token warmup or leak route details',async()=>{
  const {app,calls,timers}=fixture();app.scheduleYouTubeWarmup();app.settings.proxy='http://127.0.0.1:1234';
  await timers.at(-1).fn();assert.deepEqual(calls,[[]]);
});
test('prestart errors leave ordinary parsing available',async()=>{
  const {app,timers}=fixture();app.youtubeProvider.prestart=async()=>{throw new Error('fixture failure');};
  app.scheduleYouTubeWarmup();await assert.doesNotReject(timers.at(-1).fn());
});
test('real parsing reserves the provider and releases it on success, failure or cancellation',async()=>{
  for(const mode of ['success','failure','cancel']) {
    const {app}=fixture();const provider=app.youtubeProvider=new YouTubeProvider();let resolve,reject;
    provider.ensure=async()=> 'http://127.0.0.1:1234';app.cookieSnapshot=async()=> 'fixture-cookie';
    app.credentials={remove(){}};app.track=handle=>handle;app.externalTasks=new WeakMap();app.effectiveProxy=async()=>'';
    app.runTask=()=>({promise:new Promise((yes,no)=>{resolve=yes;reject=no;}),cancel:()=>reject(Object.assign(new Error('cancel'),{cancelled:true}))});
    const task=app.withCookies({command:'inspect',url:'https://www.youtube.com/watch?v=abcdefghijk',settings:{}},()=>{});
    await tick();assert.equal(provider.users,1);assert.equal(await provider.prestart(),false);
    if(mode==='success'){resolve({ok:true});assert.equal((await task.promise).ok,true);}
    else {if(mode==='cancel')task.cancel();else reject(new Error('failed'));await assert.rejects(task.promise);}
    assert.equal(provider.users,0);provider.close();
  }
});
