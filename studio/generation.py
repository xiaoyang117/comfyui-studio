"""Standalone ComfyUI command and generation service.

GenerationService is assembled from focused mixins:
  command_handlers  chat command routing and help texts
  command_parsing   pure parsers for selectors, LoRA segments and presets
  image_sources     picking source / mask / reference images, img2img prep
  workflow_graph    turning settings into a ComfyUI API graph
  delivery          notifications and sending results back to chat
  chat_settings     the step-by-step personal settings wizard
  ai_commands       the optional /ai natural-language planner
This module keeps configuration helpers, LoRA resolution, the job pipeline
and the desktop-facing api_* probes.
"""
import asyncio
import copy
import logging
import random
import time
import uuid
from io import BytesIO
from pathlib import Path
from typing import Optional
from PIL import Image as PillowImage

from .bed_uploader import test_upload
from .comfy_client import ComfyClient, ComfyClientError
from .image_inputs import ImageInputError
from .chat_settings import ChatSettingsMixin, SettingsError
from .ai_commands import AiDrawingMixin
from .command_handlers import CommandHandlersMixin
from .civitai_commands import CivitaiCommandsMixin
# Names below marked F401 are re-exported: runtime.py and the tests import them from here.
from .command_parsing import CommandParsingMixin, _CMD_RE  # noqa: F401
from .delivery import DeliveryMixin
from .image_sources import ImageInputMixin, _RECENT_INPUTS  # noqa: F401
from .workflow_graph import WorkflowMixin, WORKFLOW_TEMPLATE  # noqa: F401
from .jobs import _JOBS, _JOBS_MAX, _TASKS, _job_public, _new_job, _now_str  # noqa: F401
from .model_profiles import BACKEND_SPECS, PROFILES, TOOL_NODES, backend_for, backend_spec, model_profile, sampling_parameters, sampling_feature
from .plugin_registry import plugin_for_profile
from .model_tools import (aligned_size, check_native_size, structured_prompt,
                          guidance_end_for, prepare_tool_prompt, public_options, validate_model_options)

logger = logging.getLogger("studio.generation")
PLUGIN_ID = 'comfyui_studio'
PLUGIN_DIR = Path(__file__).resolve().parent
_LORA_CACHE_TTL = 300.0


