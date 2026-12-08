"""Import the matching JPGs from a local copy of the source ZIP for private use."""
import argparse
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile

from PIL import Image

PACKAGE = Path(__file__).resolve().parents[1] / 'extensions' / 'pose_library'


def import_gallery(source):
    published = json.loads((PACKAGE / 'public' / 'pose-zh.json').read_text('utf-8'))
    names = {f'{row["id"]}.jpg' for row in published}
    target = PACKAGE / 'public' / 'offline' / 'thumbs'
    assets = {}
    with ZipFile(source) as archive:
        for entry in archive.infolist():
            parts = PurePosixPath(entry.filename).parts
            if len(parts) != 3 or not re.fullmatch(r'(?:Atom-kkk-)?AI-Pose-Resource-Library-[\da-f]+', parts[0]) or parts[1] != 'thumbs' or parts[2] not in names:
                continue
            name = parts[2]
            if name in assets or not 0 < entry.file_size <= 512 * 1024:
                raise ValueError(f'缩略图重复或大小异常：{name}')
            data = archive.read(entry)
            with Image.open(BytesIO(data), formats=('JPEG',)) as image:
                if image.size != (300, 400):
                    raise ValueError(f'缩略图尺寸异常：{name}')
                image.load()
            assets[name] = data
    if assets.keys() != names:
        raise ValueError(f'压缩包与当前目录版本不匹配，缺少 {len(names - assets.keys())} 张缩略图。')
    target.mkdir(parents=True, exist_ok=True)
    for name, data in assets.items():
        (target / name).write_bytes(data)
    return len(assets)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='Local GitHub archive of the pinned source revision')
    print('已导入本地缩略图:', import_gallery(parser.parse_args().archive))
