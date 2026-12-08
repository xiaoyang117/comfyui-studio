"""Public contract for trusted, locally installed web workbench extensions."""
import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
import re

from .persistence import atomic_json as write_json

API_VERSION = 2
EVENTS = frozenset({'startup', 'shutdown', 'job.submitted', 'job.finished', 'input.uploaded', 'settings.saved'})
_ID = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
_FILE = re.compile(r'[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\Z')
_TYPES = {'.js', '.css', '.json', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.woff2'}


def identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value) or Path(value).is_reserved():
        raise ValueError(f'无效的插件标识：{value!r}')
    return value


@dataclass(frozen=True, slots=True)
class ToolServices:
    """Opt-in host capabilities for utilities, not an image-generation runtime."""
    device_status: Callable[[], Awaitable[dict]]
    catalog: Callable[[], Awaitable[dict]]
    search_characters: Callable[..., Awaitable[dict]]
    lora_triggers: Callable[..., Awaitable[dict]]
    search_resources: Callable[..., Awaitable[dict]]
    complete_text: Callable[[str, str], Awaitable[str]]


class _ToolContext:
    @property
    def runtime(self):
        """Early v1 name, now a tool-service view only. Never the raw runtime."""
        return self.services


@dataclass(frozen=True)
class HostContext(_ToolContext):
    key: str
    data_dir: Path
    services: ToolServices
    spawn: Callable[[Coroutine], asyncio.Task]  # Cancelled on shutdown or failed startup.


@dataclass(frozen=True)
class ActionContext(_ToolContext):
    key: str
    workspace: str
    is_admin: bool
    data_dir: Path  # Persistent per installation and plugin, shared across the owner’s browsers.
    snapshot: Callable[[], Awaitable[dict]]  # Same visibility and redaction as /api/snapshot.
    services: ToolServices | None  # Only for actions registered as local-admin.


@dataclass(frozen=True)
class Page:
    key: str
    title: str
    entry: str
    summary: str
    order: int
    admin: bool
    parent: str | None = None


class Registration:
    """Passed to register(api). Register all contributions synchronously, at startup."""

    api_version = API_VERSION

    def __init__(self, key, directory):
        self.key = key
        self._public = directory / 'public'
        self._pages = {}
        self._assets = {}
        self._actions = {}
        self._hooks = defaultdict(list)
        self._sealed = False

    def _check(self, admin=True):
        if self._sealed or type(admin) is not bool:
            raise ValueError('注册已结束，或 admin 不是布尔值')

    def asset_path(self, name):
        base = self._public.resolve()
        path = (base / name).resolve()
        if (not base.is_relative_to(self._public.parent.resolve()) or not path.is_relative_to(base)
                or not path.is_file()):
            raise ValueError('网页资源不存在或不在插件 public 目录：' + name)
        return path

    def asset(self, name, *, admin=True):
        self._check(admin)
        if (not isinstance(name, str) or any(not _FILE.fullmatch(p) or Path(p).is_reserved() for p in name.split('/'))
                or Path(name).suffix.lower() not in _TYPES):
            raise ValueError(f'无效的网页资源：{name!r}')
        self.asset_path(name)
        # A shared module used on a public page must also be readable publicly.
        self._assets[name] = self._assets.get(name, True) and admin

    def sidebar_page(self, key, title, entry, *, summary='', order=100, admin=True, parent=None):
        self._check(admin)
        if (identifier(key) in self._pages or not isinstance(title, str) or not title.strip()
                or not isinstance(summary, str) or type(order) is not int
                or not isinstance(entry, str) or not entry.endswith('.js')):
            raise ValueError(f'无效或重复的侧边页：{key}')
        if parent is not None:
            owner = self._pages.get(identifier(parent))
            if owner is None or owner.parent or (owner.admin and not admin):
                raise ValueError('子页需要先注册同插件、可见范围兼容的顶层页面')
        self.asset(entry, admin=admin)
        self._pages[key] = Page(key, title.strip(), entry, summary, order, admin, parent)

    def action(self, key, handler, *, admin=True):
        self._check(admin)
        if identifier(key) in self._actions or not callable(handler):
            raise ValueError(f'无效或重复的后台操作：{key}')
        self._actions[key] = (handler, admin)

    def on(self, event, handler):
        self._check()
        if event not in EVENTS or not callable(handler):
            raise ValueError(f'无效的插件事件：{event}')
        self._hooks[event].append(handler)
