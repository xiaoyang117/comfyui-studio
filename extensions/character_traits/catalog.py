"""The model's local character matching rules over an independent, read-only catalog."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import unicodedata

CATALOG = Path(__file__).with_name('catalog.sqlite3')
LIMIT = 20
MAX_RESULTS = 30


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().replace('_', ' ').split())


def _escape_like(value):
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def search_characters(query, limit=LIMIT):
    if not isinstance(query, str) or len(query) > 120 or '\x00' in query:
        raise ValueError('角色查询格式无效或过长')
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f'查询数量须在 1 到 {MAX_RESULTS} 之间')
    query = unicodedata.normalize('NFKC', query.strip())
    if re.search(r'[\u3400-\u9fff]', query):
        query = re.sub(r'^([^(),]+)\(([^()]+)\)$', r'\1,\2', query)
    raw_name, _, raw_series = query.partition(',')
    name, series = normalize(raw_name), normalize(raw_series)
    if not name:
        return {'items': [], 'total': 0}

    candidates = [
        'SELECT rowid FROM people WHERE id IN (SELECT slug FROM names_alias WHERE term=?)',
        '''SELECT rowid FROM people WHERE work IN (SELECT rowid FROM works WHERE slug IN
           (SELECT slug FROM works_alias WHERE term=?))''',
        'SELECT rowid FROM people WHERE id=? COLLATE NOCASE',
    ]
    params = [name, name, query.strip()]
    if len(name) >= 3:
        # Same literal phrase match as the model; index each distinct work only once.
        phrase = '"' + name.replace('"', '""') + '"'
        candidates.extend([
            'SELECT rowid FROM names WHERE names MATCH ?',
            'SELECT rowid FROM people WHERE work IN (SELECT rowid FROM names_works WHERE names_works MATCH ?)',
        ])
        params.extend((phrase, phrase))
    else:
        candidates.append("SELECT rowid FROM people WHERE name LIKE ? ESCAPE '\\'")
        params.append(_escape_like(name) + '%')
    where = 'p.rowid IN (' + ' UNION '.join(candidates) + ')'
    if series:
        where += ''' AND (w.slug IN (SELECT slug FROM works_alias WHERE term=?)
                       OR w.slug=? COLLATE NOCASE OR w.title=? COLLATE NOCASE)'''
        params.extend((series, series.replace(' ', '_'), series))
    source = ' FROM people p JOIN works w ON w.rowid=p.work WHERE ' + where
    with closing(sqlite3.connect(CATALOG.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.row_factory = sqlite3.Row
        total = db.execute('SELECT count(*)' + source, params).fetchone()[0]
        rows = db.execute('''SELECT p.id,p.name,w.title AS copyright_name,p.identity_tags AS character_tags,
                             p.features AS feature_tags''' + source +
                          ' ORDER BY p.popularity DESC,p.id LIMIT ?', (*params, limit)).fetchall()
    return {'items': [dict(row) for row in rows], 'total': total}


def search(query):
    """Compatibility for callers of the original portable catalog helper."""
    result = search_characters(query)
    return {'items': result['items'], 'more': result['total'] > LIMIT}
