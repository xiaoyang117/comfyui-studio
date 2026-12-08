"""Module-scoped editing over the existing preset and LoRA data."""
from .plugin_registry import REGISTRY, plugin_for_profile, profile_for_selection


def model_module_owner(generation, preset):
    module = plugin_for_profile(profile_for_selection(generation, preset))
    return module.key if module else ''


def apply_module_settings(generation, key, payload):
    if not isinstance(key, str) or key not in REGISTRY:
        raise ValueError('模型模块不存在或未加载')
    if not isinstance(payload, dict) or not payload.keys() <= {'model_presets', 'lora_compatibility'}:
        raise ValueError('模型模块配置无效')
    current = generation['model_presets']
    items = payload.get('model_presets')
    if not isinstance(items, list) or any(not isinstance(preset, dict) or
            not isinstance(preset.get('unet'), str) or not isinstance(preset.get('model_family', ''), str)
            for preset in items):
        raise ValueError('模块的模型配置无效')
    if any(not preset['unet'].strip() or model_module_owner(generation, preset) != key for preset in items):
        raise ValueError('只能保存属于当前模型模块的底模，请检查模型适配类型')
    other = [preset for preset in current if model_module_owner(generation, preset) != key]
    rules = payload.get('lora_compatibility', {})
    if not isinstance(rules, dict) or not rules.keys() <= {preset['unet'] for preset in items}:
        raise ValueError('只能编辑当前模型模块的 LoRA')
    shared = {preset.get('unet') for preset in other}
    if generation.get('unet_name') and model_module_owner(generation, None) != key:
        shared.add(generation['unet_name'])
    if rules.keys() & shared:
        raise ValueError('此底模文件还被其他模块使用，无法在这里变更其共享 LoRA 关联')
    target = iter(items)
    result = []
    for preset in current:
        if model_module_owner(generation, preset) != key:
            result.append(preset)
        elif (replacement := next(target, None)) is not None:
            result.append(replacement)
    result.extend(target)
    generation['model_presets'] = result
    generation['lora_compatibility'].update(rules)
