import shutil
import subprocess
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from yt_dlp import YoutubeDL
from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
from yt_dlp.utils import DownloadError, ExtractorError

from collector_core import Collector
from xhs_video import download_video, media_snapshot, tracks


class SnapshotTests(unittest.TestCase):
    note = '0123456789abcdef01234567'
    url = f'https://www.xiaohongshu.com/explore/{note}'
    row = {'format_id': '0', 'url': 'https://video.xhscdn.com/file', 'ext': 'm4s', 'height': 720}

    def test_receipt_is_note_scoped_and_only_keeps_direct_media(self):
        info = {'id': self.note, 'title': 'clip', 'http_headers': {'Authorization': 'private'}, 'formats': [
            {**self.row, 'http_headers': {'Cookie': 'private'}, 'cookies': 'private'},
            *({**self.row, **bad} for bad in ({'url': 'https://video.xhscdn.com.example/file'},
                {'url': 'https://user@video.xhscdn.com/file'}, {'url': 'https://video.xhscdn.com:8443/file'},
                {'has_drm': True}, {'protocol': 'm3u8_native'}, {'ext': 'html'}))]}
        self.assertEqual(media_snapshot(info, self.url), {'id': self.note, 'title': 'clip', 'formats': [self.row]})
        self.assertIsNone(media_snapshot(info, self.url.replace(self.note, 'a' * 24)))
        self.assertIsNone(media_snapshot({**info, 'subtitles': {'en': [{}]}}, self.url))

    def test_only_expired_receipt_is_refreshed_once(self):
        receipt = {'id': self.note, 'title': 'clip', 'formats': [self.row]}
        for status in (403, 410, 500):
            with self.subTest(status=status):
                cause = HTTPError(self.row['url'], status, 'failed', {}, None)
                error = DownloadError('failed', exc_info=(type(cause), cause, None))
                c = Mock(request={'xhsMedia': receipt, 'xhsQuality': {'height': 720}}, output_files=['stale'])
                with patch('xhs_video._finish_video', side_effect=[error, error]) as finish, self.assertRaises(DownloadError):
                    download_video(c, self.url, None, {}, '0')
                self.assertEqual([call.args[-1] for call in finish.call_args_list], [receipt] if status == 500 else [receipt, None])
                self.assertTrue(all(call.args[-2] == '0' for call in finish.call_args_list))
                self.assertEqual(c.output_files, ['stale'] if status == 500 else [])


class XhsVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe')):
            raise unittest.SkipTest('requires ffmpeg and ffprobe')
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=cls.root))
        cls.base = f'http://127.0.0.1:{server.server_port}/'
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        for name, size, sound in [('high.m4s', 160, False), ('muxed.mp4', 96, True),
                                  ('muxed.m4s', 96, True), ('audio.m4a', 0, True)]:
            cmd = ['ffmpeg', '-v', 'error']
            if size:
                cmd += ['-f', 'lavfi', '-i', f'color=size={size}x90:rate=10']
            if sound:
                cmd += ['-f', 'lavfi', '-i', 'sine=f=440', '-c:a', 'aac']
            if size:
                cmd += ['-c:v', 'mpeg4']
            cmd += ['-t', '1', '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', str(cls.root / name)]
            subprocess.run(cmd, check=True, capture_output=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def fmt(self, name, fid, width=160, **kw):
        return {'url': self.base + name, 'format_id': fid, 'width': width,
                'height': 90, 'vcodec': 'h264', **kw}

    def run_task(self, formats, *, selected='', public=None, quality=None):
        note_url = 'https://www.xiaohongshu.com/explore/123abc'
        c = Collector({'kind': 'video', 'url': note_url, 'formatId': selected, 'xhsQuality': quality,
                       'settings': {'saveDir': str(self.folder)}}, lambda *_: None)
        opts = {**c.options(note_url), 'proxy': ''}
        if public:
            opts['http_headers'] = {'User-Agent': 'fixture'}

        def extract(ydl, url, download=True):
            self.assertEqual(url, note_url)
            rows = formats if download or public is None else public
            return ydl.process_ie_result({'id': '123abc', 'title': 'clip', 'extractor': 'fixture',
                                          'extractor_key': 'fixture', 'formats': [dict(f) for f in rows]}, download)

        with patch.object(c, 'options', return_value=opts), patch.object(YoutubeDL, 'extract_info', extract):
            return Path(c.download()['files'][0])

    def assert_av(self, path, width):
        self.assertEqual(path.suffix, '.mp4')
        self.assertEqual(path.parent, self.folder)
        with YoutubeDL({'quiet': True}) as ydl:
            probe = FFmpegPostProcessor(ydl)
            self.assertEqual(tracks(probe, path), {'audio', 'video'})
            rows = probe.get_metadata_object(str(path))['streams']
            self.assertEqual(next(s for s in rows if s['codec_type'] == 'video')['width'], width)

    def test_best_keeps_high_res_and_borrows_muxed_audio(self):
        rows = [self.fmt('muxed.mp4', '1', 96, acodec='aac'), self.fmt('high.m4s', '5', acodec='aac')]
        legacy = self.folder / 'clip [123abc].m4s'
        legacy.write_bytes(b'original file')
        self.assert_av(self.run_task(rows), 160)
        self.assertEqual(legacy.read_bytes(), b'original file')
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_only_video_is_not_published(self):
        with self.assertRaisesRegex(ValueError, '音轨'):
            self.run_task([self.fmt('high.m4s', '5')])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_public_fallback_for_selected_quality_with_separate_audio(self):
        self.assert_av(self.run_task([self.fmt('high.m4s', '5')], selected='5', public=[
            self.fmt('audio.m4a', 'a', 0, vcodec='none', acodec='aac')]), 160)

    def test_renumbered_quality_uses_matching_dimensions_and_rate(self):
        quality = {'width': 96, 'height': 90, 'fps': 10}
        rows = [self.fmt('muxed.mp4', '2', 96, fps=10), self.fmt('high.m4s', '0', fps=10)]
        self.assert_av(self.run_task(rows, selected='0', quality=quality), 96)

    def test_missing_selected_frame_rate_does_not_publish_other_quality(self):
        with self.assertRaisesRegex(ExtractorError, 'Requested format'):
            self.run_task([self.fmt('muxed.mp4', '0', 96, fps=10)], selected='0',
                          quality={'width': 96, 'height': 90, 'fps': 60})
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_expired_media_url_refreshes_and_downloads_the_same_quality(self):
        note, url = SnapshotTests.note, SnapshotTests.url
        expired = 'https://video.xhscdn.com/expired.mp4'
        quality = {'width': 96, 'height': 90, 'fps': 10}
        receipt = {'id': note, 'title': 'clip', 'formats': [
            {**quality, 'url': expired, 'format_id': '0', 'ext': 'mp4', 'vcodec': 'h264', 'acodec': 'aac'}]}
        c = Collector({'kind': 'video', 'url': url, 'formatId': '0', 'xhsQuality': quality,
                       'xhsMedia': receipt, 'settings': {'saveDir': str(self.folder)}}, lambda *_: None)
        opts = {**c.options(url), 'proxy': '', 'retries': 0}
        requests, refreshes = [], []
        urlopen = YoutubeDL.urlopen

        def open_fixture(ydl, req):
            if req.url == expired:
                requests.append(req.url)
                req = req.copy()
                req.update(url=self.base + 'missing.mp4')
            return urlopen(ydl, req)

        def refresh(ydl, page, download=True):
            refreshes.append(page)
            return ydl.process_ie_result({'id': note, 'title': 'clip', 'extractor': 'fixture',
                'extractor_key': 'fixture', 'formats': [self.fmt('high.m4s', '0', fps=10),
                self.fmt('muxed.mp4', '2', 96, fps=10, acodec='aac')]}, download)

        with patch.object(c, 'options', return_value=opts), patch.object(YoutubeDL, 'urlopen', open_fixture), \
                patch.object(YoutubeDL, 'extract_info', refresh):
            self.assert_av(Path(c.download()['files'][0]), 96)
        self.assertEqual(requests, [expired])
        self.assertEqual(refreshes, [url])
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_muxed_inputs_and_conflicting_existing_mp4(self):
        legacy = self.folder / 'clip [123abc].mp4'
        legacy.write_bytes(b'original file')
        for name in ('muxed.m4s', 'muxed.mp4'):
            with self.subTest(name=name):
                self.assert_av(self.run_task([self.fmt(name, '7', 96)]), 96)
        self.assertEqual(legacy.read_bytes(), b'original file')
