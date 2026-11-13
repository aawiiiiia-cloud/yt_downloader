"""Prepare bgutil's in-memory minter; discard the synthetic token immediately."""
from __future__ import annotations

import ipaddress
import json
import re
import urllib.request
from urllib.parse import urlsplit


def warmup_payloads(proxy='', remote_host=''):
    if not isinstance(proxy, str) or len(proxy) > 2048:
        raise ValueError('Invalid warmup route')
    if proxy:
        route = urlsplit(proxy)
        if (route.scheme not in {'http', 'https', 'socks5', 'socks5h'} or not route.hostname
                or route.username or route.password or route.query or route.fragment
                or route.path not in {'', '/'} or route.port == 0):
            raise ValueError('Invalid warmup route')
    # bgutil keys one minter by route, and another by remoteHost when present.
    base = {'content_binding': 'media-dl-background-warmup', 'proxy': proxy}
    rows = [base]
    if remote_host:
        ip = str(ipaddress.ip_address(remote_host))
        rows.append({**base, 'innertube_context': {'client': {'remoteHost': ip}}})
    return rows


def warm_provider(url, proxy='', remote_host='', cancel=None, *, timeout=20):
    """Only call our loopback service; never persist bindings or returned tokens."""
    match = re.fullmatch(r'http://127\.0\.0\.1:(\d{1,5})', url or '')
    if not match or not 0 < int(match[1]) <= 65535:
        return False
    try:
        payloads = warmup_payloads(proxy, remote_host)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for payload in payloads:
            if cancel is not None and cancel.is_set():
                return False
            request = urllib.request.Request(url + '/get_pot', json.dumps(payload).encode('utf-8'),
                                             {'Content-Type': 'application/json'}, method='POST')
            with opener.open(request, timeout=timeout) as response:
                body = response.read(65537)
                if response.status != 200 or len(body) > 65536:
                    return False
                data = json.loads(body)
                if not isinstance(data, dict) or not isinstance(data.get('poToken'), str) or not data['poToken'].strip():
                    return False
        return cancel is None or not cancel.is_set()
    except Exception:
        # Provider errors can contain bindings or proxy details: do not forward them.
        return False
