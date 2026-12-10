'''Finish a Xiaohongshu video from the actual tracks, not its CDN suffix.'''
from __future__ import annotations

import filecmp
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
from yt_dlp.utils import DownloadError, PostProcessingError
from yt_dlp.networking.exceptions import network_exceptions


def media_snapshot(info, url):
    """Keep only direct CDN formats for this note, never extractor headers or cookies."""
    note = re.fullmatch(r'/(?:explore|discovery/item)/([a-f0-9]{16,32})/?', urlsplit(url).path)
    if not isinstance(info, dict) or not note or info.get('id') != note[1] or info.get('subtitles') or info.get('automatic_captions'):
        return None
    formats = []
    for f in (info.get('formats') or [])[:100]:
        if not isinstance(f, dict) or f.get('has_drm') or not re.fullmatch(r'[\w.-]{1,100}', str(f.get('format_id') or '')):
            continue
        link = f.get('url')
        if not isinstance(link, str) or len(link) > 8192:
            continue
        try:
            p = urlsplit(link)
            if (p.scheme not in {'https', 'http'} or p.username is not None or p.password is not None or p.port is not None
                    or not (p.hostname or '').endswith('.xhscdn.com') or '\\' in p.netloc):
                continue
        except ValueError:
            continue
        if f.get('ext') not in {'mp4', 'm4s', 'm4a', 'webm', 'mov'} or f.get('protocol') not in (None, 'http', 'https'):
            continue
        formats.append({k: f[k] for k in ('format_id', 'url', 'ext', 'width', 'height', 'fps', 'vcodec', 'acodec',
                                          'filesize', 'tbr', 'vbr', 'abr', 'audio_channels') if k in f})
    if formats:
        return {'id': note[1], 'title': info.get('title') or note[1], 'formats': formats}


def video_selector(identifier, quality=None):
    def select(ctx):
        wanted = {k: quality[k] for k in ('width', 'height', 'fps') if quality and quality.get(k)}
        ordered = sorted(reversed(ctx['formats']), key=lambda f: (f['format_id'] == identifier,
            (f.get('width') or 0) * (f.get('height') or 0), f.get('fps') or 0), reverse=True)
        for fmt in ordered:
            if fmt.get('has_drm') or fmt.get('vcodec') == 'none' or fmt.get('ext') in {'m4a', 'mp3', 'aac'}:
                continue
            if identifier and (any(fmt.get(k) != value for k, value in wanted.items()) or
                               (fmt['format_id'] != identifier and not {'width', 'height'} <= wanted.keys())):
                continue
            yield fmt
            return
    return select


def donors(formats):
    def rank(f):
        return (f.get('vcodec') == 'none', f.get('ext') != 'm4s', bool(f.get('audio_channels')),
                bool(f.get('acodec')), f.get('abr') or 0, -(f.get('filesize') or float('inf')))
    return sorted((f for f in formats if f.get('url') and not f.get('has_drm') and
                   f.get('acodec') != 'none'), key=rank, reverse=True)


def tracks(probe, path):
    rows = probe.get_metadata_object(str(path)).get('streams') or []
    return {s.get('codec_type') for s in rows if not (s.get('disposition') or {}).get('attached_pic')}


def find_audio(collector, ydl, probe, info, work, seen):
    for fmt in donors(info.get('formats') or []):
        if fmt['url'] in seen:
            continue
        seen.add(fmt['url'])
        collector.check_cancel()
        path = work / f'audio-{len(seen)}.media'
        try:
            success, _ = ydl.dl(str(path), {**fmt, 'id': info['id'], 'title': info['title']})
            if success and 'audio' in tracks(probe, path):
                return path
        except (DownloadError, PostProcessingError, ValueError, *network_exceptions):
            collector.check_cancel()
        path.unlink(missing_ok=True)
    return None


