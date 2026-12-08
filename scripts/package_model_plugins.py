"""Export each installed model plugin as a separate, replaceable ZIP package."""
import argparse
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio.plugin_registry import LOAD_ERRORS, PLUGIN_DIRECTORIES, REGISTRY


def package_plugins(destination):
    if LOAD_ERRORS:
        raise ValueError('请修复插件加载错误后再打包：' + '、'.join(LOAD_ERRORS))
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    packages = []
    for key, plugin in REGISTRY.items():
        root = PLUGIN_DIRECTORIES[key]
        target = destination / (key + '.zip')
        with ZipFile(target, 'w', ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob('*')):
                if path.is_file() and '__pycache__' not in path.parts:
                    archive.write(path, Path(key) / path.relative_to(root))
        packages.append(target)
        print(f'{plugin.title}: {target}')
    return packages


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT / 'build/model-plugins')
    args = parser.parse_args()
    package_plugins(args.output)


if __name__ == '__main__':
    main()
