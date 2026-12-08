"""Local and browser drawing entry point using the shared generation pipeline."""
import copy
from pathlib import Path

from .jobs import _job_public
from .settings import number, preset_output_sizes
from .model_profiles import PROFILES, backend_for, backend_spec, max_reference_images
from .model_plugins import REGISTRY, plugin_handles, profile_for_selection
from .model_tools import check_native_size, prepare_tool_prompt, public_options, validate_model_options
from .prompt_optimizer import combine_prompt, normalize_prompt_parts, optimize_drawing_prompt


async def start_local_job(service, request, *, owner=None, on_started=None, on_finished=None,
                          optimize_callback=None):
    if not isinstance(request, dict):
        raise ValueError('本地绘图请求无效')
    request = copy.deepcopy(request)
    if not service.plugin_cfg.get('enabled', True):
        raise ValueError('绘图功能已关闭，请在「绘图配置」开启后保存')
    prompt = request.get('prompt', '')
    if not isinstance(prompt, str) or len(prompt.strip()) > 8000:
        raise ValueError('请填写 1～8000 字的提示词')
    original_prompt = prompt.strip()
    prompt_parts = normalize_prompt_parts(request)
    prompt = combine_prompt(prompt, prompt_parts)
    count = number(request.get('count', 1), '张数', 1, 64, integer=True)
    seed = request.get('seed')
    if seed is not None:
        number(seed, '种子', 0, 2 ** 48 - 1, integer=True)
    # Snapshot before any network await: a concurrent settings save must not
    # change the model list or the LoRA compatibility of this request.
    worker = copy.copy(service)
    worker.plugin_cfg = copy.deepcopy(service.plugin_cfg)
    worker.ai_config = copy.deepcopy(service.ai_config)
    worker.plugin_cfg['bed_enabled'] = False
    plugin_key = request.get('model_plugin')
    if plugin_key is not None and (not isinstance(plugin_key, str) or plugin_key not in REGISTRY):
        raise ValueError('该模型插件不可用，请重新选择生成页')
    model = request.get('model')
    if plugin_key and model is not None:
        preset = next((p for p in worker._get_presets() if p['name'] == model), None)
        if preset is None:
            raise ValueError('指定的模型预设已不存在，请重新选择')
    else:
        preset = worker._select_model(model)
    size_choices = preset_output_sizes(preset or {})
    default_width, default_height = size_choices[0]
    width = number(request.get('width', default_width), '宽度', 64, 32768, integer=True)
    height = number(request.get('height', default_height), '高度', 64, 32768, integer=True)
    configured_sizes = plugin_key and (preset or {}).get('output_sizes') is not None
    if configured_sizes and [width, height] not in size_choices:
        raise ValueError('此尺寸不在当前模型预设的可选列表中，请刷新后重新选择。')
    profile_preset = {key: worker.plugin_cfg.get(key, '') for key in ('model_family', 'reference_lora')}
    profile_preset.update({key: value for key, value in (preset or {}).items() if value != ''})
    if profile_preset.get('model_family') not in ('', 'auto', None, *PROFILES):
        raise ValueError('模型适配插件不可用，请安装对应插件或重新选择模型预设')
    model_file = (preset or {}).get('unet') or worker.plugin_cfg.get('unet_name') or ''
    profile = profile_for_selection(worker.plugin_cfg, preset)
    source = request.get('source_path', '')
    if not isinstance(source, str):
        raise ValueError('原图文件路径无效')
    references = request.get('reference_paths', [])
    if not isinstance(references, list) or len(references) > max_reference_images():
        raise ValueError(f'额外参考图须为最多 {max_reference_images()} 项的文件列表')
    if references and not source:
        raise ValueError('请先选择第 1 张原图，再添加参考图')
    def local_path(value, title):
        if not isinstance(value, str) or not value or not Path(value).is_file():
            raise ValueError(f'{title}文件不存在，请重新选择')
        return {'kind': 'trusted_path', 'value': str(Path(value).resolve())}
    reference_sources = [local_path(path, '参考图') for path in references]
    mask = request.get('mask_path', '')
    if mask and not source:
        raise ValueError('蒙版需要配合原图使用')
    mask_source = local_path(mask, '蒙版') if mask else None
    raw_tools = copy.deepcopy(request.get('model_options') or {})
    if not isinstance(raw_tools, dict):
        raise ValueError('模型工具参数无效')
    if plugin_key and (not model_file or not REGISTRY[plugin_key].supports(profile)):
        raise ValueError('当前底模或生成方式不适用于所选模型插件')
    if plugin_key and not raw_tools.get('feature'):
        plugin = REGISTRY[plugin_key]
        raw_tools['feature'] = 'draw' if plugin.feature('draw', profile) else plugin.default
    if plugin_key and REGISTRY[plugin_key].native_sizes and 'width' not in request and 'height' not in request:
        raw_tools.setdefault('native_size', {2048: '2k', 4096: '4k'}.get(max(width, height), 'current'))
    raw_tools['reference_lora'] = raw_tools.get('reference_lora') or profile_preset.get('reference_lora') or ''
    tools = validate_model_options(raw_tools, profile, (1 + len(references)) if source else 0,
                                   preset, worker.plugin_cfg)
    if plugin_key and (not model_file or not plugin_handles(REGISTRY[plugin_key], profile, tools['feature'])):
        raise ValueError('当前底模或生成方式不适用于所选模型插件')
    if not prepare_tool_prompt(prompt, tools, profile):
        raise ValueError('请填写提示词，或填写模型工具需要的描述')
    check_native_size(tools, width, height, worker.plugin_cfg)
    options = {}
    if source:
        options = worker._img2img_options(request.get('denoise'), request.get('resize_mode'), seed=seed)
        source = local_path(source, '原图')
    if source and not configured_sizes and request.get('follow_source', True) and tools['native_size'] not in ('2k', '4k'):
        width = height = 0
    loras = []
    selection = request.get('lora', '')
    if selection:
        if not isinstance(selection, str):
            raise ValueError('LoRA 文件名无效')
        if selection not in worker._compatible_loras(model_file):
            raise ValueError('所选 LoRA 尚未适配当前底模，请重新选择或先在「LoRA 适配」配置')
        strength = number(request.get('lora_strength', 1.0), 'LoRA 强度', -1, 2)
        loras = [{'name': selection, 'strength_model': strength, 'strength_clip': strength}]
    backend = backend_for(profile, preset, worker.plugin_cfg, tools['feature'])
    role = tools['reference_lora'] if backend_spec(backend).requires_role else ''
    if role and role not in worker._compatible_loras(model_file):
        raise ValueError('功能 LoRA 尚未适配当前底模，请先在「LoRA 适配」配置并保存')
    if selection or role:
        installed = await worker._comfy_client(None).list_loras()
        if any(name not in installed for name in (selection, role) if name):
            raise ValueError('LoRA 文件已失效，请刷新模型列表后重新选择')
    optimized_prompt = ''
    # Empty free-form text needs no rewriting; plugin-generated operations
    # (such as cutout) and locked-only character prompts remain usable.
    if prompt_parts['optimize_prompt'] and original_prompt:
        result = (await optimize_callback(worker, request) if optimize_callback is not None else
                  await optimize_drawing_prompt(worker, request, worker.ai_config))
        prompt, optimized_prompt = result['combined_prompt'], result['prompt']
    before = set(worker._tasks) if owner is not None else set()
    session = 'web:' + owner if owner is not None else 'desktop:local'
    job = worker._start_job('local', session, prompt.strip(), width, height, count, False,
                            preset=preset, source_image=source or None, tool_loras=loras,
                            mask_image=mask_source, reference_images=reference_sources, model_options=tools,
                            replace_default_loras=True, **dict(options, seed=seed))
    job['model_options'] = public_options(tools)
    job.update(prompt_parts, original_prompt=original_prompt, optimized_prompt=optimized_prompt)
    if plugin_key:
        job['model_plugin'] = plugin_key
    if owner is not None:
        # No await occurs between task creation and owner assignment. The
        # worker cannot run without its ownership metadata.
        job['owner'] = owner
        if on_finished is not None:
            for task in worker._tasks - before:
                task.add_done_callback(lambda _task: on_finished(job))
        if on_started is not None:
            on_started(job)
    return _job_public(job)
