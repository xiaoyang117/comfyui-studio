"""Common request validation and dispatch through the plugin contract."""
import copy
from types import MappingProxyType

from .plugin_registry import REGISTRY, feature_spec, layout_provider, plugin_for_profile
from .model_profiles import backend_for, backend_spec, reference_limit
from .plugin_api import preserved_prompt

COMMON_FIELDS = ('feature', 'parameter_mode', 'reference_lora', 'native_size', 'preserve')
_features, OPTION_FIELDS = {}, []
FEATURES = MappingProxyType(_features)


def capabilities(entries):
    features = {'draw': ('常规绘图 / 改图', None), **{
        f.key:(f.title or f.key, tuple(p.family for p in entries.values() if p.feature(f.key)))
        for p in entries.values() for f in p.features if f.key != 'draw'}}
    fields = list(dict.fromkeys((*COMMON_FIELDS,*(field.key for p in entries.values() for f in p.features for field in f.fields),
                                 *(key for p in entries.values() for key in p.option_fields))))
    return features, fields


def publish(tables):
    features, fields = tables
    _features.clear(); _features.update(features); OPTION_FIELDS[:] = fields


publish(capabilities(REGISTRY))


def feature_allowed(feature, profile):
    return feature == 'draw' or feature_spec(feature, profile) is not None


def validate_model_options(raw, profile, image_count, preset=None, generation=None):
    raw = {} if raw is None else raw
    plugin = plugin_for_profile(profile)
    fields = tuple(dict.fromkeys((*COMMON_FIELDS,
        *(tuple(field.key for f in plugin.features for field in f.fields) if plugin else ()),
        *(plugin.option_fields if plugin else ()))))
    # Old task snapshots contained empty options for every bundled plugin.
    # Preserve their readability while keeping each current request local to its plugin.
    if not isinstance(raw, dict) or any(key not in (*fields, 'layout') and raw[key] != '' for key in raw):
        raise ValueError('模型工具参数无效')
    result = {}
    for key in fields:
        value = raw.get(key, '')
        if not isinstance(value, str) or len(value) > 4000:
            raise ValueError('模型工具参数必须为 4000 字以内的文本')
        result[key] = value
    result['feature'] = result['feature'] or 'draw'
    if not feature_allowed(result['feature'], profile):
        raise ValueError('当前底模不支持这个模型工具，请切换对应的模型预设')
    if result['parameter_mode'] not in ('', 'saved', 'recommended', 'quality'):
        raise ValueError('采样参数策略无效')
    if result['native_size'] not in ('', 'current', '2k', '4k'):
        raise ValueError('高清尺寸选项无效')
    backend = backend_for(profile, preset, generation, result['feature'])
    workflow = backend_spec(backend)
    if profile.key != 'generic' and workflow.family and profile.family != workflow.family:
        raise ValueError('模型适配类型与所选图生图工作流不匹配，请检查模型预设')
    limit = reference_limit(profile, backend)
    if image_count > limit:
        raise ValueError(f'{profile.label} 当前功能最多使用 {limit} 张原图与参考图')
    if result['native_size'] in ('2k', '4k') and not (plugin and plugin.native_sizes):
        raise ValueError('此高清尺寸选项需要支持高清输出的模型插件')
    spec = feature_spec(result['feature'], profile)
    if spec:
        if spec.min_images and not image_count:
            raise ValueError('这个功能需要原图，请先选择第 1 张图片')
        if image_count < spec.min_images:
            raise ValueError(f'这个功能需要至少 {spec.min_images} 张图片')
        if image_count and not spec.source_allowed:
            raise ValueError('此功能使用空白画布，请清除原图后生成')
        for key, message in spec.required_fields:
            if not result.get(key, '').strip():
                raise ValueError(message)
        if spec.role_lora and not result['reference_lora'].strip():
            raise ValueError('请先选择并适配这个功能的参考 / 编辑 LoRA')
    if workflow.requires_role:
        if not result['reference_lora'].strip():
            raise ValueError('请先选择并适配这个功能的参考 / 编辑 LoRA')
        if not image_count:
            raise ValueError('这个参考 / 编辑工作流需要原图，请先选择第 1 张图片')
    result['layout'] = []
    if plugin and plugin.validate_options:
        plugin.validate_options(result, raw, profile, image_count)
    return result


def prepare_tool_prompt(prompt, options, profile=None):
    plugin = plugin_for_profile(profile) if profile is not None else next(
        (p for p in REGISTRY.values() if p.feature(options['feature']) and p.prepare_prompt), None)
    return plugin.prepare_prompt(prompt, options) if plugin and plugin.prepare_prompt else preserved_prompt(prompt, options)


def structured_prompt(profile, prompt, options, width, height):
    plugin = plugin_for_profile(profile)
    return plugin.structured_prompt(prompt, options, width, height) if plugin and plugin.structured_prompt else None


def guidance_end_for(profile, preset, generation, options, backend='standard'):
    plugin = plugin_for_profile(profile)
    return plugin.guidance_end(profile, preset, generation, options, backend) if plugin and plugin.guidance_end else None


def aligned_size(width, height, profile, backend='standard'):
    alignment = max(profile.alignment, backend_spec(backend or 'standard').alignment)
    return max(64, width // alignment * alignment), max(64, height // alignment * alignment)


def check_native_size(options, width, height, generation):
    if options.get('native_size') in ('2k', '4k'):
        target = 2048 if options['native_size'] == '2k' else 4096
        if max(width, height) != target:
            raise ValueError(f'所选高清输出需要长边 {target} 像素，请重新选择高清尺寸')
        if width * height > generation.get('max_pixels', 1048576) or max(width, height) > generation.get('max_side', 1536):
            raise ValueError('当前全局像素或单边上限不足以生成所选高清尺寸，请在「绘图配置」调整上限后保存')


def public_options(options):
    return copy.deepcopy(options)


def validate_layout(items):
    return layout_provider().validate_layout(items)


def compile_moss_layout(prompt, items, width, height):
    return layout_provider().compile_layout(prompt, items, width, height)


def is_moss_layout_prompt(prompt):
    return layout_provider().is_layout_prompt(prompt)


moss_guidance_end_for = guidance_end_for
