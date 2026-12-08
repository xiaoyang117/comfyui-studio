"""Defaults, legacy normalization and validation without GUI/runtime dependencies."""
import copy
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from .ai_planner import DEFAULT_AI, ai_settings
from .ai_prompt_guides import MAX_GUIDE_LENGTH
from .ai_services import DEFAULT_VLM, vlm_settings
from .civitai_client import DEFAULT_CIVITAI, network_settings, validate_token
from .model_profiles import BACKENDS, PROFILES

SCHEMA = json.loads(Path(__file__).with_name('schema.json').read_text(encoding='utf-8'))
SCHEMA['img2img_backend']['options'] = list(BACKENDS)


DEFAULT_TRANSLATION = {key: DEFAULT_AI[key] for key in ('enabled', 'provider', 'base_url', 'model', 'api_key', 'timeout')}
DEFAULT_TRANSLATION.update(timeout=20, use_ai=False, inherited_model='')


def default_config():
    return {
        'bot': {'adapter_id': 'qq', 'app_id': '', 'app_secret': '', 'permission_mode': 'deny_list'},
        'generation': {key: copy.deepcopy(spec['default']) for key, spec in SCHEMA.items() if 'default' in spec},
        'ai': copy.deepcopy(DEFAULT_AI),
        'vlm': copy.deepcopy(DEFAULT_VLM),
        'translation': copy.deepcopy(DEFAULT_TRANSLATION),
        'civitai': copy.deepcopy(DEFAULT_CIVITAI),
        'autostart': False,
    }


def effective_config(raw):
    """Merge missing defaults, preserving unknown fields for forward compatibility."""
    if not isinstance(raw, dict):
        raise ValueError('配置文件最外层必须是 JSON 对象')
    result = default_config()
    result.update(copy.deepcopy(raw))
    defaults = default_config()
    for section in ('bot', 'generation', 'ai', 'vlm', 'translation', 'civitai'):
        supplied = raw.get(section, {})
        if not isinstance(supplied, dict):
            raise ValueError(f'配置分组 {section} 必须是对象')
        result[section] = {**defaults[section], **copy.deepcopy(supplied)}
    # Old installations used one switch for desktop and QQ. Keep their choice.
    legacy_civitai = raw.get('civitai', {})
    if legacy_civitai.get('enabled') is True and 'chat_enabled' not in legacy_civitai:
        result['civitai']['chat_enabled'] = True
    presets = result['generation']['model_presets']
    if isinstance(presets, str):
        try:
            presets = json.loads(presets)
        except ValueError:
            raise ValueError('模型预设不是有效的 JSON 列表') from None
    if not isinstance(presets, list) or any(not isinstance(p, dict) for p in presets):
        raise ValueError('模型预设必须是对象列表')
    result['generation']['model_presets'] = presets
    if result['generation'].get('send_mode') == 'image':
        result['generation']['send_mode'] = 'media'
    return result


def http_url(value, name):
    try:
        url = urlsplit(value) if isinstance(value, str) else None
        valid = (url is not None and url.scheme in ('http', 'https') and url.hostname
                 and url.username is None and url.password is None
                 and not url.query and not url.fragment and not re.search(r'[\s\\]', value))
        if url is not None:
            url.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f'{name}须为有效 HTTP(S) 地址，不能包含账号、密码、查询参数或空格')
    return value.rstrip('/')


def number(value, name, minimum, maximum, *, integer=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not minimum <= value <= maximum or (integer and type(value) is not int)):
        kind = '整数' if integer else '数值'
        raise ValueError(f'{name}须为 {minimum:g}～{maximum:g} 之间的{kind}')
    return value


def preset_output_sizes(preset):
    if preset.get('output_sizes') is not None:
        return preset['output_sizes']
    if 'width' in preset or 'height' in preset:
        return [[preset.get('width', 1024), preset.get('height', 1024)]]
    return [[1024, 1024], [832, 1216], [1216, 832]]


def translation_connection(translation, ai):
    """Resolve the connection for this request without copying secrets into translation settings."""
    inherited = translation.get('use_ai', False)
    source = ai if inherited else translation
    connection = {key: source[key] for key in ('provider', 'base_url', 'model', 'api_key')}
    if inherited and translation.get('inherited_model'):
        connection['model'] = translation['inherited_model']
    connection.update(enabled=translation['enabled'], timeout=translation['timeout'])
    return connection


