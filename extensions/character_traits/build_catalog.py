"""Export only the source character/alias tables and build the portable extension ZIP."""
from contextlib import closing
from pathlib import Path
import argparse
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
FILES = ('plugin.json', '__init__.py', 'catalog.py', 'build_catalog.py', 'README.md',
         'public/browse.js', 'public/tags.js')


def export(source, target):
    with closing(sqlite3.connect(target.as_uri(), uri=True)) as db, db:
        db.execute('ATTACH DATABASE ? AS src', (source.resolve(strict=True).as_uri() + '?mode=ro',))
        db.executescript('''
            CREATE TABLE works(slug TEXT NOT NULL, title TEXT NOT NULL, UNIQUE(slug,title));
            INSERT INTO works SELECT DISTINCT copyright,copyright_name FROM src.characters ORDER BY 1,2;
            CREATE TABLE people(id TEXT NOT NULL, name TEXT COLLATE NOCASE NOT NULL, work INTEGER NOT NULL,
                                identity_tags TEXT NOT NULL, features TEXT NOT NULL, popularity INTEGER NOT NULL);
            INSERT INTO people SELECT c.id,c.name,w.rowid,c.character_tags,c.feature_tags,c.popularity
                FROM src.characters c JOIN works w ON w.slug=c.copyright AND w.title=c.copyright_name ORDER BY c.rowid;
            CREATE INDEX person_id ON people(id);
            CREATE INDEX person_id_nocase ON people(id COLLATE NOCASE);
            CREATE INDEX person_name ON people(name);
            CREATE INDEX person_work ON people(work);
            CREATE TABLE names_alias(term TEXT, slug TEXT, PRIMARY KEY(term,slug)) WITHOUT ROWID;
            INSERT INTO names_alias SELECT alias,character_id FROM src.character_aliases;
            CREATE TABLE works_alias(term TEXT, slug TEXT, PRIMARY KEY(term,slug)) WITHOUT ROWID;
            INSERT INTO works_alias SELECT alias,series FROM src.series_aliases;
            CREATE VIRTUAL TABLE names USING fts5(terms,content='',tokenize='trigram');
            INSERT INTO names(rowid,terms) SELECT rowid, CASE WHEN lower(name)=replace(lower(id),'_',' ')
                THEN lower(name) ELSE lower(name) || char(10) || replace(lower(id),'_',' ') END FROM people;
            INSERT INTO names(names) VALUES ('optimize');
            CREATE VIRTUAL TABLE names_works USING fts5(terms,content='',tokenize='trigram');
            INSERT INTO names_works(rowid,terms) SELECT rowid, lower(title) || ' ' || replace(lower(slug),'_',' ') FROM works;
            INSERT INTO names_works(names_works) VALUES ('optimize');
        ''')
        count = db.execute('SELECT count(*) FROM people').fetchone()[0]
        if not count or count != db.execute('SELECT count(*) FROM src.characters').fetchone()[0]:
            raise ValueError('角色库为空或导出条数与来源不一致')
        db.commit()
        db.execute('DETACH DATABASE src')
        db.execute('VACUUM')
        assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    return count


def build(source, output):
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(prefix='.character-build-', dir=output.parent) as temp:
        target = Path(temp)/'catalog.sqlite3'
        count = export(source,target)
        draft = Path(temp)/'plugin.zip'
        with ZipFile(draft,'w',ZIP_DEFLATED,compresslevel=9) as archive:
            for name in FILES:
                archive.write(ROOT/name,name)
            archive.write(target,'catalog.sqlite3')
            if sum(info.file_size for info in archive.infolist()) > 128 * 1024 * 1024:
                raise ValueError('插件解压后超过安装上限 128 MiB')
        if draft.stat().st_size > 32 * 1024 * 1024:
            raise ValueError('ZIP 超过安装上限 32 MiB')
        target.replace(ROOT/'catalog.sqlite3')
        draft.rename(output)
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-library', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    print('Characters:', build(args.from_library, args.output))
    print(args.output.resolve())
