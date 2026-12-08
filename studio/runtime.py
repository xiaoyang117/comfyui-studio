"""Own the async bot and drawing lifecycle outside the GUI thread."""
import asyncio
import copy
import logging
from logging.handlers import RotatingFileHandler
import sqlite3
from .config import ConfigStore
from .ai_planner import AiPlanner
from .domain import ROOT
from .generation import GenerationService, _JOBS, _job_public
from .qq_adapter import QQAdapter, safe_error
from .settings import http_url, validate_config
from .task_history import TaskHistory, merge_records
from .local_generation import start_local_job
from .reference_prompt import generate_reference_prompt
from .prompt_optimizer import optimize_drawing_prompt
from .civitai_library import CivitaiLibrary
from .civitai_client import CivitaiError
from .civitai_bases import same_base_model
from .device_monitor import DeviceMonitor
from .web_workspaces import WorkspaceStore

WEB_USER_JOB_LIMIT = 3
WEB_TOTAL_JOB_LIMIT = 64

class Runtime:
    def __init__(self, status=lambda value:None, *, web_only=False):
        self.store = ConfigStore()
        if web_only:
            self.store.ignore_secrets = frozenset({('bot', 'app_secret'), ('generation', 'bed_token')})
        self.config = self.store.load_effective()
        self.status_callback = status
        self.status = '已停止'
        self.bot = self.bot_task = None
        self.service = GenerationService(self, copy.deepcopy(self.config['generation']),
                                         self.config.get('ai'), self.config.get('vlm'))
        self.civitai_revision = 0
        self.civitai_bindings = []
        self.civitai = CivitaiLibrary(self)
        self.accepting = False
        self._local_pending = 0
        self._reference_tasks = set()
        self._web_active = {}
        self._web_jobs = {}
        self._web_reference_owners = set()
        self._workspace_store = None
        self._history_cache = None
        self._device_monitor = None
        self.operation_lock = asyncio.Lock()

    def get_plugin_data_dir(self):
        return str(ROOT/'data')

    def set_status(self, value):
        self.status = value
        self.status_callback(value)
        logging.getLogger('studio').info('官 Bot：%s',value)

    async def send_message_chain(self, sid, chain):
        if self.bot is None:
            raise RuntimeError('官 Bot 已停止，图片已保存在本地任务记录')
        return await self.bot.send_message_chain(sid,chain)

    async def on_message(self, event):
        if self.accepting:
            await self.service.handle_command(event)

    def active_jobs(self):
        # Worker tasks remain active through QQ delivery, even if the job
        # is marked done or was evicted from the bounded display history.
        return ([{'status': 'processing'} for task in self.service._tasks if not task.done()]
                + [{'status': 'planning'} for _ in self.service._ai_pending]
                + [{'status': 'preparing'} for _ in range(self._local_pending)]
                + [{'status': 'planning'} for task in self._reference_tasks if not task.done()]
                + [{'status': 'downloading'} for job_id in set(self.civitai.tasks) | set(self.civitai.checks)
                   if any(task is not None and not task.done() for task in
                          (self.civitai.tasks.get(job_id), self.civitai.checks.get(job_id)))])

    async def start(self):
        async with self.operation_lock:
            if self.bot_task and not self.bot_task.done(): return self.status
            if not self.config['bot'].get('app_id') or not self.config['bot'].get('app_secret'):
                raise ValueError('请先在「官 Bot」页保存 AppID 和 AppSecret')
            self.bot = QQAdapter(self.config['bot'],self.on_message,self.set_status)
            self.accepting = True
            self.bot_task = asyncio.create_task(self.bot.run())
            return '正在连接'

    async def stop(self, force=False):
        async with self.operation_lock:
            result = await self._stop_locked(force)
            try:
                self._write_task_snapshot([_job_public(j) for j in reversed(_JOBS)])
            except OSError as exc:
                logging.getLogger('studio').warning('停止时保存任务记录失败：%s', type(exc).__name__)
            return result

    async def _stop_locked(self, force=False):
        if self.active_jobs() and not force:
            raise ValueError('还有绘图任务正在生成或发送，或有 LoRA 正在下载或检查；请等待完成或在 C站页取消后停止')
        self.accepting = False
        if force:
            await self.close_device_monitor()
            reference_tasks = list(self._reference_tasks)
            for task in reference_tasks:
                task.cancel()
            if reference_tasks:
                await asyncio.gather(*reference_tasks, return_exceptions=True)
            await self.service.terminate()
            await self.civitai.close()
            self.close_workspaces()
        if self.bot_task:
            self.bot_task.cancel()
            await asyncio.gather(self.bot_task,return_exceptions=True)
        if self.bot: await self.bot.close()
        self.bot = self.bot_task = None
        self.set_status('已停止')
        return '已停止'

    async def authorize_bot(self, credentials):
        """Validate, persist and switch accounts without moving in-flight jobs."""
        if self.active_jobs():
            raise ValueError('还有绘图任务正在生成或发送，请等待完成后再切换机器人')
        candidate = dict(self.config['bot'], app_id=credentials.app_id,
                         app_secret=credentials.app_secret, sandbox=False)
        probe = QQAdapter(candidate, self.on_message)
        try:
            await probe.probe()
        except Exception:
            raise ValueError('扫码已完成，但机器人连接验证失败。原账号未更换，请稍后重试') from None
        finally:
            await probe.close()
        async with self.operation_lock:
            if self.active_jobs():
                raise ValueError('还有绘图任务正在生成或发送，请等待完成后再切换机器人')
            config = copy.deepcopy(self.config)
            changed = str(config['bot'].get('app_id', '')) != credentials.app_id
            config['bot'].update(app_id=credentials.app_id,
                                 app_secret=credentials.app_secret, sandbox=False)
            if changed:
                config['bot']['adapter_id'] = 'qq-' + credentials.app_id
            self.validate_config(config)
            await self._stop_locked()
            # ConfigStore encrypts the secret; a failed save keeps old in-memory settings.
            self.store.save(config)
            self.config = config
            self.bot = QQAdapter(config['bot'], self.on_message, self.set_status)
            self.accepting = True
            self.bot_task = asyncio.create_task(self.bot.run())
            self.set_status('正在连接')
            return copy.deepcopy(config['bot'])

    async def save(self, config, civitai_revision=None):
        config = self.validate_config(config, previous=self.config)
        bot_changed = config['bot'] != self.config['bot']
        running = self.bot_task is not None and not self.bot_task.done()
        if bot_changed and running:
            await self.stop()
        # A download may finish while the user has an old settings form open.
        # Preserve only bindings created after that form's observed revision.
        if civitai_revision is not None:
            rules = config['generation']['lora_compatibility']
            for update in self.civitai_bindings:
                if update['revision'] > civitai_revision:
                    names = rules.setdefault(update['unet'], [])
                    if update['name'] not in names:
                        names.append(update['name'])
        self.store.save(config)
        self.config = config
        self.service.plugin_cfg = copy.deepcopy(config['generation'])
        self.service.ai_config = dict(config.get('ai') or {})
        self.service.vlm_config = dict(config.get('vlm') or {})
        if bot_changed and running: await self.start()
        return '配置已保存，新任务使用新配置'

    async def save_form(self, config, civitai_revision):
        message = await self.save(config, civitai_revision)
        return {'message': message, 'config': copy.deepcopy(self.config), 'civitai_revision': self.civitai_revision,
                'civitai_bindings': copy.deepcopy(self.civitai_bindings)}

    def bind_civitai(self, job, name, resolved_unet):
        self.bind_civitai_many(job, name, [(job['preset'], job['unet'], resolved_unet)])

    def bind_civitai_many(self, job, name, targets):
        if self.config['generation']['comfy_url'] != job['comfy_url']:
            raise CivitaiError('ComfyUI 地址已变化，文件保留；切回原地址后再检查识别')
        presets = {(p['name'], p['unet']): p for p in self.service._get_presets()}
        config = copy.deepcopy(self.config)
        rules = config['generation']['lora_compatibility']
        updates = []
        for preset_name, configured_unet, resolved_unet in targets:
            preset = presets.get((preset_name, configured_unet))
            if preset is None:
                raise CivitaiError('下载时选择的预设已更改，请在 LoRA 管理中手动关联')
            family = preset.get('civitai_base_model', '').strip()
            if not family or not job['base_model'] or not same_base_model(family, job['base_model']):
                raise CivitaiError('预设的 C站底模系列已变化，请重新检查适配关系')
            for unet in dict.fromkeys((configured_unet, resolved_unet)):
                names = rules.setdefault(unet, [])
                if name not in names:
                    names.append(name)
                    updates.append({'unet': unet, 'name': name})
        if updates:
            self.store.save(config)
            self.config = config
            self.service.plugin_cfg = copy.deepcopy(config['generation'])
            self.civitai_revision += 1
            self.civitai_bindings.extend(dict(update, revision=self.civitai_revision) for update in updates)

    async def start_civitai(self, version_id, preset, file_id=None):
        return self.civitai.start(version_id, preset, file_id)

    async def civitai_usage(self, job_id):
        job = self.civitai.public_job(self.civitai.find(job_id))
        return {'job': job, 'command': self.civitai.usage(job)}

    validate_config = staticmethod(validate_config)

    async def probe_comfy(self):
        result = await self.service.api_test_comfy()
        if not result['ok']: raise ValueError(result['error'])
        return 'ComfyUI 已连接 · '+result['resolved_model']

    async def probe_ai(self, config):
        planner = AiPlanner(config)
        plan = await planner.plan('画一个放在白色桌上的蓝色杯子', {
            '可选底模': [{'id': 1, 'name': '连接测试示例', '提示词写法': '用自然语言描述画面'}],
            '可选LoRA': [], '最大张数': 1, '最大单边像素': 512, '最大总像素': 512 ** 2,
        })
        if plan.model != 1:
            raise ValueError('模型已连接，但没有返回有效的底模预设编号')
        return '模型已连接，可以返回绘图计划。'

    async def probe_bot(self):
        bot = QQAdapter(self.config['bot'],self.on_message)
        try: return await bot.probe()
        except Exception as exc: raise ValueError(safe_error(exc)) from None
        finally: await bot.close()

    async def catalog(self, comfy_url=None):
        service = copy.copy(self.service)
        service.plugin_cfg = copy.deepcopy(self.service.plugin_cfg)
        if comfy_url is not None:
            service.plugin_cfg['comfy_url'] = http_url(comfy_url, 'ComfyUI 地址')
        result = await service.api_comfy_info()
        if not result['ok']: raise ValueError(result['error'])
        return result

    async def profiles(self):
        return copy.deepcopy(list(self.service._profile_store.profiles.values()))

    async def update_profile(self, key, values):
        return await self.service._admin_save_profile(key,values)

    @property
    def workspace_store(self):
        if self._workspace_store is None:
            self._workspace_store = WorkspaceStore(ROOT)
            self._workspace_store.sync_jobs(self._history())
        return self._workspace_store

    def _history(self):
        if self._history_cache is None:
            self._history_cache = TaskHistory(ROOT).load()
        return self._history_cache

    def close_workspaces(self):
        store, self._workspace_store = self._workspace_store, None
        if store is not None:
            store.close()

    async def generate_local(self, request, *, owner=None, on_finished=None):
        if owner is not None:
            if not WorkspaceStore.valid_workspace(owner):
                raise ValueError('工作区无效，请刷新页面')
            if self._web_active.get(owner, 0) >= WEB_USER_JOB_LIMIT:
                raise ValueError('当前工作区最多同时保留 3 个等待或生成任务，请等待完成')
            if len(self.service._tasks) + self._local_pending >= WEB_TOTAL_JOB_LIMIT:
                raise ValueError('生成队列已满，请稍后再试')
            # Reserve before the first network await, including preprocessing.
            self._web_active[owner] = self._web_active.get(owner, 0) + 1
        released = False
        started = False

        def track(job):
            # The legacy display ring holds only 50 records. Keep references
            # to at most the 64 admitted live web jobs until completion.
            self._web_jobs[job['id']] = job

        def finished(job=None):
            nonlocal released
            if released or owner is None:
                return
            released = True
            remaining = self._web_active.get(owner, 1) - 1
            if remaining:
                self._web_active[owner] = remaining
            else:
                self._web_active.pop(owner, None)
            if job is not None:
                if self._web_jobs.get(job['id']) is job:
                    self._web_jobs.pop(job['id'], None)
                try:
                    self.workspace_store.record_job(owner, _job_public(job))
                except (OSError, ValueError, sqlite3.Error) as exc:
                    logging.getLogger('studio').error('工作区任务归属保存失败：%s', type(exc).__name__)
                if on_finished is not None:
                    on_finished(job)

        self._local_pending += 1
        try:
            async def optimize(worker, body):
                return await self.optimize_prompt(body, owner=owner, _service=worker)
            extra = ({'optimize_callback': optimize} if isinstance(request, dict)
                     and request.get('optimize_prompt') is True else {})
            if owner is None:
                return await start_local_job(self.service, request, **extra)
            result = await start_local_job(self.service, request, owner=owner, on_started=track,
                                           on_finished=finished, **extra)
            started = True
            self.workspace_store.record_job(owner, result)
            return result
        finally:
            self._local_pending -= 1
            if owner is not None and not started:
                finished()

    async def reference_prompt(self, request, *, owner=None):
        if owner is not None:
            if not WorkspaceStore.valid_workspace(owner):
                raise ValueError('工作区无效，请刷新页面')
            if owner in self._web_reference_owners:
                raise ValueError('当前工作区已有 AI 处理任务，请等待完成')
        if len(self._reference_tasks) >= 3:
            raise ValueError('AI 处理任务已满，请稍后再试')
        task = asyncio.current_task()
        self._reference_tasks.add(task)
        if owner is not None:
            self._web_reference_owners.add(owner)
        try:
            return await generate_reference_prompt(self.service, request, self.config.get('ai'),
                                                   self.config.get('vlm'))
        finally:
            self._reference_tasks.discard(task)
            self._web_reference_owners.discard(owner)

    async def optimize_prompt(self, request, *, owner=None, _service=None):
        if owner is not None:
            if not WorkspaceStore.valid_workspace(owner):
                raise ValueError('工作区无效，请刷新页面')
            if owner in self._web_reference_owners:
                raise ValueError('当前工作区已有 AI 处理任务，请等待完成')
        if len(self._reference_tasks) >= 3:
            raise ValueError('AI 处理任务已满，请稍后再试')
        task = asyncio.current_task()
        self._reference_tasks.add(task)
        if owner is not None:
            self._web_reference_owners.add(owner)
        try:
            service = _service or self.service
            config = service.ai_config if _service is not None else self.config.get('ai')
            return await optimize_drawing_prompt(service, request, config)
        finally:
            self._reference_tasks.discard(task)
            self._web_reference_owners.discard(owner)

    async def device_status(self):
        if self._device_monitor is None:
            self._device_monitor = DeviceMonitor()
        return await self._device_monitor.snapshot(self.config['generation'].get('comfy_url', ''))

    async def close_device_monitor(self):
        monitor, self._device_monitor = self._device_monitor, None
        if monitor is not None:
            await monitor.close()

    @staticmethod
    def _write_task_snapshot(jobs):
        return TaskHistory(ROOT).save(jobs)

    async def snapshot(self, *, owner=None, persist=True, include_legacy=False, shared=False):
        jobs = merge_records([_job_public(j) for j in reversed(list(self._web_jobs.values()))],
                             [_job_public(j) for j in reversed(_JOBS)])
        if persist:
            history = self._write_task_snapshot(jobs)
            self._history_cache = history
        else:
            history = merge_records(jobs, self._history())
        active = len(self.active_jobs())
        if shared:
            visible = lambda job: bool(job.get('owner')) or job.get('source') == 'local'
            jobs = [job for job in jobs if visible(job)]
            history = merge_records(jobs, self.workspace_store.jobs(None), [job for job in history if visible(job)])
        elif owner is not None:
            if not WorkspaceStore.valid_workspace(owner):
                raise ValueError('工作区无效，请刷新页面')
            visible = lambda job: (job.get('owner') == owner or (
                include_legacy and not job.get('owner') and job.get('source') == 'local'))
            own_current = [job for job in jobs if visible(job)]
            history = merge_records(own_current, self.workspace_store.jobs(owner),
                                    [job for job in history if visible(job)])
            jobs = own_current
            active = self._web_active.get(owner, 0)
            if include_legacy:
                active += sum(not job.get('owner') and job.get('status') in ('pending', 'preparing', 'running')
                              for job in own_current)
        return {'status':self.status,'jobs':history, 'current_total':len(jobs),
                'users':len(self.service._profile_store.profiles),'active':active,
                'civitai_jobs': self.civitai.snapshot(), 'civitai_revision': self.civitai_revision,
                'civitai_bindings': copy.deepcopy(self.civitai_bindings)}

def setup_logging(handler=None):
    directory=ROOT/'data/logs';directory.mkdir(parents=True,exist_ok=True)
    logger=logging.getLogger('studio');logger.setLevel(logging.INFO)
    disk=RotatingFileHandler(directory/'studio.log',maxBytes=2*1024*1024,backupCount=3,encoding='utf-8')
    fmt=logging.Formatter('%(asctime)s  %(levelname)s  %(message)s','%H:%M:%S')
    disk.setFormatter(fmt);logger.addHandler(disk)
    if handler: handler.setFormatter(fmt);logger.addHandler(handler)

def archive_tasks():
    TaskHistory(ROOT).archive()
