'use strict';
const fs = require('node:fs');
const path = require('node:path');

function taskOutputFiles(task) {
  if (Array.isArray(task?.result?.files)) return task.result.files;
  // Older task records only retain the exact merged/extracted path in their logs.
  for (const line of [...(task?.logs || [])].reverse()) {
    if (typeof line !== 'string') continue;
    const match = line.match(/^\[Merger\] Merging formats into "(.+)"$/) ||
      line.match(/^\[ExtractAudio\] Destination: (.+)$/);
    if (match) return [match[1]];
  }
  return [];
}

async function openFolder(folder, openPath, task = false, { files = [], showItemInFolder } = {}) {
  const missing = task ? '下载目录不存在，可能已被删除或移动。' : '保存目录尚不存在，请先下载资源或重新选择保存位置。';
  if (typeof folder !== 'string' || !folder) throw new Error(missing);
  try {
    if (!fs.statSync(folder).isDirectory()) throw Object.assign(new Error(), { code: 'ENOTDIR' });
  } catch (error) {
    if (['ENOENT', 'ENOTDIR'].includes(error.code)) throw new Error(missing);
    throw new Error('无法访问目录，请检查磁盘连接或访问权限。');
  }
  try {
    if (task && typeof showItemInFolder === 'function') {
      for (const file of files) {
        if (typeof file !== 'string' || !path.isAbsolute(file)) continue;
        const relative = path.relative(folder, file);
        if (!relative || relative === '..' || relative.startsWith('..' + path.sep) || path.isAbsolute(relative)) continue;
        try {
          if (!fs.statSync(file).isFile()) continue;
        } catch (error) {
          if (['ENOENT', 'ENOTDIR'].includes(error.code)) continue;
          throw error;
        }
        await showItemInFolder(file);
        return;
      }
    }
    // Electron resolves with an error string when the OS cannot open a path.
    const error = await openPath(folder);
    if (error) throw new Error();
  } catch {
    throw new Error('无法打开目录，目录可能已被移动或没有访问权限。');
  }
}
module.exports = { openFolder, taskOutputFiles };
