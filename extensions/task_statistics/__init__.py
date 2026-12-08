def register(api):
    api.sidebar_page('statistics', '任务统计', 'statistics.js', summary='按状态统计最近生成记录，不重复查询生成队列。', order=10, admin=False)
