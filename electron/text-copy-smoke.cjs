'use strict';
const { Menu, clipboard } = require('electron');

async function run(collector, check, until) {
  const build = Menu.buildFromTemplate, write = clipboard.writeText;
  const menus = [], copied = [], web = collector.browser.webContents, ui = collector.window.webContents;
  // Exercise actual renderer selection and native right-click events, but keep
  // clipboard writes in this fixture so the user's clipboard stays untouched.
  Menu.buildFromTemplate = function (template) {
    const menu = build.call(this, template);
    menu.popup = options => menus.push({ menu, options });
    return menu;
  };
  clipboard.writeText = text => copied.push(text);
  const select = (editable, right, text) => `(() => {
    document.getElementById('collector-copy-fixture')?.remove();
    const element = document.createElement(${JSON.stringify(editable ? 'textarea' : 'div')});
    element.id = 'collector-copy-fixture';
    element.style.cssText = 'position:fixed;${right ? 'right:25px' : 'left:25px'};top:180px;z-index:2147483647;width:260px;height:80px;white-space:pre-wrap;background:white;color:black;font-size:14px';
    const text = ${JSON.stringify(text)};
    if (${editable}) element.value = text; else element.textContent = text;
    document.body.append(element);
    let bounds;
    if (${editable}) { element.focus(); element.select(); bounds = element.getBoundingClientRect(); }
    else { const range = document.createRange(); range.selectNodeContents(element);
      getSelection().removeAllRanges(); getSelection().addRange(range); bounds = range.getClientRects()[0]; }
    return {x: Math.round(bounds.left + Math.min(bounds.width / 2, 30)), y: Math.round(bounds.top + 8)};
  })()`;
  try {
    for (const [source, right, editable, label] of [[web, false, false, 'browser text'], [ui, true, false, 'panel text'],
      [web, false, true, 'browser input'], [ui, true, true, 'panel input']]) {
      const text = `右键复制 · ${label} 🖼️\n第二行：原样保留`;
      source.focus();
      const point = await source.executeJavaScript(select(editable, right, text));
      const count = menus.length;
      source.sendInputEvent({ type: 'mouseDown', button: 'right', clickCount: 1, ...point });
      source.sendInputEvent({ type: 'mouseUp', button: 'right', clickCount: 1, ...point });
      await until(() => menus.length > count, label + ' right-click menu did not appear');
      const opened = menus.at(-1), item = opened.menu.getMenuItemById('copy-selection');
      check(label + ' native right click exposes Copy in the owning window',
        item?.label === '复制' && opened.options.window === collector.window);
      // A native menu may change focus. Copy must still use its source selection.
      (source === web ? ui : web).focus();
      await source.executeJavaScript("getSelection().removeAllRanges();document.activeElement?.blur()");
      item.click();
      check(label + ' copies the original Unicode and multiline selection after focus changes', copied.at(-1) === text);
      await source.executeJavaScript("document.getElementById('collector-copy-fixture')?.remove();getSelection().removeAllRanges()");
    }
  } finally {
    Menu.buildFromTemplate = build; clipboard.writeText = write;
    for (const source of [web, ui]) if (!source.isDestroyed())
      await source.executeJavaScript("document.getElementById('collector-copy-fixture')?.remove();getSelection().removeAllRanges()").catch(() => {});
  }
}
module.exports = { run };
