import json
import queue
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from provider_warmup import warm_provider, warmup_payloads


class WarmupTests(unittest.TestCase):
    def server(self, data=None, status=200):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps({'poToken': 'PRIVATE_TEST_TOKEN'} if data is None else data).encode())
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}', requests

    def test_matching_route_and_remote_host_contexts_without_cookies_or_video_binding(self):
        url, requests = self.server()
        self.assertTrue(warm_provider(url, 'http://127.0.0.1:7890', '203.0.113.2'))
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0][2], {'content_binding': 'media-dl-background-warmup', 'proxy': 'http://127.0.0.1:7890'})
        self.assertEqual(requests[1][2]['innertube_context'], {'client': {'remoteHost': '203.0.113.2'}})
        self.assertNotIn('Cookie', requests[0][1])
        self.assertEqual({row[0] for row in requests}, {'/get_pot'})

    def test_direct_loopback_transport_ignores_system_proxy(self):
        url, requests = self.server()
        with mock.patch.dict('os.environ', {'HTTP_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}):
            self.assertTrue(warm_provider(url))
        self.assertEqual(len(requests), 1)

    def test_invalid_empty_or_oversized_token_responses_are_not_success(self):
        for data in [{'poToken': ''}, {'poToken': 42}, [], {'poToken': 'x' * 65537}]:
            url, _ = self.server(data)
            self.assertFalse(warm_provider(url))

    def test_errors_timeout_and_http_failures_are_silent_optional_failures(self):
        url, _ = self.server(status=503)
        self.assertFalse(warm_provider(url))
        with mock.patch('urllib.request.OpenerDirector.open', side_effect=TimeoutError('PRIVATE_ERROR')):
            self.assertFalse(warm_provider(url))

    def test_rejects_external_service_and_invalid_routes_before_network(self):
        with mock.patch('urllib.request.OpenerDirector.open') as request:
            for url in ['http://example.org:123', 'http://127.0.0.1:0', 'http://127.0.0.1:65536', 'http://user@127.0.0.1:1', None]:
                self.assertFalse(warm_provider(url))
            for proxy in ['http://user:password@localhost:80', 'file:///tmp', 'http://localhost/a', 'http://localhost:0', 'http://localhost?secret=1']:
                self.assertFalse(warm_provider('http://127.0.0.1:1234', proxy))
            self.assertFalse(warm_provider('http://127.0.0.1:1234', remote_host='host.example'))
            request.assert_not_called()

    def test_cancelled_warmup_does_not_send_any_requests(self):
        cancel = threading.Event(); cancel.set()
        with mock.patch('urllib.request.OpenerDirector.open') as request:
            self.assertFalse(warm_provider('http://127.0.0.1:1234', cancel=cancel))
            request.assert_not_called()

    def test_ipv6_context_uses_a_normalized_address(self):
        rows = warmup_payloads(remote_host='2001:db8:0:0::1')
        self.assertEqual(rows[1]['innertube_context']['client']['remoteHost'], '2001:db8::1')

    def test_failed_warmup_stops_owned_node_before_releasing_foreground(self):
        import collector_worker
        cancel = threading.Event(); controls = queue.Queue(); controls.put({'command': 'warmup'})
        manager = mock.Mock(url='http://127.0.0.1:1234', is_running=True)
        manager.ensure_started.return_value = True
        rows = []
        def emit(kind, data):
            if kind == 'provider-warmed':
                self.assertGreaterEqual(manager.stop.call_count, 1)
            rows.append((kind, data))
        with mock.patch('pot_provider.PotProviderManager', return_value=manager), mock.patch('provider_warmup.warm_provider', return_value=False):
            collector_worker.run_provider(emit, cancel, controls)
        self.assertTrue(any(kind == 'provider-warmed' and not data['ok'] for kind, data in rows))

    def test_close_during_blocked_warmup_stops_owned_child_promptly(self):
        import collector_worker
        cancel = threading.Event(); controls = queue.Queue(); controls.put({'command': 'warmup'})
        manager = mock.Mock(url='http://127.0.0.1:1234', is_running=True)
        manager.ensure_started.return_value = True
        entered = threading.Event(); release = threading.Event(); rows = []
        def slow(*args):
            entered.set(); release.wait(3); return True
        try:
            with mock.patch('pot_provider.PotProviderManager', return_value=manager), mock.patch('provider_warmup.warm_provider', side_effect=slow):
                task = threading.Thread(target=collector_worker.run_provider, args=(lambda *row: rows.append(row), cancel, controls))
                task.start(); self.assertTrue(entered.wait(2)); cancel.set(); task.join(1)
                self.assertFalse(task.is_alive()); self.assertGreaterEqual(manager.stop.call_count, 1)
                self.assertFalse(any(row[0] == 'provider-warmed' for row in rows))
        finally:
            release.set()


if __name__ == '__main__':
    unittest.main()
