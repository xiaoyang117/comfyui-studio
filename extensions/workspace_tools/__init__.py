"""Operator notebook. Its installed key and data directory remain unchanged."""
import asyncio
import json
from studio.workbench_api import Registration, write_json


def read_note(ctx, body):
    path = ctx.data_dir / 'note.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {'text': '', 'revision': 0}


def register(api: Registration):
    lock = asyncio.Lock()

    async def save_note(ctx, body):
        text, revision = body.get('text'), body.get('revision')
        if not isinstance(text, str) or len(text) > 10000 or type(revision) is not int:
            raise ValueError('便笺最多可保存 10000 字，请重新读取后再保存')
        async with lock:
            current = await asyncio.to_thread(read_note, ctx, {})
            if revision != current['revision']:
                raise ValueError('另一个页面已更新便笺，请复制当前修改，刷新后再保存')
            note = {'text': text, 'revision': revision + 1}
            await asyncio.to_thread(write_json, ctx.data_dir / 'note.json', note)
            return note

    api.sidebar_page('notes', '工作台便笺', 'notes.js', summary='在本机记下待试的提示词、参数和工作流想法。', order=20)
    api.action('read-note', read_note)
    api.action('save-note', save_note)
