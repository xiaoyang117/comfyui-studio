"""Bounded, restart-safe task history; files remain compatible with older releases."""
import copy
import json
import logging
from pathlib import Path
import uuid

from .persistence import atomic_json, atomic_write

HISTORY_LIMIT = 200
ACTIVE_STATUSES = frozenset(('pending', 'preparing', 'running'))
STATUS_LABELS = {'pending': '等待', 'preparing': '准备中', 'running': '生成中',
                 'done': '已完成', 'failed': '失败', 'interrupted': '上次中断'}


def delivery_label(job):
    if not job.get('deliver_directly', True):
        return '仅保存在本地'
    if job.get('delivered'):
        return '失败通知已发' if job.get('status') == 'failed' else '已发送'
    if job.get('delivery_error'):
        count = job.get('sent_count', 0)
        return f'已发 {count}/{len(job.get("files", []))}' if count else '发送失败'
    return '待发送'


def merge_records(*groups, limit=HISTORY_LIMIT):
    """Newest authoritative group wins; preserve input ordering and unique IDs."""
    records, seen = [], set()
    for group in groups:
        for record in group:
            if record['id'] not in seen:
                records.append(copy.deepcopy(record))
                seen.add(record['id'])
                if len(records) >= limit:
                    return records
    return records


def filter_jobs(records, query='', status=''):
    needle = query.strip().casefold()
    return [job for job in records
            if (not status or job.get('status') == status)
            and (not needle or needle in ' '.join(str(job.get(key, '')) for key in
                 ('id', 'time', 'prompt', 'preset', 'unet', 'source', 'error', 'delivery_error')).casefold())]


class TaskHistory:
    def __init__(self, root):
        self.directory = Path(root) / 'data'
        self.current = self.directory / 'tasks.json'
        self.previous = self.directory / 'tasks.previous.json'

    @staticmethod
    def _read(path):
        if not path.exists():
            return []
        try:
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(value, list) or any(
                not isinstance(job, dict) or not isinstance(job.get('id'), str) or not job['id']
                for job in value
            ):
                raise ValueError('invalid task list')
            return value
        except (ValueError, UnicodeError):
            # Preserve bad input before the next snapshot replaces it.
            backup = path.with_name(path.name + '.invalid-' + uuid.uuid4().hex[:8])
            atomic_write(backup, path.read_bytes())
            logging.getLogger('studio').warning('任务记录格式损坏，已保留副本：%s', backup.name)
            atomic_json(path, [])
            return []

    def archive(self):
        records = merge_records(self._read(self.current), self._read(self.previous))
        for job in records:
            if job.get('status') in ACTIVE_STATUSES:
                job['status'] = 'interrupted'
                job['error'] = '上次退出时未完成，请检查 ComfyUI 队列后再决定是否重新生成'
            elif (job.get('status') == 'done' and job.get('deliver_directly')
                  and not job.get('delivered') and not job.get('delivery_error')):
                job['delivery_error'] = '上次退出时未确认发送完成，图片已保存在本地'
        if records:
            atomic_json(self.previous, records)
        # Archive first: interruption here can only leave duplicate IDs, never lose history.
        if self.current.exists():
            atomic_json(self.current, [])

    def save(self, current):
        existing = self._read(self.current)
        combined = merge_records(current, existing)
        if combined != existing:
            atomic_json(self.current, combined)
        return merge_records(combined, self._read(self.previous))

    def load(self):
        """Read persisted records once for a caller's in-memory read cache."""
        return merge_records(self._read(self.current), self._read(self.previous))
