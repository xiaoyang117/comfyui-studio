"""Local host preferences; never edit or execute a package to change its setting."""
import asyncio
import json
from pathlib import Path

from .persistence import atomic_json


class ManagementPreferences:
    def __init__(self, root):
        self.path = Path(root) / 'data' / 'workbench-management.json'
        self._lock = asyncio.Lock()
        self.disabled = set()
        self.error = ''
        try:
            raw = json.loads(self.path.read_text(encoding='utf8'))
            version = raw.get('version', 1) if isinstance(raw, dict) else None
            if (type(version) is not int or version not in (1, 2) or not isinstance(raw.get('extensions'), list)
                    or not all(isinstance(key, str) for key in raw['extensions'])):
                raise ValueError('invalid preferences')
            # Legacy files also contain a models list. It no longer controls draft access.
            self.disabled = set(raw['extensions'])
            if version == 1 and 'workspace_tools' in self.disabled:
                self.disabled.add('task_statistics')
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            self.error = '无法读取 data/workbench-management.json。已暂停加载通用插件；请恢复该文件并重启网页工作台。'

    def enabled(self, key):
        return not self.error and key not in self.disabled

    async def change(self, key, enabled, expected):
        """Return False for a stale admin tab without undoing other preferences."""
        async with self._lock:
            if self.error:
                raise ValueError(self.error)
            if self.enabled(key) != expected:
                return False
            updated = self.disabled.copy()
            (updated.discard if enabled else updated.add)(key)
            # Keep the v2 disk format readable by older workbenches.
            try:
                await asyncio.to_thread(atomic_json, self.path, {'version': 2, 'extensions': sorted(updated), 'models': []})
            except OSError as exc:
                raise ValueError('无法保存插件启停状态，请检查 data/ 的写入权限和磁盘空间') from exc
            self.disabled = updated
            return True
