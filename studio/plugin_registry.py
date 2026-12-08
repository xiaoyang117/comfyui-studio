"""Discover local plugin packages through manifests; isolate broken packages."""
import importlib
import json
import logging
from pathlib import Path
import re
import sys
from types import MappingProxyType

from .package_images import PackageImage, forget_package, import_package
from .plugin_api import API_VERSION, Plugin

PLUGIN_ROOT = Path(__file__).with_name('model_plugins')
_IDENTIFIER = re.compile(r'[a-z][a-z0-9_]*\Z')


def register(plugins):
    entries, routes, profiles, backends = {}, set(), set(), set()
    for plugin in plugins:
        if not isinstance(plugin, Plugin):
            raise ValueError('插件未提供有效的接口声明')
        keys = {f.key for f in plugin.features}
        if (plugin.api_version != API_VERSION or not _IDENTIFIER.fullmatch(plugin.key)
                or plugin.key in entries or plugin.default not in keys or len(keys) != len(plugin.features)
                or not plugin.profiles or not callable(plugin.detect)
                or any(not _IDENTIFIER.fullmatch(key) for key in keys)
                or any(not _IDENTIFIER.fullmatch(key) for key in plugin.option_fields)
                or any(f.layout for f in plugin.features) and not (
                    callable(plugin.layout_editor) and callable(plugin.validate_layout) and callable(plugin.compile_layout))):
            raise ValueError(f'插件声明不受支持：{plugin.key}')
        plugin_routes = {(plugin.family, key) for key in keys}
        profile_keys = {p.key for p in plugin.profiles}
        backend_keys = {b.key for b in plugin.backends}
        if (routes & plugin_routes or profiles & profile_keys or backends & backend_keys
                or len(profile_keys) != len(plugin.profiles) or len(backend_keys) != len(plugin.backends)
                or 'generic' in profile_keys or backend_keys & {'auto', 'standard'}
                or any(p.family != plugin.family or not _IDENTIFIER.fullmatch(p.key) for p in plugin.profiles)
                or any(b.family not in ('', plugin.family) or not _IDENTIFIER.fullmatch(b.key) for b in plugin.backends)
                or any(f.backend and f.backend not in backend_keys for f in plugin.features)
                or any(not set(f.profile_keys) <= profile_keys for f in plugin.features)
                or any(Path(asset).name != asset for asset in plugin.assets)
                or plugin.layout_asset and plugin.layout_asset not in plugin.assets
                or plugin.page_asset and (plugin.page_asset not in plugin.assets or not plugin.page_asset.endswith('.js'))):
            raise ValueError(f'插件重复注册或声明了无效的模型 / 功能：{plugin.key}')
        routes.update(plugin_routes)
        profiles.update(profile_keys)
        backends.update(backend_keys)
        entries[plugin.key] = plugin
    return MappingProxyType(entries)


def discover(root=PLUGIN_ROOT, namespace='studio.model_plugins', *, images=None):
    """Load manifests from one directory. No imports of individual model names."""
    entries, errors, directories = [], {}, {}
    root = Path(root)
    parent = importlib.import_module(namespace)
    for manifest_path in sorted(root.glob('*/plugin.json')):
        package = manifest_path.parent
        module_name = namespace + '.' + package.name
        before = set(sys.modules)
        image = None
        try:
            if images is not None:
                image = PackageImage(package)
                package = image.path
                manifest_path = package / 'plugin.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if (not isinstance(manifest, dict) or manifest.get('key') != package.name
                    or not _IDENTIFIER.fullmatch(package.name) or manifest.get('api_version') != API_VERSION):
                raise ValueError('插件清单或接口版本无效')
            module = import_package(package,module_name)
            plugin = module.PLUGIN
            if plugin.key != package.name:
                raise ValueError('插件标识与清单不一致')
            register((*entries, plugin))
            entries.append(plugin)
            directories[plugin.key] = package.resolve()
            setattr(parent, package.name, module)
            if images is not None: images[package.name] = image
        except Exception as exc:
            if image: image.close()
            for name in set(sys.modules) - before:
                if name == module_name or name.startswith(module_name + '.'):
                    sys.modules.pop(name, None)
            errors[package.name] = f'{type(exc).__name__}: {exc}'
            logging.getLogger('studio.plugins').warning('Plugin %s unavailable: %s', package.name, exc)
    return (register(sorted(entries, key=lambda p: (p.order, p.key))),
            MappingProxyType(errors), MappingProxyType(directories))


MODEL_IMAGES = {}
_entries, _errors, _dirs = (dict(m) for m in discover(images=MODEL_IMAGES))
REGISTRY, LOAD_ERRORS, PLUGIN_DIRECTORIES = map(MappingProxyType, (_entries, _errors, _dirs))
RUNTIME_ERRORS = {}


