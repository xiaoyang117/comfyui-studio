"""Local-administrator file management for the configured LoRA library."""
import copy
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from uuid import uuid4

from .lora_rename import EXTENSIONS, _no_link, _rename, _same
from .prompt_library import _filename


def root_for(runtime, location):
    if location == 'portable':
        return runtime.civitai.portable_directory()
    if location != 'configured':
        raise ValueError('未知的 LoRA 文件库')
    configured = runtime.config['civitai'].get('download_dir')
    return Path(configured).expanduser() if configured else runtime.civitai.portable_directory()


def managed_root(runtime, location):
    root = root_for(runtime, location)
    if not root.is_absolute() or '..' in root.parts or not stat.S_ISDIR(_no_link(root).st_mode):
        raise ValueError('请设置有效的本地 LoRA 目录')
    for parent in root.parents:
        _no_link(parent)
    return root.resolve(strict=True)


def model_filename(filename):
    name = _filename(filename)
    path = PureWindowsPath(name)
    if (not name or path.suffix.lower() not in EXTENSIONS
            or any(PureWindowsPath(part).is_reserved() or part.endswith((' ', '.')) for part in name.split('/'))):
        raise ValueError('只允许管理 LoRA 模型文件')
    return name


def local_files(runtime, location, *, scan_limit=20000):
    """Scan on request; don't follow links or walk an unbounded directory tree."""
    try:
        root = managed_root(runtime, location)
    except (OSError, ValueError):
        return [], False
    names, pending = [], [root]
    while pending:
        directory = pending.pop()
        try:
            _no_link(directory)
            with os.scandir(directory) as entries:
                for entry in entries:
                    scan_limit -= 1
                    if scan_limit < 0:
                        return names, True
                    path = Path(entry.path)
                    try:
                        info = _no_link(path)
                    except (OSError, ValueError):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif stat.S_ISREG(info.st_mode) and path.suffix.lower() in EXTENSIONS:
                        try:
                            filename = path.relative_to(root).as_posix()
                            if filename == model_filename(filename):
                                names.append(filename)
                        except ValueError:
                            continue
        except (OSError, ValueError):
            continue
    return names, False


def managed_file(runtime, location, filename):
    name = model_filename(filename)
    try:
        root = managed_root(runtime, location)
        current = root
        for part in name.split('/'):
            current = current / part
            info = _no_link(current)
        if not current.resolve(strict=True).is_relative_to(root) or not stat.S_ISREG(info.st_mode):
            raise ValueError('只允许管理已配置目录内的普通 LoRA 文件')
        return name, current
    except OSError:
        raise ValueError('配置的 LoRA 文件库中找不到该文件；外部模型目录不会被改动') from None


def forget_lora(generation, name):
    for files in generation['lora_compatibility'].values():
        files[:] = [file for file in files if not _same(file, name)]
    for preset in [generation, *generation.get('model_presets', [])]:
        if _same(preset.get('reference_lora'), name):
            preset['reference_lora'] = ''
    lines = generation.get('default_loras', '').splitlines(keepends=True)
    generation['default_loras'] = ''.join(line for line in lines if not _same(re.split(':', line, 1)[0].strip(), name))


def delete_lora_file(runtime, location, filename):
    if runtime.active_jobs():
        raise ValueError('请等生成、识图和下载任务结束后再删除 LoRA')
    name, source = managed_file(runtime, location, filename)
    # Unrelated portable archives can share a basename with a ComfyUI file.
    same_library = root_for(runtime, location) == root_for(runtime, 'configured')
    original = runtime.config
    config = copy.deepcopy(original)
    if same_library:
        forget_lora(config['generation'], name)
    staged = source.with_name('.studio-lora-delete-' + uuid4().hex + '.pending')
    moved = saved = False
    try:
        _rename(source, staged)
        moved = True
        if config != original:
            runtime.store.save(config)
            saved = True
        staged.unlink()
    except Exception:
        try:
            if moved:
                _rename(staged, source)
            if saved:
                runtime.store.save(original)
        except Exception:
            logging.getLogger('studio').exception('LoRA deletion rollback failed')
            raise ValueError('删除未完整撤回，请先核对 LoRA 目录和设置，不要重复操作') from None
        raise ValueError('删除失败，未改变原文件与适配；请检查占用和目录权限') from None
    if same_library:
        runtime.config = config
        runtime.service.plugin_cfg = copy.deepcopy(config['generation'])
        runtime.civitai_bindings[:] = [b for b in runtime.civitai_bindings if not _same(b['name'], name)]
        runtime.civitai_revision += 1
    runtime.service._lora_cache = (0.0, [])
    return name
