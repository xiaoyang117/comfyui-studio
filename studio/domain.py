"""Message types shared by the standalone adapter and drawing service."""
import asyncio
from dataclasses import dataclass
import ipaddress
from pathlib import Path
import socket
from types import SimpleNamespace
import sys
from urllib.parse import urljoin, urlsplit

import aiohttp

ROOT = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent.parent

def get_data_path():
    return ROOT / 'data'

@dataclass
class Text:
    text: str

class Image:
    def __init__(self, image, file_type=None):
        self.image = self.file = image
        self.file_type = file_type or ('url' if str(image).startswith(('https://', 'http://')) else 'path')
        self.type = SimpleNamespace(value='image')

@dataclass
class Keyboard:
    keyboard: dict

class MessageChain(list):
    pass

class Event:
    def __init__(self, adapter, target, user, text, *, group=True, nickname='', images=(), message_id='', event_id='', reply=None):
        self.session = SimpleNamespace(sid=f'{adapter}:{"gm" if group else "dm"}:{target}', adapter_name=adapter)
        chain = MessageChain([Text(text)] + [Image(x) for x in images])
        if reply is not None:
            chain.append(reply)
        self.message = SimpleNamespace(chain=chain, sender=SimpleNamespace(user_id=user, nickname=nickname or user), self_id='')
        self.is_notice = False
        self.message_id, self.event_id = message_id, event_id
        self.target, self.group, self.stopped = target, group, False

    def stop(self):
        self.stopped = True

MAX_IMAGE_REDIRECTS = 5


def _validate_image_url(value):
    if (not isinstance(value, str) or not value or any(char.isspace() for char in value)
            or '\\' in value):
        raise ValueError('无效的图片链接')
    try:
        parsed = urlsplit(value)
        parsed.port
    except (TypeError, ValueError):
        raise ValueError('无效的图片链接') from None
    if (parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.fragment or '%' in parsed.hostname):
        raise ValueError('无效的图片链接')
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return value
    if not _is_public_address(address):
        raise ValueError('图片链接必须指向公网地址')
    return value


def _is_public_address(address):
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_global


class _PublicAddressResolver(aiohttp.abc.AbstractResolver):
    """Resolve hostnames once and pass only validated addresses to the connector."""

    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM)
        results = []
        seen = set()
        for record_family, _socktype, proto, _canonname, sockaddr in records:
            address = sockaddr[0]
            try:
                public = _is_public_address(ipaddress.ip_address(address))
            except ValueError:
                public = False
            if not public:
                raise OSError('图片链接解析到非公网地址')
            key = (record_family, address)
            if key in seen:
                continue
            seen.add(key)
            results.append({
                'hostname': host,
                'host': address,
                'port': port,
                'family': record_family,
                'proto': proto,
                'flags': 0,
            })
        if not results:
            raise OSError('无法解析图片链接')
        return results

    async def close(self):
        return None


async def _download_with_session(client, url, destination, *, max_bytes, max_redirects=MAX_IMAGE_REDIRECTS):
    current = _validate_image_url(url)
    for redirect_count in range(max_redirects + 1):
        async with client.get(current, allow_redirects=False) as response:
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get('Location')
                if not location or redirect_count == max_redirects:
                    raise ValueError('图片链接重定向无效或过多')
                current = _validate_image_url(urljoin(current, location))
                continue
            response.raise_for_status()
            total = 0
            with open(destination, 'wb') as stream:
                async for chunk in response.content.iter_chunked(65536):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError('图片超过大小限制')
                    stream.write(chunk)
            return
    raise ValueError('图片链接重定向无效或过多')


async def download_file(url, destination, *, timeout=30, max_bytes=20971520):
    connector = aiohttp.TCPConnector(resolver=_PublicAddressResolver(), use_dns_cache=False)
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(connector=connector, timeout=client_timeout, trust_env=False) as client:
        await _download_with_session(client, url, destination, max_bytes=max_bytes)
