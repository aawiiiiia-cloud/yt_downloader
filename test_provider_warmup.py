"""Service-only prestart regressions; no tokens, cookies or external network."""
import io
import threading
import unittest
from unittest import mock

import collector_worker


class ServicePrestartTests(unittest.TestCase):
    def manager(self):
        manager = mock.Mock(url='http://127.0.0.1:1234', is_running=True)
        manager.ensure_started.return_value = True
        return manager

    def test_ready_service_only_waits_for_close_and_never_requests_tokens(self):
        manager, cancel, rows = self.manager(), mock.Mock(), []
        cancel.wait.side_effect = [False, False, True]
        with mock.patch('pot_provider.PotProviderManager', return_value=manager), \
                mock.patch('urllib.request.OpenerDirector.open') as request:
            self.assertEqual(collector_worker.run_provider(lambda *row: rows.append(row), cancel), {'stopped': True})
        self.assertEqual(rows, [('provider-ready', {'url': manager.url})])
        request.assert_not_called()
        manager.stop.assert_called_once()

    def test_failed_startup_releases_callers_and_stops_only_owned_service(self):
        manager, rows = self.manager(), []
        manager.ensure_started.return_value = False
        with mock.patch('pot_provider.PotProviderManager', return_value=manager):
            collector_worker.run_provider(lambda *row: rows.append(row), threading.Event())
        self.assertEqual(rows, [('provider-ready', {'url': None})])
        manager.stop.assert_called_once()

    def test_exited_service_is_reported_and_cleaned_up(self):
        manager, cancel = self.manager(), mock.Mock()
        cancel.wait.return_value = False
        manager.is_running = False
        with mock.patch('pot_provider.PotProviderManager', return_value=manager):
            with self.assertRaises(RuntimeError):
                collector_worker.run_provider(lambda *row: None, cancel)
        manager.stop.assert_called_once()

    def test_cancel_after_readiness_closes_owned_service_promptly(self):
        manager, cancel = self.manager(), threading.Event()
        def emit(kind, data):
            if kind == 'provider-ready':
                cancel.set()
        with mock.patch('pot_provider.PotProviderManager', return_value=manager):
            self.assertEqual(collector_worker.run_provider(emit, cancel), {'stopped': True})
        manager.stop.assert_called_once()

    def test_startup_exception_always_cleans_up_owned_service(self):
        manager = self.manager()
        manager.ensure_started.side_effect = RuntimeError('fixture startup failure')
        with mock.patch('pot_provider.PotProviderManager', return_value=manager):
            with self.assertRaises(RuntimeError):
                collector_worker.run_provider(lambda *row: None, threading.Event())
        manager.stop.assert_called_once()

    def test_legacy_warmup_controls_are_ignored_without_network_or_extra_worker(self):
        output = io.StringIO()
        inputs = io.StringIO('{"command":"provider"}\n{"command":"warmup","remoteHost":"203.0.113.2"}\n{"command":"cancel"}\n')
        with mock.patch.object(collector_worker.sys, 'stdin', inputs), \
                mock.patch.object(collector_worker.sys, 'stdout', output), \
                mock.patch.object(collector_worker, 'prepare_runtime'), \
                mock.patch.object(collector_worker, 'run_provider', return_value={'stopped': True}) as provider, \
                mock.patch('urllib.request.OpenerDirector.open') as request:
            collector_worker.main()
        self.assertEqual(len(provider.call_args.args), 2)
        request.assert_not_called()
        self.assertNotIn('provider-warmed', output.getvalue())


if __name__ == '__main__':
    unittest.main()
