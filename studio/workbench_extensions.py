"""App-scoped registry. Only the operator's extensions/ directory is executable."""
import asyncio
from dataclasses import dataclass, field
import inspect
import json
import logging
from pathlib import Path
from uuid import uuid4

from .package_images import PackageImage, forget_package, import_package
from .workbench_api import API_VERSION, HostContext, Registration, identifier

log = logging.getLogger('studio.extensions')


async def invoke(callback, *args):
    value = callback(*args)
    return await value if inspect.isawaitable(value) else value


@dataclass
class Loaded:
    api: Registration
    module_name: str
    host: HostContext = field(init=False)
    tasks: set = field(default_factory=set)
    stopping: bool = False
    calls: int = 0
    image: PackageImage | None = None

    def spawn(self, coroutine):
        if self.stopping:
            coroutine.close()
            raise RuntimeError('插件正在停止')
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)

        def done(finished):
            self.tasks.discard(finished)
            if not finished.cancelled() and (exc := finished.exception()) is not None:
                log.error('Extension %s: background task failed', self.api.key, exc_info=exc)
        task.add_done_callback(done)
        return task


class WorkbenchExtensions:
    def __init__(self, root, services, *, enabled=lambda key: True):
        self.root = Path(root)
        self.services = services
        self.enabled = enabled
        self.installed = {}
        self.loaded = {}
        self.errors = {}
        self.restart_required = set()
        self.prefix = '_studio_ext_' + uuid4().hex + '_'

    async def _shutdown(self, item):
        item.stopping = True
        pending = tuple(item.tasks)
        for task in pending:
            task.cancel()
        if pending:
            _, remaining = await asyncio.wait(pending, timeout=10)
            if remaining:
                log.error("Extension %s did not stop its tasks", item.api.key)
                return False
        clean = True
        for handler in reversed(item.api._hooks['shutdown']):
            try:
                async with asyncio.timeout(10):
                    await invoke(handler, item.host)
            except Exception:
                clean = False
                log.exception('Extension %s: shutdown failed', item.api.key)
        return clean

    def folder(self, key):
        return self.root / 'extensions' / identifier(key)

    @staticmethod
    def _manifest(folder, key):
        info = json.loads((folder/'plugin.json').read_text(encoding='utf-8-sig'))
        if (not isinstance(info, dict) or info.get('key') != key or type(info.get('api_version')) is not int
                or info['api_version'] not in (1, API_VERSION)):
            raise ValueError('清单标识或接口版本不匹配')
        text = lambda name: info[name].strip() if isinstance(info.get(name), str) else ''
        detail = info.get('details')
        settings = detail.get('settings_page') if isinstance(detail,dict) else None
        return dict(settingsPage=settings if isinstance(settings,str) else None,key=key,title=text('title') or key,version=text('version'),description=text('description'),
                    apiVersion=info['api_version'])

    def _prepare(self, key, name, image):
        module = import_package(image.path, name)
        api = Registration(key, image.path)
        result = module.register(api)
        if result is not None:
            if inspect.iscoroutine(result): result.close()
            raise ValueError('register 必须同步注册并返回 None')
        api._sealed = True
        item = Loaded(api, name, image=image)
        item.host = HostContext(key, self.root / 'data' / 'extensions' / key, self.services, item.spawn)
        return item

    async def _activate(self, item):
        for callback in item.api._hooks['startup']:
            async with asyncio.timeout(15):
                await invoke(callback, item.host)

    async def start(self, _app):
        for manifest in sorted((self.root/'extensions').glob('*/plugin.json')):
            key = manifest.parent.name
            active = self.enabled(key)
            self.installed[key] = dict(key=key,title=key,version='',description='',apiVersion=None)
            name, item, image = self.prefix+key, None, None
            try:
                folder = self.folder(key)
                self.installed[key] = self._manifest(folder,key)
                if not active: continue
                image = PackageImage(folder)
                item = self._prepare(key,name,image)
                await self._activate(item)
                self.loaded[key] = item
            except Exception as exc:
                if item: await self._shutdown(item)
                forget_package(name)
                if image: image.close()
                self.errors[key] = f'{type(exc).__name__}: {exc}'
                log.exception('Extension %s unavailable', key)

    async def reload(self, key, image):
        # The caller owns the image until this returns. No startup/shutdown overlap.
        old = self.loaded.get(key)
        if not self.enabled(key):
            raise ValueError('插件已停用，请先启用')
        if old and old.calls: raise ValueError('插件操作执行中，请稍后重试')
        name = self.prefix+key+'_'+uuid4().hex
        if key in self.restart_required:
            raise ValueError('插件未能安全停止，请重启网页工作台')
        try:
            meta = self._manifest(image.path,key)
            candidate = self._prepare(key,name,image)
        except BaseException:
            forget_package(name)
            raise
        if old and not await self._shutdown(old):
            self.restart_required.add(key)
            self.errors[key] = '旧版未能安全停止；未启动新版，请重启网页工作台'
            forget_package(name)
            raise ValueError(self.errors[key])
        try:
            await self._activate(candidate)
        except BaseException:
            clean = await self._shutdown(candidate)
            forget_package(name)
            if not clean:
                self.restart_required.add(key)
                self.errors[key] = '新版启动失败且未能安全清理，请重启网页工作台'
                raise ValueError(self.errors[key])
            if old:
                old.stopping = False
                try: await self._activate(old)
                except Exception as exc:
                    if not await self._shutdown(old): self.restart_required.add(key)
                    self.loaded.pop(key,None); forget_package(old.module_name); old.image.close()
                    self.errors[key] = f'旧版恢复失败：{exc}'
                    raise ValueError(self.errors[key]) from exc
            raise
        self.loaded[key], self.installed[key] = candidate, meta
        self.errors.pop(key,None)
        if old:
            forget_package(old.module_name)
            old.image.close()

    async def unload(self, key):
        item = self.loaded[key]
        if item.calls: raise ValueError('插件操作执行中，请稍后再停用')
        if not await self._shutdown(item):
            self.restart_required.add(key)
            self.errors[key] = '插件未能安全停止，已撤下入口；请重启工作台后再启用'
            raise ValueError(self.errors[key])
        self.loaded.pop(key)
        forget_package(item.module_name)
        item.image.close()
        self.errors.pop(key, None)

    async def stop(self, _app):
        for item in reversed(self.loaded.values()):
            await self._shutdown(item)
            forget_package(item.module_name)
            item.image.close()
        self.loaded.clear()

    def notify(self, event, **payload):
        # A web request has already committed. A slow or failed callback must not
        # delay its response, and shutdown owns all event tasks, including errors.
        async def deliver(item, handler):
            async with asyncio.timeout(10):
                await invoke(handler, item.host, dict(payload))
        for item in self.loaded.values():
            if not item.stopping:
                for handler in item.api._hooks[event]:
                    item.spawn(deliver(item, handler))

    def inventory(self):
        rows = []
        for key, meta in self.installed.items():
            item = self.loaded.get(key) if key not in self.restart_required else None
            api = item.api if item and not item.stopping else None
            pages = sorted(api._pages.values(), key=lambda p: (p.order, p.key)) if api else []
            roots = [p for p in pages if not p.parent]
            description = meta['description'] or (roots[0].summary if len(roots) == 1 else '')
            rows.append(dict(meta, description=description, enabled=self.enabled(key), loaded=bool(api), error=self.errors.get(key, ''),
                             pages=[dict(key=p.key, title=p.title, admin=p.admin, parent=p.parent) for p in pages],
                             actions=sorted(api._actions) if api else [],
                             events=sorted(k for k, handlers in api._hooks.items() if handlers) if api else []))
        return rows

    def pages(self, admin):
        pages = [(p.order, key, p.key, p) for key, item in self.loaded.items() for p in item.api._pages.values()
                 if not item.stopping and (admin or not p.admin)]
        return [dict(plugin=key, key=page_key, title=p.title, summary=p.summary,
                     entry=self.asset_base(key)+p.entry, assetBase=self.asset_base(key), **({'parent': p.parent} if p.parent else {})) for _, key, page_key, p in sorted(pages)]

    def asset_base(self,key):
        image = self.loaded[key].image
        prefix = f'/v/{image.revision}' if image.hot else ''
        return f'/extensions/{key}{prefix}/assets/'

    def asset(self, key, name, admin):
        item = self.loaded.get(key)
        if item and not item.stopping and name in item.api._assets and (admin or not item.api._assets[name]):
            try:
                return item.api.asset_path(name)
            except (ValueError, OSError):
                pass
        return None
