"""Display the current page only; use existing offline files before consulting the original gallery."""
import asyncio
import base64
from pathlib import Path

import httpx

BASE = 'https://ai-costume-anime-gallery.pages.dev/'
LIMITS = {'thumbs': 256 * 1024, 'img': 2 * 1024 * 1024, 'png': 12 * 1024 * 1024}


def valid(data, kind):
    return (data.startswith(b'\x89PNG\r\n\x1a\n') if kind == 'png'
            else data[:4] == b'RIFF' and data[8:12] == b'WEBP')


def local_image(root, kind, key):
    suffix = 'png' if kind == 'png' else 'webp'
    file = root / kind / f'{key}.{suffix}'
    if not file.resolve().is_relative_to(root.resolve()):
        return None
    try:
        with file.open('rb') as stream:
            raw = stream.read(LIMITS[kind]+1)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if len(raw) <= LIMITS[kind] and valid(raw, kind):
        return raw
    return None


def installed_image(user_dir, kind, key):
    package = Path(__file__).parent
    # Match the browser's static edition; retain both legacy offline locations.
    for root in (package / 'public' / 'offline', user_dir, package / 'offline'):
        raw = local_image(root, kind, key)
        if raw is not None:
            return raw
    return None


def image_actions(ids):
    slots = asyncio.Semaphore(6)

    async def remote(client, kind, key):
        suffix = 'png' if kind == 'png' else 'webp'
        async with slots, client.stream('GET', f'{BASE}{kind}/{key}.{suffix}') as response:
            if response.status_code != 200:
                return None
            raw = bytearray()
            async for chunk in response.aiter_bytes(65536):
                if len(raw)+len(chunk)>LIMITS[kind]:
                    return None
                raw.extend(chunk)
            return raw if valid(raw,kind) else None

    async def get(ctx, client, kind, key, use_preview=False):
        try:
            raw = await asyncio.to_thread(installed_image, ctx.data_dir, kind, key)
            if raw is None and use_preview:
                raw = await asyncio.to_thread(installed_image, ctx.data_dir, 'img', key)
                if raw is not None:
                    kind = 'img'
            if raw is None:
                async with asyncio.timeout(20):
                    raw = await remote(client, kind, key)
            if raw:
                return {'format':'png' if kind=='png' else 'webp','bytes':base64.b64encode(raw).decode('ascii')}
        except (OSError, TimeoutError, httpx.HTTPError):
            pass
        return None

    def client():
        return httpx.AsyncClient(follow_redirects=False, headers={'User-Agent':'ComfyStudio/1.0 (wardrobe reference viewer)'})

    async def gallery(ctx, body):
        kind, keys = body.get('kind'), body.get('ids')
        if (set(body) != {'kind','ids'} or kind not in ('thumbs','img') or not isinstance(keys,list)
                or not 1 <= len(keys) <= (12 if kind=='thumbs' else 1)
                or any(not isinstance(k,str) or k not in ids for k in keys) or len(set(keys))!=len(keys)):
            raise ValueError('只能查看当前页的服装图片。')
        async with client() as c:
            values=await asyncio.gather(*(get(ctx,c,kind,k) for k in keys))
        return {k:v['bytes'] for k,v in zip(keys,values) if v}

    async def selected(ctx, body):
        key=body.get('id')
        if set(body)!={'id'} or not isinstance(key,str) or key not in ids:
            raise ValueError('请选择目录中的一套服装。')
        async with client() as c:
            value=await get(ctx,c,'png',key,use_preview=True)
        if not value:
            raise ValueError('原站图片暂不可用，未上传素材。')
        return value

    return gallery, selected