class GenerationService(CommandHandlersMixin, CommandParsingMixin, DeliveryMixin, ImageInputMixin,
                        WorkflowMixin, ChatSettingsMixin, AiDrawingMixin, CivitaiCommandsMixin):
    """ComfyUI generation with markdown delivery and a sidebar config page."""
    _PROBE_TIMEOUT = 15.0

    def __init__(self, ctx, cfg: dict, ai_config=None, vlm_config=None):
        self.ctx = ctx
        self.plugin_cfg = cfg
        self._tasks = _TASKS
        self._data_dir = Path(ctx.get_plugin_data_dir())
        self._lora_cache: tuple[float, list[str]] = (0.0, [])
        self._deliver_lock = asyncio.Lock()
        self.ai_config = dict(ai_config or {})
        self.vlm_config = dict(vlm_config or {})
        self._ai_pending = set()

    async def initialize(self):
        logger.info('[comfyui_studio] loaded (comfy=%s, send_mode=%s, bed=%s)', self.plugin_cfg.get('comfy_url'), self.plugin_cfg.get('send_mode', 'markdown'), bool(self.plugin_cfg.get('bed_enabled', True)))

    async def terminate(self):
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    def _int(self, key: str, default: int) -> int:
        try:
            return int(self.plugin_cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    def _float(self, key: str, default: float) -> float:
        try:
            return float(self.plugin_cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    @property
    def _send_mode(self) -> str:
        return str(self.plugin_cfg.get('send_mode', 'markdown') or 'markdown')

    def _comfy_client(self, timeout: Optional[float] = _PROBE_TIMEOUT) -> ComfyClient:
        """Single construction point so tests can patch studio.generation.ComfyClient."""
        return ComfyClient(str(self.plugin_cfg.get('comfy_url') or ''),
                           timeout=timeout)

    def _select_model(self, model):
        if not model:
            return None
        preset, ambiguous = self._resolve_preset(str(model), self._get_presets())
        if not preset:
            reason = '匹配到多个预设：' + '、'.join(ambiguous) if ambiguous else '未找到对应预设'
            raise ImageInputError(f'模型「{model}」{reason}，请使用正确的预设编号或完整名称')
        return preset

    def _clamp_size(self, width: int, height: int, count: int) -> tuple[int, int, int]:
        """Clamp resolution to max side / max pixels; round to multiples of 8."""
        width = max(64, int(width or 1024))
        height = max(64, int(height or 1024))
        max_side = max(64, self._int('max_side', 1536))
        scale = min(1.0, max_side / max(width, height))
        width, height = (max(64, int(width * scale)), max(64, int(height * scale)))
        width = max(64, width // 8 * 8)
        height = max(64, height // 8 * 8)
        max_pixels = max(64 * 64, self._int('max_pixels', 1048576))
        if width * height > max_pixels:
            scale = (max_pixels / (width * height)) ** 0.5
            width = max(64, int(width * scale) // 8 * 8)
            height = max(64, int(height * scale) // 8 * 8)
            if width * height > max_pixels:
                width = max(64, min(width, max_pixels // height // 8 * 8))
                height = max(64, min(height, max_pixels // width // 8 * 8))
        count = max(1, min(self._int('max_batch', 4), int(count or 1)))
        return (width, height, count)

    def _parse_default_loras(self) -> list[dict]:
        """Parse the default_loras textarea: one entry per line, ``name[:strength]``."""
        out: list[dict] = []
        raw = str(self.plugin_cfg.get('default_loras') or '')
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            strength = 1.0
            name = line
            if ':' in line:
                head, _, suffix = line.rpartition(':')
                try:
                    strength = max(-1.0, min(2.0, float(suffix.strip())))
                    name = head.strip()
                except ValueError:
                    name = line
            if name:
                out.append({'name': name, 'strength_model': strength, 'strength_clip': strength})
        return out

    def _compatible_loras(self, unet: str) -> set[str]:
        rules = self.plugin_cfg.get('lora_compatibility')
        names = rules.get(unet) if isinstance(rules, dict) else None
        return {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()

    async def _resolve_loras(self, tool_loras, client: ComfyClient, unet: str) -> tuple[list[dict], list[str]]:
        """Return applicable LoRAs and the requested files that will be skipped."""
        merged: dict[str, dict] = {}
        for entry in self._parse_default_loras():
            merged[entry['name']] = entry
        for item in tool_loras or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            if not name:
                continue
            sm = self._clamp_strength(item.get('strength_model', 1.0))
            sc = self._clamp_strength(item.get('strength_clip', sm))
            merged[name] = {'name': name, 'strength_model': sm, 'strength_clip': sc}
        allowed = self._compatible_loras(unet).intersection(merged)
        if allowed:
            allowed.intersection_update(await client.list_loras())
        return ([entry for name, entry in merged.items() if name in allowed],
                [name for name in merged if name not in allowed])

    async def _get_lora_names(self) -> list[str]:
        """Fetch (cached) LoRA file names from the server for prompt injection."""
        now = time.time()
        cached_ts, cached = self._lora_cache
        if now - cached_ts < _LORA_CACHE_TTL:
            return cached
        try:
            client = self._comfy_client(15.0)
            names = await client.list_loras()
            self._lora_cache = (now, names)
            return names
        except Exception as exc:
            logger.debug('[comfyui_studio] lora list fetch failed: %s', exc)
            return cached

    def _positive_prompt(self, prompt: str, preset: Optional[dict]=None) -> str:
        """Add only quality words explicitly set on the selected model preset."""
        quality = str((preset or {}).get('positive_quality') or '').strip().rstrip(',').rstrip()
        content = prompt.strip()
        return f'{quality}, {content}' if quality else content

    def _negative_prompt(self, preset: Optional[dict]=None) -> str:
        return str((preset or {}).get('negative_quality') or '').strip()

    def _preset_cfg(self, preset: Optional[dict]) -> float:
        """Per-preset CFG; empty/0 inherits the global value."""
        raw = (preset or {}).get('cfg')
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return self._float('cfg', 4.0)
        return value if value > 0 else self._float('cfg', 4.0)

    async def _execute_job(self, job: dict):
        """Run one generation job end-to-end and deliver if requested."""
        cancelled = False
        try:
            client = self._comfy_client(None)
            job['status'] = 'preparing'
            preset = job.get('preset') or {}
            unet = await client.resolve_unet(str(preset.get('unet') or self.plugin_cfg.get('unet_name') or ''))
            job['unet'] = unet
            profile_preset = {key: self.plugin_cfg.get(key, '') for key in ('model_family', 'model_parameters', 'reference_lora')}
            profile_preset.update({key: value for key, value in preset.items() if value != ''})
            if profile_preset.get('model_family') not in ('', 'auto', None, *PROFILES):
                raise ValueError('模型适配插件不可用，请安装对应插件或重新选择模型预设')
            profile = model_profile(unet, profile_preset)
            raw_options = copy.deepcopy(job.get('_model_options') or {})
            raw_options['reference_lora'] = raw_options.get('reference_lora') or profile_preset.get('reference_lora') or ''
            image_count = 1 + len(job.get('_reference_images') or []) if job.get('mode') == 'img2img' else 0
            options = validate_model_options(raw_options, profile, image_count, preset, self.plugin_cfg)
            job['_model_options'] = options
            job['model_options'] = public_options(options)
            job['model_profile'] = profile.key
            backend = backend_for(profile, preset, self.plugin_cfg, options['feature'], unet)
            job['img2img_backend'] = backend
            requested_loras = copy.deepcopy(job.get('tool_loras') or [])
            plugin = plugin_for_profile(profile)
            role = options['reference_lora'] if backend_spec(backend).requires_role else ''
            if backend_spec(backend).requires_role:
                if not role or not image_count:
                    raise ImageInputError('这个参考 / 编辑工作流需要原图和配套功能 LoRA，请在本地绘图的模型工具中选择')
                if not any(lora.get('name') == role for lora in requested_loras):
                    requested_loras.append({'name': role, 'strength_model': 1.0, 'strength_clip': 0.0})
            loras, skipped = await self._resolve_loras(requested_loras, client, unet)
            if role and not any(lora['name'] == role and lora['strength_model'] > 0 for lora in loras):
                raise ImageInputError('配套功能 LoRA 未安装、未适配当前底模或强度为 0；请先在「LoRA 适配」配置后刷新列表')
            job['_applied_loras'] = loras
            job['loras'] = [f'{l['name']}@{l['strength_model']:g}' for l in loras]
            job['skipped_loras'] = skipped
            img2img_args, prepared = ({'img2img_backend': backend}, None)
            if job.get('mode') == 'img2img':
                img2img_args, prepared = await self._prepare_img2img_job(job, client, unet)
            else:
                check_native_size(options, job['width'], job['height'], self.plugin_cfg)
                width, height, count = self._clamp_size(job['width'], job['height'], job['count'])
                width, height = aligned_size(width, height, profile, backend)
                job.update(width=width, height=height, count=count)
            if job.get('source') == 'command':
                try:
                    async with asyncio.timeout(5):
                        await self._notify_generation(None, job)
                except Exception as exc:
                    # A failed status message must not prevent local generation.
                    logger.warning('[comfyui_studio] job %s progress notice failed: %s', job['id'], type(exc).__name__)
            seed = job.get('seed')
            if seed is None:
                seed = random.randrange(2 ** 48)
            job['seed'] = seed
            prompt = prepare_tool_prompt(job['prompt'], options, profile)
            positive = structured_prompt(profile, prompt, options, job['width'], job['height'])
            if positive is None:
                positive = self._positive_prompt(prompt, preset)
            sampling = sampling_parameters(profile, preset, self.plugin_cfg, options['parameter_mode'],
                                           loras, sampling_feature(profile, options['feature'], backend))
            job['sampling'] = sampling
            job['positive_prompt'] = positive
            guidance_end = guidance_end_for(profile, preset, self.plugin_cfg, options, backend)
            job['model_guidance'] = plugin.guidance_info(guidance_end) if plugin and plugin.guidance_info else {}
            clip_type = profile.clip_type if profile.key != 'generic' else str(preset.get('clip_type') or self.plugin_cfg.get('clip_type') or 'stable_diffusion')
            graph = self._build_graph(unet=unet, clip=str(preset.get('clip') or self.plugin_cfg.get('clip_name') or ''), clip_type=clip_type,
                                      vae=str(preset.get('vae') or self.plugin_cfg.get('vae_name') or ''),
                                      weight_dtype=str(preset.get('weight_dtype') or self.plugin_cfg.get('weight_dtype') or 'default'),
                                      positive=positive, negative=self._negative_prompt(preset), width=job['width'], height=job['height'],
                                      batch=job['count'], seed=seed, loras=loras, profile=profile,
                                      guidance_end=guidance_end, **sampling, **img2img_args)
            # Check the full native graph before submitting; a missing new core
            # node should be reported as a setup issue, not a generic draw failure.
            classes = {node['class_type'] for node in graph.values()}
            if (backend_spec(backend).native or profile.text_nodes or guidance_end is not None) and not (prepared is not None and job['denoise'] == 0):
                info = job.get('_node_info')
                if info is None:
                    info = await client.object_info()
                missing = sorted(classes.difference(info))
                if missing:
                    raise ImageInputError('ComfyUI 缺少模型专用工作流节点：' + '、'.join(missing) + '。请更新 ComfyUI 后刷新模型列表。')
            job.pop('_node_info', None)
            job['status'] = 'running'
            bypass = prepared is not None and job['denoise'] == 0
            warnings = []
            if bypass:
                outputs = [prepared] * job['count']
            else:
                prompt_id = await client.submit(graph, client_id=uuid.uuid4().hex)
                job['prompt_id'] = prompt_id
                result = await client.wait_result(prompt_id, timeout=None)
                if not result.ok:
                    raise ComfyClientError(result.error)
                outputs = result.images
                if getattr(result, 'error', ''):
                    warnings.append('ComfyUI 只返回部分输出：' + result.error)
            out_dir = self._image_dir()
            paths: list[Path] = []
            errors = []
            transparency = []
            for output in outputs:
                try:
                    data = output if bypass else await client.download_image(output)
                    path = out_dir / f'{_now_str()}_{uuid.uuid4().hex[:8]}.png'
                    path.write_bytes(data)
                    if plugin and options['feature'] in plugin.alpha_features:
                        try:
                            with PillowImage.open(BytesIO(data)) as image:
                                transparency.append('A' in image.getbands() and image.getchannel('A').getextrema()[0] < 255)
                        except (OSError, ValueError):
                            transparency.append(False)
                except ComfyClientError as exc:
                    errors.append(str(exc))
                except OSError:
                    errors.append('无法写入本地图片目录')
                else:
                    paths.append(path)
                    job['files'].append(str(path))
            if not paths:
                raise ComfyClientError(errors[0] if errors else 'ComfyUI 未返回任何输出图片')
            if errors:
                warnings.append(f'已保存 {len(paths)} 张，另有 {len(errors)} 张无法下载或保存：{errors[0]}')
            if transparency:
                job['has_alpha'] = any(transparency)
                missing_alpha = transparency.count(False)
                if missing_alpha:
                    warnings.append(f'{missing_alpha} 张图片没有返回透明像素；' + plugin.alpha_warning)
            if warnings:
                job['warning'] = '；'.join(warnings)
                logger.warning('[comfyui_studio] job %s partial output: %s', job['id'], job['warning'])
            if job.get('source') != 'llm' and self.plugin_cfg.get('bed_enabled', True):
                urls: list[str] = []
                bed_error = ''
                for path in paths:
                    url, error = await self._upload_one(path)
                    if url:
                        urls.append(url)
                    elif not bed_error:
                        bed_error = error
                job['urls'] = urls
                if len(urls) != len(paths):
                    logger.warning('[comfyui_studio] bed upload failed, fallback to media: %s', bed_error)
                    job['error'] = f'图床上传失败：{bed_error}'
            job['status'] = 'done'
            logger.info('[comfyui_studio] job %s done: %s image(s), %s uploaded', job['id'], len(job['files']), len(job['urls']))
        except asyncio.CancelledError:
            cancelled = True
            job['status'] = 'failed'
            job['error'] = '任务已取消'
            raise
        except Exception as exc:
            job['status'] = 'failed'
            job['error'] = str(exc)
            logger.error('[comfyui_studio] job %s failed: %s', job['id'], exc)
        finally:
            job.pop('_node_info', None)
            try:
                if job['deliver_directly'] and not cancelled:
                    await self._deliver_job(job)
            finally:
                job['done'].set()

    def _start_job(self, source: str, session: str, prompt: str, width: int, height: int, count: int, deliver_directly: bool, tool_loras: Optional[list]=None, preset: Optional[dict]=None, *, source_image=None, denoise=None, resize_mode=None, seed=None, mask_image=None, reference_images=None, replace_default_loras=False, upscale_scale=None, model_options=None) -> dict:
        options = self._img2img_options(denoise, resize_mode, seed) if source_image is not None else {}
        job = _new_job(source, session, prompt, width, height, count)
        job['deliver_directly'] = deliver_directly
        job['tool_loras'] = copy.deepcopy(tool_loras)
        job['preset'] = copy.deepcopy(preset)
        job['mode'] = 'img2img' if source_image is not None else 'txt2img'
        job['seed'] = seed
        job['replace_default_loras'] = replace_default_loras
        job['_model_options'] = copy.deepcopy(model_options or {})
        job['requested_width'], job['requested_height'] = width, height
        if upscale_scale is not None:
            job['upscale_scale'] = upscale_scale
        if source_image is not None:
            job.update(options)
            job['_source_image'] = copy.deepcopy(source_image)
            job['_mask_image'] = copy.deepcopy(mask_image)
            job['_reference_images'] = copy.deepcopy(reference_images or [])
        worker = copy.copy(self)
        worker.plugin_cfg = copy.deepcopy(self.plugin_cfg)
        if source == 'local':
            worker.plugin_cfg['bed_enabled'] = False
        if replace_default_loras:
            worker.plugin_cfg['default_loras'] = ''
        task = asyncio.create_task(worker._execute_job(job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    def _get_presets(self) -> list[dict]:
        """Normalized model presets from config (order = the --model number)."""
        raw = self.plugin_cfg.get('model_presets')
        presets = raw if isinstance(raw, list) else []
        out = []
        for item in presets:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            unet = str(item.get('unet') or '').strip()
            if not name or not unet:
                continue
            normalized = {key: str(item.get(key) or '').strip() for key in (
                'clip', 'vae', 'sampler', 'scheduler', 'positive_quality', 'negative_quality',
                'img2img_backend', 'civitai_base_model', 'model_family', 'model_parameters', 'reference_lora')}
            normalized.update(name=name, unet=unet, steps=self._preset_steps(item.get('steps')),
                              cfg=self._preset_cfg_raw(item.get('cfg')),
                              **{key: copy.deepcopy(item[key]) for key in ('width', 'height', 'output_sizes', 'llm_prompt_guide') if key in item})
            for key, fallback in (('clip_type', 'stable_diffusion'), ('weight_dtype', 'default')):
                normalized[key] = str(item.get(key) or '').strip() or str(self.plugin_cfg.get(key) or fallback)
            out.append(normalized)
        return out

    @staticmethod
    def _preset_cfg_raw(value) -> float:
        """Per-preset CFG as stored; 0 means inherit the global value."""
        try:
            cfg = float(value)
        except (TypeError, ValueError):
            return 0.0
        return cfg if cfg > 0 else 0.0

    def _preset_steps(self, value) -> int:
        """Per-preset steps; 0 means inherit the global default."""
        try:
            steps = int(value)
        except (TypeError, ValueError):
            return 0
        return steps if steps > 0 else 0

    async def api_comfy_info(self):
        """Proxy ComfyUI node lists for the sidebar dropdowns."""
        client = self._comfy_client()
        try:
            info, queue = await asyncio.gather(client.object_info(), client.queue_status())
            options = lambda node, key: client._required_options(info, node, key)
            unets = options('UNETLoader', 'unet_name')
            clips = options('CLIPLoader', 'clip_name')
            vaes = options('VAELoader', 'vae_name')
            loras = options('LoraLoader', 'lora_name')
            samplers = options('KSampler', 'sampler_name')
            schedulers = options('KSampler', 'scheduler')
            clip_types = options('CLIPLoader', 'type')
            weight_dtypes = options('UNETLoader', 'weight_dtype')
            return {'ok': True, 'comfy_url': self.plugin_cfg.get('comfy_url'), 'unets': unets, 'clips': clips,
                    'vaes': vaes, 'loras': loras, 'samplers': samplers, 'schedulers': schedulers,
                    'clip_types': clip_types, 'weight_dtypes': weight_dtypes,
                    'queue_running': len(queue.get('queue_running', []) or []),
                    'queue_pending': len(queue.get('queue_pending', []) or []),
                    'img2img_ready': all(node in info for node in ('LoadImage', 'VAEEncode', 'RepeatLatentBatch')),
                    'img2img_backends': [name for name, spec in BACKEND_SPECS.items() if spec.probe_node in info],
                    'model_tools': {key: not nodes.difference(info) for key, nodes in TOOL_NODES.items()},
                    'model_profiles': [{'key': key, 'name': profile.label, 'description': profile.description}
                                       for key, profile in PROFILES.items() if key != 'generic'],
                    'inpaint_ready': all(node in info for node in ('VAEEncodeForInpaint', 'ImageToMask', 'ImageCompositeMasked', 'RepeatImageBatch'))}
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    async def api_test_comfy(self):
        """Connection test: system_stats + checkpoint resolution."""
        client = self._comfy_client()
        try:
            stats = await client.system_stats()
            unet = await client.resolve_unet(str(self.plugin_cfg.get('unet_name') or ''))
            return {'ok': True, 'system': stats.get('system', {}), 'resolved_model': unet}
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    async def api_test_bed(self):
        """Upload a tiny test PNG using the current bed settings."""
        try:
            url, error = await test_upload(base_url=str(self.plugin_cfg.get('bed_base_url') or ''), upload_path=str(self.plugin_cfg.get('bed_upload_path') or '/upload'), file_field=str(self.plugin_cfg.get('bed_file_field') or 'files'), token=str(self.plugin_cfg.get('bed_token') or ''), timeout=self._PROBE_TIMEOUT)
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}
        if url:
            return {'ok': True, 'url': url}
        return {'ok': False, 'error': error}

    async def api_jobs(self):
        """Recent generation jobs for the sidebar page."""
        return {'ok': True, 'jobs': [_job_public(j) for j in reversed(_JOBS)]}

    async def api_user_settings(self):
        try:
            profiles = list(self._profile_store.profiles.values())
            return {'ok': True, 'profiles': sorted(profiles, key=lambda x: x.get('updated_at', ''), reverse=True)}
        except (SettingsError, ValueError, OSError) as exc:
            return {'ok': False, 'error': f'读取用户配置失败：{exc}'}
