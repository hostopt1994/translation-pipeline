#!/usr/bin/env python3
"""Export the current reader as a self-contained static site for web and Android."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import urllib.parse

import standalone_app as app

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'reader_site'
MANIFEST=OUT/'.export-manifest.json'
MANIFEST_VERSION=1

ALIASES={
    '1 Locke':['1 Locke'],
    '2 Locke':['2 Locke'],
    'Ps':['Psalm'], 'John':['Jn'], 'Luke':['Lk'], 'Mark':['Mrk'],
    '1John':['1 Jn'], '2John':['2 Jn'], '3John':['3 Jn'],
    '1Sam':['First Samuel','I Samuel'], '2Sam':['Second Samuel','II Samuel'],
    '1Kgs':['First Kings','I Kings'], '2Kgs':['Second Kings','II Kings'],
    '1Chr':['First Chronicles','I Chronicles'], '2Chr':['Second Chronicles','II Chronicles'],
    '1Cor':['First Corinthians','I Corinthians'], '2Cor':['Second Corinthians','II Corinthians'],
}

def staticize(page,book,chapter,catalog,root_prefix='../'):
    def reader_link(match):
        target_book=urllib.parse.unquote(match.group(1))
        target_chapter=match.group(2)
        if target_book==book:
            return f'href="{target_chapter}.html"'
        return f'href="../{target_book}/{target_chapter}.html"'
    page=re.sub(r'href="/reader\?book=([^"&]+)(?:&amp;|&)chapter=(\d+)"',reader_link,page)
    page=page.replace('method="get" action="/reader"','method="get" action="#"')
    if re.search(r'(?:href|action)=["\']/translation(?:[/?#][^"\']*)?["\']',page,re.I):
        raise RuntimeError('Reader export contains a translation-service route.')
    config=(f'<script>window.READER_ROOT={json.dumps(root_prefix)};'
            f'window.READER_BOOKS={json.dumps(catalog,ensure_ascii=False)};</script>')
    script=f'<script src="{root_prefix}offline.js"></script>'
    return page+config+script

def file_hash(path):
    digest=hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):
            digest.update(block)
    return digest.hexdigest()

def json_hash(value):
    payload=json.dumps(value,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()

def load_manifest():
    try:
        value=json.loads(MANIFEST.read_text(encoding='utf-8'))
        return value if value.get('version')==MANIFEST_VERSION else {}
    except (OSError,ValueError,AttributeError):
        return {}

def translation_fingerprints(db):
    """Hash the translation inputs used by reader_page, grouped by unit."""
    latest=db.execute('''SELECT t.id,t.book,t.start_verse,t.end_verse,t.updated_at,t.raw_translation
        FROM translations t JOIN (
          SELECT book,start_verse,end_verse,MAX(id) AS id FROM translations
          WHERE status='complete' GROUP BY book,start_verse,end_verse
        ) current ON current.id=t.id ORDER BY t.book,t.start_verse,t.end_verse''').fetchall()
    if not latest:return {}
    spans={row[0]:[] for row in latest};notes={row[0]:[] for row in latest}
    latest_ids=','.join(str(row[0]) for row in latest)
    for translation_id,ordinal,start,end,text in db.execute(f'''SELECT translation_id,ordinal,
            start_verse,end_verse,translated_text FROM spans
            WHERE translation_id IN ({latest_ids}) ORDER BY translation_id,ordinal'''):
        spans[translation_id].append((ordinal,start,end,text))
    for translation_id,ordinal,start,end,term,note in db.execute(f'''SELECT translation_id,ordinal,
            start_verse,end_verse,term,note FROM notes
            WHERE translation_id IN ({latest_ids}) ORDER BY translation_id,ordinal'''):
        notes[translation_id].append((ordinal,start,end,term,note))
    result={}
    for translation_id,book,start,end,updated_at,raw in latest:
        digest=json_hash((start,end,updated_at,raw,spans[translation_id],notes[translation_id]))
        result.setdefault(book,[]).append((start,end,digest))
    return result

def main(argv=None):
    parser=argparse.ArgumentParser(description='Export all changed reader pages or selected books and chapters.')
    parser.add_argument('--book',action='append',default=[],metavar='BOOK',help='Export every chapter in a book; repeat to select multiple books.')
    parser.add_argument('--page',action='append',default=[],metavar='BOOK:CHAPTER',help='Export one chapter; repeat to select multiple pages.')
    args=parser.parse_args(argv)
    OUT.mkdir(parents=True,exist_ok=True)
    previous=load_manifest()
    with app.db_open() as db:
        books=[r[0] for r in db.execute('SELECT book FROM app_books ORDER BY book')]
        translations=translation_fingerprints(db)
        contents_markup=app.reader_contents_markup(db)[1]
    catalog=[];page_sources={}
    for book in books:
        _,tsv,_=app.corpus_for(book)
        with tsv.open(encoding='utf-8',newline='') as source:
            chapters=sorted({app.verse(row['ref'])[0] for row in csv.DictReader(source,delimiter='\t')})
        names=([app.BOOK_FULL_NAMES[book]] if book in ('1 Locke','2 Locke') else
               [book,app.BOOK_FULL_NAMES.get(book,book),*ALIASES.get(book,[])])
        catalog.append({'id':book,'name':app.BOOK_FULL_NAMES.get(book,book),'names':names,'chapters':chapters})
        for chapter in chapters:
            page_sources[(book,chapter)]=(tsv,chapters)
    if not page_sources:raise RuntimeError('No configured reader books are available to export.')
    selective=bool(args.book or args.page)
    chosen=set()
    for name in args.book:
        try:book,_,_,_=app.parse_reader_reference(name)
        except ValueError as exc:parser.error(str(exc))
        matches={key for key in page_sources if key[0]==book}
        if not matches:parser.error(f'{name} is not registered for export.')
        chosen.update(matches)
    for name in args.page:
        match=re.fullmatch(r'\s*(.+?):(\d+)\s*',name)
        if not match:parser.error(f'Invalid page {name!r}; use BOOK:CHAPTER, e.g. AthPol:1.')
        try:book,_,_,_=app.parse_reader_reference(match.group(1))
        except ValueError as exc:parser.error(str(exc))
        key=(book,int(match.group(2)))
        if key not in page_sources:parser.error(f'{name} is not a registered reader page.')
        chosen.add(key)
    renderer_hash=json_hash((file_hash(Path(__file__)),file_hash(Path(app.__file__)),
                             file_hash(ROOT/'reader_notes_sync.js')))
    catalog_hash=json_hash((catalog,contents_markup))
    next_pages=dict(previous.get('pages',{})) if selective else {}
    rebuilt=0;skipped=0;source_hashes={}
    for (book,chapter),(tsv,chapters) in page_sources.items():
        if selective and (book,chapter) not in chosen:continue
        rel=f'{book}/{chapter}.html';target=OUT/rel
        source_key=str(tsv)
        if source_key not in source_hashes:source_hashes[source_key]=file_hash(tsv)
        source_hash=source_hashes[source_key]
        lo=(chapter,1);hi=(chapter,10**6)
        relevant=[(start,end,digest) for start,end,digest in translations.get(book,[])
                  if app.verse(start)<=hi and app.verse(end)>=lo]
        # Job quote carry-over can make a chapter depend on previous units.
        if book=='Job':relevant=translations.get(book,[])
        fingerprint=json_hash((renderer_hash,catalog_hash,source_hash,relevant))
        next_pages[rel]=fingerprint
        if not selective and previous.get('pages',{}).get(rel)==fingerprint and target.is_file():
            skipped+=1
            continue
        target.parent.mkdir(parents=True,exist_ok=True)
        page=staticize(app.reader_page(book,chapter,show_translation_link=False),book,chapter,catalog)
        temporary=target.with_suffix(target.suffix+'.tmp')
        temporary.write_text(page,encoding='utf-8')
        temporary.replace(target)
        rebuilt+=1
    for stale in (() if selective else set(previous.get('pages',{}))-set(next_pages)):
        target=OUT/stale
        if target.is_file():target.unlink()
        if target.parent.exists() and not any(target.parent.iterdir()):target.parent.rmdir()
    first_rel='Gen/1.html' if ('Gen',1) in page_sources else f'{next(iter(page_sources))[0]}/{next(iter(page_sources))[1]}.html'
    if not selective or any(first_rel==f'{book}/{chapter}.html' for book,chapter in chosen):
        first=OUT/first_rel
        html=first.read_text(encoding='utf-8')
        html=html.replace('window.READER_ROOT="../";','window.READER_ROOT="./";')
        html=html.replace('<script src="../offline.js"></script>','<script src="./offline.js"></script>')
        book=first.parent.name
        html=re.sub(r'href="(\d+\.html)"',lambda m:f'href="{book}/{m.group(1)}"',html)
        html=re.sub(r'href="\.\./([^/\"]+)/(\d+\.html)"',r'href="\1/\2"',html)
        (OUT/'index.html').write_text(html,encoding='utf-8')
    MANIFEST.write_text(json.dumps({'version':MANIFEST_VERSION,'pages':next_pages},
                                   ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'Exported {rebuilt} changed pages; skipped {skipped} unchanged pages '
          f'for {len(catalog)} books to {OUT}')

if __name__=='__main__':main()
