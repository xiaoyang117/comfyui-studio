"""Host facade for discovered model capabilities and common sampling policy."""
import re
from types import MappingProxyType

from .plugin_api import Backend, ModelProfile, compact_name  # noqa: F401
from .plugin_registry import REGISTRY, plugin_for_profile, record_failure

def capabilities(entries):
    profiles = {'generic': ModelProfile('generic','通用模型','generic','使用已保存的模型参数与普通图生图。',recommend_sampling=False),
                **{p.key:p for entry in entries.values() for p in entry.profiles}}
    backends = {'standard':Backend('standard',nodes=frozenset(('VAEEncode','RepeatLatentBatch')),probe_node='VAEEncode'),
                **{b.key:b for entry in entries.values() for b in entry.backends}}
    nodes = {**{b.key:b.nodes for entry in entries.values() for b in entry.backends},
             **{k:v for entry in entries.values() for k,v in entry.tool_nodes}}
    return profiles, backends, nodes


_profiles, _backends, _nodes = {}, {}, {}
PROFILES, BACKEND_SPECS, TOOL_NODES = map(MappingProxyType, (_profiles, _backends, _nodes))
BACKENDS, NATIVE_BACKENDS = [], set()


def publish(tables):
    for target, values in zip((_profiles,_backends,_nodes),tables):
        target.clear(); target.update(values)
    BACKENDS[:] = ['auto', *_backends]
    NATIVE_BACKENDS.clear(); NATIVE_BACKENDS.update(k for k,b in _backends.items() if b.native)


publish(capabilities(REGISTRY))


def backend_spec(backend):
    if backend not in BACKEND_SPECS:
        raise ValueError('工作流插件不可用，请检查模型预设或安装对应插件后重启')
    return BACKEND_SPECS[backend]


def text_workflow_nodes(profile):
    return set(profile.text_nodes)


def detect_profile(model_file, names=()):
    filename = re.split(r'[/\\]', str(model_file or ''))[-1]
    plugins = sorted(REGISTRY.values(), key=lambda p: (p.detect_priority, p.key))
    for name in (filename, *names):
        for plugin in plugins:
            try:
                key = plugin.detect(name)
            except Exception as exc:
                record_failure(plugin.key, '模型识别', exc)
                continue
            if key in PROFILES and PROFILES[key].family == plugin.family:
                return key
    return 'generic'


def model_profile(model_file, preset=None):
    key = (preset or {}).get('model_family', 'auto')
    if key == 'auto' or not key:
        key = detect_profile(model_file, ((preset or {}).get('name', ''),))
    return PROFILES.get(key, PROFILES['generic'])


def sampling_parameters(profile, preset, generation, mode=None, loras=(), feature='draw'):
    policy = mode or preset.get('model_parameters') or generation.get('model_parameters') or 'recommended'
    raw_cfg = preset.get('cfg')
    values = {
        'steps': int(preset.get('steps') or generation.get('steps', 30)),
        'cfg_scale': float(raw_cfg) if isinstance(raw_cfg, (int, float)) and raw_cfg > 0 else float(generation.get('cfg', 4)),
        'sampler': preset.get('sampler') or generation.get('sampler', 'euler'),
        'scheduler': preset.get('scheduler') or generation.get('scheduler', 'simple'),
    }
    if profile.recommend_sampling and policy != 'saved':
        values.update(steps=profile.quality_steps if policy == 'quality' else profile.steps,
                      cfg_scale=profile.quality_cfg if policy == 'quality' else profile.cfg,
                      sampler=(profile.quality_sampler or profile.sampler) if policy == 'quality' else profile.sampler,
                      scheduler=profile.scheduler)
    plugin = plugin_for_profile(profile)
    if plugin and plugin.adjust_sampling:
        plugin.adjust_sampling(profile, policy, loras, feature, values)
    return values


def backend_for(profile, preset=None, generation=None, feature='draw', model_file=''):
    plugin = plugin_for_profile(profile)
    spec = plugin.feature(feature, profile) if plugin else None
    if spec and spec.backend:
        return spec.backend
    if profile.backend in NATIVE_BACKENDS:
        return profile.backend
    configured = (preset or {}).get('img2img_backend') or (generation or {}).get('img2img_backend') or 'auto'
    if configured != 'auto':
        return configured
    filename = str(model_file or (preset or {}).get('unet') or (generation or {}).get('unet_name') or '').casefold()
    for entry in REGISTRY.values():
        try:
            detected = entry.detect_backend(filename) if entry.detect_backend else None
        except Exception as exc:
            record_failure(entry.key, '工作流识别', exc)
            continue
        if detected and any(b.key == detected for b in entry.backends):
            return detected
    return profile.backend


def reference_limit(profile, backend):
    return backend_spec(backend).limit


def model_available(preset, generation=None):
    generation = generation or {}
    family = preset.get('model_family') or generation.get('model_family') or 'auto'
    if family not in ('auto', *PROFILES):
        return False
    options = {'model_family':family, **{k:v for k,v in preset.items() if v != ''}}
    profile = model_profile(preset.get('unet') or generation.get('unet_name', ''), options)
    try:
        backend_spec(backend_for(profile, preset, generation))
    except ValueError:
        return False
    return True


def max_reference_images():
    return max(b.limit for b in BACKEND_SPECS.values()) - 1


def sampling_feature(profile, feature, backend):
    plugin = plugin_for_profile(profile)
    return next((f.key for f in plugin.features if f.backend == backend), feature) if plugin else feature


def role_lora_matches(filename, family):
    plugin = next((p for p in REGISTRY.values() if p.family == family), None)
    return bool(plugin and plugin.role_match and plugin.role_match(filename))


def component_matches(filename, patterns):
    return any(pattern in compact_name(filename) for pattern in patterns)


def recommended_preset(preset, catalog):
    result = dict(preset)
    profile = model_profile(result.get('unet', ''), result)
    if profile.key == 'generic':
        return result, ['无法识别这个底模，请手动选择模型适配类型']
    result.update(model_family=profile.key, model_parameters='recommended', clip_type=profile.clip_type, img2img_backend='auto')
    if profile.recommend_sampling:
        result.update(steps=profile.steps, cfg=profile.cfg, sampler=profile.sampler, scheduler=profile.scheduler)
    missing = []
    for key, source, patterns in (('clip', 'clips', profile.clip_patterns), ('vae', 'vaes', profile.vae_patterns)):
        current = result.get(key, '')
        if current in catalog.get(source, []) and component_matches(current, patterns):
            continue
        choices = [name for name in catalog.get(source, []) if component_matches(name, patterns)]
        if choices:
            result[key] = choices[0]
        else:
            missing.append('未找到配套文本编码器' if key == 'clip' else '未找到配套 VAE')
    plugin = plugin_for_profile(profile)
    role = next((name for name in catalog.get('loras', []) if plugin and plugin.role_match
                 and any(f.role_lora and f.supports(profile) for f in plugin.features)
                 and plugin.role_match(name)), None)
    if role:
        result['reference_lora'] = role
    return result, missing
