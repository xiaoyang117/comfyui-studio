"""Immutable local package images. Never import code when checking for changes."""
from contextlib import nullcontext
import hashlib
import importlib.util
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def package_digest(source, dest=None):
    source = Path(source)
    base = source.resolve()
    if source.is_symlink() or base != source.parent.resolve() / source.name:
        raise ValueError('包目录不能指向其他位置')
    if not (source / 'plugin.json').is_file():
        raise ValueError('找不到插件清单 plugin.json')
    digest = hashlib.sha256()
    total = 0
    for directory, dirs, files in os.walk(source):
        folder = Path(directory)
        dirs[:] = sorted(n for n in dirs if n != '__pycache__' and not n.startswith('.'))
        for name in [*dirs, *files]:
            path = folder / name
            if path.is_symlink() or path.resolve() != base / path.relative_to(source):
                raise ValueError('包内不能含有目录联接或符号链接')
        for name in sorted(files):
            if name.startswith('.') or name.endswith(('.pyc', '.pyo')):
                continue
            path = folder / name
            rel = path.relative_to(source)
            if not path.is_file():
                raise ValueError('包内只能包含常规文件')
            file_digest = hashlib.sha256()
            if dest is not None:
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
            with path.open('rb') as src, (target.open('wb') if dest is not None else nullcontext()) as out:
                while chunk := src.read(1024 * 1024):
                    total += len(chunk)
                    if total > 128 * 1024 * 1024:
                        raise ValueError('代码包超过 128 MiB，请将模型和运行数据放在包外')
                    file_digest.update(chunk)
                    if out is not None: out.write(chunk)
            digest.update(rel.as_posix().encode('utf8') + b'\0' + file_digest.digest())
    return digest.hexdigest()


class PackageImage:
    def __init__(self, source):
        self.revision = uuid4().hex
        self.hot = False
        self.temp = TemporaryDirectory(prefix='comfystudio-package-', ignore_cleanup_errors=True)
        self.path = Path(self.temp.name) / source.name
        try:
            self.digest = package_digest(source, self.path)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.temp.cleanup()


def import_package(folder, name):
    spec = importlib.util.spec_from_file_location(name, folder / '__init__.py', submodule_search_locations=[str(folder)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def forget_package(name):
    for key in tuple(sys.modules):
        if key == name or key.startswith(name + '.'):
            sys.modules.pop(key, None)
