'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { installTextContextMenu } = require('../text-context-menu.cjs');

function fixture() {
  const web = Object.assign(new EventEmitter(), { dead: false, isDestroyed() { return this.dead; } });
  const window = { dead: false, isDestroyed() { return this.dead; } }, menus = [], copied = [];
  const native = { clipboard: { writeText: text => copied.push(text) }, Menu: { buildFromTemplate(template) {
    const menu = { template, popup(options) { menu.options = options; }, closePopup(owner) { menu.closed = owner; } };
    menus.push(menu); return menu;
  } } };
  const dispose = installTextContextMenu(web, window, native);
  const select = params => web.emit('context-menu', {}, { editFlags: { canCopy: true }, ...params });
  return { web, window, native, menus, copied, dispose, select };
}
test('copy uses the exact right-click selection, including Unicode and line breaks', () => {
  const f = fixture(), selected = '  测试标题 🖼️\n[PO Token] 已取得\nhttps://example.org/?a=1&b=2  ';
  f.select({ selectionText: selected }); assert.equal(f.menus.length, 1);
  const menu = f.menus[0]; assert.equal(menu.options.window, f.window);
  assert.equal(menu.template[0].label, '复制'); assert.equal(menu.template[0].accelerator, 'CommandOrControl+C');
  menu.template[0].click(); assert.deepEqual(f.copied, [selected]); f.dispose();
});
test('left and right selections copy independently even after the other panel gains focus', () => {
  const left = fixture(), right = fixture();
  left.select({ selectionText: '网页的文字', frame: { url: 'https://frame.example' } });
  right.select({ selectionText: '任务日志\n第二行' });
  left.menus[0].template[0].click(); right.menus[0].template[0].click();
  assert.deepEqual(left.copied, ['网页的文字']); assert.deepEqual(right.copied, ['任务日志\n第二行']);
  left.dispose(); right.dispose();
});
test('unselected, noncopyable and password fields do not open a copy menu', () => {
  const f = fixture();
  for (const params of [{}, { selectionText: '' }, { selectionText: 123 },
    { selectionText: 'masked', inputFieldType: 'password' }, { selectionText: 'blocked', editFlags: { canCopy: false } }]) f.select(params);
  assert.equal(f.menus.length, 0); assert.deepEqual(f.copied, []); f.dispose();
});
test('editable input selection works without exposing clipboard IPC to the page', () => {
  const f = fixture(); f.select({ selectionText: 'selected address', isEditable: true, inputFieldType: 'plainText' });
  f.menus[0].template[0].click(); assert.deepEqual(f.copied, ['selected address']); f.dispose();
});
test('navigation closes a pending menu; repeat registration and disposal do not leak handlers', () => {
  const f = fixture(); assert.equal(installTextContextMenu(f.web, f.window, f.native), f.dispose);
  assert.equal(f.web.listenerCount('context-menu'), 1); f.select({ selectionText: 'before navigation' });
  f.web.emit('did-start-navigation'); assert.equal(f.menus[0].closed, f.window);
  f.dispose(); f.dispose(); assert.equal(f.web.listenerCount('context-menu'), 0);
  f.select({ selectionText: 'after dispose' }); assert.equal(f.menus.length, 1);
});
test('closing the source or owning window prevents late clipboard writes', () => {
  for (const target of ['web', 'window']) {
    const f = fixture(); f.select({ selectionText: 'old selection' }); f[target].dead = true;
    if (target === 'web') f.web.emit('destroyed');
    f.menus[0].template[0].click(); assert.deepEqual(f.copied, []); f.dispose();
  }
});
