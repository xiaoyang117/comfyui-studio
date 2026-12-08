"""Local character search and a small, editable LoRA trigger notebook.

The database is independent from model plugins and never calls an AI service.
Character data is imported once; normal requests reuse one bounded SQLite
connection and its search index instead of loading the source dataset.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
import threading
import unicodedata
import uuid

MAX_QUERY = 120
MAX_RESULTS = 30
MAX_SEGMENTS = 24
MAX_TRIGGER_TEXT = 16000

CHARACTER_SCHEMA = '''
CREATE TABLE IF NOT EXISTS characters (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, copyright_name TEXT NOT NULL,
    copyright TEXT NOT NULL, character_tags TEXT NOT NULL, feature_tags TEXT NOT NULL,
    popularity INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS characters_name ON characters(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS characters_slug ON characters(id COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS characters_series ON characters(copyright COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS characters_series_exact ON characters(copyright);
CREATE VIRTUAL TABLE IF NOT EXISTS character_search USING fts5(
    name, slug, series, tokenize='trigram');
CREATE TABLE IF NOT EXISTS character_aliases (
    alias TEXT NOT NULL, character_id TEXT NOT NULL,
    PRIMARY KEY(alias, character_id));
CREATE TABLE IF NOT EXISTS series_aliases (
    alias TEXT NOT NULL, series TEXT NOT NULL, PRIMARY KEY(alias,series));
CREATE TABLE IF NOT EXISTS library_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
'''

LORA_SCHEMA = '''
CREATE TABLE IF NOT EXISTS lora_entries (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, filename TEXT NOT NULL DEFAULT '',
    aliases TEXT NOT NULL DEFAULT '[]', segments TEXT NOT NULL, source_key TEXT UNIQUE);
CREATE UNIQUE INDEX IF NOT EXISTS lora_filename ON lora_entries(filename) WHERE filename <> '';
CREATE TABLE IF NOT EXISTS library_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
'''

CHARACTER_INDEX_SQL = '''
INSERT INTO character_search(rowid,name,slug,series)
SELECT rowid,lower(name),replace(lower(id),'_',' '),
       lower(copyright_name)||' '||replace(lower(copyright),'_',' ') FROM characters
'''

# Only aliases with a known exact source slug are included. An unmatched alias
# is not installed. Other Chinese names can be translated by the HTTP layer
# and must still be verified against the real local library.
CHARACTER_ALIASES = {
    'hatsune_miku': ('初音', '初音未来', '初音ミク'),
    'hakurei_reimu': ('博丽灵梦', '灵梦'),
    'kirisame_marisa': ('雾雨魔理沙', '魔理沙'),
    'remilia_scarlet': ('蕾米莉亚', '蕾米莉亚斯卡蕾特'),
    'flandre_scarlet': ('芙兰朵露', '芙兰朵露斯卡蕾特'),
    'izayoi_sakuya': ('十六夜咲夜', '咲夜'),
    'reisen_udongein_inaba': ('铃仙', '铃仙优昙华院因幡'),
    'cirno': ('琪露诺',),
    'tokisaki_kurumi': ('时崎狂三', '狂三'),
    'hoshino_ai': ('星野爱',),
    'ayanami_rei': ('绫波丽',),
    'souryuu_asuka_langley': ('惣流明日香', '明日香'),
    'shikinami_asuka_langley': ('式波明日香', '明日香'),
    'asuka_langley': ('明日香',),
    'saber': ('阿尔托莉雅', '呆毛王'),
    'tohsaka_rin': ('远坂凛',),
    'rem_(re:zero)': ('蕾姆',),
    'ram_(re:zero)': ('拉姆',),
    'emilia_(re:zero)': ('爱蜜莉雅', '艾米莉亚'),
    'furina_(genshin_impact)': ('芙宁娜',),
    'raiden_shogun': ('雷电将军',),
    'nahida_(genshin_impact)': ('纳西妲',),
    'klee_(genshin_impact)': ('可莉',),
    'hutao_(genshin_impact)': ('胡桃',),
    'hu_tao_(genshin_impact)': ('胡桃',),
    'ganyu_(genshin_impact)': ('甘雨',),
    'keqing_(genshin_impact)': ('刻晴',),
    'shiroko_(blue_archive)': ('砂狼白子', '白子'),
    'hoshino_(blue_archive)': ('小鸟游星野', '星野'),
    'arona_(blue_archive)': ('阿罗娜',),
    'asuma_toki': ('飞鸟马时',),
    'toki_(blue_archive)': ('飞鸟马时',),
    'march_7th_(honkai:_star_rail)': ('三月七',),
    'firefly_(honkai:_star_rail)': ('流萤',),
    'kafka_(honkai:_star_rail)': ('卡芙卡',),
}
SERIES_ALIASES = {
    'vocaloid': ('虚拟歌手', '术力口'),
    'touhou': ('东方', '东方project', '东方幻想乡'),
    'genshin_impact': ('原神',),
    'blue_archive': ('蔚蓝档案', '碧蓝档案'),
    'honkai:_star_rail': ('崩坏星穹铁道', '星穹铁道', '星铁'),
    'honkai_(series)': ('崩坏',),
    'azur_lane': ('碧蓝航线',),
    'fate_(series)': ('命运系列', '型月'),
    'date_a_live': ('约会大作战',),
    'neon_genesis_evangelion': ('新世纪福音战士',),
    're:zero_kara_hajimeru_isekai_seikatsu': ('从零开始的异世界生活',),
}


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().replace('_', ' ').split())


def _text(value, title, maximum, *, empty=True):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value:
        raise ValueError(f'{title}格式无效或过长')
    value = value.strip()
    if not empty and not value:
        raise ValueError(f'请填写{title}')
    return value


def _filename(value):
    value = _text(value, 'LoRA 文件名', 512).replace('\\', '/')
    if value and (PurePosixPath(value).is_absolute() or ':' in value or
                  any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError('LoRA 文件名必须是模型目录中的相对文件名')
    return value


def _escape_like(value):
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def parse_lora_text(text):
    """Read the user's plain text notebook, retaining section boundaries."""
    if not isinstance(text, str) or len(text) > 1000000:
        raise ValueError('LoRA 文本过长')
    entries, current, segment = [], None, None
    for raw in text.lstrip('\ufeff').splitlines():
        line = raw.strip()
        if not line:
            continue
        heading = re.fullmatch(r'([^:：,，]{1,120})[:：](.*)', line)
        if heading:
            title, trailing = heading.groups()
            is_segment = bool(re.match(r'^第.+块', title) or title in ('角色', '角色的衣服', '完整'))
            if not is_segment and not trailing.strip():
                current = {'name': title.strip(), 'filename': '', 'aliases': [], 'segments': []}
                entries.append(current)
                segment = None
                continue
            if current is not None and (is_segment or trailing.strip()):
                segment = {'title': title.strip(), 'text': trailing.strip()}
                current['segments'].append(segment)
                continue
        if current is None:
            raise ValueError('请先用“LoRA 名称：”标明激活词所属的 LoRA')
        if segment is None:
            segment = {'title': '激活词', 'text': ''}
            current['segments'].append(segment)
        segment['text'] = '\n'.join(filter(None, (segment['text'], line)))
    for entry in entries:
        entry['segments'] = [item for item in entry['segments'] if item['text']]
        if entry['segments']:
            trigger = entry['segments'][0]['text'].split(',', 1)[0].strip()
            if trigger and trigger.casefold() != entry['name'].casefold():
                entry['aliases'] = [trigger]
    return [entry for entry in entries if entry['segments']]


