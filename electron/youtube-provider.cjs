'use strict';
const { pythonTask } = require('./bridge.cjs');
const { isIP } = require('node:net');
const warmupScript = `(() => { try { return window.ytcfg?.get('INNERTUBE_CONTEXT')?.client?.remoteHost || ''; } catch { return ''; } })()`;

function waitWithSignal(promise, signal) {
  if (signal?.aborted) return Promise.resolve(null);
  if (!signal) return promise;
  return new Promise(resolve => {
    const abort = () => finish(null);
    const finish = value => { signal.removeEventListener('abort', abort); resolve(value); };
    signal.addEventListener('abort', abort, { once: true });
    promise.then(finish, () => finish(null));
  });
}

function providerUrl(value) {
  const match = typeof value === 'string' && value.match(/^http:\/\/127\.0\.0\.1:(\d{1,5})$/);
  return match && Number(match[1]) > 0 && Number(match[1]) <= 65535 ? value : null;
}

function providerTiming(row) {
  if (!row || !['validation', 'node-ready', 'service-ready', 'token', 'worker-ready'].includes(row.stage) ||
      typeof row.seconds !== 'number' || !Number.isFinite(row.seconds) || row.seconds < 0 || row.seconds > 3600) return null;
  const safe = { stage: row.stage, seconds: row.seconds };
  for (const key of ['cpuSeconds', 'nodeSeconds', 'importSeconds', 'prepareSeconds'])
    if (typeof row[key] === 'number' && Number.isFinite(row[key]) && row[key] >= 0 && row[key] <= 3600) safe[key] = row[key];
  if (Number.isInteger(row.status) && row.status >= 100 && row.status <= 599) safe.status = row.status;
  if (Number.isInteger(row.attempt) && row.attempt >= 1 && row.attempt <= 3) safe.attempt = row.attempt;
  if (typeof row.optimized === 'boolean') safe.optimized = row.optimized;
  return safe;
}

