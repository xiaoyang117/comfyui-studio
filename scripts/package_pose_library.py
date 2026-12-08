"""Build the installable pose-library ZIP without any personal gallery media."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'extensions' / 'pose_library'
FILES = ('plugin.json', '__init__.py', 'README.md', 'LICENSE-INDEX.txt', 'NOTICE-IMAGES.md',
         'public/browse.js', 'public/poses.css', 'public/pose-zh.json')


def package(out=None):
    out = out or ROOT / 'build' / 'extensions' / 'pose_library.zip'
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, 'w', ZIP_DEFLATED, compresslevel=9) as archive:
        for name in FILES:
            archive.write(PACKAGE / name, name)
    return out


if __name__ == '__main__':
    print(package())
