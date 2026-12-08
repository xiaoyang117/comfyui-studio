"""Rebuild only the offline clothing index from pinned GitHub metadata. Never fetch images."""
import hashlib
import json
import re
from pathlib import Path
from urllib.request import urlopen

REVISION = '10a25355897066ef44e667df0b990f1cf381ab45'
SOURCE = f'https://raw.githubusercontent.com/Atom-kkk/AI-Costume-Anime-Resource-Library/{REVISION}/data.zh.json'
DIGEST = '5c7542a73589901c355cf0fc4ae933ed81600c554ed488c416a64cf64c1ae04e'
TARGET = Path(__file__).resolve().parents[1] / 'extensions/anime_wardrobe/public/index.json'
CATEGORIES = dict(SPR='春装', SUM='夏装', AUT='秋装', WIN='冬装', PTY='派对', SWM='泳装', LNG='内衣', SXY='性感')


def main():
    with urlopen(SOURCE, timeout=30) as response:
        raw = response.read()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError('服装索引校验失败，未写入文件')
    terms, items = {}, {}
    for row in json.loads(raw)['items']:
        key = row['id']
        if not re.fullmatch(r'[A-Z]{3}-\d{4}', key) or key[:3] not in CATEGORIES or key in items:
            raise ValueError(f'无效或重复的服装编号：{key}')
        for en, zh in zip(row['keywordsEn'], row['keywords'], strict=True):
            if terms.setdefault(en, zh) != zh:
                raise ValueError(f'同一关键词有不同译名：{en}')
        items[key] = row['keywordsEn']
    # Only factual identifiers and short search labels. No image bytes, source HTML or executable code.
    index = dict(revision=REVISION, categories=CATEGORIES, terms=dict(sorted(terms.items())), items=items)
    TARGET.write_text(json.dumps(index, ensure_ascii=False, separators=(',', ':'))+'\n', encoding='utf-8', newline='\n')
    print(f'{len(items)} outfits, {len(terms)} bilingual terms')


if __name__ == '__main__':
    main()