def validate_config(raw, previous=None):
    """Return a normalized copy; never mutate the form or saved configuration."""
    config = effective_config(raw)
    config['ai'] = ai_settings(config['ai'])
    config['vlm'] = vlm_settings(config['vlm'], config['ai'])
    translation = config['translation']
    try:
        if type(translation['enabled']) is not bool or type(translation['use_ai']) is not bool:
            raise ValueError('启用和沿用上方 AI 服务必须为开关值')
        if not isinstance(translation['inherited_model'], str):
            raise ValueError('沿用时的翻译模型 ID 必须为文本')
        translation['inherited_model'] = translation['inherited_model'].strip()
        checked = ai_settings({**translation, 'enabled': translation['enabled'] and not translation['use_ai']})
        translation.update({key: checked[key] for key in ('provider', 'base_url', 'model', 'api_key', 'timeout')})
        if translation['enabled'] and translation['use_ai']:
            ai_settings(translation_connection(translation, config['ai']), require_ready=True)
    except ValueError as exc:
        raise ValueError(f'中文翻译服务：{exc}') from None
    config['translation'] = {key: translation[key] for key in DEFAULT_TRANSLATION}
    generation = config['generation']
    generation['comfy_url'] = http_url(generation['comfy_url'], 'ComfyUI 地址')
    for key, spec in SCHEMA.items():
        value = generation.get(key)
        if spec.get('type') == 'switch' and type(value) is not bool:
            raise ValueError(f'{spec["name"]}必须为开关值')
        if spec.get('type') in ('string', 'sensitive', 'textarea') and not isinstance(value, str):
            raise ValueError(f'{spec["name"]}必须为文本')
    ranges = {
        'max_pixels': (4096, 32768 ** 2), 'max_side': (64, 32768), 'max_batch': (1, 64),
        'steps': (1, 1000),
        'img2img_max_input_mb': (1, 100), 'img2img_max_input_pixels': (4096, 100000000),
        'img2img_history_minutes': (0, 10080), 'img2img_history_limit': (1, 100),
    }
    for key, (low, high) in ranges.items():
        number(generation[key], SCHEMA[key]['name'], low, high, integer=True)
    for key, low, high in (('cfg', 0, 1000), ('img2img_denoise', 0, 1),
                           ('upscale_denoise', .1, .95), ('upscale_scale', 1.1, 2)):
        number(generation[key], SCHEMA[key]['name'], low, high)
    for key, choices in (
        ('send_mode', ('markdown', 'media')),
        ('img2img_resize_mode', ('contain', 'crop', 'stretch')),
        ('img2img_backend', BACKENDS),
        ('model_family', ('auto', *PROFILES)),
        ('model_parameters', ('recommended', 'quality', 'saved')),
    ):
        saved = (previous or {}).get('generation', {}).get(key)
        if generation[key] not in choices and not (
                key in ('model_family', 'img2img_backend') and saved == generation[key]):
            raise ValueError(f'{SCHEMA[key]["name"]}无效，请从列表选择')
    prefixes = {'/ai', '/help', '/c站', '/civitai', '/__comfy_settings', '/__comfy_upscale'}
    for key in ('command_prefix', 'img2img_command_prefix', 'upscale_command_prefix',
                'lora_command_prefix', 'model_command_prefix', 'settings_command_prefix'):
        value = generation[key].strip()
        if not value or re.search(r'\s', value) or value.casefold() in prefixes:
            raise ValueError(f'{SCHEMA[key]["name"]}不能为空、包含空格或与其他指令重复')
        prefixes.add(value.casefold())
        generation[key] = value
    names = set()
    for preset in generation['model_presets']:
        for key, value in preset.items():
            if key not in ('steps', 'cfg', 'width', 'height', 'output_sizes') and not isinstance(value, str):
                raise ValueError('模型预设中的名称和文件路径必须为文本')
        name = preset.get('name', '').strip()
        if not name or name.casefold() in names:
            raise ValueError('模型预设名称不能为空或重复')
        if not preset.get('unet', '').strip():
            raise ValueError('每个模型预设都需要选择底模文件')
        if len(preset.get('llm_prompt_guide', '').strip()) > MAX_GUIDE_LENGTH:
            raise ValueError(f'预设「{name}」的 LLM 提示词写法最多 {MAX_GUIDE_LENGTH} 字')
        names.add(name.casefold())
        preset['name'] = name
        for key, choices in (('model_family', ('auto', *PROFILES)),
                             ('model_parameters', ('recommended', 'quality', 'saved')),
                             ('img2img_backend', BACKENDS)):
            old_preset = next((p for p in (previous or {}).get('generation', {}).get('model_presets', [])
                               if p.get('name') == name and p.get('unet') == preset.get('unet')), {})
            if preset.get(key) and preset[key] not in choices and not (
                    key in ('model_family', 'img2img_backend') and old_preset.get(key) == preset[key]):
                raise ValueError(f'预设「{name}」的模型适配类型、采样策略或工作流无效')
        for key, low, high in (('steps', 0, 1000), ('cfg', -1, 1000)):
            if key in preset:
                number(preset[key], f'预设「{name}」的 {key}', low, high, integer=key == 'steps')
        for key, label in (('width', '出图宽度'), ('height', '出图高度')):
            if key in preset:
                number(preset[key], f'预设「{name}」的{label}', 64, 32768, integer=True)
        if 'output_sizes' in preset:
            sizes = preset['output_sizes']
            if not isinstance(sizes, list) or not 1 <= len(sizes) <= 24:
                raise ValueError(f'预设「{name}」须设置 1～24 个出图尺寸')
            seen = set()
            for size in sizes:
                if not isinstance(size, list) or len(size) != 2:
                    raise ValueError(f'预设「{name}」的出图尺寸须包含宽和高')
                for value in size:
                    number(value, f'预设「{name}」的出图宽高', 64, 32768, integer=True)
                pair = tuple(size)
                if pair in seen:
                    raise ValueError(f'预设「{name}」的出图尺寸不能重复')
                seen.add(pair)
    rules = generation.get('lora_compatibility', {})
    if not isinstance(rules, dict) or any(
        not isinstance(model, str) or not model.strip() or not isinstance(loras, list)
        or any(not isinstance(name, str) or not name.strip() for name in loras)
        for model, loras in rules.items()
    ):
        raise ValueError('LoRA 适配配置无效，请在「LoRA 适配」中重新选择')
    if generation['bed_enabled']:
        generation['bed_base_url'] = http_url(generation['bed_base_url'], '图床地址')
    bot = config['bot']
    for key in ('adapter_id', 'app_id', 'app_secret'):
        if not isinstance(bot[key], str):
            raise ValueError('账号标识、AppID 和 AppSecret 必须为文本')
    if not bot['adapter_id'].strip() or ':' in bot['adapter_id']:
        raise ValueError('账号标识不能为空，不能包含冒号')
    if bot['permission_mode'] not in ('allow_list', 'deny_list'):
        raise ValueError('请选择有效的接收范围')
    for key in ('group_allow_list', 'user_allow_list', 'group_deny_list', 'user_deny_list'):
        value = bot.get(key, [])
        if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
            raise ValueError('白名单和黑名单必须是 OpenID 文本列表')
    for key in ('sandbox', 'proactive_enabled'):
        if key in bot and type(bot[key]) is not bool:
            raise ValueError('机器人连接选项必须为开关值')
    if type(config['autostart']) is not bool:
        raise ValueError('自动连接选项必须为开关值')
    civitai = config['civitai']
    if any(type(civitai[key]) is not bool for key in ('enabled', 'chat_enabled')):
        raise ValueError('LoRA 超市和 QQ 指令的启用选项必须为开关值')
    for key in ('api_key', 'download_dir'):
        if not isinstance(civitai[key], str):
            raise ValueError('C站 API Key 和下载目录必须为文本')
        civitai[key] = civitai[key].strip()
    validate_token(civitai['api_key'])
    civitai['proxy_url'] = network_settings(civitai['source'], civitai['proxy_mode'], civitai['proxy_url'])
    admins = civitai['admin_ids']
    if not isinstance(admins, list) or any(not isinstance(x, str) or not x.strip() or re.search(r'\s', x) for x in admins):
        raise ValueError('C站下载管理员必须为 OpenID 文本列表')
    number(civitai['max_file_mb'], 'LoRA 单文件上限（MB）', 1, 16384, integer=True)
    if civitai['download_dir'] and not Path(civitai['download_dir']).expanduser().is_absolute():
        raise ValueError('LoRA 下载目录须为绝对路径或共享目录路径')
    return config
