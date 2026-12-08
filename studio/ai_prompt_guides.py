"""Editable AI guidance supplied by installed model plugins."""
from .plugin_api import PromptGuide
from .model_profiles import PROFILES, detect_profile
from .plugin_registry import REGISTRY

MAX_GUIDE_LENGTH = 3000
PROMPT_TEMPLATES = {'generic': PromptGuide(
        '通用',
        '必须用清晰的自然语言写画面，不写聊天答复。依次描述主体、动作、场景、构图、光线和风格。'
        '只补与请求一致的视觉细节，不添加人物、品牌、文字或风格限制。指定文字逐字保留；改图明确说明修改内容及保留内容。',
        '俯拍一杯刚泡好的红茶，旁边放着切开的柠檬，晨光照在浅色木桌上，画面简洁。',
    ),
    **{p.family:p.prompt_guide for p in REGISTRY.values() if p.prompt_guide}}


def prompt_family(model_file, names=()):
    return PROFILES[detect_profile(model_file,names)].family


def default_prompt_guide(model_file, names=(), *, profile=None):
    family = profile.family if profile is not None else prompt_family(model_file, names)
    return PROMPT_TEMPLATES.get(family, PROMPT_TEMPLATES['generic'])


def effective_prompt_guide(model_file, names, guides, *, profile=None, preset=None):
    if preset is not None and 'llm_prompt_guide' in preset:
        custom = preset['llm_prompt_guide']
    else:
        custom = guides.get(model_file) if isinstance(guides, dict) else None
    return ((custom.strip() if isinstance(custom, str) else '') or
            default_prompt_guide(model_file, names, profile=profile).instruction)


def guide_model_names(presets):
    """Collect preset labels for each model file eligible for /ai."""
    models = {}
    for preset in presets:
        name = str(preset.get('name') or '').strip()
        unet = str(preset.get('unet') or '').strip()
        if name and unet:
            models.setdefault(unet, []).append(name)
    return models
