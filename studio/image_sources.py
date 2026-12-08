"""Source-image selection and img2img preparation for GenerationService."""
import asyncio
import logging
import math
import re
import time

from .domain import Image, download_file, get_data_path
from .comfy_client import ComfyClient  # type annotation only; instances come from _comfy_client()
from .image_inputs import ImageInputStore, ImageInputError
from .model_profiles import BACKENDS, NATIVE_BACKENDS, PROFILES, backend_for, backend_spec, model_profile, reference_limit, max_reference_images
from .model_tools import aligned_size, check_native_size

logger = logging.getLogger("studio.generation")
# (session, user) -> {"time": monotonic, "images": [...]}; in-memory only.
_RECENT_INPUTS: dict[tuple[str, str], dict] = {}


class ImageInputMixin:
    def _input_store(self) -> ImageInputStore:
        return ImageInputStore(self._data_dir / 'inputs',
                               max_bytes=max(1, min(100, self._int('img2img_max_input_mb', 20))) * 1048576,
                               max_pixels=max(4096, min(100000000, self._int('img2img_max_input_pixels', 40000000))),
                               max_storage_bytes=512 * 1048576,
                               downloader=download_file,
                               timeout=min(45, self._float('request_timeout', 120)))

    @staticmethod
    def _chain_images(chain, *, archived=False, depth=0) -> list:
        if depth > 2:
            return []
        direct, quoted = ([], [])
        for element in chain or []:
            if isinstance(element, dict):
                kind = element.get('type')
                if kind in ('image', 'file') and (kind == 'image' or str(element.get('mime', '')).startswith('image/')):
                    value = element.get('file')
                    if value and archived and (element.get('file_type') == 'archive'):
                        path = (get_data_path() / value).resolve()
                        media_root = (get_data_path() / 'session_media').resolve()
                        if path.is_relative_to(media_root):
                            direct.append({'kind': 'trusted_path', 'value': str(path)})
                elif kind == 'reply':
                    quoted.extend(ImageInputMixin._chain_images(element.get('chain'), archived=archived, depth=depth + 1))
                continue
            kind = getattr(getattr(element, 'type', None), 'value', '')
            if isinstance(element, Image) or (kind == 'file' and str(getattr(element, 'mime', '')).startswith('image/')):
                value = getattr(element, 'file', None) or getattr(element, 'image', None)
                file_type = getattr(element, 'file_type', None)
                if value:
                    if file_type == 'path':
                        direct.append({'kind': 'trusted_path', 'value': value})
                    elif file_type == 'base64':
                        direct.append({'kind': 'base64', 'value': value})
                    else:
                        direct.append(value)
            elif kind == 'reply' or element.__class__.__name__ == 'Reply':
                quoted.extend(ImageInputMixin._chain_images(getattr(element, 'chain', None), depth=depth + 1))
        return direct + quoted

    @staticmethod
    def _event_owner(event) -> tuple[str, str]:
        message = getattr(event, 'message', None)
        if message is None:
            messages = getattr(event, 'messages', None) or []
            message = messages[-1] if messages else None
        user = getattr(getattr(message, 'sender', None), 'user_id', '')
        sid = getattr(event, 'sid', None) or getattr(getattr(event, 'session', None), 'sid', '')
        return (str(sid or ''), str(user or ''))

    def _remember_images(self, event) -> list:
        images = self._chain_images(getattr(getattr(event, 'message', None), 'chain', None))
        key = self._event_owner(event)
        if images and key[1]:
            _RECENT_INPUTS[key] = {'time': time.monotonic(), 'images': images}
            while len(_RECENT_INPUTS) > 128:
                _RECENT_INPUTS.pop(next(iter(_RECENT_INPUTS)))
        return images

    async def _select_images(self, event):
        images = self._remember_images(event)
        sid, user = self._event_owner(event)
        history = getattr(self.ctx, 'message_history', None)
        records = None
        quote_ids = {str(e.get('message_id', '') if isinstance(e, dict) else getattr(e, 'message_id', ''))
                     for e in getattr(getattr(event, 'message', None), 'chain', None) or []
                     if (e.get('type') if isinstance(e, dict) else getattr(getattr(e, 'type', None), 'value', '')) == 'reply'}
        if not images and history is not None:
            try:
                records = (await history.list_messages(sid, limit=max(1, min(100, self._int('img2img_history_limit', 30))))).get('messages', [])
                if quote_ids:
                    for record in records:
                        if record.get('session_id') == sid and str(record.get('platform_message_id')) in quote_ids:
                            images = self._chain_images(record.get('chain'), archived=True)
                            if images:
                                break
                    if not images:
                        raise ImageInputError('引用的消息中没有可读取的图片，请重新附带原图')
            except ImageInputError:
                raise
            except Exception as exc:
                logger.debug('[comfyui_studio] image history lookup failed: %s', type(exc).__name__)
        if not images and quote_ids:
            raise ImageInputError('无法读取引用的图片，请重新附带原图')
        ttl = max(0, self._int('img2img_history_minutes', 10)) * 60
        if not images and user and ttl:
            cached = _RECENT_INPUTS.get((sid, user))
            if cached and time.monotonic() - cached['time'] <= ttl:
                images = cached['images']
            elif cached:
                _RECENT_INPUTS.pop((sid, user), None)
            if not images and records is not None:
                now = time.time()
                for record in records:
                    if record.get('session_id') == sid and record.get('direction') == 'incoming' and (str(record.get('sender_id')) == user):
                        try:
                            stamp = float(record.get('timestamp', 0))
                        except (TypeError, ValueError):
                            continue
                        if stamp > 1000000000000.0:
                            stamp /= 1000
                        if not 0 <= now - stamp <= ttl:
                            continue
                        images = self._chain_images(record.get('chain'), archived=True)
                        if images:
                            break
        if not images:
            raise ImageInputError('没有找到原图，请在当前消息附带图片或引用含图片的消息，再说明希望怎样修改')
        return images

    async def _select_source(self, event, source_image=None, image_index=1):
        if source_image:
            return self._public_image_source(source_image)
        images = await self._select_images(event)
        try:
            index = int(image_index)
        except (TypeError, ValueError) as exc:
            raise ImageInputError('图片序号必须从 1 开始') from exc
        if not 1 <= index <= len(images):
            raise ImageInputError(f'当前有 {len(images)} 张可用图片，请选择 1~{len(images)} 的图片序号')
        return images[index - 1]

    @staticmethod
    def _public_image_source(value):
        if not isinstance(value, str) or not value.strip():
            raise ImageInputError('图片来源必须是图片链接或上传编号')
        value = value.strip()
        if value.startswith(('http://', 'https://', 'data:image/', 'input:', 'upload:')) or re.fullmatch('[0-9a-f]{32}', value):
            return value
        raise ImageInputError('图片来源仅接受 HTTP(S) 图片链接或上传编号，不接受本地路径')

    def _optional_image_sources(self, mask_image=None, reference_images=None):
        mask = self._public_image_source(mask_image) if mask_image else None
        if reference_images is not None and (not isinstance(reference_images, list)):
            raise ImageInputError('额外参考图必须是图片链接或编号列表')
        references = reference_images or []
        if len(references) > max_reference_images():
            raise ImageInputError(f'最多可添加 {max_reference_images()} 张额外参考图；实际数量取决于所用模型')
        return (mask, [self._public_image_source(value) for value in references])

    def _img2img_options(self, denoise=None, resize_mode=None, seed=None) -> dict:
        if not self.plugin_cfg.get('img2img_enabled', True):
            raise ImageInputError('图生图功能当前已关闭')
        try:
            amount = float(self.plugin_cfg.get('img2img_denoise', 0.6) if denoise is None else denoise)
        except (TypeError, ValueError) as exc:
            raise ImageInputError('重绘幅度必须是 0~1 的数字') from exc
        if not math.isfinite(amount) or not 0 <= amount <= 1:
            raise ImageInputError('重绘幅度必须在 0~1 之间')
        mode = resize_mode or str(self.plugin_cfg.get('img2img_resize_mode') or 'contain')
        if mode not in ('contain', 'crop', 'stretch'):
            raise ImageInputError('请选择留白适配、居中裁切或拉伸')
        if seed is not None:
            if isinstance(seed, bool) or not isinstance(seed, int) or (not 0 <= seed < 2 ** 48):
                raise ImageInputError('种子必须是 0~281474976710655 的整数')
        return {'denoise': amount, 'resize_mode': mode, 'seed': seed}

    async def _prepare_img2img_job(self, job: dict, client: ComfyClient, unet: str):
        preset = job.get('preset') or {}
        profile = PROFILES.get(job.get('model_profile')) or model_profile(unet, preset)
        options = job.get('_model_options') or {}
        backend = backend_for(profile, preset, self.plugin_cfg, options.get('feature', 'draw'), unet)
        if backend not in BACKENDS or backend == 'auto':
            raise ImageInputError('图生图工作流类型无效，请检查模型预设')
        references = job.get('_reference_images') or []
        limit = reference_limit(profile, backend)
        if 1 + len(references) > limit:
            raise ImageInputError(f'当前模型工作流最多使用 {limit} 张原图与参考图')
        store = self._input_store()
        data = await store.read(job['_source_image'])
        image = await asyncio.to_thread(store.decode, data)
        input_info = await store.save(data)
        job.update(input_id=input_info['id'], input_width=image.width, input_height=image.height)
        width, height = (int(job['width'] or 0), int(job['height'] or 0))
        if width <= 0 and height <= 0:
            width, height = image.size
        elif width <= 0:
            width = round(height * image.width / image.height)
        elif height <= 0:
            height = round(width * image.height / image.width)
        check_native_size(options, width, height, self.plugin_cfg)
        width, height, count = self._clamp_size(width, height, job['count'])
        width, height = aligned_size(width, height, profile, backend)
        if job.get('upscale_scale') is not None and width <= image.width and height <= image.height:
            raise ImageInputError('受生成尺寸上限或模型尺寸对齐限制，放大后的尺寸不会增加。请提高像素上限或单边上限。')
        mask_data = await store.read(job['_mask_image']) if job.get('_mask_image') else None
        preserve_alpha = backend_spec(backend).preserve_alpha
        prepared, mask = await asyncio.to_thread(store.prepare, data, width, height, job['resize_mode'], mask_data,
                                                preserve_alpha=preserve_alpha)
        if mask is not None:
            job['mask_id'] = (await store.save(mask_data))['id']
        job.update(width=width, height=height, count=count, img2img_backend=backend)
        if backend in NATIVE_BACKENDS:
            if job['denoise'] != 1:
                job['requested_denoise'] = job['denoise']
            job['denoise'] = 1.0
        if job['denoise'] == 0:
            return ({}, prepared)
        required = {'LoadImage'}
        required.update(backend_spec(backend).nodes)
        if mask is not None:
            required.update({'ImageToMask', 'ImageCompositeMasked', 'RepeatImageBatch'})
            if backend not in NATIVE_BACKENDS:
                required.add('VAEEncodeForInpaint')
        info = await client.object_info()
        job['_node_info'] = info
        missing = sorted(required.difference(info))
        if missing:
            raise ImageInputError('ComfyUI 缺少图生图节点：' + '、'.join(missing))
        uploaded = await client.upload_input_image(prepared, f'{job['id']}_source.png')
        mask_name = await client.upload_input_image(mask, f'{job['id']}_mask.png') if mask else None
        reference_names, reference_ids = [], []
        for index, source in enumerate(references):
            raw = await store.read(source)
            reference = await asyncio.to_thread(store.decode, raw)
            rw, rh, _ = self._clamp_size(reference.width, reference.height, 1)
            rw, rh = aligned_size(rw, rh, profile, backend)
            normalized, _ = await asyncio.to_thread(store.prepare, raw, rw, rh, 'contain', preserve_alpha=preserve_alpha)
            reference_ids.append((await store.save(raw))['id'])
            reference_names.append(await client.upload_input_image(normalized, f'{job['id']}_ref{index + 1}.png'))
        job['reference_ids'] = reference_ids
        return ({'input_image': uploaded, 'denoise': job['denoise'], 'mask_image': mask_name,
                 'img2img_backend': backend, 'reference_images': reference_names, 'preserve_alpha': preserve_alpha}, prepared)
