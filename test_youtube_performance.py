from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from unittest import mock

import yt_dlp
from yt_dlp.extractor.youtube import YoutubeIE
from yt_dlp.extractor.youtube._base import _PoTokenContext

from youtube_extractor import LoggedYoutubeIE, PLAYER_CACHE, MAX_PLAYER_BYTES, player_cache_key


PLAYER = 'https://www.youtube.com/s/player/fad7e4e9/player_ias.vflset/en_US/base.js'
CODE = 'var publicPlayerVersion = "fixture";'
TV_PLAYERS = [f'https://www.youtube.com/s/player/e7620c75/tv-player-{variant}.vflset/tv-player-{variant}.js'
              for variant in ['ias', 'es6']]


class YouTubePerformanceTests(unittest.TestCase):
    @contextmanager
    def extractor(self, cache):
        events = []
        logger = mock.Mock()
        logger.debug.side_effect = events.append
        with yt_dlp.YoutubeDL({'quiet': True, 'logger': logger, 'cachedir': cache}, auto_init=False) as ydl:
            yield LoggedYoutubeIE(ydl), events

    def test_public_player_survives_a_new_downloader_without_another_request(self):
        with tempfile.TemporaryDirectory() as root:
            with self.extractor(root) as (ie, events), mock.patch.object(ie, '_download_webpage', return_value=CODE) as fetch:
                self.assertEqual(ie._load_player('abcdefghijk', PLAYER), CODE)
                fetch.assert_called_once()
                self.assertEqual(ie._load_player('abcdefghijk', PLAYER), CODE)
                fetch.assert_called_once()
                self.assertTrue(any('网络读取' in line for line in events))
            with self.extractor(root) as (ie, events), mock.patch.object(ie, '_download_webpage') as fetch:
                self.assertEqual(ie._load_player('other-video', PLAYER), CODE)
                fetch.assert_not_called()
                self.assertTrue(any('本机缓存' in line for line in events))

    def test_current_upstream_default_player_url_is_cacheable(self):
        with self.extractor(False) as (ie, _):
            self.assertIsNotNone(player_cache_key(ie._construct_player_url(player_id='e7620c75')))

    def test_tv_player_scripts_survive_a_new_downloader_without_another_request(self):
        for player in TV_PLAYERS:
            with self.subTest(player=player), tempfile.TemporaryDirectory() as root:
                with self.extractor(root) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=CODE) as fetch:
                    self.assertIsNotNone(player_cache_key(player))
                    self.assertEqual(ie._load_player('video', player), CODE)
                    fetch.assert_called_once()
                with self.extractor(root) as (ie, _), mock.patch.object(ie, '_download_webpage') as fetch:
                    self.assertEqual(ie._load_player('other-video', player), CODE)
                    fetch.assert_not_called()

    def test_tv_script_variants_are_separate_and_unrecognized_paths_are_not_cached(self):
        self.assertNotEqual(player_cache_key(TV_PLAYERS[0]), player_cache_key(TV_PLAYERS[1]))
        for player in [TV_PLAYERS[0] + '?signature=secret', TV_PLAYERS[0] + '#fragment',
                       TV_PLAYERS[0].replace('tv-player-ias.js', 'tv-player-es6.js'),
                       TV_PLAYERS[0].replace('tv-player-ias', 'tv-player-unknown'),
                       TV_PLAYERS[0].replace('www.youtube.com', 'untrusted.invalid')]:
            self.assertIsNone(player_cache_key(player))
            with self.extractor(False) as (ie, _), mock.patch.object(YoutubeIE, '_load_player', return_value=CODE):
                with mock.patch.object(ie.cache, 'load') as load, mock.patch.object(ie.cache, 'store') as store:
                    self.assertEqual(ie._load_player('video', player), CODE)
                    load.assert_not_called()
                    store.assert_not_called()

    def test_player_versions_and_locales_have_independent_cache_entries(self):
        with tempfile.TemporaryDirectory() as root:
            with self.extractor(root) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=CODE):
                ie._load_player('video', PLAYER)
            for other in [PLAYER.replace('fad7e4e9', '12345678'), PLAYER.replace('en_US', 'zh_CN')]:
                with self.extractor(root) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value='new code') as fetch:
                    self.assertEqual(ie._load_player('video', other), 'new code')
                    fetch.assert_called_once()

    def test_changed_corrupt_or_oversized_cache_falls_back_to_the_network(self):
        for change in [{'sha256': 'bad'}, {'url': PLAYER + '?private=forbidden'},
                       {'code': ''}, {'code': 42}, {'code': '\ud800'},
                       {'code': 'a' * (MAX_PLAYER_BYTES + 1)}, {'code': '<html>temporary block</html>'}, {'version': 2}]:
            with self.subTest(change=list(change)):
                with self.extractor(False) as (ie, _):
                    entry = {'version': 1, 'url': PLAYER, 'code': CODE,
                             'sha256': hashlib.sha256(CODE.encode()).hexdigest(), **change}
                    if isinstance(change.get('code'), str):
                        try: entry['sha256'] = hashlib.sha256(change['code'].encode()).hexdigest()
                        except UnicodeError: pass
                    with (mock.patch.object(ie.cache, 'load', return_value=entry),
                          mock.patch.object(ie, '_download_webpage', return_value=CODE) as fetch):
                        self.assertEqual(ie._load_player('video', PLAYER), CODE)
                        fetch.assert_called_once()

    def test_unversioned_signed_or_foreign_urls_never_read_or_write_shared_cache(self):
        for url in [PLAYER.replace('https:', 'http:'), PLAYER + '?signature=secret',
                    PLAYER + '#fragment', PLAYER.replace('www.youtube.com', 'youtube.com.evil.invalid'),
                    PLAYER.replace('www.youtube.com', 'user:secret@www.youtube.com'),
                    PLAYER.replace('www.youtube.com', 'www.youtube.com:8443'),
                    PLAYER.replace('/s/player/fad7e4e9/', '/player/'),
                    PLAYER.replace('base.js', 'other.js')]:
            self.assertIsNone(player_cache_key(url))
            with self.extractor(False) as (ie, _), mock.patch.object(YoutubeIE, '_load_player', return_value=CODE) as upstream:
                with mock.patch.object(ie.cache, 'load') as load, mock.patch.object(ie.cache, 'store') as store:
                    self.assertEqual(ie._load_player('video', url), CODE)
                    load.assert_not_called(); store.assert_not_called(); upstream.assert_called_once()

    def test_cache_disabled_preserves_normal_network_behavior_between_tasks(self):
        for _ in range(2):
            with self.extractor(False) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=CODE) as fetch:
                self.assertEqual(ie._load_player('video', PLAYER), CODE)
                fetch.assert_called_once()

    def test_cache_io_failure_and_nonfatal_network_failure_preserve_upstream_behavior(self):
        with self.extractor(False) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=CODE) as fetch:
            with (mock.patch.object(ie.cache, 'load', side_effect=OSError('denied')),
                  mock.patch.object(ie.cache, 'store', side_effect=OSError('full'))):
                self.assertEqual(ie._load_player('video', PLAYER), CODE)
                fetch.assert_called_once()
        with self.extractor(False) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=None):
            with mock.patch.object(ie.cache, 'store') as store:
                self.assertIsNone(ie._load_player('video', PLAYER, fatal=False)); store.assert_not_called()

    def test_only_public_script_data_is_persisted_without_credentials_or_tokens(self):
        with tempfile.TemporaryDirectory() as root:
            with self.extractor(root) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=CODE):
                ie._load_player('private-video-id', PLAYER)
            files = list(Path(root).rglob('*.json'))
            self.assertEqual(len(files), 1)
            serialized = files[0].read_text(encoding='utf-8')
            self.assertNotIn('private-video-id', serialized)
            self.assertEqual(set(json.loads(serialized)['data']), {'version', 'url', 'sha256', 'code'})

    def test_html_and_oversized_responses_are_not_cached(self):
        for body in ['<!doctype html><html>temporary error</html>', 'x' * (MAX_PLAYER_BYTES + 1)]:
            with self.extractor(False) as (ie, _), mock.patch.object(ie, '_download_webpage', return_value=body):
                with mock.patch.object(ie.cache, 'store') as store:
                    self.assertEqual(ie._load_player('video', PLAYER), body)
                    store.assert_not_called()

    def test_token_timing_preserves_success_text_and_does_not_print_token(self):
        with self.extractor(False) as (ie, events), mock.patch.object(YoutubeIE, 'fetch_po_token', return_value='secret-token'):
            with mock.patch('youtube_extractor.time.perf_counter', side_effect=[10.0, 12.25]):
                self.assertEqual(ie.fetch_po_token(client='web', context=_PoTokenContext.GVS), 'secret-token')
            text = '\n'.join(events)
            self.assertIn('[PO Token] 已取得 · 视频/音频下载（gvs）· web', text)
            self.assertIn('2.25 秒', text)
            self.assertNotIn('secret-token', text)

    def test_total_timing_preserves_return_and_failure(self):
        with self.extractor(False) as (ie, events):
            with mock.patch.object(YoutubeIE, '_real_extract', return_value={'formats': ['unchanged']}):
                self.assertEqual(ie._real_extract('fixture'), {'formats': ['unchanged']})
            with mock.patch.object(YoutubeIE, '_real_extract', side_effect=RuntimeError('fixture failure')):
                with self.assertRaisesRegex(RuntimeError, 'fixture failure'): ie._real_extract('fixture')
            self.assertEqual(sum('提取流程总耗时' in line for line in events), 2)


if __name__ == '__main__':
    unittest.main()
