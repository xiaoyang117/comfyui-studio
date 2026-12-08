"""Civitai's public catalog and bounded, authenticated SafeTensor downloads.

Protocol reference: https://developer.civitai.com/site/reference/models.md
Tokens are sent only to the selected Civitai origin, never to redirected storage.
"""
import asyncio
import hashlib
from html.parser import HTMLParser
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
from urllib.parse import urljoin, urlsplit, parse_qsl, urlencode, urlunsplit
from urllib.request import getproxies

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from .civitai_bases import canonical_base_model, same_base_model


CIVITAI_HOSTS = ('civitai.red', 'civitai.com')
SORTS = {'popular': 'Most Downloaded', 'latest': 'Newest', 'liked': 'Highest Rated'}
DEFAULT_CIVITAI = {
    'enabled': False, 'chat_enabled': False, 'api_key': '', 'download_dir': '', 'admin_ids': [],
    'max_file_mb': 2048, 'download_timeout': 1800,
    'source': 'civitai.red', 'proxy_mode': 'system', 'proxy_url': '',
}


class CivitaiError(ValueError):
    """User-facing errors intentionally exclude URLs, tokens and response bodies."""


def proxy_address(value):
    try:
        parsed = urlsplit(value)
        if (not isinstance(value, str) or any(c.isspace() or c == '\\' for c in value)
                or parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or (parsed.port is not None and not 0 < parsed.port < 65536)
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError()
        return urlunsplit((parsed.scheme, parsed.netloc, '', '', ''))
    except (ValueError, TypeError, AttributeError):
        raise CivitaiError('代理地址须为 HTTP(S)，例如 http://127.0.0.1:7897，不含账号和密码') from None


def network_settings(source, mode, address):
    if source not in CIVITAI_HOSTS:
        raise CivitaiError('请选择有效的 LoRA 超市资源源')
    if mode not in ('system', 'custom', 'direct'):
        raise CivitaiError('请选择有效的 LoRA 超市代理模式')
    if not isinstance(address, str):
        raise CivitaiError('代理地址须为文本')
    return proxy_address(address) if mode == 'custom' or address else ''


def resolve_proxy(mode, manual):
    if mode == 'system':
        # urllib reads HTTPS_PROXY / ALL_PROXY and Windows Internet Settings.
        # Use the selected proxy for the entire HTTPS chain including CDN hosts.
        proxies = getproxies()
        value = proxies.get('https') or proxies.get('all') or proxies.get('http')
        if value:
            return proxy_address(value if '://' in value else 'http://' + value)
        return None
    return manual if mode == 'custom' else None


def validate_token(token):
    if not isinstance(token, str) or (token and not re.fullmatch(r'[\x21-\x7e]{1,4096}', token)):
        raise CivitaiError('C站 API Key 格式无效，请只粘贴 Key 本身，不要添加空格、换行或 Bearer 前缀')
    return token


def identifier(value):
    if not re.fullmatch(r'[1-9][0-9]{0,11}', str(value)):
        raise CivitaiError('请输入有效的 C站数字 ID（模型 ID 和版本 ID 不同）')
    return int(value)


def model_reference(value):
    """Parse a model ID or page link; never request the supplied URL itself."""
    text = str(value).strip()
    if text.isdecimal():
        return identifier(text), None
    hosts = tuple(prefix + host for host in CIVITAI_HOSTS for prefix in ('', 'www.'))
    if text.startswith(tuple(host + '/' for host in hosts)):
        text = 'https://' + text
    if '://' not in text:
        return None
    try:
        parsed = urlsplit(text)
        match = re.fullmatch(r'/models/([1-9][0-9]{0,11})(?:/[^/]*)?/?', parsed.path)
        if (len(text) > 2000 or parsed.scheme != 'https'
                or parsed.hostname not in hosts
                or parsed.port not in (None, 443) or parsed.username or parsed.password or not match):
            raise ValueError()
        versions = [value for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                    if key == 'modelVersionId']
        if len(versions) > 1:
            raise ValueError()
        return identifier(match[1]), identifier(versions[0]) if versions else None
    except ValueError:
        raise CivitaiError('请输入有效的 Civitai 模型页面链接，例如 https://civitai.red/models/123；也可直接填写模型 ID') from None


def plain(value, limit=160):
    return re.sub(r'[\x00-\x1f\x7f]', ' ', str(value or '')).strip()[:limit]



class _Description(HTMLParser):
    blocks = {'p', 'br', 'div', 'li', 'ul', 'ol', 'blockquote', 'pre', 'h1', 'h2', 'h3', 'h4', 'hr'}
    skip = {'script', 'style', 'iframe', 'svg'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.skip:
            self.hidden += 1
        elif not self.hidden and tag in self.blocks:
            self.parts.append('\n• ' if tag == 'li' else '\n')

    def handle_endtag(self, tag):
        if tag in self.skip:
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in self.blocks:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def description(value):
    if not isinstance(value, str):
        return ''
    parser = _Description()
    parser.feed(value[:50000])
    parser.close()
    text = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', ''.join(parser.parts))
    text = re.sub(r'\n[ \t]+\n', '\n\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    return text[:12000] + ('…' if len(text) > 12000 else '')


def stats_info(value):
    value = value if isinstance(value, dict) else {}
    return {key: value[key] for key in ('downloadCount', 'thumbsUpCount', 'commentCount')
            if type(value.get(key)) is int and 0 <= value[key] < 10**12}


_PREVIEW_ORIGINS = {'image.civitai.com', 'image.civitai.red'}
_PREVIEW_REDIRECTS = _PREVIEW_ORIGINS | {'blobs-b2.civitai.com', 'blobs-b2.civitai.red'}
_PREVIEW_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif', 'application/octet-stream'}
_PREVIEW_MAX = 6 * 1024 * 1024


def preview_url(value, hosts):
    try:
        url = urlsplit(str(value))
        if (len(str(value)) > 2500 or any(c.isspace() or c == chr(92) for c in str(value))
                or url.scheme != 'https' or url.hostname not in hosts or url.port not in (None, 443)
                or url.username is not None or url.password is not None or not url.path.startswith('/')
                or url.fragment):
            raise ValueError()
        return url
    except ValueError:
        raise CivitaiError('示例图地址不受支持') from None


def preview_links(images):
    urls = []
    if not isinstance(images, list):
        return urls
    for item in images[:80]:
        if not isinstance(item, dict) or item.get('type') not in (None, 'image'):
            continue
        level = item.get('nsfwLevel')
        if item.get('nsfw') not in (None, False, 'None') or not (
                type(level) is int and level in (0, 1) or level is None and item.get('nsfw') in (False, 'None')):
            continue
        try:
            parsed = preview_url(item.get('url'), _PREVIEW_ORIGINS)
        except CivitaiError:
            continue
        path = parsed.path.replace('/original=true/', '/width=640,quality=85/', 1)
        url = urlunsplit(('https', parsed.hostname, path, '', ''))
        if url not in urls:
            urls.append(url)
            if len(urls) == 8:
                break
    return urls


def thumbnail_bytes(data):
    try:
        with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP', 'GIF']) as image:
            if image.width * image.height > 24_000_000:
                raise ValueError()
            image.thumbnail((720, 720))
            output = BytesIO()
            ImageOps.exif_transpose(image).convert('RGB').save(output, 'JPEG', quality=88)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise CivitaiError('示例图格式无效或尺寸过大，可到 C 站查看') from None

def file_info(item):
    size = item.get('sizeKB') or 0
    size = float(size) if type(size) in (int, float) and math.isfinite(size) else 0
    return {'id': identifier(item.get('id')), 'name': plain(item.get('name')),
            'size_bytes': max(0, round(size * 1024)), 'type': item.get('type'),
            'primary': bool(item.get('primary')), 'sha256': (item.get('hashes') or {}).get('SHA256', ''),
            'download_url': item.get('downloadUrl', ''),
            'scan': item.get('virusScanResult', ''),
            'format': (item.get('metadata') or {}).get('format', '')}


def version_info(item, model=None, *, details=False):
    model = model or item.get('model') or {}
    result = {'id': identifier(item.get('id')), 'model_id': item.get('modelId') or model.get('id'),
            'name': plain(item.get('name')), 'model_name': plain(model.get('name')),
            'type': model.get('type', ''), 'base_model': plain(item.get('baseModel')),
            'trigger_words': [plain(s, 200) for s in (item.get('trainedWords') or [])[:16] if isinstance(s, str)],
            'files': [file_info(f) for f in item.get('files', []) if isinstance(f, dict)],
            'availability': plain(item.get('availability'))}
    if details:
        result.update(description=description(item.get('description')), stats=stats_info(item.get('stats')),
                      published=plain(item.get('publishedAt') or item.get('createdAt'), 30)[:10],
                      previews=preview_links(item.get('images')))
    return result


def safe_files(version):
    return [f for f in version.get('files', []) if f['type'] == 'Model'
            and f['name'].lower().endswith('.safetensors')
            and f['format'] in ('', 'SafeTensor') and f['download_url']
            and f['scan'] not in ('Danger', 'Error', 'Infected')]


def select_file(version, file_id=None):
    if version.get('type') != 'LORA':
        raise CivitaiError('这个版本不是 LoRA；请从 LoRA 搜索结果中选择版本 ID')
    choices = safe_files(version)
    if file_id is not None:
        choices = [f for f in choices if f['id'] == identifier(file_id)]
    if not choices:
        raise CivitaiError('没有可下载的 SafeTensor 模型文件，资源可能受限或已下架')
    if len(choices) > 1:
        primary = [f for f in choices if f['primary']]
        if len(primary) != 1:
            raise CivitaiError('此版本有多个文件，请通过 --file 文件ID 或界面文件列表选择')
        return primary[0]
    return choices[0]


def local_name(version_id, file):
    # Do not accept any remote path component or command delimiter.
    stem = re.sub(r'[^\w.-]', '_', Path(file['name']).stem, flags=re.UNICODE).strip('._')[:60] or 'lora'
    return f'civitai/cv_{identifier(version_id)}_{identifier(file["id"])}_{stem}.safetensors'


def status_error(status):
    messages = {401: 'C站需要有效的 API Key，请在接入配置中填写',
                403: 'C站拒绝访问：请检查账号权限、地区限制或网站验证',
                404: 'C站资源不存在、未公开或已下架',
                429: 'C站请求过于频繁，请稍后再试',
                407: '代理要求身份验证，请检查代理工具设置',
                402: '此资源需要在 C站取得访问权限后才能下载'}
    return CivitaiError(messages.get(status, f'C站返回 HTTP {status}，请稍后重试'))


class CivitaiClient:
    def __init__(self, token='', *, source='civitai.com', proxy_mode='system', proxy_url='', transport=None):
        self.token = validate_token(token.strip() if isinstance(token, str) else token)
        self.source = source
        self.proxy_mode = proxy_mode
        self.proxy_url = network_settings(source, proxy_mode, proxy_url)
        self.transport = transport

    @classmethod
    def from_config(cls, config):
        return cls(config.get('api_key', ''), source=config['source'],
                   proxy_mode=config['proxy_mode'], proxy_url=config['proxy_url'])

    def _client(self, timeout):
        proxy = None if self.transport is not None else resolve_proxy(self.proxy_mode, self.proxy_url)
        return httpx.AsyncClient(timeout=timeout, proxy=proxy, trust_env=False, transport=self.transport)

    async def test_connection(self):
        route = '代理' if resolve_proxy(self.proxy_mode, self.proxy_url) else '直连'
        await self.search('', sort='latest')
        return f'{self.source} 连接成功 · {route} · 已读取 LoRA 列表'

    def _headers(self, url, *, auth=True):
        headers = {'User-Agent': 'ComfyStudio/1.0', 'Accept-Encoding': 'identity'}
        if auth and self.token and urlsplit(str(url)).hostname == self.source:
            headers['Authorization'] = 'Bearer ' + self.token
        return headers

    async def _get(self, path, params=None):
        url = f'https://{self.source}/api/v1/' + path
        try:
            async with self._client(None) as client:
                async with client.stream('GET', url, params=params, headers=self._headers(url)) as response:
                    if response.status_code != 200:
                        raise status_error(response.status_code)
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 16 * 1024 * 1024:
                            raise CivitaiError('C站返回的数据过大，请缩小搜索范围')
            result = json.loads(data)
            if not isinstance(result, dict):
                raise CivitaiError('C站返回的数据格式无效，请稍后重试')
            return result
        except (httpx.HTTPError, TimeoutError):
            raise CivitaiError('连接 LoRA 超市失败或超时，请检查代理工具是否运行及「接入配置」中的代理模式') from None
        except (json.JSONDecodeError, UnicodeError):
            raise CivitaiError('C站未返回有效的数据，可能需要在浏览器中完成网站验证') from None

    async def base_models(self):
        data = await self._get('enums')
        models = data.get('BaseModel')
        if not isinstance(models, list) or not models or len(models) > 1000:
            raise CivitaiError('资源源未返回有效的底模系列列表')
        names = list(dict.fromkeys(plain(model, 80) for model in models if isinstance(model, str)))
        if not any(names):
            raise CivitaiError('资源源没有返回底模系列')
        return [name for name in names if name]

    async def search(self, query='', base_model='', cursor=None, *, sort='popular'):
        query = str(query).strip()
        if model_reference(query) is not None:
            model = await self.model(query)
            model['direct'] = True
            return {'items': [model], 'next_cursor': None}
        if len(query) > 200 or sort not in SORTS:
            raise CivitaiError('搜索词最多 200 个字符，并请选择有效排序')
        params = {'types': 'LORA', 'limit': 10, 'nsfw': 'false', 'sort': SORTS[sort]}
        if query:
            params['query'] = query
        base_model = canonical_base_model(base_model)
        if base_model:
            params['baseModels'] = base_model[:80]
        if cursor:
            params['cursor'] = str(cursor)[:2000]
        data = await self._get('models', params)
        items = []
        for model in data.get('items', []):
            if model.get('type') != 'LORA' or model.get('nsfw') is True:
                continue
            versions = [version_info(v, model) for v in model.get('modelVersions', [])[:100]
                        if not base_model or same_base_model(v.get('baseModel'), base_model)]
            items.append({'id': identifier(model['id']), 'name': plain(model.get('name')),
                          'creator': plain((model.get('creator') or {}).get('username')),
                          'versions': versions})
        return {'items': items, 'next_cursor': (data.get('metadata') or {}).get('nextCursor')}

    async def model(self, model_id):
        reference = model_reference(model_id)
        if reference is None:
            raise CivitaiError('请填写 C站模型 ID 或模型页面链接')
        model_id, version_id = reference
        data = await self._get(f'models/{model_id}')
        if data.get('type') != 'LORA':
            raise CivitaiError('该模型不是 LoRA，请使用 LoRA 模型 ID')
        if identifier(data.get('id')) != model_id:
            raise CivitaiError('C站返回的模型 ID 不一致，请重新选择')
        versions = [version_info(v, data, details=True) for v in data.get('modelVersions', [])[:100]]
        if version_id is not None:
            version = await self.version(version_id)
            if (version['id'] != version_id or version['model_id'] != model_id or version['type'] != 'LORA'):
                raise CivitaiError('链接中的版本不属于这个 LoRA 模型，请重新复制模型页面链接')
            version['model_name'] = plain(data.get('name'))
            versions = [version] + [v for v in versions if v['id'] != version_id]
        tags = data.get('tags')
        return {'id': identifier(data['id']), 'name': plain(data.get('name')),
                'creator': plain((data.get('creator') or {}).get('username')),
                'versions': versions, 'selected_version_id': version_id,
                'description': description(data.get('description')), 'stats': stats_info(data.get('stats')),
                'tags': [plain(tag, 50) for tag in tags[:25] if isinstance(tag, str)] if isinstance(tags, list) else []}

    async def version(self, version_id):
        return version_info(await self._get(f'model-versions/{identifier(version_id)}'), details=True)

    async def preview(self, url):
        preview_url(url, _PREVIEW_ORIGINS)
        try:
            async with self._client(None) as client:
                for _ in range(4):
                    async with client.stream('GET', url, headers=self._headers(url, auth=False)) as response:
                        if response.status_code in (301, 302, 303, 307, 308) and response.headers.get('location'):
                            url = urljoin(url, response.headers['location'])
                            preview_url(url, _PREVIEW_REDIRECTS)
                            continue
                        if response.status_code != 200:
                            raise CivitaiError('示例图暂不可用，可到 C 站查看')
                        content_type = response.headers.get('content-type', '').split(';', 1)[0].lower()
                        size = response.headers.get('content-length', '')
                        if content_type not in _PREVIEW_TYPES or (size.isdigit() and int(size) > _PREVIEW_MAX):
                            raise CivitaiError('示例图格式不支持或文件过大，可到 C 站查看')
                        content = bytearray()
                        async for chunk in response.aiter_bytes(65536):
                            content.extend(chunk)
                            if len(content) > _PREVIEW_MAX:
                                raise CivitaiError('示例图文件过大，可到 C 站查看')
                        return await asyncio.to_thread(thumbnail_bytes, bytes(content))
                raise CivitaiError('示例图跳转次数过多，可到 C 站查看')
        except (httpx.HTTPError, TimeoutError):
            raise CivitaiError('示例图加载超时，请检查超市代理或到 C 站查看') from None

    async def download(self, version_id, file, directory, *, max_bytes, timeout, progress):
        """Stream to an inert .part, validate, then atomically install on Windows."""
        try:
            async with asyncio.timeout(timeout):
                return await self._download(version_id, file, directory, max_bytes, progress)
        except (httpx.HTTPError, TimeoutError):
            raise CivitaiError('下载超时或连接中断，请检查网络及 LoRA 超市代理后重试') from None
        except OSError:
            raise CivitaiError('无法写入 LoRA 目录，请检查目录权限、共享连接和磁盘空间') from None

    async def _download(self, version_id, file, directory, max_bytes, progress):
        if file['size_bytes'] > max_bytes:
            raise CivitaiError('文件超过设置的单文件大小上限，请在接入配置中调整')
        sha = str(file.get('sha256') or '').lower()
        if not re.fullmatch('[0-9a-f]{64}', sha):
            raise CivitaiError('该文件缺少有效的 SHA256，无法校验完整性，未开始下载')
        root = Path(directory).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise CivitaiError('请先选择实际存在的 ComfyUI LoRA 文件夹')
        relative = local_name(version_id, file)
        destination = root / relative
        destination.parent.mkdir(exist_ok=True)
        if not destination.resolve().is_relative_to(root):
            raise CivitaiError('下载子目录指向了 LoRA 目录外部，请检查 civitai 文件夹')
        if destination.exists():
            if destination.stat().st_size > max_bytes:
                raise CivitaiError('已有文件超过设置的单文件大小上限，已保留原文件')
            if await asyncio.to_thread(digest_file, destination) == sha:
                validate_safetensor(destination)
                progress(destination.stat().st_size, destination.stat().st_size)
                return relative
            raise CivitaiError('目标文件已存在但校验不同，已保留原文件；请先在磁盘中检查它')
        if shutil.disk_usage(root).free < (file['size_bytes'] or max_bytes) + 16 * 1024 * 1024:
            raise CivitaiError('LoRA 所在磁盘的可用空间不足')
        partial = destination.with_suffix('.safetensors.part')
        if partial.is_symlink():
            raise CivitaiError('下载临时文件不能是链接，请检查目标目录')
        url = _download_url(file['download_url'], version_id, self.source)
        try:
            async with self._client(None) as client:
                for hop in range(6):
                    async with client.stream('GET', url, headers=self._headers(url, auth=hop == 0)) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get('location')
                            if not location:
                                raise CivitaiError('C站下载没有返回有效的跳转地址')
                            url = _redirect_url(urljoin(url, location))
                            continue
                        if response.status_code != 200:
                            raise status_error(response.status_code)
                        size = response.headers.get('content-length', '')
                        size = int(size) if size.isdigit() else 0
                        if size > max_bytes:
                            raise CivitaiError('文件超过设置的单文件大小上限')
                        if any(x in response.headers.get('content-type', '').lower() for x in ('text/', 'json', 'html')):
                            raise CivitaiError('C站返回了网页而非模型，请检查 API Key 和资源权限')
                        digest, count = hashlib.sha256(), 0
                        progress(0, size or file['size_bytes'])
                        with partial.open('wb') as stream:
                            async for chunk in response.aiter_bytes(1024 * 1024):
                                count += len(chunk)
                                if count > max_bytes:
                                    raise CivitaiError('下载内容超过大小上限，已停止')
                                stream.write(chunk)
                                digest.update(chunk)
                                progress(count, size or file['size_bytes'])
                                await asyncio.sleep(0)
                            stream.flush()
                            os.fsync(stream.fileno())
                        if not count or (size and count != size) or digest.hexdigest() != sha:
                            raise CivitaiError('文件 SHA256 或长度校验失败，未安装；请重试')
                        validate_safetensor(partial)
                        # Windows rename refuses an existing destination; no existing model is replaced.
                        if destination.exists():
                            raise CivitaiError('下载期间出现了同名文件，已保留它，请重新检查')
                        partial.rename(destination)
                        return relative
                raise CivitaiError('C站下载重定向次数过多，请稍后重试')
        finally:
            partial.unlink(missing_ok=True)


def _download_url(url, version_id, source):
    try:
        parsed = urlsplit(str(url))
        if (parsed.scheme != 'https' or parsed.hostname not in CIVITAI_HOSTS or parsed.port not in (None, 443)
                or parsed.username is not None or parsed.password is not None
                or parsed.path != f'/api/download/models/{identifier(version_id)}'):
            raise ValueError()
    except ValueError:
        raise CivitaiError('C站返回的下载地址无效，未开始下载') from None
    # Preserve official file selectors, including legacy format/precision URLs.
    # Credentials in query strings are dropped; auth is provided by our headers.
    selectors = {'fileid', 'type', 'format', 'size', 'fp'}
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query) if k.casefold() in selectors])
    return urlunsplit(('https', source, parsed.path, query, ''))