def reload_model(key, image):
    """Commit a complete package and its derived capability tables without an await."""
    from . import ai_prompt_guides, model_profiles, model_tools, settings
    from .draft_slots import DraftSlotCatalog
    folder = image.path
    manifest = json.loads((folder/'plugin.json').read_text(encoding='utf8'))
    if (not isinstance(manifest, dict) or manifest.get('key') != key or not _IDENTIFIER.fullmatch(key)
            or type(manifest.get('api_version')) is not int or manifest['api_version'] != API_VERSION):
        raise ValueError('模块清单或接口版本无效')
    name = 'studio.model_plugins.' + key
    previous = {k:v for k,v in sys.modules.items() if k==name or k.startswith(name+'.')}
    forget_package(name)
    try:
        module = import_package(folder, name)
        plugin = module.PLUGIN
        if plugin.key != key: raise ValueError('模块标识与清单不一致')
        if any(not (folder/a).is_file() for a in plugin.assets): raise ValueError('模块缺少已声明的网页资源')
        proposed = dict(_entries, **{key:plugin})
        entries = register(sorted(proposed.values(),key=lambda p:(p.order,p.key)))
        _, error = DraftSlotCatalog({key:folder}).declaration(plugin)
        if error: raise ValueError(error)
        profiles = model_profiles.capabilities(entries)
        tools = model_tools.capabilities(entries)
        guides = {p.family:p.prompt_guide for p in entries.values() if p.prompt_guide}
    except BaseException:
        forget_package(name);sys.modules.update(previous)
        raise
    _entries.clear(); _entries.update(entries)
    _dirs[key] = folder
    model_profiles.publish(profiles); model_tools.publish(tools)
    generic = ai_prompt_guides.PROMPT_TEMPLATES['generic']
    ai_prompt_guides.PROMPT_TEMPLATES.clear(); ai_prompt_guides.PROMPT_TEMPLATES.update({'generic':generic, **guides})
    settings.SCHEMA['img2img_backend']['options'] = list(model_profiles.BACKENDS)
    setattr(sys.modules['studio.model_plugins'],key,module)
    _errors.pop(key,None); RUNTIME_ERRORS.pop(key,None)
    old = MODEL_IMAGES.get(key); MODEL_IMAGES[key] = image
    if old: old.close()


def record_failure(plugin, operation, error):
    message = f'{operation}: {type(error).__name__}: {error}'
    if RUNTIME_ERRORS.get(plugin) != message:
        logging.getLogger('studio.plugins').warning('Plugin %s failed: %s', plugin, message)
    RUNTIME_ERRORS[plugin] = message


def plugin_errors():
    return {**LOAD_ERRORS, **RUNTIME_ERRORS}


def plugin_for_profile(profile):
    return next((p for p in REGISTRY.values() if p.supports(profile)), None)


def plugin_for_backend(backend):
    return next((p for p in REGISTRY.values() if any(b.key == backend for b in p.backends)), None)


def feature_spec(feature, profile=None):
    if profile is not None:
        plugin = plugin_for_profile(profile)
        return plugin.feature(feature, profile) if plugin else None
    return next((f for p in REGISTRY.values() for f in p.features if f.key == feature), None)


def plugin_handles(plugin, profile, feature):
    return plugin.supports(profile) and plugin.feature(feature, profile) is not None


def layout_provider():
    plugin = next((p for p in REGISTRY.values() if p.compile_layout), None)
    if plugin is None:
        raise ValueError('布局插件不可用，请安装对应插件后重启')
    return plugin


def asset_path(key, name):
    plugin = REGISTRY.get(key)
    if plugin is None or name not in plugin.assets:
        return None
    folder = PLUGIN_DIRECTORIES[key]
    path = (folder / name).resolve()
    return path if path.parent == folder and path.is_file() else None


def profile_for_selection(generation, preset=None):
    from .model_profiles import model_profile
    preset = preset or {}
    options = {'model_family': generation.get('model_family', ''),
               **{key: value for key, value in preset.items() if value != ''}}
    return model_profile(preset.get('unet') or generation.get('unet_name', ''), options)


def history_profile(job, generation):
    from .model_profiles import PROFILES
    if job.get('model_profile') in PROFILES:
        return PROFILES[job['model_profile']]
    preset = job.get('preset') or {}
    if job.get('unet') and not preset.get('unet'):
        preset = {'unet': job['unet']}
    return profile_for_selection(generation, preset)


def plugin_for_job(job, profile):
    explicit = job.get('model_plugin')
    if explicit:
        return explicit
    options = job.get('model_options') or {}
    feature = options.get('feature') or 'draw'
    if feature == 'draw' and options.get('native_size') not in ('2k', '4k') and not any(
            options.get(p.guidance_option) for p in REGISTRY.values() if p.guidance_option):
        return None
    return next((p.key for p in REGISTRY.values() if plugin_handles(p, profile, feature)), None)