def publish(source, target):
    # Reserve before replacing (also on Windows volumes without hard-link support).
    for n in range(1, 10000):
        destination = target if n == 1 else target.with_name(f'{target.stem} ({n}){target.suffix}')
        try:
            with destination.open('xb'):
                pass
        except FileExistsError:
            if destination.is_file() and filecmp.cmp(source, destination, shallow=False):
                return destination
            continue
        try:
            os.replace(source, destination)
        except OSError:
            destination.unlink(missing_ok=True)
            raise
        return destination
    raise FileExistsError('同名文件过多，请更换保存目录')


def download_video(collector, url, folder, options, identifier):
    from collector_errors import error_payload
    snapshot = media_snapshot(collector.request.get('xhsMedia'), url) if identifier else None
    if snapshot and any(f['format_id'] == identifier for f in snapshot['formats']):
        try:
            return _finish_video(collector, url, folder, options, identifier, snapshot)
        except (DownloadError, *network_exceptions) as exc:
            collector.check_cancel()
            if error_payload(exc).get('httpStatus') not in {401, 403, 404, 410}:
                raise
            collector.output_files.clear()
            collector.log('[小红书] 原素材地址已不可用，正在重新获取同画质地址')
    return _finish_video(collector, url, folder, options, identifier, None)


def _finish_video(collector, url, folder, options, identifier, snapshot):
    with TemporaryDirectory(prefix='.xhs-', dir=folder) as tmp:
        work = Path(tmp)
        options = {**options, 'outtmpl': str(work / Path(options['outtmpl']).name),
                   'format': video_selector(identifier, collector.request.get('xhsQuality')), 'noplaylist': True}
        with YoutubeDL(options) as ydl:
            collector.configure_media_progress(ydl)
            if snapshot:
                collector.log('[小红书] 使用本次解析选中的画质和素材地址')
                info = ydl.process_ie_result({**snapshot, 'extractor': 'XiaoHongShu', 'extractor_key': 'XiaoHongShu',
                                              'webpage_url': url}, download=True)
            else:
                info = ydl.extract_info(url, download=True)
            if not info or len(collector.output_files) != 1:
                raise ValueError('未取得小红书视频文件，请重新解析')
            source = Path(collector.output_files.pop())
            probe = FFmpegPostProcessor(ydl)
            kinds = tracks(probe, source)
            if 'video' not in kinds:
                raise ValueError('所选画质没有视频轨，请重新解析')
            audio = None
            if 'audio' not in kinds:
                collector.log('[小红书] 当前画质只有画面，正在从同一笔记补充音轨')
                seen = {info.get('url')}
                audio = find_audio(collector, ydl, probe, info, work, seen)
                if not audio and (options.get('cookiefile') or options.get('http_headers')):
                    # The public page can offer a muxed version absent from the signed-in list.
                    collector.check_cancel()
                    public = {k: v for k, v in options.items() if k not in {'cookiefile', 'http_headers'}}
                    public['format'] = 'best*'
                    with YoutubeDL(public) as public_ydl:
                        alt = public_ydl.extract_info(url, download=False)
                        if alt and alt.get('id') == info['id']:
                            audio = find_audio(collector, public_ydl, probe, alt, work, seen)
                if not audio:
                    raise ValueError('这条小红书笔记只取得了画面，未找到可用音轨；未保存无声视频')
            collector.check_cancel()
            final = source
            if audio or source.suffix.lower() != '.mp4':
                final = work / 'verified-output.mp4'
                inputs = [str(source)] + ([str(audio)] if audio else [])
                probe.run_ffmpeg_multiple_files(inputs, str(final), [
                    '-map', '0:v:0', '-map', '1:a:0' if audio else '0:a:0', '-c', 'copy'])
                if not {'video', 'audio'} <= tracks(probe, final):
                    raise ValueError('小红书 MP4 音视频轨校验失败，未保存成片')
            collector.check_cancel()
            output = publish(final, folder / source.with_suffix('.mp4').name)
            for sub in (info.get('requested_subtitles') or {}).values():
                sidecar = Path(sub.get('filepath') or '')
                if sidecar.parent == work and sidecar.is_file():
                    publish(sidecar, folder / sidecar.name)
            collector.log('[小红书] MP4 已校验：包含视频轨和音轨')
            collector.output_files.append(str(output))
            return {'folder': str(folder), 'count': 1}
