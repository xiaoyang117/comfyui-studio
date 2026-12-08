"""The chat /ai command. The planner can propose one drawing, never execute code."""

import copy
import re

from .ai_planner import AiError, AiPlanner
from .ai_prompt_guides import effective_prompt_guide, guide_model_names
from .comfy_client import ComfyClientError
from .model_profiles import backend_for, backend_spec, model_profile, reference_limit, model_available
from .plugin_registry import plugin_for_profile
from .reference_prompt import generate_reference_prompt, MAX_REFERENCE_IMAGES


# Legacy manual selectors are not inputs to the AI planner. Preserve quoted
# scene text verbatim (including numeric hashtags inside the quotes).
_MANUAL_SELECTOR = re.compile(
    r'''("[^"]*"|'[^']*'|“[^”]*”|「[^」]*」)|'''
    r'''(?<!\S)(?:--model(?:[=\s]+(?:"[^"]+"|'[^']+'|\S+))?|#[0-9][^\s]*)(?=\s|$)'''
)

class AiDrawingMixin:
    async def _handle_ai_command(self, event, text):
        if not text:
            await self._reply(event, '用法：/ai 用自然语言说想画什么。附图可改图；/ai --参考图 绘图要求：识图后用文字绘图。')
            return
        if not self.ai_config.get('enabled'):
            await self._reply(event, 'AI 绘图尚未开启，请在桌面「AI 模式 → 模型服务」中配置并保存。')
            return
        if len(text) > 4000:
            await self._reply(event, '绘图要求太长，请控制在 4000 字以内。')
            return
        owner = self._event_owner(event)
        if owner in self._ai_pending or len(self._ai_pending) >= 3:
            await self._reply(event, 'AI 正在处理绘图要求，请稍后再试。')
            return
        self._ai_pending.add(owner)
        try:
            planner = AiPlanner(self.ai_config)
            worker = copy.copy(self)
            worker.plugin_cfg = copy.deepcopy(self.plugin_cfg)
            worker.ai_config = copy.deepcopy(self.ai_config)
            worker.vlm_config = copy.deepcopy(self.vlm_config)
            await worker._plan_ai_job(event, text, planner)
        except (ComfyClientError, ValueError) as exc:
            await self._reply(event, f'AI 绘图未开始：{exc}')
        except OSError:
            await self._reply(event, 'AI 绘图未开始：无法读取本地配置或原图。')
        finally:
            self._ai_pending.discard(owner)

    async def _plan_ai_job(self, event, text, planner):
        reference_flag = re.match(r'^(?:--参考图|--reference)(?:\s+|$)', text)
        reference_mode = bool(reference_flag)
        if reference_flag:
            text = text[reference_flag.end():]
            if not text.strip():
                text = '根据参考图重新绘制画面'
        request = _MANUAL_SELECTOR.sub(lambda match: match[1] if match[1] is not None else '', text).strip()
        if not request:
            raise AiError('请用自然语言说明想画什么，或希望怎样修改图片')
        attached = self._chain_images(event.message.chain)
        quoted = any((element.get('type') if isinstance(element, dict)
                      else getattr(getattr(element, 'type', None), 'value', '')) == 'reply'
                     for element in event.message.chain)
        if reference_mode and not attached and quoted:
            attached = await self._select_images(event)
        if reference_mode and not 1 <= len(attached) <= MAX_REFERENCE_IMAGES:
            raise AiError(f'参考图模式需要附上或引用 1～{MAX_REFERENCE_IMAGES} 张图片')
        if attached and not reference_mode and not self.plugin_cfg.get('img2img_enabled', True):
            raise AiError('图生图已关闭，请在桌面启用后再发送原图')

        presets = self._get_presets()
        if not presets:
            raise AiError('没有可选底模，请先在桌面「模型预设」添加至少一套预设')
        client = self._comfy_client()
        installed = set(await client.list_unets())
        candidates = {i: preset for i, preset in enumerate(presets, 1)
                      if preset['unet'] in installed and model_available(preset, self.plugin_cfg)}
        if not candidates:
            raise AiError('没有可用的模型预设，请检查底模文件及对应插件是否可用')

        choices = {i: self._compatible_loras(preset['unet']) for i, preset in candidates.items()}
        names = await client.list_loras() if any(choices.values()) else []
        lora_options = {}
        for index, name in enumerate(names, 1):
            models = [model for model, allowed in choices.items() if name in allowed]
            if models:
                lora_options[index] = {'id': index, 'name': name, 'models': models}

        overrides = self.ai_config.get('prompt_guides')
        labels_by_file = guide_model_names(candidates.values())
        max_batch = max(1, self._int('max_batch', 4))
        def capabilities(index, preset):
            profile = model_profile(preset['unet'], preset)
            backend = backend_for(profile, preset, self.plugin_cfg)
            role = preset.get('reference_lora')
            plugin = plugin_for_profile(profile)
            if plugin and plugin.ai_edit_feature and role in choices[index] and role in names:
                backend = backend_for(profile, preset, self.plugin_cfg, plugin.ai_edit_feature)
            return {'适合用途': profile.description,
                    '原生指令编辑': backend_spec(backend).native_edit,
                    '最大参考图数量': reference_limit(profile, backend),
                    '透明PNG': bool(plugin and plugin.alpha_features),
                    '框选排版': bool(plugin and any(f.layout for f in plugin.features))}
        plan = await planner.plan(request, {
            '可选底模': [
                {'id': i, 'name': preset['name'], 'file': preset['unet'], **capabilities(i, preset), '提示词写法':
                 effective_prompt_guide(preset['unet'], labels_by_file[preset['unet']], overrides,
                                        profile=model_profile(preset['unet'], preset), preset=preset)}
                for i, preset in candidates.items()
            ],
            '可选LoRA': list(lora_options.values()),
            '附带或引用的图片数量': 0 if reference_mode else len(attached),
            '最大张数': max_batch,
            '最大单边像素': self._int('max_side', 1536),
            '最大总像素': self._int('max_pixels', 1048576),
            '选模建议': ('本次参考图将由识图服务转为文字，选择文生图底模，mode 使用 txt2img。'
                       if reference_mode else '依据各底模的适合用途选择模型；改字、换背景或多图合成优先选择原生指令编辑模型。'),
        })
        preset = candidates.get(plan.model)
        if preset is None:
            raise AiError('AI 未选中可用的底模预设，请重试')
        loras = [
            {'name': option['name'], 'strength_model': strength, 'strength_clip': strength}
            for index, strength in plan.loras
            if (option := lora_options.get(index)) is not None and plan.model in option['models']
        ]

        count = plan.count or 1
        source = None
        options = {}
        references = []
        model_options = {}
        drawing_prompt = plan.prompt
        if reference_mode:
            result = await generate_reference_prompt(self, {
                'model': preset['name'], 'intent': request, 'images': attached,
            }, self.ai_config, self.vlm_config)
            drawing_prompt = result['prompt']
            width, height, count = self._clamp_size(plan.width, plan.height, count)
        elif attached or plan.mode == 'img2img':
            options = self._img2img_options(denoise=plan.denoise)
            source = await self._select_source(event, image_index=plan.image_index)
            profile = model_profile(preset['unet'], preset)
            backend = backend_for(profile, preset, self.plugin_cfg)
            role = preset.get('reference_lora')
            plugin = plugin_for_profile(profile)
            if plugin and plugin.ai_edit_feature and role in choices[plan.model] and role in names:
                model_options = {'feature': plugin.ai_edit_feature, 'reference_lora': role}
                backend = backend_for(profile, preset, self.plugin_cfg, plugin.ai_edit_feature)
            if backend_spec(backend).native_edit:
                references = [image for index, image in enumerate(attached, 1) if index != plan.image_index]
                if 1 + len(references) > reference_limit(profile, backend):
                    raise AiError('附带图片超过所选模型的参考图上限，请减少图片后重试')
            width, height = plan.width, plan.height
            count = min(count, max_batch)
        else:
            width, height, count = self._clamp_size(plan.width, plan.height, count)
        self._start_job('llm', event.session.sid, drawing_prompt, width, height, count, True,
                        preset=preset, tool_loras=loras, source_image=source,
                        reference_images=references, model_options=model_options,
                        replace_default_loras=True, **options)
