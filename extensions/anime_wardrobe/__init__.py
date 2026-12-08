import json
from pathlib import Path

from .single_image import image_actions


def register(api):
    api.sidebar_page('browse', '二次元服装参考', 'browse.js', order=8, admin=False,
                     summary='按编号查看原版服装缩略图和完整展示图。')
    for name in ('index.json', 'wardrobe.css'):
        api.asset(name, admin=False)
    ids = frozenset(json.loads((Path(__file__).parent/'public/index.json').read_text('utf-8'))['items'])
    # Serve read-only catalogue media as native assets, not rate-limited plugin actions.
    for kind in ('thumbs', 'img'):
        folder = Path(__file__).parent / 'public' / 'offline' / kind
        for file in folder.glob('*.webp'):
            if file.stem in ids:
                api.asset(f'offline/{kind}/{file.name}', admin=False)
    gallery, selected = image_actions(ids)
    api.action('gallery-images', gallery, admin=False)
    api.action('selected-image', selected, admin=False)
