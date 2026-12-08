from __future__ import annotations

import io
import json
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import yt_dlp
from yt_dlp.networking import Request, Response
from yt_dlp.networking.common import RequestDirector
from yt_dlp.networking.exceptions import CertificateVerifyError, HTTPError, TransportError

from bilibili_media import BilibiliMediaFallback, BiliBiliBackupIE, media_url, prepare_player_info
from collector_core import Cancelled, Collector, browser_bilibili
from collector_errors import error_payload

PRIMARY = 'https://primary.bilivideo.com/audio?signature=private'
BACKUP = 'https://backup.bilivideo.com/audio?signature=private'
LAST = 'https://last.bilivideo.com/audio?signature=private'


def play_info():
    return {'dash': {'audio': [{'id': 30280, 'baseUrl': PRIMARY,
        'backupUrl': [BACKUP, LAST], 'mimeType': 'audio/mp4', 'codecs': 'mp4a.40.2'}]}}


class BackupTests(unittest.TestCase):
    def fallback(self, opener):
        self.logs, self.phases = [], []
        fallback = BilibiliMediaFallback(opener, lambda: None, self.logs.append, self.phases.append)
        fallback.register(prepare_player_info(play_info())[1])
        return fallback

    def test_certificate_failure_keeps_headers_range_and_same_quality(self):
        calls = []
        def opener(req):
            calls.append(req)
            if req.url != LAST:
                raise CertificateVerifyError('CERTIFICATE_VERIFY_FAILED')
            return Response(io.BytesIO(b'data'), req.url, {}, 206)
        fallback = self.fallback(opener)
        request = Request(PRIMARY, headers={'Range': 'bytes=12-', 'Referer': 'https://www.bilibili.com/'},
                          proxies={'all': 'http://127.0.0.1:7890'}, extensions={'timeout': 3})
        with fallback.open(request) as response:
            self.assertEqual(response.read(), b'data')
        self.assertEqual([req.url for req in calls], [PRIMARY, BACKUP, LAST])
        self.assertEqual(request.url, PRIMARY)
        for req in calls:
            self.assertEqual(req.headers, request.headers)
            self.assertEqual(req.extensions, request.extensions)
            self.assertEqual(req.proxies, request.proxies)
        self.assertNotIn('private', '\n'.join(self.logs))
        self.assertEqual(self.phases, ['audio'])
        with fallback.open(request):
            pass
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[-1].url, LAST)

    def test_all_certificates_invalid_stays_certificate_error_and_is_bounded(self):
        opener = mock.Mock(side_effect=CertificateVerifyError('certificate verify failed'))
        with self.assertRaises(CertificateVerifyError) as caught:
            self.fallback(opener).open(Request(PRIMARY))
        self.assertEqual(opener.call_count, 3)
        self.assertEqual(error_payload(caught.exception)['kind'], 'certificate')
        wrapped = TransportError(cause=ssl.SSLCertVerificationError('bad certificate'))
        self.assertEqual(error_payload(wrapped)['kind'], 'certificate')

    def test_rate_limits_range_rejection_and_programming_errors_do_not_switch(self):
        for error in [HTTPError(Response(io.BytesIO(), PRIMARY, {}, status)) for status in (416, 429)] + [ValueError('bug')]:
            opener = mock.Mock(side_effect=error)
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.fallback(opener).open(Request(PRIMARY))
            self.assertEqual(opener.call_count, 1)
            if isinstance(error, HTTPError):
                error.close()

    def test_other_requests_are_untouched(self):
        opener = mock.Mock(return_value=object())
        fallback = self.fallback(opener)
        for req in (Request('https://api.bilibili.com/x/player'), Request(PRIMARY, data=b'body'), Request(PRIMARY, method='POST')):
            self.assertIs(fallback.open(req), opener.return_value)
            self.assertIs(opener.call_args.args[0], req)
        self.assertFalse(self.phases)

    def test_cancellation_stops_before_the_next_backup(self):
        opener = mock.Mock(side_effect=CertificateVerifyError('bad certificate'))
        fallback = self.fallback(opener)
        checks = 0
        def cancel():
            nonlocal checks
            checks += 1
            if checks == 2:
                raise Cancelled('cancelled')
        fallback.check_cancel = cancel
        with self.assertRaises(Cancelled):
            fallback.open(Request(PRIMARY))
        self.assertEqual(opener.call_count, 1)

    def test_cancellation_closes_failed_or_successful_response(self):
        for failing in (True, False):
            with self.subTest(failing=failing):
                body = io.BytesIO(b'data')
                response = Response(body, PRIMARY, {}, 403 if failing else 200)
                opener = mock.Mock(side_effect=HTTPError(response)) if failing else mock.Mock(return_value=response)
                fallback = self.fallback(opener)
                fallback.check_cancel = mock.Mock(side_effect=[None, Cancelled('cancelled')])
                with self.assertRaises(Cancelled):
                    fallback.open(Request(PRIMARY))
                self.assertTrue(body.closed)
                self.assertEqual(opener.call_count, 1)

    def test_recovered_certificate_failure_cannot_hide_a_terminal_rate_limit(self):
        response = Response(io.BytesIO(), BACKUP, {}, 429)
        fallback = self.fallback(mock.Mock(side_effect=[CertificateVerifyError('bad certificate'), HTTPError(response)]))
        try:
            with self.assertRaises(HTTPError) as caught:
                fallback.open(Request(PRIMARY))
            payload = error_payload(caught.exception)
            self.assertEqual(payload['httpStatus'], 429)
            self.assertNotEqual(payload.get('kind'), 'certificate')
            self.assertNotIn('bad certificate', payload['message'])
        finally:
            response.close()

    def test_malformed_backup_lists_do_not_hide_valid_primary(self):
        for invalid in (123, {'url': BACKUP}):
            with self.subTest(invalid=invalid):
                data = play_info()
                data['dash']['audio'][0]['backupUrl'] = invalid
                self.assertEqual(prepare_player_info(data)[1], {PRIMARY: ((PRIMARY,), 'audio')})

    def test_validates_primary_and_every_backup_before_any_request(self):
        for unsafe in ('http://127.0.0.1/private', 'https://bilivideo.com.evil.invalid/a',
                       'https://user:pass@backup.bilivideo.com/a', 'https://backup.bilivideo.com:444/a', 'file:///a'):
            with self.subTest(url=unsafe):
                data = play_info()
                row = data['dash']['audio'][0]
                row['backupUrl'] = [unsafe, BACKUP]
                self.assertEqual(prepare_player_info(data)[1], {PRIMARY: ((PRIMARY, BACKUP), 'audio')})
                row.update(baseUrl=unsafe, backupUrl=[unsafe])
                with self.assertRaisesRegex(ValueError, '没有可用的媒体地址'):
                    browser_bilibili('https://www.bilibili.com/video/BVfixture',
                                     {'videoId': 'BVfixture', 'playInfo': data}, None)
        self.assertEqual(media_url('http://backup.bilivideo.com:80/a?q=1'), 'https://backup.bilivideo.com/a?q=1')

    def test_duplicate_backups_and_aliases_keep_one_format_and_do_not_probe(self):
        data = play_info()
        data['dash']['audio'][0]['backup_url'] = [BACKUP, PRIMARY, LAST]
        self.assertEqual(prepare_player_info(data)[1][PRIMARY][0], (PRIMARY, BACKUP, LAST))
        self.assertEqual([f['format_id'] for f in BiliBiliBackupIE().extract_formats(data)], ['30280'])

    def test_mcdn_port_only_skips_bad_addresses_in_each_track(self):
        blocked = 'https://node.mcdn.bilivideo.cn:8082'
        video = 'https://backup.bilivideo.cn/720p.m4s'
        other = 'https://backup.bilivideo.cn/1080p.m4s'
        data = {'dash': {'video': [
            {'id': 64, 'baseUrl': blocked + '/720p', 'backupUrl': [video], 'height': 720},
            {'id': 80, 'base_url': other, 'height': 1080},
            {'id': 16, 'baseUrl': blocked + '/360p'}], 'audio': [
            {'id': 30232, 'base_url': blocked + '/audio', 'backup_url': [BACKUP, LAST]}]}}
        ydl = mock.Mock()
        ydl._bilibili_media_fallback = self.fallback(mock.Mock())
        info = browser_bilibili('https://www.bilibili.com/video/BVfixture',
                                {'videoId': 'BVfixture', 'playInfo': data}, ydl)
        formats = {f['format_id']: f['url'] for f in info['formats']}
        self.assertEqual(formats, {'64': video, '80': other, '30232': BACKUP})
        self.assertEqual(ydl._bilibili_media_fallback.streams[BACKUP], ((BACKUP, LAST), 'audio'))
        self.assertEqual(data['dash']['video'][0]['baseUrl'], blocked + '/720p')
        ydl.urlopen.assert_not_called()

    def test_special_audio_tracks_use_their_own_backups(self):
        data = {'dash': {'dolby': {'audio': [{'id': 30250, 'backupUrl': BACKUP}]},
                         'flac': {'audio': {'id': 30251, 'backup_url': LAST}}}}
        self.assertEqual([(f['format_id'], f['url']) for f in BiliBiliBackupIE().extract_formats(data)],
                         [('30250', BACKUP), ('30251', LAST)])

    def test_durl_preserves_every_fragment_or_skips_the_whole_format(self):
        data = play_info()
        data['durl'] = [{'url': BACKUP}, {'url': 'https://node.mcdn.bilivideo.cn:8082/part2', 'backup_url': [LAST]}]
        formats = BiliBiliBackupIE().extract_formats(data)
        self.assertEqual([f['url'] for f in formats[-1]['fragments']], [BACKUP, LAST])
        del data['durl'][1]['backup_url']
        self.assertEqual([f['url'] for f in BiliBiliBackupIE().extract_formats(data)], [PRIMARY])
        self.assertEqual(set(prepare_player_info(data)[1]), {PRIMARY})


class DownloadIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = Path(sys.executable).parent.parent / 'ffmpeg'
        cls.ffmpeg = shutil.which('ffmpeg') or str(tools / 'ffmpeg.exe')
        cls.ffprobe = shutil.which('ffprobe') or str(tools / 'ffprobe.exe')
        if not Path(cls.ffmpeg).is_file() or not Path(cls.ffprobe).is_file():
            raise unittest.SkipTest('FFmpeg is required for the merge regression')
        cls.assets = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.assets.cleanup)
        root = Path(cls.assets.name)
        for name, arguments in [('video.mp4', ['-f', 'lavfi', '-i', 'color=c=red:s=256x144:r=10', '-an', '-c:v', 'libx264']),
                                ('audio.m4a', ['-f', 'lavfi', '-i', 'sine=frequency=440', '-vn', '-c:a', 'aac'])]:
            subprocess.run([cls.ffmpeg, '-hide_banner', '-loglevel', 'error', *arguments, '-t', '1', str(root / name)],
                           check=True, capture_output=True, timeout=20)
        cls.video = (root / 'video.mp4').read_bytes()
        cls.audio = (root / 'audio.m4a').read_bytes()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.requests, self.events = [], []
        self.ignore_range = False
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                owner.requests.append((self.path, self.headers.get('Range'), self.headers.get('Referer')))
                body = owner.audio if self.path == '/audio' else owner.video
                start = int(self.headers['Range'].split('=')[1].split('-')[0]) if self.headers.get('Range') and not owner.ignore_range else 0
                self.send_response(206 if start else 200)
                self.send_header('Content-Length', str(len(body) - start))
                if start:
                    self.send_header('Content-Range', f'bytes {start}-{len(body) - 1}/{len(body)}')
                self.end_headers()
                self.wfile.write(body[start:])
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        def cleanup():
            self.server.shutdown()
            self.server.server_close()
            thread.join(2)
        self.addCleanup(cleanup)

    def download(self, *, blocked_primaries=False):
        data = play_info()
        data['dash']['video'] = [{'id': 100029, 'baseUrl': 'https://video.bilivideo.com/100029.m4s',
            'mimeType': 'video/mp4', 'codecs': 'avc1', 'width': 256, 'height': 144, 'frameRate': '10'}]
        if blocked_primaries:
            video = data['dash']['video'][0]
            video.update(backupUrl=[video['baseUrl']], baseUrl='https://node.mcdn.bilivideo.cn:8082/video')
            data['dash']['audio'][0]['baseUrl'] = 'https://node.mcdn.bilivideo.cn:8082/audio'
        context = {'videoId': 'BVfixture', 'video': {'title': 'fixture', 'duration': 1}, 'playInfo': data}
        worker = Collector({'url': 'https://www.bilibili.com/video/BVfixture', 'context': context,
                            'formatId': '100029', 'settings': {'saveDir': str(self.folder)}},
                           lambda kind, data: self.events.append((kind, data)))
        options = worker.options(worker.request['url'])
        options.update(ffmpeg_location=str(Path(self.ffmpeg).parent), proxy='', socket_timeout=2)
        original_send = RequestDirector.send
        def send(director, req):
            if req.url in {PRIMARY, BACKUP}:
                self.requests.append(('certificate', req.headers.get('Range'), req.headers.get('Referer')))
                raise CertificateVerifyError('CERTIFICATE_VERIFY_FAILED: self-signed certificate')
            if '.bilivideo.com/' in req.url:
                routed = req.copy()
                routed.url = f'http://127.0.0.1:{self.server.server_port}/' + ('audio' if req.url == LAST else 'video')
                return original_send(director, routed)
            raise AssertionError('Unexpected external request')
        with mock.patch.object(worker, 'options', return_value=options), mock.patch.object(RequestDirector, 'send', send):
            result = worker.download()
        self.assertEqual(result['count'], 1)
        target = self.folder / 'fixture [BVfixture_p1].mp4'
        self.assertEqual(result['files'], [str(target.resolve())])
        result = subprocess.run([self.ffprobe, '-v', 'error', '-show_streams', '-of', 'json', str(target)],
                                check=True, capture_output=True, text=True, timeout=10)
        self.assertEqual({stream['codec_type'] for stream in json.loads(result.stdout)['streams']}, {'video', 'audio'})
        progress = [event for kind, event in self.events if kind == 'progress']
        self.assertTrue(all(event['percent'] is None or event['percent'] < 100 for event in progress))
        self.assertTrue(any(event['status'] == 'audio-connecting' for event in progress))
        self.assertTrue(any(event['status'] == 'processing' for event in progress))
        return progress

    def test_existing_video_is_reused_then_audio_backup_is_downloaded_and_merged(self):
        (self.folder / 'fixture [BVfixture_p1].f100029.mp4').write_bytes(self.video)
        progress = self.download()
        self.assertFalse(any(path == '/video' for path, *_ in self.requests))
        self.assertEqual([path for path, *_ in self.requests], ['certificate', 'certificate', '/audio'])
        self.assertTrue(any(event['status'] == 'video-finished' and event['percent'] == 47.5 for event in progress))

    def test_blocked_primaries_use_validated_backups_and_merge_with_audio(self):
        self.download(blocked_primaries=True)
        self.assertEqual([path for path, *_ in self.requests], ['/video', 'certificate', '/audio'])

    def test_audio_partial_resumes_through_backups_without_appending_wrong_bytes(self):
        (self.folder / 'fixture [BVfixture_p1].f30280.m4a.part').write_bytes(self.audio[:1024])
        self.download()
        requests = [(path, byte_range) for path, byte_range, _ in self.requests if path != '/video']
        self.assertEqual(requests, [('certificate', 'bytes=1024-'), ('certificate', 'bytes=1024-'), ('/audio', 'bytes=1024-')])
        self.assertTrue(all(referrer == 'https://www.bilibili.com/' for _, _, referrer in self.requests))

    def test_backup_ignoring_range_restarts_cleanly_instead_of_corrupting_output(self):
        self.ignore_range = True
        (self.folder / 'fixture [BVfixture_p1].f30280.m4a.part').write_bytes(self.audio[:1024])
        self.download()


if __name__ == '__main__':
    unittest.main()
