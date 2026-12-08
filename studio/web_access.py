"""Anonymous browser workspaces and exact public origins; no account service."""
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import re
import secrets
import socket
from urllib.parse import urlsplit

COOKIE = 'studio_workspace'
COOKIE_AGE = 365 * 24 * 60 * 60
_LAN_IPV4 = tuple(ipaddress.ip_network(block) for block in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_FORWARDING_HEADERS = (
    'Forwarded', 'X-Forwarded-For', 'X-Forwarded-Host',
    'X-Forwarded-Proto', 'X-Real-IP', 'CF-Connecting-IP',
)


def public_origin(value):
    if not value:
        return ''
    try:
        parsed = urlsplit(value)
        parsed.port
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment
                or re.search(r'[\s\\]', value)):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError('公开地址须为完整的 http:// 或 https:// 域名地址，不包含路径或密码') from None
    return f'{parsed.scheme}://{parsed.netloc.lower()}'


def bind_host(value):
    try:
        ipaddress.ip_address(value)
    except ValueError:
        if value != 'localhost':
            raise ValueError('监听地址须为 IP 地址或 localhost') from None
    return value


def _host_port(host, port):
    return f'[{host}]:{port}' if ':' in host else f'{host}:{port}'


class BrowserAccess:
    def __init__(self, root, *, host='127.0.0.1', port=8189, public_url='', shared=False):
        self.key_path = Path(root) / 'data' / 'web-workspaces.key'
        self._key = None
        self.local_hosts = {_host_port('127.0.0.1', port), _host_port('localhost', port)}
        if host == '::1':
            self.local_hosts.add(_host_port('::1', port))
        self.origins = {authority: 'http://' + authority for authority in self.local_hosts}
        host = bind_host(host)
        self.public_url = public_origin(public_url)
        self.shared = shared
        if self.public_url:
            parsed = urlsplit(self.public_url)
            if parsed.netloc in self.local_hosts:
                raise ValueError('公开域名须与本机管理地址不同')
            self.origins[parsed.netloc] = self.public_url
        # Binding a network interface also permits its LAN IP as a non-admin
        # authority. With a public domain, only add assigned private IPv4s.
        if host not in ('localhost', '127.0.0.1', '::1'):
            addresses = {host}
            if host in ('0.0.0.0', '::'):
                addresses = set()
                try:
                    addresses.update(record[4][0] for record in socket.getaddrinfo(socket.gethostname(), None))
                except OSError:
                    pass
            for address in addresses:
                if address in ('0.0.0.0', '::'):
                    continue
                if (self.public_url or shared) and not any(ipaddress.ip_address(address) in block for block in _LAN_IPV4):
                    continue
                authority = _host_port(address, port)
                self.origins.setdefault(authority, 'http://' + authority)

    @property
    def key(self):
        if self._key is None:
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                descriptor = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(secrets.token_bytes(32))
                    stream.flush()
                    os.fsync(stream.fileno())
            self._key = self.key_path.read_bytes()
            if len(self._key) != 32:
                raise ValueError('工作区签名文件无效，请恢复 data/web-workspaces.key 的备份')
        return self._key

    def _sign(self, label, owner):
        return hmac.new(self.key, (label + ':' + owner).encode('utf-8'), hashlib.sha256).hexdigest()

    def cookie(self, owner):
        return owner + '.' + self._sign('workspace', owner)

    def owner(self, value):
        if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{32}\.[0-9a-f]{64}', value):
            return None
        owner, signature = value.split('.')
        return owner if hmac.compare_digest(signature, self._sign('workspace', owner)) else None

    def token(self, owner):
        return self._sign('csrf', owner)

    def origin(self, request):
        authority = request.host.lower()
        known = self.origins.get(authority)
        if known or self.public_url or not self.shared:
            return known
        # Accept the actual external Host only from a loopback reverse proxy.
        # Do not trust a direct network client's forwarding headers or rewrite Host.
        try:
            if not ipaddress.ip_address(request.remote).is_loopback:
                return None
        except (TypeError, ValueError):
            return None
        scheme = request.headers.get('X-Forwarded-Proto')
        if scheme not in ('http', 'https') or not request.headers.get('X-Forwarded-For'):
            return None
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[0-9]{1,5})?', authority):
            return None
        try:
            return public_origin(f'{scheme}://{authority}')
        except ValueError:
            return None

    def admin(self, request):
        # A proxy that rewrites Host can make a public request look local. Any
        # forwarding marker therefore makes the request non-administrative,
        # even when the proxy connection itself comes from loopback.
        if request.host.lower() not in self.local_hosts:
            return False
        if any(name in request.headers for name in _FORWARDING_HEADERS):
            return False
        try:
            return ipaddress.ip_address(request.remote).is_loopback
        except (ValueError, TypeError):
            return False
