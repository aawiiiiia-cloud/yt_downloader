"""Task-local retries for the exact media backups supplied by Bilibili."""
from __future__ import annotations

from urllib.parse import urlparse

from yt_dlp.extractor.bilibili import BiliBiliIE
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import CertificateVerifyError, HTTPError, TransportError


def media_url(value):
    parsed = urlparse(str(value or ''))
    host = (parsed.hostname or '').lower()
    domains = ('bilivideo.com', 'bilivideo.cn', 'bilibili.com', 'akamaized.net', 'biliapi.net')
    if (parsed.scheme not in {'https', 'http'} or parsed.username or parsed.password
            or parsed.port not in {None, 443 if parsed.scheme == 'https' else 80}
            or not any(host == domain or host.endswith('.' + domain) for domain in domains)):
        raise ValueError('B站播放器资源地址不属于支持的素材域名，请刷新后重新解析')
    return parsed._replace(scheme='https', netloc=host).geturl()


def player_streams(play_info):
    dash = play_info.get('dash') or {}
    for key in ('video', 'audio'):
        for item in dash.get(key) or []:
            if isinstance(item, dict):
                yield item, key
    for item in (dash.get('dolby') or {}).get('audio') or []:
        if isinstance(item, dict):
            yield item, 'audio'
    flac = (dash.get('flac') or {}).get('audio')
    if isinstance(flac, dict):
        yield flac, 'audio'
    for item in play_info.get('durl') or []:
        if isinstance(item, dict):
            yield item, 'video'


def player_backups(play_info):
    result = {}
    for stream, kind in player_streams(play_info):
        primary = stream.get('baseUrl') or stream.get('base_url') or stream.get('url')
        if not primary:
            continue
        primary = media_url(primary)
        candidates = [primary]
        for field in ('backupUrl', 'backup_url'):
            values = stream.get(field) or []
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, (list, tuple)):
                raise ValueError('B站播放器备用资源格式异常，请刷新页面重新解析')
            for value in values[:8]:
                candidate = media_url(value)
                if candidate not in candidates and len(candidates) < 8:
                    candidates.append(candidate)
        result[primary] = (tuple(candidates), kind)
    return result


class BilibiliMediaFallback:
    def __init__(self, urlopen, check_cancel, log, connecting):
        self.urlopen = urlopen
        self.check_cancel, self.log, self.connecting = check_cancel, log, connecting
        self.streams, self.preferred = {}, {}

    def register(self, streams):
        self.streams.update(streams)

    def open(self, request):
        req = Request(request) if isinstance(request, str) else request
        stream = self.streams.get(req.url) if isinstance(req, Request) else None
        if not stream or req.method not in {'GET', 'HEAD'} or req.data is not None:
            return self.urlopen(request)
        primary = req.url
        urls, kind = stream
        preferred = self.preferred.get(primary, primary)
        candidates = [preferred, *(url for url in urls if url != preferred)]
        self.connecting(kind)
        for index, candidate in enumerate(candidates):
            self.check_cancel()
            attempt = req.copy()
            attempt.url = candidate
            try:
                response = self.urlopen(attempt)
            except (HTTPError, TransportError) as error:
                # Let yt-dlp handle Range rejection and site-wide rate limits.
                if (isinstance(error, HTTPError) and error.status not in {403, 404, 408, 410}
                        and not 500 <= error.status < 600):
                    raise
                try:
                    self.check_cancel()
                except Exception:
                    if isinstance(error, HTTPError):
                        error.close()
                    raise
                if index == len(candidates) - 1:
                    raise
                if isinstance(error, HTTPError):
                    error.close()
                reason = '证书校验失败' if isinstance(error, CertificateVerifyError) else '连接失败'
                self.log(f'[B站备用地址] {"音频" if kind == "audio" else "视频"}{reason}，尝试备用地址（{index + 1}/{len(candidates) - 1}）')
            else:
                try:
                    self.check_cancel()
                    if candidate != preferred:
                        self.log('[B站备用地址] 已连接同一资源的备用地址，证书校验保持开启')
                except Exception:
                    response.close()
                    raise
                self.preferred[primary] = candidate
                return response


class BiliBiliBackupIE(BiliBiliIE):
    @classmethod
    def ie_key(cls):
        return BiliBiliIE.ie_key()

    def extract_formats(self, play_info):
        streams = player_backups(play_info)
        formats = super().extract_formats(play_info)
        for item in formats:
            item['url'] = media_url(item.get('url'))
            for fragment in item.get('fragments') or []:
                fragment['url'] = media_url(fragment.get('url'))
        fallback = getattr(self._downloader, '_bilibili_media_fallback', None)
        if isinstance(fallback, BilibiliMediaFallback):
            fallback.register(streams)
        return formats


def install_fallback(ydl, check_cancel, log, connecting):
    fallback = BilibiliMediaFallback(ydl.urlopen, check_cancel, log, connecting)
    ydl._bilibili_media_fallback = fallback
    ydl.urlopen = fallback.open
    ydl.add_info_extractor(BiliBiliBackupIE(ydl))
    return fallback