// The application owns this service. Cancelling one extraction must not stop it
// underneath another extraction or download.
class YouTubeProvider {
  constructor({ task = pythonTask, track = handle => handle, startupTimeout = 90000, onTiming = () => {} } = {}) {
    this.makeTask = task; this.track = track; this.startupTimeout = startupTimeout;
    this.instance = null; this.listeners = new Set(); this.closed = false;
    this.onTiming = onTiming;
    this.users = 0; this.warm = null; this.warmed = new Map(); this.cooldownUntil = 0;
  }
  reserve() {
    this.users++;
    let released = false;
    return () => { if (!released) { released = true; this.users--; } };
  }
  warmup({ proxy = '', remoteHost = '', credentialKey = '' } = {}) {
    if (this.closed || this.users || !credentialKey || this.warm || this.cooldownUntil > Date.now()) return this.warm?.promise || Promise.resolve(false);
    if (typeof remoteHost !== 'string' || (remoteHost && !isIP(remoteHost))) return Promise.resolve(false);
    const key = JSON.stringify([proxy, remoteHost, credentialKey]);
    if ((this.warmed.get(key) || 0) > Date.now()) return Promise.resolve(true);
    const warm = { key };
    warm.promise = new Promise(resolve => { warm.resolve = resolve; }); this.warm = warm;
    warm.timer = setTimeout(() => {
      // If the control pipe stalls, stop only our owned service before fallback.
      if (warm.instance) warm.instance.handle.cancel();
      else this.finishWarm(false);
    }, this.startupTimeout + 45000);
    warm.timer.unref?.();
    (async () => {
      const url = await this.ready();
      if (this.warm !== warm) return;
      if (!url || this.closed || this.users) return this.finishWarm(false);
      warm.instance = this.instance;
      if (!warm.instance.handle.send?.({ command: 'warmup', proxy, remoteHost })) this.finishWarm(false);
    })().catch(() => { if (this.warm === warm) this.finishWarm(false); });
    return warm.promise;
  }
  finishWarm(ok) {
    const warm = this.warm;
    if (!warm) return;
    this.warm = null;
    clearTimeout(warm.timer);
    if (!ok && warm.instance) this.cooldownUntil = Date.now() + 60_000;
    this.warmed.delete(warm.key);
    if (ok) this.warmed.set(warm.key, Date.now() + 10 * 60_000);
    while (this.warmed.size > 8) this.warmed.delete(this.warmed.keys().next().value);
    warm.resolve(ok);
  }
  start() {
    if (this.closed) return null;
    if (this.instance) return this.instance;
    this.warmed.clear();
    const instance = { url: null, logs: [] };
    instance.ready = new Promise(resolve => { instance.resolve = resolve; });
    this.instance = instance;
    const finish = () => {
      clearTimeout(instance.timer); instance.resolve(null);
      if (this.instance === instance) { this.instance = null; this.warmed.clear(); }
      if (this.warm?.instance === instance) this.finishWarm(false);
    };
    try {
      instance.handle = this.track(this.makeTask({ command: 'provider' }, (type, data) => {
        if (this.instance !== instance || this.closed) return;
        if (type === 'provider-ready') {
          instance.url = providerUrl(data?.url);
          clearTimeout(instance.timer); instance.resolve(instance.url);
        } else if (type === 'provider-warmed') {
          if (!this.warm || this.warm.instance !== instance) return;
          const ok = data?.ok === true;
          if (!ok) { instance.url = null; this.instance = null; }
          const seconds = data?.seconds;
          if (Number.isFinite(seconds) && seconds >= 0 && seconds <= 60) {
            try { this.onTiming({ stage: 'warmup', seconds, status: ok ? 200 : 503 }); } catch {}
          }
          this.finishWarm(ok);
        } else if (type === 'log') {
          if (typeof data !== 'string') return;
          if (!instance.url) instance.logs = [...instance.logs, data.slice(0, 1000)].slice(-12);
          for (const listener of this.listeners) { try { listener(type, data); } catch {} }
        } else if (type === 'provider-timing') {
          const row = providerTiming(data);
          if (row) { try { this.onTiming(row); } catch {} }
        }
      }));
      instance.handle.promise.then(finish, finish);
      if (!instance.url) {
        instance.timer = setTimeout(() => { instance.resolve(null); instance.handle.cancel(); }, this.startupTimeout);
        instance.timer.unref?.();
      }
    } catch { finish(); }
    return instance;
  }
  async ensure(onEvent = () => {}, signal) {
    if (this.warm) {
      try { onEvent('log', '[PO Token] 正在复用后台预热，请稍候…'); } catch {}
      await waitWithSignal(this.warm.promise, signal);
    }
    return this.ready(onEvent, signal);
  }
  async ready(onEvent = () => {}, signal) {
    if (this.closed || signal?.aborted) return null;
    this.listeners.add(onEvent);
    let abort;
    try {
      const existing = this.instance;
      const instance = existing || this.start();
      if (!instance) return null;
      if (instance.url) return instance.url;
      if (existing) for (const text of instance.logs) { try { onEvent('log', text); } catch {} }
      const aborted = new Promise(resolve => {
        abort = () => resolve(null);
        signal?.addEventListener('abort', abort, { once: true });
        if (signal?.aborted) abort();
      });
      return await Promise.race([instance.ready, aborted]);
    } finally {
      if (abort) signal?.removeEventListener('abort', abort);
      this.listeners.delete(onEvent);
    }
  }
  close() {
    this.closed = true;
    this.finishWarm(false); this.warmed.clear();
    if (this.instance) {
      clearTimeout(this.instance.timer); this.instance.resolve(null); this.instance.handle?.cancel();
    }
    this.listeners.clear();
  }
}
module.exports = { YouTubeProvider, providerUrl, providerTiming, warmupScript };
