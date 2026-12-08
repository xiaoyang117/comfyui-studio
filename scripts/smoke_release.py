"""Check an unpacked Anima source release without touching its runtime data."""
import asyncio
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import DummyCookieJar
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.settings import default_config
from studio.web_app import create_app
from studio.web_workspaces import WorkspaceStore

EXPECTED = {'anime_wardrobe', 'character_traits', 'lora_market', 'pose_library', 'task_statistics', 'workspace_tools'}


async def smoke():
    with tempfile.TemporaryDirectory(prefix='comfystudio-public-check-') as folder:
        root = Path(folder)
        for key in EXPECTED:
            shutil.copytree(ROOT / 'extensions' / key, root / 'extensions' / key,
                            ignore=shutil.ignore_patterns('offline', '__pycache__'))
        config = default_config()
        config['generation']['model_presets'] = [dict(name='Anima', unet='anima_base.safetensors', clip='clip', vae='vae')]
        config['generation']['lora_compatibility'] = {'anima_base.safetensors': ['test.safetensors']}
        store = WorkspaceStore(root)
        runtime = SimpleNamespace(config=config, workspace_store=store, civitai_revision=0,
                                  catalog=AsyncMock(return_value={'loras': ['test.safetensors']}),
                                  close_device_monitor=AsyncMock())
        app = create_app(runtime, root, shared=True)
        try:
            async with TestClient(TestServer(app), cookie_jar=DummyCookieJar()) as client:
                origin = 'http://127.0.0.1:8189'
                headers = {'Host': '127.0.0.1:8189', 'Origin': origin}
                html = await client.get('/', headers=headers)
                assert html.status == 200, await html.text()
                boot = await client.get('/api/bootstrap', headers=headers)
                assert boot.status == 200, await boot.text()
                state = await boot.json()
                assert state['access']['admin'], state['access']
                assert not state['plugin_errors'] and not state['extension_errors'], state
                assert {row['key'] for row in state['plugins']} == {'anima'}, state['plugins']
                assert {row['plugin'] for row in state['extension_pages']} == EXPECTED, state['extension_pages']
                headers['Cookie'] = '; '.join(f'{key}={value.value}' for key, value in boot.cookies.items())
                headers['X-Studio-Session'] = state['token']
                for asset in ['/assets/app.js', state['plugins'][0]['page_asset']]:
                    page = await client.get(asset, headers=headers)
                    assert page.status == 200 and await page.text(), asset
                for plugin in ('anime_wardrobe', 'pose_library'):
                    name = 'index.json' if plugin == 'anime_wardrobe' else 'pose-zh.json'
                    index = await client.get(next(row['assetBase'] for row in state['extension_pages'] if row['plugin'] == plugin) + name, headers=headers)
                    assert index.status == 200, (plugin, await index.text())
                    assert await index.json(), plugin
                search = await client.post('/api/extensions/character_traits/search', headers=headers, json={'query': 'hatsune miku'})
                assert search.status == 200 and (await search.json())['items'], await search.text()
                inputs = await client.get('/api/model-drafts/anima/inputs?lora=test.safetensors', headers=headers)
                assert inputs.status == 200, await inputs.text()
                mode = (await inputs.json())['mode']
                assert any(item['op'] == 'add' for item in mode['loraSlots']), mode
                assert any(item['bind'] == 'loraTags' for item in mode['textSlots']), mode
        finally:
            store.close()
    print('发布验收通过：Anima、六个通用插件、离线角色查询、LoRA 草稿入口。未连接真实 ComfyUI。')


if __name__ == '__main__':
    asyncio.run(smoke())
