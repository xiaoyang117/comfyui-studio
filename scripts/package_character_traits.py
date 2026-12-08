"""Build a portable, character-only snapshot and the installable extension ZIP."""
from contextlib import closing
from pathlib import Path
import argparse
import sqlite3
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'extensions' / 'character_traits'
sys.path.insert(0, str(ROOT))
from studio.prompt_library import CHARACTER_ALIASES, SERIES_ALIASES, normalize


def export(source, target):
    # Start with an empty file: never copy notebook tables, free pages or personal aliases.
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        dest = Path(temp) / 'catalog.sqlite3'
        with closing(sqlite3.connect(dest.as_uri(), uri=True)) as db, db:
            db.execute('ATTACH DATABASE ? AS src', (source.resolve().as_uri() + '?mode=ro',))
            db.executescript('''
                CREATE TABLE works(slug TEXT PRIMARY KEY, title TEXT, terms TEXT);
                INSERT INTO works SELECT copyright, min(copyright_name), lower(min(copyright_name)) || char(10) || replace(lower(copyright),'_',' ')
                    FROM src.characters GROUP BY copyright ORDER BY copyright;
                CREATE TABLE people(id TEXT COLLATE NOCASE, name TEXT COLLATE NOCASE, work INTEGER, identity_tags TEXT, features TEXT, popularity INTEGER);
                INSERT INTO people SELECT c.id,c.name,w.rowid,c.character_tags,c.feature_tags,c.popularity
                    FROM src.characters c JOIN works w ON w.slug=c.copyright ORDER BY c.rowid;
                CREATE INDEX person_id ON people(id);
                CREATE INDEX person_name ON people(name);
                CREATE INDEX person_work ON people(work);
                CREATE VIRTUAL TABLE names USING fts5(terms,content='',tokenize='trigram');
                INSERT INTO names(rowid,terms) SELECT rowid, CASE WHEN lower(name)=replace(lower(id),'_',' ')
                    THEN name ELSE name || char(10) || replace(lower(id),'_',' ') END FROM people;
                INSERT INTO names(names) VALUES ('optimize');
                CREATE TABLE names_alias(term TEXT, slug TEXT, PRIMARY KEY(term,slug)) WITHOUT ROWID;
                CREATE TABLE works_alias(term TEXT, slug TEXT, PRIMARY KEY(term,slug)) WITHOUT ROWID;
            ''')
            for table, entries, lookup in [('names_alias', CHARACTER_ALIASES,'SELECT id FROM people WHERE id=?'),
                                          ('works_alias', SERIES_ALIASES,'SELECT slug FROM works WHERE slug=?')]:
                db.executemany(f'INSERT OR IGNORE INTO {table} SELECT ?, * FROM ({lookup})',
                               ((normalize(alias), slug) for slug, aliases in entries.items() for alias in aliases))
            count = db.execute('SELECT count(*) FROM people').fetchone()[0]
            if not count:
                raise ValueError('来源中没有角色，不替换现有目录')
            db.commit()
            db.execute('VACUUM')
        dest.replace(target)
        return count


def package():
    out = ROOT / 'build' / 'extensions' / 'character_traits.zip'
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, 'w', ZIP_DEFLATED, compresslevel=9) as archive:
        for name in ('plugin.json','__init__.py','catalog.py','catalog.sqlite3','README.md','public/browse.js','public/tags.js'):
            archive.write(PACKAGE / name, name)
    return out


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-library', type=Path, help='Rebuild the bundled character-only index before packaging')
    args = parser.parse_args()
    if args.from_library:
        print('Characters:', export(args.from_library, PACKAGE / 'catalog.sqlite3'))
    print(package())
