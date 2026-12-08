"""Persistent LoRA download jobs shared by the desktop and chat commands."""
import asyncio
import copy
from collections import deque
import json
import logging
from pathlib import Path
import time
import uuid

from .civitai_bases import same_base_model
from .civitai_client import CivitaiClient, CivitaiError, identifier, local_name, select_file
from .persistence import atomic_json
from .prompt_library import PromptLibrary

ACTIVE = {'queued', 'downloading', 'checking'}
STATES = {'queued': '准备中', 'downloading': '下载中', 'checking': '检查 ComfyUI',
          'installed': '已下载，待识别', 'saved': '已下载', 'ready': '可使用', 'failed': '失败',
          'cancelled': '已取消', 'interrupted': '上次运行中断'}
READ_CONCURRENCY = 4
READ_PENDING = 24
READ_LIMIT = 30
READ_WINDOW = 60.0
READ_INTERVAL = 0.1
BASE_FORCE_COOLDOWN = 60.0


class CivitaiLibrary:
    def __init__(self, runtime):
        self.runtime = runtime
        self.path = Path(runtime.get_plugin_data_dir()) / 'civitai-downloads.json'
        self.tasks = {}
        self.checks = {}
        self.jobs = []
        self.base_cache = {}
        self._base_tasks = {}
        self._base_force_at = {}
        self._base_lock = asyncio.Lock()
        self._read_slots = asyncio.Semaphore(READ_CONCURRENCY)
        self._read_lock = asyncio.Lock()
        self._read_events = deque()
        self._read_pending = 0
        self._read_next_at = 0.0
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                required = {'id', 'version_id', 'status', 'preset', 'unet', 'download_dir', 'comfy_url'}
                if not isinstance(data, list) or any(not isinstance(j, dict) or not required.issubset(j) for j in data):
                    raise ValueError()
                self.jobs = data[:100]
                for job in self.jobs:
                    if job.get('status') == 'checking':
                        job.update(status='installed', message='上次识别检查已中断，文件已保存；可点击「检查识别」继续。')
                    elif job.get('status') in ACTIVE:
                        job.update(status='interrupted', message='上次运行已中断，可重新下载；旧临时文件会在重试时替换。')
            except (ValueError, UnicodeError):
                self.path.rename(self.path.with_name(f'civitai-downloads.invalid-{uuid.uuid4().hex[:8]}.json'))
                logging.getLogger('studio').warning('C站下载记录格式损坏，已保留原文件并新建记录')

    def settings(self):
        config = copy.deepcopy(self.runtime.config['civitai'])
        if not config['enabled']:
            raise CivitaiError('请先在桌面「LoRA 超市 → 接入配置」启用超市并保存')
        return config

    def client(self, config=None):
        return CivitaiClient.from_config(config or self.settings())

    async def _public_read(self, operation):
        """Bound anonymous/public catalog reads before they reach Civitai."""
        async with self._read_lock:
            if self._read_pending >= READ_PENDING:
                raise CivitaiError('C站读取请求较多，请稍后再试')
            self._read_pending += 1
        try:
            async with self._read_slots:
                async with self._read_lock:
                    now = time.monotonic()
                    cutoff = now - READ_WINDOW
                    while self._read_events and self._read_events[0] <= cutoff:
                        self._read_events.popleft()
                    if len(self._read_events) >= READ_LIMIT:
                        retry = max(1, int(self._read_events[0] + READ_WINDOW - now + 0.999))
                        raise CivitaiError(f'C站读取请求过于频繁，请 {retry} 秒后再试')
                    scheduled = max(now, self._read_next_at)
                    self._read_next_at = scheduled + READ_INTERVAL
                    self._read_events.append(scheduled)
                delay = scheduled - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                return await operation()
        finally:
            async with self._read_lock:
                self._read_pending -= 1

    def portable_directory(self):
        return self.path.parent / 'lora-library'

    def snapshot(self):
        return [self.public_job(job) for job in self.jobs]

    def public_job(self, job):
        result = copy.deepcopy(job)
        if result.get('portable'):
            result['download_dir'] = str(self.portable_directory())
        if result.get('status') == 'ready':
            try:
                self.usage(result)
            except CivitaiError as exc:
                result.update(status='installed', message=str(exc))
        return result

    def persist(self):
        atomic_json(self.path, self.jobs[:100])

    def find(self, job_id):
        job = next((j for j in self.jobs if j['id'] == job_id), None)
        if job is None:
            raise CivitaiError('未找到下载任务，请先查看下载状态')
        return job

    async def base_models(self, *, force=False):
        config = self.settings()
        source = config['source']
        cached = self.base_cache.get(source)
        if not force and cached and time.monotonic() - cached[0] < 3600:
            return list(cached[1])
        async with self._base_lock:
            task = self._base_tasks.get(source)
            if task is None or task.done():
                now = time.monotonic()
                last_force = self._base_force_at.get(source, 0.0)
                if force and now - last_force < BASE_FORCE_COOLDOWN:
                    retry = max(1, int(BASE_FORCE_COOLDOWN - (now - last_force) + 0.999))
                    raise CivitaiError(f'底模系列刚刷新过，请 {retry} 秒后再试')
                if force:
                    self._base_force_at[source] = now
                async def fetch():
                    names = await self._public_read(lambda: self.client(config).base_models())
                    self.base_cache[source] = (time.monotonic(), tuple(names))
                    return names
                task = asyncio.create_task(fetch())
                self._base_tasks[source] = task
        try:
            return list(await asyncio.shield(task))
        finally:
            if task.done():
                async with self._base_lock:
                    if self._base_tasks.get(source) is task:
                        self._base_tasks.pop(source, None)

    async def search(self, query, base_model='', cursor=None, *, sort='popular'):
        return await self._public_read(lambda: self.client().search(query, base_model, cursor, sort=sort))

    async def versions(self, model_id):
        return await self._public_read(lambda: self.client().model(model_id))

    async def version_details(self, model_id, version_id):
        version = await self._public_read(lambda: self.client().version(version_id))
        if version['id'] != identifier(version_id) or version['model_id'] != identifier(model_id) or version['type'] != 'LORA':
            raise CivitaiError('返回的版本不属于当前 LoRA')
        return version

    async def preview(self, url):
        return await self._public_read(lambda: self.client().preview(url))

    def start(self, version_id, model_token, file_id=None, owner='desktop'):
        config = self.settings()
        version_id = identifier(version_id)
        file_id = identifier(file_id) if file_id is not None else None
        if any(not task.done() for task in self.tasks.values()):
            raise CivitaiError('已有 LoRA 正在下载，请等待完成或先取消当前下载')
        if not model_token and owner != 'desktop':
            raise CivitaiError('请指定适配预设，例如：/c站 下载 版本ID --model 1')
        portable = not config['download_dir']
        if portable:
            if model_token:
                raise CivitaiError('关联预设前，请在「接入配置」指定 ComfyUI 的 models/loras 目录；也可选择「仅下载」')
            directory = self.portable_directory()
            try:
                directory.mkdir(exist_ok=True)
            except OSError:
                raise CivitaiError('无法创建便携 LoRA 库，请检查程序 data 目录权限') from None
        else:
            directory = Path(config['download_dir']).expanduser()
        if not directory.is_absolute() or not directory.is_dir():
            raise CivitaiError('下载目录不存在；请选择现有文件夹，或留空使用便携 LoRA 库')
        preset = copy.deepcopy(self.runtime.service._select_model(model_token)) if model_token else {}
        job = {'id': uuid.uuid4().hex[:12], 'version_id': version_id, 'file_id': file_id,
               'owner': owner, 'status': 'queued', 'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
               'preset': preset.get('name', ''), 'unet': preset.get('unet', ''),
               'download_dir': str(directory), 'portable': portable, 'auto_match': not portable and not model_token,
               'source': config['source'],
               'comfy_url': self.runtime.config['generation']['comfy_url'],
               'downloaded': 0, 'total': 0, 'message': '正在读取版本信息'}
        self.jobs.insert(0, job)
        self.jobs = self.jobs[:100]
        try:
            self.persist()
        except OSError:
            self.jobs.remove(job)
            raise CivitaiError('无法保存下载记录，请检查 data 目录权限') from None
        task = asyncio.create_task(self._run(job, config, preset))
        self.tasks[job['id']] = task
        task.add_done_callback(lambda _: self.tasks.pop(job['id'], None))
        return copy.deepcopy(job)

    async def _run(self, job, config, preset):
        try:
            client = self.client(config)
            version = await client.version(job['version_id'])
            if version['id'] != job['version_id']:
                raise CivitaiError('C站返回的版本 ID 不一致，请重新选择')
            family = preset.get('civitai_base_model', '').strip()
            if preset and (not family or not version['base_model']):
                raise CivitaiError('所选预设或 C站版本未标记底模系列，不能确认适配；可改为自动匹配下载')
            if family and not same_base_model(family, version['base_model']):
                raise CivitaiError(f'底模系列不一致：预设标记为 {family}，LoRA 需要 {version["base_model"]}，未下载')
            file = select_file(version, job['file_id'])
            job.update(model_name=version['model_name'], version_name=version['name'],
                       base_model=version['base_model'], trigger_words=version['trigger_words'],
                       file_id=file['id'], file_name=local_name(version['id'], file),
                       sha256=file['sha256'], status='downloading', message='正在下载并校验 SHA256')
            self.persist()

            def progress(received, total):
                job.update(downloaded=received, total=total)

            await client.download(version['id'], file, job['download_dir'],
                                  max_bytes=config['max_file_mb'] * 1024 * 1024,
                                  timeout=None, progress=progress)
            job.update(status='saved', message='文件已下载并通过校验；未分配底模')
            await self._import_triggers(job, str(Path(job['file_name']).as_posix()))
            if preset or job['auto_match']:
                job.update(status='installed', message='文件已下载并通过校验，正在检查 ComfyUI')
                self.persist()
                await self.refresh(job['id'])
        except asyncio.CancelledError:
            if job['status'] not in ('installed', 'ready', 'saved'):
                job.update(status='cancelled', message='下载已取消，未完成的临时文件已清理')
            elif job['status'] == 'installed':
                job['message'] = '文件已保存，识别检查已取消；可手动点击「检查识别」'
            raise
        except CivitaiError as exc:
            job.update(status='failed', message=str(exc))
        except Exception:
            installed = job['status'] in ('installed', 'ready', 'saved')
            job.update(status=job['status'] if installed else 'failed', message=(
                '文件已保存，但记录或适配设置保存失败，请检查目录权限后点击「检查识别」' if installed else
                '下载未完成，请检查网络、目录权限和资源是否可用后重试'))
            logging.getLogger('studio').warning('C站下载任务 %s 未完成', job['id'])
        finally:
            try:
                self.persist()
            except OSError:
                job['message'] += '；下载记录保存失败，请检查 data 目录权限'

    async def _import_triggers(self, job, name):
        words = [word.strip() for word in job.get('trigger_words', []) if word.strip()]
        if not words:
            return
        def store():
            library = PromptLibrary(self.path.parent.parent)
            try:
                library.save_lora_entry({
                    'name': job.get('model_name', '').strip()[:120] or Path(name).stem[:120],
                    'filename': name,
                    'segments': [{'title': 'C站原版激活词', 'text': ', '.join(words)}],
                }, overwrite=False)
            finally:
                library.close()
        try:
            await asyncio.to_thread(store)
            job.pop('trigger_import_warning', None)
        except Exception:
            job['trigger_import_warning'] = '文件已下载，但未能写入激活词库；原版触发词仍可从下载记录复制。'
            logging.getLogger('studio').warning('C站下载任务 %s 激活词录入失败', job['id'])

    async def refresh(self, job_id):
        job = self.find(job_id)
        if job_id in self.checks:
            raise CivitaiError('这个 LoRA 正在检查识别，请等待完成或取消检查')
        if job['status'] == 'saved':
            raise CivitaiError('这是仅下载的文件，未指定关联预设')
        if job['status'] not in ('installed', 'ready'):
            raise CivitaiError('请等待下载完成，再检查 ComfyUI 是否识别')
        job.update(status='checking', message='文件已保存，正在检查 ComfyUI 识别与预设适配')
        task = asyncio.create_task(self._check(job))
        self.checks[job_id] = task
        try:
            await task
        except asyncio.CancelledError:
            job.update(status='installed', message='文件已保存，识别检查已取消；可稍后点击「检查识别」')
            # Cancelling the check should leave its UI/chat caller able to report
            # the result. Cancellation of that caller still propagates normally.
            if asyncio.current_task().cancelling():
                raise
        finally:
            self.checks.pop(job_id, None)
            try:
                self.persist()
            except OSError:
                job['message'] += '；下载记录保存失败，请检查 data 目录权限'
        return copy.deepcopy(job)

    async def _check(self, job):
        try:
            self.persist()
            if self.runtime.config['generation']['comfy_url'] != job['comfy_url']:
                raise CivitaiError('ComfyUI 地址已变化，请切回下载时的地址后再检查识别')
            client = self.runtime.service._comfy_client()
            names = await client.list_loras()
            expected = job['file_name'].replace('\\', '/')
            name = next((n for n in names if n.replace('\\', '/') == expected), None)
            if not name:
                raise CivitaiError('文件已保存，但 ComfyUI 尚未识别。请核对共享目录/extra_model_paths，必要时重启 ComfyUI 后点「检查识别」')
            self.runtime.service._lora_cache = (0.0, [])
            if job.get('auto_match'):
                family = job.get('base_model', '').strip()
                matches = [p for p in self.runtime.service._get_presets()
                           if family and p.get('civitai_base_model', '').strip()
                           and same_base_model(p['civitai_base_model'], family)]
                if not matches:
                    job.update(status='saved', lora_name=name, message='ComfyUI 已识别；没有标记同系列的预设，未分配底模')
                    return
                targets = [(p['name'], p['unet'], await client.resolve_unet(p['unet'])) for p in matches]
                self.runtime.bind_civitai_many(job, name, targets)
                job.update(status='ready', lora_name=name, preset=matches[0]['name'], unet=matches[0]['unet'],
                           message='ComfyUI 已识别，已关联同系列预设：' + '、'.join(p['name'] for p in matches))
            else:
                unet = await client.resolve_unet(job['unet'])
                self.runtime.bind_civitai(job, name, unet)
                job.update(status='ready', lora_name=name, message='ComfyUI 已识别，已关联所选预设；可使用触发词绘图')
        except asyncio.CancelledError:
            raise
        except CivitaiError as exc:
            job.update(status='installed', message=str(exc))
        except Exception:
            job.update(status='installed', message='文件已保存，暂时无法连接 ComfyUI 或保存适配配置；恢复后点「检查识别」')

    async def cancel(self, job_id):
        self.find(job_id)
        task = next((task for task in (self.tasks.get(job_id), self.checks.get(job_id))
                     if task is not None and not task.done()), None)
        if task is None:
            raise CivitaiError('这个下载已经结束')
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        job = self.find(job_id)
        if job['status'] == 'checking':
            job.update(status='installed', message='文件已保存，识别检查已取消；可稍后点击「检查识别」')
            self.persist()
        elif job['status'] in ACTIVE:  # Also covers cancellation before the coroutine first ran.
            job.update(status='cancelled', message='下载已取消')
            self.persist()
        return copy.deepcopy(job)

    async def close(self):
        base_tasks = [task for task in self._base_tasks.values() if not task.done()]
        for task in base_tasks:
            task.cancel()
        if base_tasks:
            await asyncio.gather(*base_tasks, return_exceptions=True)
        self._base_tasks.clear()
        for job_id in set(self.tasks) | set(self.checks):
            if any(task is not None and not task.done()
                   for task in (self.tasks.get(job_id), self.checks.get(job_id))):
                await self.cancel(job_id)

    def usage(self, job):
        if job.get('status') != 'ready':
            return job.get('message', '')
        if self.runtime.config['generation']['comfy_url'] != job['comfy_url']:
            raise CivitaiError('ComfyUI 地址已变化，请切回下载时的地址并检查识别后再使用这个 LoRA')
        presets = self.runtime.service._get_presets()
        index = next((i for i, p in enumerate(presets, 1) if p['name'] == job['preset'] and p['unet'] == job['unet']), None)
        if index is None:
            raise CivitaiError('所选预设已更改，请在 LoRA 适配页重新关联')
        family = presets[index - 1].get('civitai_base_model', '').strip()
        if family and not same_base_model(family, job.get('base_model', '')):
            raise CivitaiError('预设的 C站底模系列已变化，请检查适配关系后再使用这个 LoRA')
        if job['lora_name'] not in self.runtime.service._compatible_loras(job['unet']):
            raise CivitaiError('LoRA 适配已取消，请在下载记录中检查识别或在 LoRA 适配页重新关联')
        prompt = ', '.join(job.get('trigger_words') or []) or '在这里填写画面描述'
        prefix = self.runtime.config['generation'].get('command_prefix', '/comfy')
        return f'{prefix} --model {index} [{job["lora_name"]}:0.8] {prompt}'


def status_text(job):
    progress = ''
    if job.get('total'):
        progress = f' · {min(100, job.get("downloaded", 0) * 100 / job["total"]):.0f}%'
    return f'{job["id"]} · {STATES.get(job["status"], job["status"])}{progress}\n{job.get("model_name", "版本 " + str(job["version_id"]))} → {job["preset"] or ('便携库' if job.get('portable') else '仅下载')}\n{job.get("message", "")}'
