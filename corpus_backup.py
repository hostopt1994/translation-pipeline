#!/usr/bin/env python3
"""Export final corpus records and their source files, or restore a backup."""
import argparse
import os
from pathlib import Path, PurePosixPath
import sqlite3
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'translations.sqlite'


def checked_source(value):
    path = Path(value)
    path = (path if path.is_absolute() else ROOT / path).resolve()
    try:
        relative = path.relative_to(ROOT)
    except ValueError:
        raise ValueError(f'Source is outside the project: {value}')
    if not path.is_file():
        raise ValueError(f'Source file missing: {path}')
    return path, relative


def export(archive):
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / 'corpus.sqlite'
        with sqlite3.connect(f'file:{DB}?mode=ro', uri=True) as source, sqlite3.connect(snapshot) as target:
            source.backup(target)
            target.execute('PRAGMA foreign_keys=ON')
            with target:
                target.execute("DELETE FROM translations WHERE status != 'complete' OR final != 1")
                sources = []
                for book, value in target.execute('SELECT book,source_file FROM app_books').fetchall():
                    path, relative = checked_source(value)
                    target.execute('UPDATE app_books SET source_file=? WHERE book=?', (relative.as_posix(), book))
                    sources.append((path, relative))
            target.execute('VACUUM')
            if target.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('Foreign key errors in exported database')
        archive = Path(archive).resolve()
        if archive == DB or archive in [p for p, _ in sources]:
            raise ValueError('Archive path would overwrite a source file or the database')
        with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as temp:
            temp_path = Path(temp.name)
        try:
            with zipfile.ZipFile(temp_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as out:
                out.write(snapshot, 'corpus.sqlite')
                for path, relative in sorted(set(sources)):
                    out.write(path, 'sources/' + relative.as_posix())
            os.replace(temp_path, archive)
        finally:
            temp_path.unlink(missing_ok=True)
        print(f'Exported {archive} ({archive.stat().st_size:,} bytes).')


def restore(archive):
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp, zipfile.ZipFile(archive) as src:
        tmp = Path(tmp)
        names = src.namelist()
        if len(names) != len(set(names)) or names.count('corpus.sqlite') != 1:
            raise ValueError('Invalid archive entries')
        files = {}
        for name in names:
            if name == 'corpus.sqlite':
                (tmp / 'corpus.sqlite').write_bytes(src.read(name))
            elif name.startswith('sources/'):
                relative = PurePosixPath(name[len('sources/'):])
                if not relative.parts or relative.is_absolute() or '..' in relative.parts:
                    raise ValueError(f'Unsafe archive path: {name}')
                dest = (ROOT / Path(*relative.parts)).resolve()
                if not dest.is_relative_to(ROOT):
                    raise ValueError(f'Unsafe archive path: {name}')
                files[relative.as_posix()] = (dest, src.read(name))
            else:
                raise ValueError(f'Unexpected archive entry: {name}')
        snapshot = tmp / 'corpus.sqlite'
        with sqlite3.connect(snapshot) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('Database integrity check failed')
            required = {'translations','spans','notes','span_verses','note_verses','validation_results','app_books','app_units'}
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not required <= tables:
                raise ValueError('Backup is missing required tables')
            with db:
                for book, source in db.execute('SELECT book,source_file FROM app_books').fetchall():
                    if source not in files:
                        raise ValueError(f'Missing source for {book}: {source}')
                    db.execute('UPDATE app_books SET source_file=? WHERE book=?', (str(files[source][0]), book))
        for dest, data in files.values():
            if dest.exists() and (not dest.is_file() or dest.read_bytes() != data):
                raise ValueError(f'Existing source differs from backup: {dest}; move it aside first')
        # A live SQLite connection or WAL can make replacement unsafe. Stop the app first.
        if any(Path(str(DB)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
            raise ValueError('Database journal exists; stop the app and translation jobs before restoring')
        for dest, data in files.values():
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        os.replace(snapshot, DB)
        print(f'Restored {DB}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('export', 'restore'))
    parser.add_argument('archive', help='Path to compressed backup ZIP')
    args = parser.parse_args()
    try:
        (export if args.action == 'export' else restore)(args.archive)
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        parser.exit(1, f'Error: {exc}\n')


if __name__ == '__main__':
    main()