def _redirect_url(url):
    parsed = urlsplit(str(url))
    host = parsed.hostname or ''
    # Storage hosts used by Civitai; adding a new CDN requires an explicit code change.
    allowed = host in CIVITAI_HOSTS or any(host.endswith(suffix) for suffix in (
        '.civitai.com', '.civitai.red', '.civitai.net', '.r2.cloudflarestorage.com'))
    allowed |= host.startswith('civitai-delivery-worker-') and host.endswith('.workers.dev')
    if (parsed.scheme != 'https' or parsed.port not in (None, 443) or parsed.username
            or parsed.password or not allowed):
        raise CivitaiError('下载跳转到了未支持的地址，请在 C站查看资源或更新程序')
    return url


def digest_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate_safetensor(path):
    """Reject error pages and malformed containers without loading any tensor."""
    try:
        with Path(path).open('rb') as stream:
            length = int.from_bytes(stream.read(8), 'little')
            if not 2 <= length <= 16 * 1024 * 1024:
                raise ValueError()
            header = json.loads(stream.read(length))
        tensors = [v for k, v in header.items() if k != '__metadata__']
        body = Path(path).stat().st_size - 8 - length
        if body <= 0 or not tensors:
            raise ValueError()
        for tensor in tensors:
            start, end = tensor['data_offsets']
            if not (type(start) is int and type(end) is int and 0 <= start <= end <= body
                    and isinstance(tensor['shape'], list) and isinstance(tensor['dtype'], str)):
                raise ValueError()
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
        raise CivitaiError('下载文件不是有效的 SafeTensor 模型，未安装') from None
