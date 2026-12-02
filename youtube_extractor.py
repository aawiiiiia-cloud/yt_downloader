"""Keep YouTube extraction observable and reuse immutable public player scripts."""
from __future__ import annotations

import hashlib
import re
import time
from urllib.parse import urlparse

from yt_dlp.extractor.youtube import YoutubeIE
from yt_dlp.version import __version__ as YT_DLP_VERSION


PLAYER_CACHE = 'media-dl-youtube-player'
MAX_PLAYER_BYTES = 8 * 1024 * 1024


def player_cache_key(value):
    """Only immutable, public, versioned YouTube player URLs may cross tasks."""
    if not isinstance(value, str):
        return None
    try:
        url = urlparse(value)
        if (url.scheme != 'https' or url.hostname not in {'www.youtube.com', 'youtube.com'}
                or url.username or url.password or url.port not in {None, 443}
                or url.query or url.fragment or url.params
                or not re.fullmatch(
                    r'/s/player/[a-f0-9]{8,}/(?:(?:[^/]+/)*base\.js|'
                    r'tv-player-(ias|es6)\.vflset/tv-player-\1\.js)', url.path, re.I)):
            return None
    except ValueError:
        return None
    return hashlib.sha256((YT_DLP_VERSION + '\n' + value).encode()).hexdigest()


def player_digest(code):
    if (not isinstance(code, str) or not code or len(code) > MAX_PLAYER_BYTES
            or code.lstrip().startswith('<')):
        return None
    try:
        data = code.encode('utf-8')
    except UnicodeError:
        return None
    return hashlib.sha256(data).hexdigest() if len(data) <= MAX_PLAYER_BYTES else None


class LoggedYoutubeIE(YoutubeIE):
    @classmethod
    def ie_key(cls):
        return YoutubeIE.ie_key()

    def __init__(self, downloader):
        super().__init__(downloader)
        self._reported_po_tokens = set()

    def _load_player(self, video_id, player_url, fatal=True):
        key = player_cache_key(player_url)
        if not key or self._player_js_cache_key(player_url) in self._code_cache:
            return super()._load_player(video_id, player_url, fatal=fatal)
        started = time.perf_counter()
        cached = False
        try:
            entry = self.cache.load(PLAYER_CACHE, key)
            if (isinstance(entry, dict) and entry.get('version') == 1
                    and entry.get('url') == player_url and entry.get('sha256')
                    and entry['sha256'] == player_digest(entry.get('code'))):
                self._code_cache[self._player_js_cache_key(player_url)] = entry['code']
                cached = True
        except Exception:
            # An unavailable cache must never break ordinary network extraction.
            pass
        code = super()._load_player(video_id, player_url, fatal=fatal)
        if not cached and (digest := player_digest(code)):
            try:
                self.cache.store(PLAYER_CACHE, key, {'version': 1, 'url': player_url,
                    'sha256': digest, 'code': code})
            except Exception:
                pass
        origin = '本机缓存' if cached else '网络读取'
        self.to_screen(f'[解析耗时] 播放器脚本：{time.perf_counter() - started:.2f} 秒（{origin}）')
        return code

    def _real_extract(self, url):
        started = time.perf_counter()
        try:
            return super()._real_extract(url)
        finally:
            self.to_screen(f'[解析耗时] YouTube 提取流程总耗时：{time.perf_counter() - started:.2f} 秒')

    def fetch_po_token(self, *args, **kwargs):
        # Preserve upstream generation, validation, caching and failure handling.
        started = time.perf_counter()
        token = super().fetch_po_token(*args, **kwargs)
        if not isinstance(token, str) or not token.strip():
            return token

        client = kwargs.get('client', args[0] if args else 'web')
        if not isinstance(client, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', client):
            client = 'unknown'
        context = kwargs.get('context', args[1] if len(args) > 1 else 'gvs')
        context = getattr(context, 'value', context)
        purposes = {'player': '视频信息', 'gvs': '视频/音频下载', 'subs': '字幕'}
        if not isinstance(context, str) or context not in purposes:
            context = 'unknown'
        video_id = kwargs.get('video_id')
        key = (video_id if isinstance(video_id, str) else None, client, context)
        if key not in self._reported_po_tokens:
            purpose = purposes.get(context, '其他用途')
            # "Acquired" includes valid cache/config returns; it does not claim
            # a new token was minted or that YouTube will accept the download.
            self.to_screen(f'[PO Token] 已取得 · {purpose}（{context}）· {client}')
            self.to_screen(f'[解析耗时] Token {context} · {client}：{time.perf_counter() - started:.2f} 秒（含缓存查询）')
            self._reported_po_tokens.add(key)
        return token
