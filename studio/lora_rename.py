"""Rename an existing LoRA within the administrator's configured library."""
import copy
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from .prompt_library import _filename

EXTENSIONS = {'.safetensors', '.pt', '.pth', '.ckpt', '.bin'}


def _same(left, right):
    return isinstance(left, str) and left.replace('\\', '/').casefold() == right.casefold()


def _no_link(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('不能重命名链接指向的 LoRA 文件')
    return info


def _rename(source, target):
    # Windows rename refuses an existing destination; do the equivalent on POSIX.
    if os.name == 'nt':
        source.rename(target)
    else:
        os.link(source, target, follow_symlinks=False)
        try:
            source.unlink()
        except OSError:
            target.unlink()
            raise


def _rewrite_config(generation, old, new):
    def replace(value):
        if not _same(value, old):
            return value
        return new.replace('/', '\\') if '\\' in value else new

    for names in generation['lora_compatibility'].values():
        names[:] = list(dict.fromkeys(map(replace, names)))
    for section in [generation, *generation.get('model_presets', [])]:
        if 'reference_lora' in section:
            section['reference_lora'] = replace(section['reference_lora'])
    def line_ref(match):
        return match[1] + replace(match[2].rstrip()) + match[2][len(match[2].rstrip()):]
    generation['default_loras'] = re.sub(r'^([^\S\r\n]*)([^:\r\n]+)', line_ref,
                                         generation.get('default_loras', ''), flags=re.M)


def rename_lora_file(runtime, library, filename, new_name):
    if runtime.active_jobs():
        raise ValueError('请等生成、识图和下载任务结束后再改名')
    old = _filename(filename)
    extension = PureWindowsPath(old).suffix
    if (not old or extension.lower() not in EXTENSIONS or PureWindowsPath(old).is_reserved()
            or any(part.endswith((' ', '.')) for part in old.split('/'))):
        raise ValueError('只支持重命名 LoRA 模型文件')
    if not isinstance(new_name, str):
        raise ValueError('请填写新文件名')
    stem = new_name.strip()
    if stem.lower().endswith(extension.lower()):
        stem = stem[:-len(extension)]
    if (not 1 <= len(stem) <= 120 or stem[-1] in ' .' or re.search(r'[<>:"/\\|?*\[\]\x00-\x1f]', stem)
            or PureWindowsPath(stem + extension).is_reserved()):
        raise ValueError('新名称须为 1～120 字的有效文件名，不能包含目录或特殊符号')
    new = str(PureWindowsPath(old).with_name(stem + extension)).replace('\\', '/')
    if new == old:
        raise ValueError('新文件名与原名相同')
    if new.casefold() == old.casefold():
        raise ValueError('暂不支持只变更大小写；请先换一个不同的名称')
    if _filename(new) != new:
        raise ValueError('新文件名无效')
    configured = runtime.config['civitai'].get('download_dir')
    root = Path(configured).expanduser() if configured else runtime.civitai.portable_directory()
    try:
        if not root.is_absolute() or not root.is_dir():
            raise ValueError('请在 LoRA 超市配置实际的 LoRA 下载目录')
        root = root.resolve(strict=True)
        source, target = root / old, root / new
        for parent in source.parents:
            if parent == root:
                break
            _no_link(parent)
        if not stat.S_ISREG(_no_link(source).st_mode):
            raise ValueError('所选 LoRA 不是普通模型文件')
        if os.path.lexists(target):
            raise ValueError('同目录已存在这个名字，未覆盖任何文件')
    except FileNotFoundError:
        raise ValueError('配置的 LoRA 目录下找不到该文件；外部模型目录不会被改动') from None
    except OSError:
        raise ValueError('无法读取 LoRA 文件，请检查目录权限') from None

    previous_config = runtime.config
    config = copy.deepcopy(previous_config)
    _rewrite_config(config['generation'], old, new)
    previous_jobs = runtime.civitai.jobs
    jobs = copy.deepcopy(previous_jobs)
    for job in jobs:
        keys = [key for key in ('file_name', 'lora_name') if _same(job.get(key), old)]
        if not keys:
            continue
        directory = runtime.civitai.portable_directory() if job.get('portable') else Path(job['download_dir'])
        if directory.resolve() == root:
            for key in keys:
                job[key] = new.replace('/', '\\') if '\\' in job[key] else new

    moved = saved_config = saved_jobs = False
    try:
        with library.rename_lora_binding(old, new):
            _rename(source, target)
            moved = True
            if config != previous_config:
                runtime.store.save(config)
                saved_config = True
            if jobs != previous_jobs:
                runtime.civitai.jobs = jobs
                runtime.civitai.persist()
                saved_jobs = True
    except Exception as exc:
        runtime.civitai.jobs = previous_jobs
        repairs = ((moved, lambda: _rename(target, source)),
                   (saved_jobs, runtime.civitai.persist),
                   (saved_config, lambda: runtime.store.save(previous_config)))
        rollback_failed = False
        for needed, undo in repairs:
            if needed:
                try:
                    undo()
                except Exception:
                    logging.getLogger('studio').exception('LoRA rename rollback failed')
                    rollback_failed = True
        if rollback_failed:
            raise ValueError('改名未能撤回完整，请先核对文件和绑定，不要重复操作') from None
        if isinstance(exc, FileExistsError):
            raise ValueError('同目录已存在这个名字，未覆盖任何文件') from None
        if isinstance(exc, ValueError):
            raise
        raise ValueError('改名失败，已保留原文件和绑定；请检查文件占用与目录权限') from None
    runtime.config = config
    runtime.service.plugin_cfg = copy.deepcopy(config['generation'])
    runtime.service._lora_cache = (0.0, [])
    # Settings version invalidates any forms opened before this rename.
    # Also rewrite in-flight Civitai binding metadata so it cannot restore the old name.
    for binding in runtime.civitai_bindings:
        if _same(binding.get('name'), old):
            binding['name'] = new.replace('/', '\\') if '\\' in binding['name'] else new
    runtime.civitai_revision += 1
    return old, new
