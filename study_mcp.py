#!/usr/bin/env python3
"""Read-only study tools for the locally translated corpus."""
import os
import re
import sqlite3
import csv
import json
import sys
from contextlib import closing
from pathlib import Path

import standalone_app as app

DB_PATH = Path(os.environ.get('STUDY_DB', Path(__file__).resolve().parent / 'translations.sqlite')).resolve()
CURRENT = '''t.status='complete' AND EXISTS
    (SELECT 1 FROM app_units u WHERE u.book=t.book AND u.start=t.start_verse AND u.end=t.end_verse)
    AND t.id=(SELECT MAX(t2.id) FROM translations t2 WHERE t2.book=t.book
      AND t2.start_verse=t.start_verse AND t2.end_verse=t.end_verse AND t2.status='complete')'''


def connect():
    db = sqlite3.connect(DB_PATH.as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    return db


def parse_reference(reference):
    book, chapter, number, end = app.parse_reader_reference(reference)
    start = (chapter, number or 1)
    finish = (end[0], end[1] or 10**9) if end else (chapter, 10**9)
    return book, start, finish


def available_works():
    with closing(connect()) as db:
        rows = db.execute(f'''SELECT t.book,COUNT(*) AS units FROM translations t WHERE {CURRENT}
                                GROUP BY t.book''').fetchall()
    return [{'book': row['book'], 'name': app.BOOK_FULL_NAMES.get(row['book'], row['book']),
             'completed_units': row['units']} for row in rows]


def passage(reference, context=0):
    if not 0 <= context <= 20:
        raise ValueError('Context must be between 0 and 20 verses or sections.')
    book, start, finish = parse_reference(reference)
    if context:
        start = (start[0], max(1, start[1] - context))
        if finish[1] != 10**9:
            finish = (finish[0], finish[1] + context)
    with closing(connect()) as db:
        units = db.execute(f'''SELECT t.id,t.start_verse,t.end_verse FROM translations t
                               WHERE t.book=? AND {CURRENT}''', (book,)).fetchall()
        units = sorted((u for u in units if app.verse(u['start_verse']) <= finish
                        and app.verse(u['end_verse']) >= start), key=lambda u: app.verse(u['start_verse']))
        spans, notes = [], []
        for u in units:
            for s in db.execute('SELECT start_verse,end_verse,translated_text FROM spans WHERE translation_id=? ORDER BY ordinal', (u['id'],)):
                if app.verse(s['start_verse']) <= finish and app.verse(s['end_verse']) >= start:
                    spans.append({'start': s['start_verse'], 'end': s['end_verse'], 'text': s['translated_text']})
            for n in db.execute('SELECT start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal', (u['id'],)):
                if app.verse(n['start_verse']) <= finish and app.verse(n['end_verse']) >= start:
                    notes.append({'start': n['start_verse'], 'end': n['end_verse'], 'term': n['term'], 'text': n['note']})
        present = db.execute('SELECT source_file FROM app_books WHERE book=?', (book,)).fetchone()
    missing = None
    if present and Path(present['source_file']).is_file():
        with open(present['source_file'], encoding='utf-8', newline='') as source:
            refs = [app.verse(row['ref']) for row in csv.DictReader(source, delimiter='\t')]
        missing = [f'{ch}:{v}' for ch,v in refs if start <= (ch,v) <= finish
                   and not any(app.verse(u['start_verse']) <= (ch,v) <= app.verse(u['end_verse']) for u in units)]
    return {'book': book, 'requested': reference, 'retrieved_start': f'{start[0]}:{start[1]}',
            'retrieved_end': f'{finish[0]}:{finish[1]}' if finish[1] != 10**9 else f'{finish[0]}:end',
            'units': [{'start': u['start_verse'], 'end': u['end_verse']} for u in units],
            'spans': spans, 'notes': notes, 'source_registered': bool(present), 'unavailable_references': missing,
            'coverage_notice': 'Only completed current units are included; unlisted portions may be unavailable. Literary paragraph addresses are estimates.'}


def search_text(query, book='', limit=20, offset=0):
    if not query.strip(): raise ValueError('Enter words or a phrase to search.')
    if not 1 <= limit <= 100 or offset < 0: raise ValueError('Limit must be 1–100 and offset must be nonnegative.')
    if book:
        book = app.parse_reader_reference(book)[0]
    words = re.findall(r'[^\W_]+', query, re.UNICODE)
    if not words: raise ValueError('Search must contain at least one word.')
    # Literal phrase search: never pass user-provided FTS syntax through.
    expression = '"' + ' '.join(words).replace('"', '""') + '"'
    with closing(connect()) as source, closing(sqlite3.connect(':memory:')) as index:
        index.execute('CREATE VIRTUAL TABLE search USING fts5(book UNINDEXED, start UNINDEXED, end UNINDEXED, text, tokenize="unicode61 remove_diacritics 2")')
        rows = source.execute(f'''SELECT t.book,s.start_verse,s.end_verse,s.translated_text FROM translations t
            JOIN spans s ON s.translation_id=t.id WHERE {CURRENT} AND (?='' OR t.book=?)''', (book,book))
        index.executemany('INSERT INTO search(book,start,end,text) VALUES(?,?,?,?)', (tuple(r) for r in rows))
        total = index.execute('SELECT COUNT(*) FROM search WHERE search MATCH ?', (expression,)).fetchone()[0]
        matches = index.execute('SELECT book,start,end,text FROM search WHERE search MATCH ? ORDER BY rank LIMIT ? OFFSET ?', (expression,limit,offset)).fetchall()
    return {'query': query, 'mode': 'literal phrase, case insensitive', 'total': total, 'offset': offset,
            'results': [dict(zip(('book','start','end','text'), row)) for row in matches]}


def main():
    sdk_v2 = False
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:
        try:
            from mcp.server.mcpserver import MCPServer as FastMCP
            sdk_v2 = True
        except ImportError:
            raise SystemExit('Install the MCP Python package: python3 -m pip install "mcp[cli]"')
    mcp = FastMCP('Corpus study', instructions='Use search and passage lookup to support study answers with references. Literary paragraph addresses are estimates. Results may omit untranslated units.')

    @mcp.tool()
    def list_works() -> list[dict]:
        """List works with current completed translation units."""
        return available_works()

    @mcp.tool()
    def get_passage(reference: str, context: int = 0) -> dict:
        """Get translated spans and notes for a reference; context adds up to 20 surrounding verse numbers within each endpoint chapter."""
        return passage(reference, context)

    @mcp.tool()
    def search_corpus(query: str, book: str = '', limit: int = 20, offset: int = 0) -> dict:
        """Find a literal phrase in current translated spans; optionally filter by book and paginate."""
        return search_text(query, book, limit, offset)

    if sdk_v2:
        run_stdio_v2()
    else:
        mcp.run(transport='stdio')


def run_stdio_v2():
    """Serve the small read-only tool set over newline-delimited MCP JSON-RPC."""
    definitions = [
        {'name':'list_works','description':'List works with completed translations.',
         'inputSchema':{'type':'object','properties':{}}},
        {'name':'get_passage','description':'Get translated spans, notes, and coverage for a reference.',
         'inputSchema':{'type':'object','properties':{'reference':{'type':'string'},'context':{'type':'integer','minimum':0,'maximum':20}},'required':['reference']}},
        {'name':'search_corpus','description':'Search translated text for a literal phrase.',
         'inputSchema':{'type':'object','properties':{'query':{'type':'string'},'book':{'type':'string'},'limit':{'type':'integer','minimum':1,'maximum':100},'offset':{'type':'integer','minimum':0}},'required':['query']}}
    ]
    actions={'list_works':available_works,'get_passage':passage,'search_corpus':search_text}
    for line in sys.stdin:
        try:
            request=json.loads(line)
            if 'id' not in request:continue
            method=request.get('method'); params=request.get('params') or {}; ident=request['id']
            if method=='initialize':
                result={'protocolVersion':params.get('protocolVersion','2025-06-18'),
                        'capabilities':{'tools':{}},'serverInfo':{'name':'corpus-study','version':'1.0'}}
            elif method=='ping':result={}
            elif method=='tools/list':result={'tools':definitions}
            elif method=='tools/call':
                try:
                    data=actions[params['name']](**params.get('arguments',{}))
                    result={'content':[{'type':'text','text':json.dumps(data,ensure_ascii=False)}]}
                except (KeyError,TypeError,ValueError,sqlite3.Error,OSError) as exc:
                    result={'content':[{'type':'text','text':str(exc)}],'isError':True}
            else:
                print(json.dumps({'jsonrpc':'2.0','id':ident,'error':{'code':-32601,'message':'Method not found'}}),flush=True)
                continue
            print(json.dumps({'jsonrpc':'2.0','id':ident,'result':result},ensure_ascii=False),flush=True)
        except (ValueError,TypeError):
            print(json.dumps({'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Invalid request'}}),flush=True)


if __name__ == '__main__':
    main()
