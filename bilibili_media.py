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
    if (parsed.scheme not in {'https', 'http'} or parsed.username is not None or parsed.password is not None
            or parsed.port not in {None, 443 if parsed.scheme == 'https' else 80}
            or not any(host == domain or host.endswith('.' + domain) for domain in domains)):
        raise ValueError('B站播放器资源地址不属于支持的素材域名，请刷新后重新解析')
    return parsed._replace(scheme='https', netloc=host).geturl()


def stream_urls(row):
    values = [row.get(key) for key in ('baseUrl', 'base_url', 'url')]
    for key in ('backupUrl', 'backup_url'):
        backups = row.get(key)
        if isinstance(backups, str):
            values.append(backups)
        elif isinstance(backups, (list, tuple)):
            values.extend(backups[:8])
    urls = []
    for value in values:
        if not isinstance(value, str) or not value:
            continue
        try:
            url = media_url(value)
        except ValueError:
            continue
        if url not in urls:
            urls.append(url)
            if len(urls) == 8:
                break
    return tuple(urls)


def prepare_player_info(play_info):
    streams = {}
    rejected = False

    def clean_rows(rows, kind, *, fragments=False):
        nonlocal rejected
        cleaned, group = [], {}
        for row in rows or ():
            urls = stream_urls(row) if isinstance(row, dict) else ()
            if not urls:
                rejected = True
                if fragments:  # durl rows are successive pieces of one format.
                    return []
                continue
            item = {k: v for k, v in row.items() if k not in ('baseUrl', 'base_url', 'url', 'backupUrl', 'backup_url')}
            item['url' if fragments else 'baseUrl'] = urls[0]
            cleaned.append(item)
            group[urls[0]] = (urls, kind)
        streams.update(group)
        return cleaned

    dash = dict(play_info.get('dash') or {})
    for kind in ('video', 'audio'):
        dash[kind] = clean_rows(dash.get(kind), kind)
    for key in ('dolby', 'flac'):
        section = dash.get(key) or {}
        if section.get('audio'):
            audio = section['audio']
            rows = clean_rows([audio] if key == 'flac' else audio, 'audio')
            dash[key] = {**section, 'audio': next(iter(rows), None) if key == 'flac' else rows}
    cleaned = {**play_info, 'dash': dash, 'durl': clean_rows(play_info.get('durl'), 'video', fragments=True)}
    if rejected and not streams:
        raise ValueError('B站播放器没有可用的媒体地址：主地址和备用地址均缺失或未通过安全校验，请刷新后重新解析')
    return cleaned, streams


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
        cleaned, streams = prepare_player_info(play_info)
        formats = super().extract_formats(cleaned)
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
