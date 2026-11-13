"""JSON-lines process bridge. One task per process, cancellation on stdin."""
from __future__ import annotations

import contextlib
import json
import queue
import sys
import threading
import time

_WORKER_STARTED = time.monotonic()
from collector_core import Cancelled, Collector, prepare_runtime, runtime_health
from collector_errors import error_payload
_IMPORT_SECONDS = time.monotonic() - _WORKER_STARTED


def run_provider(emit, cancel, controls=None):
    """Keep one owned provider alive until Electron closes its control pipe."""
    from pot_provider import PotProviderManager
    manager = PotProviderManager(timing=lambda row: emit('provider-timing', row))
    try:
        if not manager.ensure_started(lambda text: emit('log', text), cancel, timeout=80):
            emit('provider-ready', {'url': None})
            return {'stopped': True}
        emit('provider-ready', {'url': manager.url})
        while not cancel.wait(0.5):
            if not manager.is_running:
                raise RuntimeError('YouTube 辅助服务已停止，下次解析会重新启动')
            if controls is None:
                continue
            try:
                command = controls.get_nowait()
            except queue.Empty:
                continue
            from provider_warmup import warm_provider
            result, done = [], threading.Event()
            def warm():
                try:
                    result.append(warm_provider(manager.url, command.get('proxy', ''),
                                                command.get('remoteHost', ''), cancel))
                finally:
                    done.set()
            started = time.monotonic()
            threading.Thread(target=warm, daemon=True).start()
            # Stop our owned Node child before releasing a failed/timed-out warmup.
            # Otherwise it could keep generating in parallel with ordinary parsing.
            timed_out = False
            while not done.wait(0.1):
                if cancel.is_set() or time.monotonic() - started > 42:
                    timed_out = True
                    manager.stop()
                    if cancel.is_set():
                        return {'stopped': True}
                    break
            ok = not timed_out and done.is_set() and bool(result and result[0])
            if not ok:
                manager.stop()
            emit('provider-warmed', {'ok': ok, 'seconds': round(time.monotonic() - started, 4)})
            if not ok:
                return {'stopped': True}
        return {'stopped': True}
    finally:
        manager.stop()


def main() -> int:
    output = sys.stdout
    lock = threading.Lock()

    def emit(kind, data):
        with lock:
            output.write(json.dumps({"type": kind, "data": data}, ensure_ascii=False, default=str) + "\n")
            output.flush()

    cancel = threading.Event()
    controls = queue.Queue(maxsize=1)
    service = None
    try:
        request = json.loads(sys.stdin.readline(2_000_001))

        def read_control():
            for line in sys.stdin:
                try:
                    control = json.loads(line)
                    if control.get("command") == "cancel":
                        cancel.set()
                    elif request.get('command') == 'provider' and control.get('command') == 'warmup':
                        try:
                            controls.put_nowait(control)
                        except queue.Full:
                            pass
                except (ValueError, AttributeError):
                    pass
            if request.get('command') == 'provider':
                cancel.set()
        threading.Thread(target=read_control, daemon=True).start()
        # Third-party print() must not corrupt the structured stdout protocol.
        with contextlib.redirect_stdout(sys.stderr):
            if request.get("command") == "download":
                emit("log", "下载器已启动，正在准备运行环境…")
            preparation_started = time.monotonic()
            prepare_runtime()
            if request.get('command') == 'provider':
                emit('provider-timing', {'stage': 'worker-ready', 'seconds': round(time.monotonic() - _WORKER_STARTED, 4),
                    'importSeconds': round(_IMPORT_SECONDS, 4),
                    'prepareSeconds': round(time.monotonic() - preparation_started, 4)})
            if request.get("command") == "download":
                emit("log", "运行环境已就绪，开始处理下载任务")
            command = request.get("command")
            if command == "health":
                result = runtime_health()
            elif command == 'provider':
                result = run_provider(emit, cancel, controls)
            elif command == "login":
                from edge_login import run_login, SITE_CONFIGS
                from pathlib import Path
                site = request["site"]
                if site not in SITE_CONFIGS:
                    raise ValueError("不支持该站点登录")
                result = run_login(
                    Path(request["cookieFile"]), site=site, progress=lambda text: emit("log", text),
                    cancel_event=cancel, proxy=request.get("proxy") or "", verify=(site == "youtube"),
                )
                result = {"site": site, "cookieFile": str(result)}
            else:
                service = Collector(request, emit, cancel)
                if command not in {"inspect", "download"}:
                    raise ValueError("未知采集任务")
                result = service.inspect() if command == "inspect" else service.download()
            if cancel.is_set():
                raise Cancelled("操作已取消")
            emit("result", result)
        return 0
    except Exception as exc:
        cancelled = cancel.is_set() or isinstance(exc, Cancelled)
        emit('cancelled' if cancelled else 'error', str(exc) if cancelled else error_payload(exc))
        return 1
    finally:
        if service is not None:
            service.close()


if __name__ == "__main__":
    raise SystemExit(main())
