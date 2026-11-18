'use strict';
const installed = new WeakMap();

function installTextContextMenu(web, window, native = require('electron')) {
  if (installed.has(web)) return installed.get(web);
  let menu = null, disposed = false;
  const alive = () => !disposed && !web.isDestroyed() && !window.isDestroyed();
  const close = () => {
    const previous = menu; menu = null;
    if (previous) { try { previous.closePopup(window.isDestroyed() ? undefined : window); } catch {} }
  };
  const show = (_event, params) => {
    close();
    if (!alive() || typeof params?.selectionText !== 'string' || !params.selectionText.length ||
        params.editFlags?.canCopy === false || params.inputFieldType === 'password') return;
    // Capture the selection from the source frame. Native menu focus can move
    // between the browser view and the local panel before the user clicks Copy.
    const selected = params.selectionText;
    const current = native.Menu.buildFromTemplate([{
      id: 'copy-selection', label: '复制', accelerator: 'CommandOrControl+C',
      click() { if (alive()) native.clipboard.writeText(selected); },
    }]);
    menu = current;
    current.popup({ window, callback() { if (menu === current) menu = null; } });
  };
  const dispose = () => {
    if (disposed) return;
    disposed = true; close();
    web.removeListener('context-menu', show);
    web.removeListener('did-start-navigation', close);
    web.removeListener('destroyed', dispose);
    installed.delete(web);
  };
  web.on('context-menu', show);
  web.on('did-start-navigation', close);
  web.once('destroyed', dispose);
  installed.set(web, dispose);
  return dispose;
}
module.exports = { installTextContextMenu };
