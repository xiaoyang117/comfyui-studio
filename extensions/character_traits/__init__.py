import asyncio

from .catalog import search_characters


def register(api):
    api.sidebar_page('browse', '角色特征查询', 'browse.js', order=7, admin=False,
                     summary='按名字或作品搜索，预览角色与服装标签后放入草稿。')
    api.asset('tags.js', admin=False)

    async def find(ctx, body):
        return await asyncio.to_thread(search_characters, body.get('query'))

    api.action('search', find, admin=False)