class PromptLibrary:
    def __init__(self, root):
        data = Path(root) / 'data'
        self.path = data / 'character-library.sqlite3'
        self.lora_path = data / 'extensions' / 'lora_market' / 'lora-triggers.sqlite3'
        self._legacy = data / 'prompt-library.sqlite3'
        self._connections = {}
        self._lock = threading.RLock()

    def _db(self, kind='characters'):
        if kind not in self._connections:
            path, schema = (self.path, CHARACTER_SCHEMA) if kind == 'characters' else (self.lora_path, LORA_SCHEMA)
            path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(path.resolve().as_uri(), uri=True, timeout=60, check_same_thread=False)
            try:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('PRAGMA busy_timeout=60000')
                db.execute('PRAGMA cache_size=-4096')
                db.executescript(schema)
                self._migrate(db, kind)
            except BaseException:
                db.close()
                raise
            self._connections[kind] = db
        return self._connections[kind]

    def _migrate(self, db, kind):
        # Migrate each store on first use. LoRA lookups never copy the large character tables.
        marker = 'split_prompt_library_v1'
        migrated = 'SELECT 1 FROM library_meta WHERE key=?'
        if db.execute(migrated, (marker,)).fetchone() or not self._legacy.is_file():
            return
        db.execute('ATTACH DATABASE ? AS legacy', (self._legacy.resolve().as_uri() + '?mode=ro',))
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute(migrated, (marker,)).fetchone():
                    return
                tables = {row[0] for row in db.execute("SELECT name FROM legacy.sqlite_master WHERE type='table'")}
                if kind == 'lora' and 'lora_entries' in tables:
                    db.execute('''INSERT OR IGNORE INTO lora_entries(id,name,filename,aliases,segments,source_key)
                        SELECT id,name,filename,aliases,segments,source_key FROM legacy.lora_entries''')
                elif kind == 'characters' and 'characters' in tables:
                    db.execute('''INSERT OR IGNORE INTO characters
                        SELECT id,name,copyright_name,copyright,character_tags,feature_tags,popularity FROM legacy.characters''')
                    db.execute('DELETE FROM character_search')
                    db.execute(CHARACTER_INDEX_SQL)
                    for table in ('character_aliases', 'series_aliases'):
                        if table in tables:
                            db.execute(f'INSERT OR IGNORE INTO {table} SELECT * FROM legacy.{table}')
                    if 'library_meta' in tables:
                        db.execute("INSERT OR IGNORE INTO library_meta SELECT * FROM legacy.library_meta WHERE key='character_source'")
                    db.execute("INSERT OR REPLACE INTO library_meta VALUES('character_count', (SELECT count(*) FROM characters))")
                db.execute('INSERT INTO library_meta VALUES(?,?)', (marker, '1'))
        finally:
            db.execute('DETACH DATABASE legacy')

    def close(self):
        with self._lock:
            for db in self._connections.values():
                db.close()
            self._connections.clear()

    @staticmethod
    def _character(row):
        return {key: row[key] for key in
                ('id', 'name', 'copyright_name', 'character_tags', 'feature_tags')}

    @staticmethod
    def _entry(row):
        return {'id': row['id'], 'name': row['name'], 'filename': row['filename'],
                'aliases': json.loads(row['aliases']), 'segments': json.loads(row['segments'])}

    def get_character(self, ident):
        ident = _text(ident, '角色编号', 300)
        with self._lock:
            row = self._db().execute('SELECT * FROM characters WHERE id=?', (ident,)).fetchone()
            return self._character(row) if row else None

    def add_character_alias(self, alias, ident):
        alias = normalize(_text(alias, '角色别名', MAX_QUERY, empty=False))
        ident = _text(ident, '角色编号', 300, empty=False)
        with self._lock:
            db = self._db()
            if not db.execute('SELECT 1 FROM characters WHERE id=?', (ident,)).fetchone():
                raise ValueError('角色不在资料库中')
            with db:
                db.execute('INSERT OR IGNORE INTO character_aliases VALUES(?,?)', (alias, ident))

    def add_series_alias(self, alias, series):
        alias = normalize(_text(alias, '作品别名', MAX_QUERY, empty=False))
        series = _text(series, '作品编号', 300, empty=False)
        with self._lock:
            db = self._db()
            if not db.execute('SELECT 1 FROM characters WHERE copyright=?', (series,)).fetchone():
                raise ValueError('作品不在资料库中')
            with db:
                db.execute('INSERT OR IGNORE INTO series_aliases VALUES(?,?)', (alias, series))

    def search_characters(self, query, limit=20):
        query = _text(query, '角色查询', MAX_QUERY)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RESULTS:
            raise ValueError(f'查询数量须在 1 到 {MAX_RESULTS} 之间')
        if not query:
            return {'items': [], 'total': 0}
        query = unicodedata.normalize('NFKC', query)
        if re.search(r'[\u3400-\u9fff]', query):
            query = re.sub(r'^([^(),]+)\(([^()]+)\)$', r'\1,\2', query)
        name, _, series = query.partition(',')
        name, series = normalize(name), normalize(series)
        if not name:
            return {'items': [], 'total': 0}
        with self._lock:
            db = self._db()
            candidates = [
                'SELECT rowid FROM characters WHERE id IN (SELECT character_id FROM character_aliases WHERE alias=?)',
                'SELECT rowid FROM characters WHERE copyright IN (SELECT series FROM series_aliases WHERE alias=?)',
                'SELECT rowid FROM characters WHERE id=? COLLATE NOCASE',
            ]
            params = [name, name, query.strip()]
            if len(name) >= 3:
                # Quote the complete phrase: punctuation is literal, never FTS syntax.
                match = '"' + name.replace('"', '""') + '"'
                candidates.append('SELECT rowid FROM character_search WHERE character_search MATCH ?')
                params.append(match)
            else:
                # SQLite can use the name index for this short prefix. Never run
                # a %substring% scan over a quarter million rows for one letter.
                candidates.append("SELECT rowid FROM characters WHERE name LIKE ? ESCAPE '\\'")
                params.append(_escape_like(name) + '%')
            # A UNION of indexed row IDs avoids SQLite choosing a table scan
            # for OR predicates across the aliases, series and virtual table.
            where = 'c.rowid IN (' + ' UNION '.join(candidates) + ')'
            if series:
                where += ''' AND (c.copyright IN (SELECT series FROM series_aliases WHERE alias=?)
                    OR c.copyright=? COLLATE NOCASE OR c.copyright_name=? COLLATE NOCASE)'''
                params.extend((series, series.replace(' ', '_'), series))
            total = db.execute('SELECT count(*) FROM characters c WHERE ' + where, params).fetchone()[0]
            rows = db.execute('SELECT c.* FROM characters c WHERE ' + where +
                              ' ORDER BY c.popularity DESC,c.id LIMIT ?', (*params, limit)).fetchall()
            return {'items': [self._character(row) for row in rows], 'total': total}

    def lora_triggers(self, filename='', query=''):
        filename = _filename(filename)
        query = _text(query, 'LoRA 查询', MAX_QUERY).casefold()
        with self._lock:
            db = self._db('lora')
            row = db.execute('SELECT * FROM lora_entries WHERE filename=?', (filename,)).fetchone() if filename else None
            # This notebook is intentionally small. Search its labels in Python
            # (at most 500 entries), never load model files or the character set.
            records = [self._entry(item) for item in db.execute(
                'SELECT * FROM lora_entries ORDER BY name LIMIT 500').fetchall()]
            items = [item for item in records if not query or query in
                     ' '.join((item['name'], item['filename'], *item['aliases'])).casefold()]
            return {'entry': self._entry(row) if row else None,
                    'candidates': [item for item in items if not item['filename']],
                    'items': items}

    def save_lora_entry(self, value, *, source_key=None, overwrite=True):
        if not isinstance(value, dict):
            raise ValueError('LoRA 激活词须为对象')
        ident = value.get('id')
        if ident is not None and (not isinstance(ident, str) or not re.fullmatch('[a-f0-9]{32}', ident)):
            raise ValueError('LoRA 记录编号无效')
        name = _text(value.get('name'), 'LoRA 名称', 120, empty=False)
        filename = _filename(value.get('filename', ''))
        aliases = value.get('aliases', [])
        if not isinstance(aliases, list) or len(aliases) > 24:
            raise ValueError('LoRA 别名须为最多 24 项的列表')
        aliases = list(dict.fromkeys(_text(item, 'LoRA 别名', 120, empty=False) for item in aliases))
        segments = value.get('segments')
        if not isinstance(segments, list) or not 1 <= len(segments) <= MAX_SEGMENTS:
            raise ValueError(f'请填写 1 到 {MAX_SEGMENTS} 段激活词')
        cleaned = []
        for item in segments:
            if not isinstance(item, dict):
                raise ValueError('激活词分段须为对象')
            cleaned.append({'title': _text(item.get('title'), '分段标题', 120, empty=False),
                            'text': _text(item.get('text'), '激活词', MAX_TRIGGER_TEXT, empty=False)})
        if sum(len(item['text']) for item in cleaned) > MAX_TRIGGER_TEXT:
            raise ValueError(f'激活词合计不能超过 {MAX_TRIGGER_TEXT} 字')
        with self._lock:
            db = self._db('lora')
            if source_key:
                existing = db.execute('SELECT * FROM lora_entries WHERE source_key=?', (source_key,)).fetchone()
                if existing and not overwrite:
                    return self._entry(existing)
                if existing:
                    ident = existing['id']
            if not overwrite and filename:
                existing = db.execute('SELECT * FROM lora_entries WHERE filename=?', (filename,)).fetchone()
                if existing:
                    return self._entry(existing)
            if ident and not db.execute('SELECT 1 FROM lora_entries WHERE id=?', (ident,)).fetchone():
                raise ValueError('这条 LoRA 记录已不存在，请刷新')
            ident = ident or uuid.uuid4().hex
            if not db.execute('SELECT 1 FROM lora_entries WHERE id=?', (ident,)).fetchone() and db.execute(
                    'SELECT count(*) FROM lora_entries').fetchone()[0] >= 500:
                raise ValueError('激活词库最多保存 500 条记录')
            try:
                with db:
                    db.execute('''INSERT INTO lora_entries(id,name,filename,aliases,segments,source_key)
                        VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                        filename=excluded.filename,aliases=excluded.aliases,segments=excluded.segments''',
                               (ident, name, filename, json.dumps(aliases, ensure_ascii=False),
                                json.dumps(cleaned, ensure_ascii=False), source_key))
            except sqlite3.IntegrityError:
                if not overwrite and filename:
                    existing = db.execute('SELECT * FROM lora_entries WHERE filename=?', (filename,)).fetchone()
                    if existing:
                        return self._entry(existing)
                raise ValueError('该 LoRA 文件已有激活词记录，请编辑原记录') from None
            return self._entry(db.execute('SELECT * FROM lora_entries WHERE id=?', (ident,)).fetchone())

    @contextmanager
    def rename_lora_binding(self, old, new):
        with self._lock:
            db = self._db('lora')
            with db:
                db.execute('BEGIN IMMEDIATE')
                rows = db.execute("SELECT id,filename FROM lora_entries WHERE filename<>''").fetchall()
                if any(row['filename'].casefold() == new.casefold() for row in rows):
                    raise ValueError('新名字已经有激活词记录，未覆盖原记录')
                sources = [row['id'] for row in rows if row['filename'].casefold() == old.casefold()]
                if len(sources) > 1:
                    raise ValueError('原文件名存在多条激活词记录，请先处理重复记录')
                if sources:
                    db.execute('UPDATE lora_entries SET filename=? WHERE id=?', (new, sources[0]))
                yield

    def import_lora_text(self, source, *, overwrite=False, bindings=None):
        source = Path(source)
        entries = parse_lora_text(source.read_text(encoding='utf-8-sig'))
        for entry in entries:
            # Bind only an explicitly supplied name-to-full-filename mapping;
            # substring and basename guessing can activate the wrong LoRA.
            if bindings and entry['name'] in bindings:
                entry['filename'] = _filename(bindings[entry['name']])
        return [self.save_lora_entry(entry, source_key='notebook:' + normalize(entry['name']),
                                     overwrite=overwrite) for entry in entries]

    def import_characters(self, source, *, replace=False):
        """Import the known source schema in batches, once per installation."""
        source = Path(source).resolve()
        if source in {self.path.resolve(), self._legacy.resolve()}:
            raise ValueError('不能将资料库自身作为导入来源')
        if not source.is_file():
            raise ValueError('角色库文件不存在')
        with self._lock:
            db = self._db()
            if not replace and db.execute('SELECT 1 FROM characters LIMIT 1').fetchone():
                return db.execute('SELECT count(*) FROM characters').fetchone()[0]
            reader = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cursor = reader.execute('''SELECT character,name,copyright_name,copyright,trigger,core_tags,count
                                           FROM characters ORDER BY rowid''')
                with db:
                    db.execute('DELETE FROM characters')
                    db.execute('DELETE FROM character_search')
                    db.execute('DELETE FROM character_aliases')
                    db.execute('DELETE FROM series_aliases')
                    count = 0
                    while rows := cursor.fetchmany(4000):
                        db.executemany('INSERT OR REPLACE INTO characters VALUES(?,?,?,?,?,?,?)', rows)
                        count += len(rows)
                    db.execute(CHARACTER_INDEX_SQL)
                    for ident, aliases in CHARACTER_ALIASES.items():
                        if db.execute('SELECT 1 FROM characters WHERE id=?', (ident,)).fetchone():
                            db.executemany('INSERT OR IGNORE INTO character_aliases VALUES(?,?)',
                                           ((normalize(alias), ident) for alias in aliases))
                    for series, aliases in SERIES_ALIASES.items():
                        if db.execute('SELECT 1 FROM characters WHERE copyright=?', (series,)).fetchone():
                            db.executemany('INSERT OR IGNORE INTO series_aliases VALUES(?,?)',
                                           ((normalize(alias), series) for alias in aliases))
                    db.execute("INSERT OR REPLACE INTO library_meta VALUES('character_source',?)", (source.name,))
                    db.execute("INSERT OR REPLACE INTO library_meta VALUES('character_count',?)", (str(count),))
                return count
            finally:
                reader.close()
