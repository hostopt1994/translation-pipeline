#!/usr/bin/env python3
"""Export the current reader as a self-contained static site for web and Android."""
from __future__ import annotations
import csv
import json
from pathlib import Path
import re
import urllib.parse

import standalone_app as app

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'reader_site'

ALIASES={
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

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    with app.db_open() as db:
        books=[r[0] for r in db.execute('SELECT book FROM app_books ORDER BY book')]
    catalog=[];pages=[]
    for book in books:
        _,tsv,_=app.corpus_for(book)
        with tsv.open(encoding='utf-8',newline='') as source:
            chapters=sorted({app.verse(row['ref'])[0] for row in csv.DictReader(source,delimiter='\t')})
        names=[book,app.BOOK_FULL_NAMES.get(book,book),*ALIASES.get(book,[])]
        catalog.append({'id':book,'name':app.BOOK_FULL_NAMES.get(book,book),'names':names,'chapters':chapters})
        for chapter in chapters:
            target=OUT/book/f'{chapter}.html';target.parent.mkdir(parents=True,exist_ok=True)
            html=staticize(app.reader_page(book,chapter,show_translation_link=False),book,chapter,catalog)
            target.write_text(html,encoding='utf-8')
            pages.append((book,chapter,target))
    # Rewrite each page now that the complete catalog is known.
    catalog_json=json.dumps(catalog,ensure_ascii=False)
    for book,chapter,target in pages:
        html=target.read_text(encoding='utf-8')
        html=re.sub(r'window\.READER_BOOKS=.*?;</script>',
                    'window.READER_BOOKS='+catalog_json+';</script>',html,count=1)
        target.write_text(html,encoding='utf-8')
    if not pages:raise RuntimeError('No configured reader books are available to export.')
    first=next((target for book,chapter,target in pages if book=='Gen' and chapter==1),pages[0][2])
    html=first.read_text(encoding='utf-8')
    html=html.replace('window.READER_ROOT="../";','window.READER_ROOT="./";')
    html=html.replace('<script src="../offline.js"></script>','<script src="./offline.js"></script>')
    book=first.parent.name
    html=re.sub(r'href="(\d+\.html)"',lambda m:f'href="{book}/{m.group(1)}"',html)
    html=re.sub(r'href="\.\./([^/\"]+)/(\d+\.html)"',r'href="\1/\2"',html)
    (OUT/'index.html').write_text(html,encoding='utf-8')
    print(f'Exported {len(pages)} offline reader pages for {len(catalog)} books to {OUT}')

if __name__=='__main__':main()
