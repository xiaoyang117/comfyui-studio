"""Standalone workbench client for the host resource library and download queue."""
def register(api):
    api.sidebar_page('browse', 'LoRA 超市', 'browse.js', summary='搜索 LoRA，查看版本、示例图与触发词。', order=5, admin=False)
    api.sidebar_page('downloads', '下载记录', 'downloads.js', parent='browse', admin=False)
    api.sidebar_page('library', '本地 LoRA', 'library.js', parent='browse')
    api.sidebar_page('settings', '超市接入配置', 'settings.js', parent='browse')
    api.asset('tabs.js', admin=False)
