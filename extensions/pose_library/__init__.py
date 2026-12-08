"""Independent pose catalogue; never contact an upstream image server."""
import json
from pathlib import Path
import re


PUBLIC = Path(__file__).parent / 'public'
POSE_ID = re.compile(r'(?:full_single|full_sexy|upper80v2|pair60)_P[0-9]{3}_(?:front|diag|side|high|low)')


def register(api):
    api.sidebar_page('browse', '姿势库', 'browse.js', order=9, admin=False,
                     summary='筛选并收藏多视角人体姿势；本机可离线看图。')
    for name in ('pose-zh.json', 'poses.css'):
        api.asset(name, admin=False)

    rows = json.loads((PUBLIC / 'pose-zh.json').read_text('utf-8'))
    ids = {row['id'] for row in rows if POSE_ID.fullmatch(row['id'])}
    media = {}
    offline = PUBLIC / 'offline'
    for kind, suffix in (('thumbs', '.jpg'), ('img', '.png')):
        available = []
        for file in sorted((offline / kind).glob('*' + suffix)):
            if (file.stem in ids and not file.is_symlink() and file.is_file()
                    and file.resolve().is_relative_to(offline.resolve())):
                api.asset(f'offline/{kind}/{file.name}', admin=True)
                available.append(file.stem)
        media[kind] = available

    async def local_media(ctx, body):
        if body:
            raise ValueError('此操作不接收参数。')
        return media

    api.action('local-media', local_media, admin=True)
