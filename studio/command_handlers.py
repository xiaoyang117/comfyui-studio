"""Chat command routing: /comfy, /img2img, /lora, /model, again, upscale, help."""
import logging
import copy
import re
from typing import Optional

from .chat_settings import SettingsError
from .comfy_client import ComfyClientError
from .command_parsing import _CMD_RE
from .domain import Text, Event
from .image_inputs import ImageInputError
from .model_profiles import model_profile, sampling_parameters
from .model_tools import aligned_size
from .plugin_registry import plugin_for_profile
from .jobs import _JOBS, UPSCALE_BUTTON

logger = logging.getLogger("studio.generation")


class CommandHandlersMixin:
    async def handle_command(self, event: Event):
        if not self.plugin_cfg.get('enabled', True):
            return
        message = event.message
        text = ''.join((getattr(ele, 'text', '') for ele in message.chain or [] if isinstance(ele, Text))).strip()
        click_match = re.match('^\\[按钮\\].*?点击了：\\s*(.+)$', text)
        clicked = click_match is not None
        if clicked:
            text = click_match.group(1).strip()
        if event.is_notice and (not clicked):
            return
        sender_id = getattr(message.sender, 'user_id', '')
        if sender_id and sender_id == getattr(message, 'self_id', ''):
            return
        if self.plugin_cfg.get('img2img_enabled', True):
            self._remember_images(event)
        if not self.plugin_cfg.get('command_enabled', True):
            return
        civitai_command = next((p for p in ('/c站', '/civitai') if text.casefold() == p
            or (text.casefold().startswith(p) and text[len(p):len(p) + 1].isspace())), None)
        if civitai_command:
            event.stop()
            self._discard_settings(event)
            await self._handle_civitai(event, text[len(civitai_command):].strip())
            return
        if text.startswith(f'{UPSCALE_BUTTON} '):
            event.stop()
            self._discard_settings(event)
            selection = re.fullmatch(r'([0-9a-f]{12}) ([12](?:\.\d{1,6})?)', text[len(UPSCALE_BUTTON) + 1:])
            if not selection or not 1.1 <= float(selection[2]) <= 2.0:
                await self._reply(event, '放大按钮参数无效，请使用新生成图片上的按钮。')
                return
            await self._handle_upscale_command(event, job_id=selection[1], scale=float(selection[2]))
            return
        if text.startswith('/__comfy_settings '):
            event.stop()
            try:
                await self._settings_action(event, text)
            except (SettingsError, ValueError, IndexError, OSError, ComfyClientError) as exc:
                await self._reply(event, f'设置未完成：{exc}。可重新发送设置指令继续。')
            return
        prefix = str(self.plugin_cfg.get('command_prefix') or '/comfy').strip()
        lora_prefix = str(self.plugin_cfg.get('lora_command_prefix') or '/lora').strip()
        model_prefix = str(self.plugin_cfg.get('model_command_prefix') or '/model').strip()
        img_prefix = str(self.plugin_cfg.get('img2img_command_prefix') or '/img2img').strip()
        upscale_prefix = str(self.plugin_cfg.get('upscale_command_prefix') or '/upscale').strip()

        if text.casefold() == '/help':
            self._discard_settings(event)
            event.stop()
            await self._reply(event, self._quick_help_text())
            return

        def matches(command):
            return text == command or (text.startswith(command) and text[len(command):len(command) + 1].isspace())
        settings_prefix = str(self.plugin_cfg.get('settings_command_prefix') or '设置').strip()
        if text in (settings_prefix, f'{prefix} 设置', f'{prefix} setup', f'{prefix} settings'):
            event.stop()
            try:
                await self._start_settings(event)
            except (SettingsError, OSError, ValueError) as exc:
                await self._reply(event, f'设置未开始：{exc}')
            return
        command = next((p for p in ('/ai', upscale_prefix, img_prefix, lora_prefix, model_prefix, prefix) if matches(p)), None)
        if command is None:
            return
        self._discard_settings(event)
        if command == '/ai':
            event.stop()
            await self._handle_ai_command(event, text[len(command):].strip())
            return
        if command == upscale_prefix:
            await self._handle_upscale_command(event)
            event.stop()
            return
        if command == img_prefix:
            await self._handle_img2img_command(event, text[len(img_prefix):].strip())
            event.stop()
            return
        if command == lora_prefix:
            await self._handle_lora_command(event, text[len(lora_prefix):].strip(), prefix, lora_prefix)
            event.stop()
            return
        if command == model_prefix:
            await self._handle_model_command(event, prefix, lora_prefix, model_prefix)
            event.stop()
            return
        rest = text[len(prefix):].strip()
        if rest.startswith('--img2img ') or rest.startswith('img2img '):
            await self._handle_img2img_command(event, rest.split(' ', 1)[1].strip())
            event.stop()
            return
        force_text = rest.startswith('--txt2img ')
        if force_text:
            rest = rest[len('--txt2img '):].strip()
        if rest.lower() == 'again':
            await self._handle_again_command(event, prefix, lora_prefix, model_prefix, upscale_prefix)
            event.stop()
            return
        if rest.lower() in ('', 'help', '用法', '帮助'):
            presets = self._get_presets()
            preset_lines = ''
            if presets:
                preset_lines = '\n可用模型预设：\n' + '\n'.join((f'{i}. {p['name']} → {p['unet']}' for i, p in enumerate(presets, 1)))
            await self._reply(event, self._usage_text(prefix, lora_prefix, model_prefix) + preset_lines)
            event.stop()
            return
        try:
            rest, requested_model, requested_loras = self._take_generation_selectors(rest)
        except ValueError as exc:
            await self._reply(event, str(exc))
            event.stop()
            return
        match = _CMD_RE.match(rest)
        try:
            profile = self._user_profile(event)
        except (SettingsError, ValueError, OSError) as exc:
            await self._reply(event, f'读取个人配置失败：{exc}')
            event.stop()
            return
        if not match:
            defaults = profile or {'width': 1024, 'height': 1024, 'count': 1, 'loras': None}
            dimensions = f'{defaults['width']}x{defaults['height']} {defaults['count']} '
            match = _CMD_RE.match(dimensions + rest)
        if not match:
            await self._reply(event, '指令格式不对哦。\n' + self._usage_text(prefix, lora_prefix, model_prefix))
            event.stop()
            return
        width = int(match.group('width'))
        height = int(match.group('height'))
        count = int(match.group('count') or (profile or {}).get('count', 1))
        prompt = match.group('prompt').strip()
        width, height, count = self._clamp_size(width, height, count)
        if not prompt:
            await self._reply(event, '提示词不能为空。\n' + self._usage_text(prefix, lora_prefix, model_prefix))
            event.stop()
            return
        try:
            preset = self._profile_model(profile)
        except SettingsError as exc:
            if not (requested_model or match.group('model')):
                await self._reply(event, str(exc))
                event.stop()
                return
            preset = None
        model_token = requested_model or match.group('model')
        if model_token:
            presets = self._get_presets()
            if not presets:
                await self._reply(event, f'没有配置模型预设（--model {model_token} 无法识别）。请在 桌面窗口的「模型预设」里添加，或省略 --model 参数使用已保存的底模。')
                event.stop()
                return
            preset, ambiguous = self._resolve_preset(model_token, presets)
            if not preset:
                listing = '\n'.join((f'{i}. {p['name']}' for i, p in enumerate(presets, 1)))
                hint = f'「{model_token}」匹配到多个：{'、'.join(ambiguous)}' if ambiguous else f'「{model_token}」没有匹配到模型预设'
                await self._reply(event, hint + '\n可用预设：\n' + listing)
                event.stop()
                return
        tool_loras = []
        replace_defaults = True
        lora_segment = ','.join(x for x in (match.group('loras'), requested_loras) if x)
        if lora_segment:
            try:
                client = self._comfy_client()
                available = await client.list_loras()
            except Exception as exc:
                await self._reply(event, f'读取 LoRA 列表失败，无法校验名称：{exc}')
                event.stop()
                return
            tool_loras, errors = self._parse_lora_segment(lora_segment, available)
            if errors:
                numbered = '\n'.join((f'{i}. {name}' for i, name in enumerate(available, 1))) or '（服务器无 LoRA）'
                await self._reply(event, 'LoRA 参数有问题，本次未开始生成：\n- ' + '\n- '.join(errors) + '\n可用 LoRA（可用序号代替名称）：\n' + numbered + '\n' + self._usage_text(prefix, lora_prefix, model_prefix))
                event.stop()
                return
        source_image = None
        if not force_text and self.plugin_cfg.get('img2img_enabled', True) and self.plugin_cfg.get('img2img_auto_on_attachment', True) and (self._chain_images(message.chain) or any((getattr(getattr(element, 'type', None), 'value', '') == 'reply' for element in message.chain or []))):
            try:
                self._img2img_options()
                source_image = await self._select_source(event)
            except ImageInputError as exc:
                await self._reply(event, f'图生图未开始：{exc}；如需忽略引用图片，请使用 --txt2img。')
                event.stop()
                return
        job = self._start_job(source='command', session=event.session.sid, prompt=prompt, width=width, height=height, count=count, deliver_directly=True, tool_loras=tool_loras, preset=preset, source_image=source_image, replace_default_loras=replace_defaults)
        logger.info('[comfyui_studio] /comfy job %s queued: %dx%d x%d preset=%s loras=%s', job['id'], width, height, count, (preset or {}).get('name', '-'), job.get('loras') or tool_loras or '-')
        event.stop()

    async def _handle_img2img_command(self, event, text):
        prefix = str(self.plugin_cfg.get('img2img_command_prefix') or '/img2img')
        if text.lower() in ('', 'help', '帮助', '用法'):
            await self._reply(event, f'发送或引用图片后输入：{prefix} [--model 编号或名称] [auto或宽x高] [张数] [-d 0.6] 提示词\n示例：{prefix} #1 auto -d 0.45 改成水彩插画（#1 为 LoRA）\n可选：-i 2 选择第2张图；--seed 123 固定种子；--fit crop 居中裁切；--source 图片链接；--mask 蒙版链接或 --mask-index 2；--ref 参考图链接或 --ref-index 3；#LoRA编号[:强度] 或 [LoRA名称:强度]，仅本次使用。\n蒙版白色区域修改、黑色区域保留。未指定尺寸时使用原图比例，超过上限自动缩小。')
            return
        try:
            values = self._parse_img2img_command(text)
            options = self._img2img_options(values.get('denoise'), values.get('resize_mode'), values.get('seed'))
            preset = self._select_model(values['model']) if values.get('model') else self._profile_model(self._user_profile(event))
            source = await self._select_source(event, values.get('source_image'), values.get('image_index', 1))
            mask, references = self._optional_image_sources(values.get('mask_image'), values.get('reference_images'))
            if values.get('mask_index') is not None:
                if mask is not None:
                    raise ImageInputError('蒙版请只指定链接或图片序号中的一种')
                mask = await self._select_source(event, image_index=values['mask_index'])
            if len(references) + len(values.get('reference_indices', [])) > 15:
                raise ImageInputError('最多可添加 15 张额外参考图；实际数量取决于所用模型')
            for index in values.get('reference_indices', []):
                references.append(await self._select_source(event, image_index=index))
            loras = []
            if values.get('lora_segment'):
                client = self._comfy_client()
                loras, errors = self._parse_lora_segment(values['lora_segment'], await client.list_loras())
                if errors:
                    raise ImageInputError('LoRA 参数无效：' + '；'.join(errors))
            self._start_job('command', event.session.sid, values['prompt'], values['width'], values['height'], max(1, min(self._int('max_batch', 4), values['count'])), True, tool_loras=loras, preset=preset, source_image=source, mask_image=mask, reference_images=references, replace_default_loras=True, **options)
        except Exception as exc:
            await self._reply(event, f'图生图未开始：{exc}')

    def _last_done_job(self, session: str, job_id: str | None = None) -> Optional[dict]:
        """Find one finished job, or the most recent if no ID was supplied."""
        for job in reversed(_JOBS):
            if job_id is not None and job.get("id") != job_id:
                continue
            if job.get('session') == session and job.get('status') == 'done' and job.get('files'):
                return job
        return None

    async def _handle_again_command(self, event: Event, prefix: str, lora_prefix: str, model_prefix: str, upscale_prefix: str):
        """``/comfy again`` - rerun the latest job in this session (new seed)."""
        job = self._last_done_job(event.session.sid)
        if not job:
            await self._reply(event, '这个会话还没有画过图，先用 /comfy 画一张吧。')
            return
        kwargs = {}
        if job.get('mode') == 'img2img':
            kwargs = {'source_image': job.get('_source_image'), 'denoise': job.get('denoise'), 'resize_mode': job.get('resize_mode'), 'mask_image': job.get('_mask_image'), 'reference_images': job.get('_reference_images')}
            if not self.plugin_cfg.get('img2img_enabled', True):
                await self._reply(event, '图生图已关闭，请先在配置页启用后再重绘。')
                return
        preset = job.get('preset')
        width, height, count = self._clamp_size(job['width'], job['height'], job['count'])
        new_job = self._start_job('command', event.session.sid, job['prompt'], width, height, count, True, preset=preset,
                                  model_options=job.get('_model_options') or job.get('model_options'),
                                  **self._repeat_lora_options(job), **kwargs)
        logger.info('[comfyui_studio] again job %s reruns %s', new_job['id'], job['id'])

    async def _handle_upscale_command(self, event: Event, *, job_id=None, scale=None):
        """Upscale a button target, or the latest output for a manual /upscale."""
        if not self.plugin_cfg.get('img2img_enabled', True):
            await self._reply(event, '放大需要图生图，请先在配置页启用图生图。')
            return
        job = self._last_done_job(event.session.sid, job_id)
        if not job:
            message = ('这条图片消息的放大按钮已失效，请用新生成图片上的按钮。' if job_id
                       else '这个会话还没有可放大的作品，先用 /comfy 画一张吧。')
            await self._reply(event, message)
            return
        if scale is None:
            scale = min(2.0, max(1.1, self._float('upscale_scale', 1.5)))
        denoise = min(0.95, max(0.1, self._float('upscale_denoise', 0.8)))
        width = max(64, round(job['width'] * scale) // 8 * 8)
        height = max(64, round(job['height'] * scale) // 8 * 8)
        width, height, _ = self._clamp_size(width, height, 1)
        profile = model_profile(job.get('unet') or (job.get('preset') or {}).get('unet'), job.get('preset'))
        width, height = aligned_size(width, height, profile, job.get('img2img_backend', ''))
        if width <= job['width'] and height <= job['height']:
            await self._reply(event, '这张图已达到当前生成尺寸上限；请先在配置页调高最大生成像素或单边上限，再进行放大。')
            return
        source = {'kind': 'trusted_path', 'value': job['files'][0]}
        preset = job.get('preset')
        model_options = copy.deepcopy(job.get('_model_options') or job.get('model_options') or {})
        model_options['native_size'] = 'current'
        prompt = job['prompt'] or ''
        plugin = plugin_for_profile(profile)
        if plugin and plugin.upscale:
            prompt = plugin.upscale(prompt, model_options, job, width, height)
        new_job = self._start_job('command', event.session.sid, prompt, width, height, 1, True,
                                  preset=preset, source_image=source, denoise=denoise, resize_mode='stretch',
                                  upscale_scale=scale, model_options=model_options, **self._repeat_lora_options(job))
        logger.info('[comfyui_studio] upscale job %s from %s (%dx%d -> %dx%d, denoise %g)', new_job['id'], job['id'], job['width'], job['height'], width, height, denoise)

    @staticmethod
    def _repeat_lora_options(job):
        if '_applied_loras' in job:
            return {'tool_loras': job['_applied_loras'], 'replace_default_loras': True}
        return {'tool_loras': job.get('tool_loras'), 'replace_default_loras': job.get('replace_default_loras', False)}

    async def _handle_model_command(self, event: Event, prefix: str, lora_prefix: str, model_prefix: str):
        """``/model`` - list configured model presets."""
        presets = self._get_presets()
        if not presets:
            await self._reply(event, '还没有配置模型预设。\n请在 桌面窗口的「模型预设」里添加（名称 + 绘图模型 + 配套文本编码器 + VAE）。')
            return
        lines = [f'已配置 {len(presets)} 个模型预设：']
        for i, preset in enumerate(presets, 1):
            profile = model_profile(preset['unet'], preset)
            sampling = sampling_parameters(profile, preset, self.plugin_cfg)
            lines.append(f'{i}. {preset["name"]} → {preset["unet"]}（{sampling["steps"]} 步 · CFG {sampling["cfg_scale"]:g}）')
        lines.append(f'用法：{prefix} --model 编号或名称 [宽x高] [张数] 提示词（配套模型与步数自动带上）')
        await self._reply(event, '\n'.join(lines))

    async def _handle_lora_command(self, event: Event, keyword: str, prefix: str, lora_prefix: str):
        """Show LoRAs for the chosen model without renumbering the catalog."""
        page = 1
        page_match = re.search(r'(?<!\S)--page\s+([0-9]+)(?=\s|$)', keyword)
        if page_match:
            page = max(1, int(page_match[1]))
            keyword = (keyword[:page_match.start()] + keyword[page_match.end():]).strip()
        pagination_query = keyword
        try:
            keyword, model_token = self._take_model_selector(keyword)
            preset = self._select_model(model_token) if model_token else self._profile_model(self._user_profile(event))
            client = self._comfy_client()
            unet = await client.resolve_unet(str((preset or {}).get('unet') or self.plugin_cfg.get('unet_name') or ''))
            available = await client.list_loras()
        except (SettingsError, ValueError, OSError, ComfyClientError) as exc:
            await self._reply(event, f'读取 LoRA 列表失败：{exc}')
            return
        allowed = self._compatible_loras(unet)
        model_name = (preset or {}).get('name') or unet
        choices = [(i, name) for i, name in enumerate(available, 1)
                   if name in allowed and keyword.casefold() in name.casefold()]
        if not choices:
            if any(name in allowed for name in available):
                await self._reply(event, f'底模「{model_name}」没有符合关键词的 LoRA。')
            else:
                await self._reply(event, f'底模「{model_name}」没有可用的 LoRA。请在桌面窗口的「LoRA 适配」中分配后保存。')
            return
        pages = max(1, (len(choices) + 19) // 20)
        page = min(page, pages)
        lines = [f'底模「{model_name}」的 LoRA：匹配 {len(choices)} 个 · 第 {page}/{pages} 页']
        lines.extend(f'#{i}  {name}' for i, name in choices[(page-1)*20:page*20])
        model_option = ' --model 底模编号' if model_token else ''
        lines.append(f'本次使用：{prefix}{model_option} #编号 提示词；调整强度：#编号:0.8；可同时写多个。')
        lines.append('未写 LoRA 时不使用；编号按当前完整列表排列，新增或删除文件后请重新查询。')
        if page < pages:
            next_command = ' '.join(part for part in (lora_prefix, pagination_query, f'--page {page+1}') if part)
            lines.append(f'下一页：{next_command}')
        await self._reply(event, '\n'.join(lines))

    def _quick_help_text(self) -> str:
        prefix = str(self.plugin_cfg.get('command_prefix') or '/comfy').strip()
        settings = str(self.plugin_cfg.get('settings_command_prefix') or '设置').strip()
        lora = str(self.plugin_cfg.get('lora_command_prefix') or '/lora').strip()
        model = str(self.plugin_cfg.get('model_command_prefix') or '/model').strip()
        edit = str(self.plugin_cfg.get('img2img_command_prefix') or '/img2img').strip()
        upscale = str(self.plugin_cfg.get('upscale_command_prefix') or '/upscale').strip()
        return (
            '绘图机器人 · 简单使用教程\n'
            '群里请先 @机器人，私聊直接发指令。\n\n'
            f'1. 先设置\n发送「{settings}」，按按钮选择底模 → 分辨率 → 张数 → 保存。再次设置可覆盖。\n'
            '保存前在同一会话发其他绘图指令，会取消本次设置。\n\n'
            f'2. 开始生图\n{prefix} 一只坐在窗边的猫\n自动沿用你的设置；未设置时使用默认配置。\n\n'
            '/ai 帮我画一张窗边的猫：AI 自选模型预设和 LoRA，不沿用个人设置，附图可改图。\n'
            '/ai --参考图 绘图要求：附上或引用图片，识图生成提示词后文生图，需启用 VLM。\n\n'
            f'3. 临时加 LoRA\n{lora} 查看当前底模可用编号；{lora} --model 2 查底模 2。\n{prefix} #1 一只猫\n{prefix} #1:0.8 #3 一只猫\n强度默认 1；只使用匹配本次底模的 LoRA，不匹配就跳过。\n\n'
            f'4. 图生图\n发送或引用图片，再输入：\n{edit} 改成水彩风格\n也可加 #编号 使用 LoRA。\n\n'
            f'5. 重画与放大\n{prefix} again：沿用最近作品的参数重画\n{upscale}：放大最近作品\n成图上的按钮也能操作。\n\n'
            '6. 复制原图链接\n点击「复制链接」，地址会填进聊天输入框，再手动复制。\n\n'
            f'更多：{model} 查看底模，{lora} 关键词 搜索 LoRA；\n'
            f'{prefix} --model 2 832x1216 1 提示词，可临时换底模、尺寸和张数。\n'
            'C站 LoRA：/c站 搜索 关键词；/c站 帮助 查看下载和使用流程。\n'
            f'详细参数：{prefix} help；再次查看教程：/help'
        )

    def _usage_text(self, prefix: str, lora_prefix: str='/lora', model_prefix: str='/model') -> str:
        return (f'个人设置：{self.plugin_cfg.get("settings_command_prefix") or "设置"} 或 {prefix} 设置，选择底模、分辨率、张数并保存。\n'
                f'直接生图：{prefix} 提示词\n'
                f'临时 LoRA：{prefix} #1 提示词；多个及强度：{prefix} #1:0.8 #3 提示词。\n'
                'LoRA 强度默认 1，范围 -1～2；只对本次生图生效，不写则不使用。\n'
                f'查看底模可用 LoRA：{lora_prefix} [--model 编号或名称] [关键词] [--page 2]。不适配的 LoRA 会跳过，筛选后编号不变。\n'
                f'临时换底模：{prefix} --model 编号或名称 提示词，列表见 {model_prefix}。\n'
                f'临时尺寸与张数：{prefix} 832x1216 2 #1 提示词。\n'
                '仍支持 [LoRA名称或编号:强度] 的写法。\n'
                f'图生图：附图或引用图片后发送 {self.plugin_cfg.get("img2img_command_prefix") or "/img2img"} #1 -d 0.6 修改要求；{prefix} 带图也可自动改图。\n'
                f'{prefix} again 重画；{self.plugin_cfg.get("upscale_command_prefix") or "/upscale"} 放大最近结果，两者保留上一张使用的 LoRA。')
