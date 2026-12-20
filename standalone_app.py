#!/usr/bin/env python3
"""Small local browser app for original-language Bible translation units."""
from __future__ import annotations
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import io
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import urllib.parse

import translate_units as translator
import translation_units as segmenter
from chatgpt_plan import ChatGPTPlan

ROOT=Path(__file__).resolve().parent
DATA=ROOT/'scripture_app_data'
DB=ROOT/'translations.sqlite'
PROFILE=DATA/'chatgpt_profile.json'
BOOKS=segmenter.OT+segmenter.NT
BOOK_FULL_NAMES={
    'Gen':'Genesis','Exod':'Exodus','Lev':'Leviticus','Num':'Numbers','Deut':'Deuteronomy',
    'Josh':'Joshua','Judg':'Judges','Ruth':'Ruth','1Sam':'1 Samuel','2Sam':'2 Samuel',
    '1Kgs':'1 Kings','2Kgs':'2 Kings','1Chr':'1 Chronicles','2Chr':'2 Chronicles','Ezra':'Ezra',
    'Neh':'Nehemiah','Esth':'Esther','Job':'Job','Ps':'Psalms','Prov':'Proverbs',
    'Eccl':'Ecclesiastes','Song':'Song of Solomon','Isa':'Isaiah','Jer':'Jeremiah',
    'Lam':'Lamentations','Ezek':'Ezekiel','Dan':'Daniel','Hos':'Hosea','Joel':'Joel',
    'Amos':'Amos','Obad':'Obadiah','Jonah':'Jonah','Mic':'Micah','Nah':'Nahum',
    'Hab':'Habakkuk','Zeph':'Zephaniah','Hag':'Haggai','Zech':'Zechariah','Mal':'Malachi',
    'Matt':'Matthew','Mark':'Mark','Luke':'Luke','John':'John','Acts':'Acts','Rom':'Romans',
    '1Cor':'1 Corinthians','2Cor':'2 Corinthians','Gal':'Galatians','Eph':'Ephesians',
    'Phil':'Philippians','Col':'Colossians','1Thess':'1 Thessalonians','2Thess':'2 Thessalonians',
    '1Tim':'1 Timothy','2Tim':'2 Timothy','Titus':'Titus','Phlm':'Philemon','Heb':'Hebrews',
    'Jas':'James','1Pet':'1 Peter','2Pet':'2 Peter','1John':'1 John','2John':'2 John',
    '3John':'3 John','Jude':'Jude','Rev':'Revelation'
}
EXTRA_BOOK_NAMES=('Tobit','Judith','Greek Esther','Wisdom of Solomon','Sirach','Baruch',
                  '1 Maccabees','2 Maccabees','1 Esdras','Prayer of Manasseh','Psalm 151',
                  '3 Maccabees','2 Esdras','4 Maccabees','Additions to Daniel')

def normalize_book_name(value):
    return re.sub(r'[^a-z0-9]','',value.casefold())

def parse_passage_reference(value):
    """Parse a flexible Bible reference; return book, chapter, verse, and end."""
    match=re.fullmatch(
        r'\s*(?P<book>.*?)\s*[,;:./-]*\s*(?P<chapter>\d+)'
        r'(?:[\s,:;./]+(?P<verse>\d+))?'
        r'(?:\s*[-–—]\s*(?:(?P<end_chapter>\d+)\s*[:.]\s*)?(?P<end_verse>\d+))?\s*',
        value)
    if not match:raise ValueError('Enter a book and chapter, optionally followed by a verse or range, e.g. “Gen 1 1-5” or “Ps 22-23”.')
    raw_book=match['book'].strip()
    key=normalize_book_name(raw_book)
    if len(key)<2:raise ValueError('Enter at least two letters of the book name.')
    aliases={}
    for book in BOOKS:
        aliases.setdefault(book,set()).update((normalize_book_name(book),normalize_book_name(BOOK_FULL_NAMES[book])))
    aliases['Ps'].add(normalize_book_name('Psalm'))
    aliases['Song'].update(map(normalize_book_name,('Song of Songs','Canticles')))
    aliases['1Sam'].update(map(normalize_book_name,('First Samuel','I Samuel')))
    aliases['2Sam'].update(map(normalize_book_name,('Second Samuel','II Samuel')))
    aliases['1Kgs'].update(map(normalize_book_name,('First Kings','I Kings')))
    aliases['2Kgs'].update(map(normalize_book_name,('Second Kings','II Kings')))
    aliases['1Chr'].update(map(normalize_book_name,('First Chronicles','I Chronicles')))
    aliases['2Chr'].update(map(normalize_book_name,('Second Chronicles','II Chronicles')))
    aliases['1Cor'].update(map(normalize_book_name,('First Corinthians','I Corinthians')))
    aliases['2Cor'].update(map(normalize_book_name,('Second Corinthians','II Corinthians')))
    aliases['John'].add(normalize_book_name('Jn'))
    aliases['Luke'].add(normalize_book_name('Lk'))
    aliases['Mark'].add(normalize_book_name('Mrk'))
    aliases['1John'].add(normalize_book_name('1 Jn'))
    aliases['2John'].add(normalize_book_name('2 Jn'))
    aliases['3John'].add(normalize_book_name('3 Jn'))
    for book in EXTRA_BOOK_NAMES:aliases[book]={normalize_book_name(book)}
    exact={book for book,names in aliases.items() if key in names}
    candidates=exact or {book for book,names in aliases.items() if any(name.startswith(key) for name in names)}
    if not candidates:raise ValueError(f'No Bible book matches “{raw_book}”. Try a longer spelling.')
    if len(candidates)>1:raise ValueError(f'“{raw_book}” could refer to {", ".join(sorted(candidates))}; type more letters.')
    book=candidates.pop()
    chapter=int(match['chapter']);verse_number=int(match['verse']) if match['verse'] else None
    chapter_range=verse_number is None and match['end_chapter'] is None and match['end_verse'] is not None
    if chapter_range:
        end=(int(match['end_verse']),None)
    else:
        end_chapter=int(match['end_chapter']) if match['end_chapter'] else chapter
        end_verse=int(match['end_verse']) if match['end_verse'] else verse_number
        end=(end_chapter,end_verse) if end_verse is not None else None
    start=(chapter,verse_number or 1)
    if chapter<1 or (verse_number is not None and verse_number<1) or (end is not None and (end[0]<1 or (end[1] is not None and end[1]<1))):
        raise ValueError('Chapter and verse numbers must be greater than zero.')
    if end is not None and (end[0],end[1] or 10**9)<start:
        raise ValueError('The passage end must not come before its start.')
    return book,chapter,verse_number,end

INLINE=re.compile(r'\[([^\]]+)]\((https?://[^)]+)\)|\*\*(.+?)\*\*|__(.+?)__|\*(.+?)\*|_(.+?)_|`([^`]+)`|([⁰¹²³⁴⁵⁶⁷⁸⁹]+)|\ue000(\d+)\ue001|\[(\d+)\]|\[([A-Za-z])\]')

def strip_unpaired_asterisks(text):
    kept=set();i=0
    while i<len(text):
        if text[i]!='*':i+=1;continue
        if text.startswith('**',i):
            close=text.find('**',i+2)
            if close>i+2 and not text[i+2].isspace() and not text[close-1].isspace():
                kept.update((i,i+1,close,close+1));i=close+2;continue
            i+=2;continue
        if i+1<len(text) and not text[i+1].isspace():
            close=i+1
            while close<len(text):
                close=text.find('*',close)
                if close<0:break
                if text.startswith('**',close):close+=2;continue
                if close>i+1 and not text[close-1].isspace():
                    kept.update((i,close));i=close+1;break
                close+=1
            else:close=-1
            if close>=0:continue
        i+=1
    return ''.join(ch for index,ch in enumerate(text) if ch!='*' or index in kept)

def inline_markup(text,footnotes=None,ref_counts=None):
    footnotes=footnotes or {};ref_counts=ref_counts if ref_counts is not None else {}
    marker=r'(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\])'
    text=re.sub(r'\*(?='+marker+r')','',text)
    text=re.sub(r'('+marker+r')\*',r'\1',text)
    text=strip_unpaired_asterisks(text)
    def escaped_text(value):
        return html.escape(value).replace('\r\n','\n').replace('\r','\n').replace('\n','<br>')
    digit_map=str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')
    superscript_numbers=set()
    for marker in INLINE.finditer(text):
        if marker.group(8) is not None:
            number=int(marker.group(8).translate(digit_map))
            if number in footnotes:superscript_numbers.add(number)
        elif marker.group(9) is not None:
            number=int(marker.group(9))
            if number in footnotes:superscript_numbers.add(number)
        elif marker.group(11) is not None:
            alias=footnotes.get('letter:'+marker.group(11).lower())
            if alias and len(alias)>3:superscript_numbers.add(alias[3])
    out=[];pos=0;previous_footnote=False;previous_footnote_number=None
    for m in INLINE.finditer(text):
        skip_duplicate_punctuation=False
        gap=text[pos:m.start()]
        out.append(escaped_text(gap))
        if gap:previous_footnote=False;previous_footnote_number=None
        if m.group(1) is not None:
            previous_footnote=False;previous_footnote_number=None
            out.append(f'<a href="{html.escape(m.group(2),quote=True)}" rel="noreferrer">{html.escape(m.group(1))}</a>')
        elif m.group(3) is not None or m.group(4) is not None: previous_footnote=False;previous_footnote_number=None;out.append('<strong>'+html.escape(m.group(3) or m.group(4))+'</strong>')
        elif m.group(5) is not None or m.group(6) is not None: previous_footnote=False;previous_footnote_number=None;out.append('<em>'+html.escape(m.group(5) or m.group(6))+'</em>')
        elif m.group(7) is not None: previous_footnote=False;previous_footnote_number=None;out.append('<code>'+html.escape(m.group(7))+'</code>')
        elif m.group(8) is not None:
            number=int(m.group(8).translate(digit_map))
            if number in footnotes:
                if previous_footnote and not gap:out.append('&nbsp;')
                entry=footnotes[number];target,ref_id=entry[:2];display=entry[2] if len(entry)>2 else number
                ref_key=entry[3] if len(entry)>3 else number
                ref_counts[ref_key]=ref_counts.get(ref_key,0)+1
                out.append(f'<sup><a href="#{target}" id="{ref_id}-{ref_counts[ref_key]}">{display}</a></sup>')
                previous_footnote=True;previous_footnote_number=number
            else: out.append(html.escape(m.group(8)));previous_footnote=False;previous_footnote_number=None
        if m.group(9) is not None:
            number=int(m.group(9))
            if number in footnotes:
                if previous_footnote and not gap:out.append('&nbsp;')
                entry=footnotes[number];target,ref_id=entry[:2];display=entry[2] if len(entry)>2 else number
                ref_key=entry[3] if len(entry)>3 else number
                ref_counts[ref_key]=ref_counts.get(ref_key,0)+1
                out.append(f'<sup><a href="#{target}" id="{ref_id}-{ref_counts[ref_key]}">{display}</a></sup>')
                previous_footnote=True;previous_footnote_number=number
            else: out.append(str(number));previous_footnote=False;previous_footnote_number=None
        if m.group(10) is not None:
            number=int(m.group(10))
            if number in footnotes:
                if number in superscript_numbers or ref_counts.get(number,0)>0:
                    before=gap.rstrip();after=text[m.end():]
                    if before and after and before[-1] in ',;:!? .' and after[0]==before[-1]:
                        skip_duplicate_punctuation=True
                else:
                    if previous_footnote and not gap:out.append('&nbsp;')
                    entry=footnotes[number];target,ref_id=entry[:2];display=entry[2] if len(entry)>2 else number
                    ref_key=entry[3] if len(entry)>3 else number
                    ref_counts[ref_key]=ref_counts.get(ref_key,0)+1
                    out.append(f'<sup><a href="#{target}" id="{ref_id}-{ref_counts[ref_key]}">{display}</a></sup>')
                    previous_footnote=True;previous_footnote_number=number
            else:
                out.append(html.escape(m.group(0)));previous_footnote=False;previous_footnote_number=None
        if m.group(11) is not None:
            entry=footnotes.get('letter:'+m.group(11).lower())
            if entry:
                number=entry[3] if len(entry)>3 else ord(m.group(11).lower())-ord('a')+1
                if previous_footnote and not gap:out.append('&nbsp;')
                ref_counts[number]=ref_counts.get(number,0)+1
                target,ref_id=entry[:2];display=entry[2] if len(entry)>2 else number
                out.append(f'<sup><a href="#{target}" id="{ref_id}-{ref_counts[number]}">{display}</a></sup>')
                previous_footnote=True;previous_footnote_number=number
            else:
                out.append(html.escape(m.group(0)));previous_footnote=False;previous_footnote_number=None
        pos=m.end()+(1 if skip_duplicate_punctuation else 0)
    out.append(escaped_text(text[pos:]));return ''.join(out)

def markdown_html(markdown,prefix='',suffix='',footnotes=None,ref_counts=None):
    footnotes=footnotes or {};ref_counts=ref_counts if ref_counts is not None else {}
    rendered=[];paragraph=[]
    def flush():
        if paragraph:
            rendered.append('<p>'+inline_markup('\n'.join(x.strip() for x in paragraph),footnotes,ref_counts)+'</p>')
            paragraph.clear()
    for raw in markdown.strip().splitlines():
        line=raw.rstrip()
        if not line.strip(): flush();continue
        m=re.match(r'^\s{0,3}(#{1,6})\s+(.+)$',line)
        if m:
            flush();n=len(m.group(1));rendered.append(f'<h{n}>{inline_markup(m.group(2),footnotes,ref_counts)}</h{n}>');continue
        m=re.match(r'^\s*[-*+]\s+(.+)$',line)
        if m: flush();rendered.append('<p class="bullet">•  '+inline_markup(m.group(1),footnotes,ref_counts)+'</p>');continue
        m=re.match(r'^\s*(\d+[.)])\s+(.+)$',line)
        if m: flush();rendered.append('<p>'+html.escape(m.group(1))+'  '+inline_markup(m.group(2),footnotes,ref_counts)+'</p>');continue
        m=re.match(r'^\s*>\s?(.*)$',line)
        if m: flush();rendered.append('<blockquote>'+inline_markup(m.group(1),footnotes,ref_counts)+'</blockquote>');continue
        if re.fullmatch(r'\s*(---+|___+|\*\*\*+)\s*',line): flush();rendered.append('<hr>');continue
        paragraph.append(line)
    flush()
    if rendered and (prefix or suffix):
        def add_edge(block,value,at_start):
            match=re.match(r'(<(?:p|h[1-6]|blockquote)(?:\s[^>]*)?>)(.*)(</(?:p|h[1-6]|blockquote)>)$',block,re.S)
            if not match:return block
            inner=(value+match.group(2)) if at_start else (match.group(2)+value)
            return match.group(1)+inner+match.group(3)
        if prefix:rendered[0]=add_edge(rendered[0],prefix,True)
        if suffix:rendered[-1]=add_edge(rendered[-1],suffix,False)
    return ''.join(rendered)

def clean_note_text(text,remove_bare_marker=False):
    text=(text or '').strip()
    marker=re.compile(r'^(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\])\s*')
    while True:
        match=marker.match(text)
        if not match:break
        text=text[match.end():].lstrip()
    if remove_bare_marker and re.fullmatch(r'(?:\d+[.)]?|[A-Za-z])',text):return ''
    return text.strip()

def render_note(number,term,body,identifier=None,ref_id=None):
    term=clean_note_text(term,remove_bare_marker=True)
    target=f' id="{html.escape(identifier,quote=True)}"' if identifier else ''
    link_id=f' id="{html.escape(ref_id,quote=True)}"' if ref_id else ''
    link=f'<a href="#{html.escape(ref_id,quote=True)}-1"{link_id}>{number}.</a>' if ref_id else f'{number}.'
    heading=f' <strong>{inline_markup(term)}</strong>' if term else ''
    body=clean_note_text(body)
    if not term:
        content=markdown_html(body,prefix=link+' ')
        if not content:content=link
        return f'<div class="footnote"{target}>{content}</div>'
    return f'<div class="footnote"{target}>{link}{heading} {markdown_html(body)}</div>'

def db_open():
    db=translator.db_open(DB)
    db.executescript('''CREATE TABLE IF NOT EXISTS app_units(
      book TEXT NOT NULL, unit INTEGER NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
      verses INTEGER NOT NULL, words INTEGER NOT NULL, boundary_type TEXT NOT NULL,
      boundary_evidence TEXT NOT NULL, boundary_note TEXT NOT NULL, status TEXT NOT NULL,
      PRIMARY KEY(book,unit));
      CREATE TABLE IF NOT EXISTS app_books(
      book TEXT PRIMARY KEY, primary_language TEXT NOT NULL, source_file TEXT NOT NULL,
      updated_at TEXT NOT NULL);''')
    db.commit()
    return db

def corpus_for(book):
    DATA.mkdir(exist_ok=True)
    cache=DATA/'sources'; cache.mkdir(exist_ok=True)
    db=db_open()
    saved=db.execute('SELECT primary_language,source_file FROM app_books WHERE book=?',(book,)).fetchone()
    if saved and Path(saved[1]).is_file():
        path=Path(saved[1])
        units=db.execute('SELECT unit,start,end,verses,words,boundary_type,boundary_evidence,boundary_note,status FROM app_units WHERE book=? ORDER BY unit',(book,)).fetchall()
        if book!='Ps':return units,path,saved[0]
        verses=segmenter.parse_tsv(path)
        rebuilt=segmenter.build_units(verses,{}, {},saved[0],'greek',450,50,psalm_units=True)
        for row in rebuilt:row['book']=book
        expected=[(row['start'],row['end']) for row in rebuilt]
        current=[(row[1],row[2]) for row in units]
        if current==expected:return units,path,saved[0]
        with db:
            db.execute('DELETE FROM app_units WHERE book=?',(book,))
            db.executemany('INSERT INTO app_units VALUES (?,?,?,?,?,?,?,?,?,?)',[
              (book,u['unit'],u['start'],u['end'],u['verses'],u['words'],u['boundary_type'],
               u['boundary_evidence'],u['boundary_note'],u['status']) for u in rebuilt])
            db.execute('UPDATE app_books SET updated_at=? WHERE book=?',(translator.utc(),book))
            db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
              WHERE book=? AND status!='superseded' AND NOT EXISTS (
                SELECT 1 FROM app_units u WHERE u.book=translations.book
                  AND u.start=translations.start_verse AND u.end=translations.end_verse)''',
              ('Replaced by chapter-scoped Psalm translation units.',translator.utc(),book))
        units=[(u['unit'],u['start'],u['end'],u['verses'],u['words'],u['boundary_type'],
                u['boundary_evidence'],u['boundary_note'],u['status']) for u in rebuilt]
        return units,path,saved[0]
    if book in segmenter.OT:
        path=cache/f'{book}.xml'
        if not path.exists(): path.write_bytes(segmenter.fetch('oshb',book))
        verses,breaks,_=segmenter.parse_oshb(path); lang='hebrew'
    else:
        path=cache/f'{book}.xml'
        if not path.exists(): path.write_bytes(segmenter.fetch('sbl',book))
        verses,breaks,_=segmenter.parse_sbl(path); lang='greek'
    if not verses: raise ValueError(f'No original-language text found for {book}.')
    units=segmenter.build_units(verses,breaks,{},lang,'greek',450,50,psalm_units=book=='Ps')
    for row in units: row['book']=book
    tsv=cache/f'{book}.tsv'
    with tsv.open('w',encoding='utf-8',newline='') as f:
        w=csv.writer(f,delimiter='\t'); w.writerow(['ref','text'])
        for (ch,v),text in verses.items(): w.writerow([f'{ch}:{v}',text])
    with db:
        db.execute('DELETE FROM app_units WHERE book=?',(book,))
        db.executemany('INSERT INTO app_units VALUES (?,?,?,?,?,?,?,?,?,?)',[
          (book,u['unit'],u['start'],u['end'],u['verses'],u['words'],u['boundary_type'],
           u['boundary_evidence'],u['boundary_note'],u['status']) for u in units])
        db.execute('INSERT OR REPLACE INTO app_books VALUES (?,?,?,?)',
          (book,lang,str(tsv),translator.utc()))
    return units,tsv,lang

def verse(s):
    m=re.fullmatch(r'(\d+):(\d+)',s.strip())
    if not m: raise ValueError('Enter a passage such as 1:1-1:5.')
    return int(m[1]),int(m[2])

def add_note_marker(text,term,ordinal,fallback=True):
    words=re.findall(r'[^\W_]+',term,flags=re.UNICODE)
    if not words:return text+'\ue000'+str(ordinal)+'\ue001' if fallback else None
    gap=r'(?:[^\w]+\w+){0,4}[^\w]+'
    pattern=r'\b'+re.escape(words[0])+r'\b'+''.join(gap+r'\b'+re.escape(w)+r'\b' for w in words[1:])
    m=re.search(pattern,text,re.IGNORECASE)
    if not m and not fallback:return None
    pos=m.end() if m else len(text)
    while pos<len(text) and text[pos] in '.,;:!?…”’\"\')]}':pos+=1
    return text[:pos]+'\ue000'+str(ordinal)+'\ue001'+text[pos:]

def note_letter(term):
    match=re.fullmatch(r'\s*([A-Za-z])\s*',term or '')
    return match.group(1).lower() if match else None

def group_anchored_notes(notes):
    """Combine identical note text while retaining every source ordinal and anchor."""
    groups=[];by_content={}
    for ordinal,start,end,term,body in notes:
        key=((term or '').strip(),(body or '').strip())
        group=by_content.get(key)
        if group is None:
            group={'ordinal':ordinal,'ordinals':[],'anchors':[],'term':term or '','note':body or ''}
            by_content[key]=group;groups.append(group)
        if ordinal not in group['ordinals']:group['ordinals'].append(ordinal)
        anchor=(start,end)
        if anchor not in group['anchors']:group['anchors'].append(anchor)
    return groups

def marker_ordinal(match,letter_ordinals,digit_map):
    if match.group(1) is not None:return int(match.group(1))
    if match.group(2) is not None:return letter_ordinals.get(match.group(2).lower())
    return int(match.group().translate(digit_map))

def place_note_marker(spans,start,end,term,ordinal):
    note_start,note_end=verse(start),verse(end)
    candidates=[i for i,s in enumerate(spans)
                if verse(s[0])<=note_end and verse(s[1])>=note_start]
    letter=note_letter(term)
    if letter and any(re.search(r'\['+re.escape(letter)+r'\]',spans[i][2],re.IGNORECASE) for i in candidates):
        return
    if letter:term=''
    for target in candidates:
        marked=add_note_marker(spans[target][2],term,ordinal,fallback=False)
        if marked is not None:
            spans[target][2]=marked
            return
    target=next((i for i,s in enumerate(spans)
                 if verse(s[0])<=note_start<=verse(s[1])),candidates[0] if candidates else 0)
    spans[target][2]=add_note_marker(spans[target][2],term,ordinal)

def coalesce_display_spans(spans):
    """Render adjacent chronologically ordered spans with shared verses as one."""
    merged=[]
    for start,end,text in spans:
        if merged:
            prior_start,prior_end,prior_text=merged[-1]
            first,last=verse(start),verse(end)
            if verse(prior_start)<=first<=verse(prior_end):
                joiner='' if not prior_text or not text or prior_text[-1].isspace() or text[0].isspace() else ' '
                merged[-1]=(prior_start,end if last>verse(prior_end) else prior_end,prior_text+joiner+text)
                continue
        merged.append((start,end,text))
    return merged

def selected_units(db,book,ref):
    m=re.fullmatch(r'\s*(\d+:\d+)\s*-\s*(\d+:\d+)\s*',ref)
    if not m: raise ValueError('Enter a passage range such as 1:1-1:5.')
    lo,hi=verse(m[1]),verse(m[2])
    if lo>hi: raise ValueError('Passage end must follow its start.')
    rows=db.execute('SELECT unit,start,end,verses,words,boundary_type,boundary_evidence,boundary_note,status FROM app_units WHERE book=? ORDER BY unit',(book,)).fetchall()
    selected=[r for r in rows if verse(r[1])<=hi and verse(r[2])>=lo]
    if not selected or verse(selected[0][1])>lo or verse(selected[-1][2])<hi:
        raise ValueError('Passage is outside the available source text.')
    return selected

def next_unfinished_unit(db,book):
    return db.execute('''SELECT u.unit,u.start,u.end,u.verses,u.words,u.boundary_type,
        u.boundary_evidence,u.boundary_note,u.status
        FROM app_units u WHERE u.book=? AND NOT EXISTS (
          SELECT 1 FROM translations t WHERE t.book=u.book
            AND t.start_verse=u.start AND t.end_verse=u.end AND t.status='complete')
        ORDER BY u.unit LIMIT 1''',(book,)).fetchone()

def run_units(book,rows,tsv,lang,force=False):
    with tempfile.TemporaryDirectory(prefix='scripture-app-') as temp:
        path=Path(temp)/'selected.csv'
        fields=['book','unit','start','end','verses','words','primary_language','secondary_language','boundary_type','boundary_evidence','boundary_note','status']
        with path.open('w',encoding='utf-8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            for n,r in enumerate(rows,1):
                w.writerow(dict(zip(fields,[book,n,r[1],r[2],r[3],r[4],lang,'',r[5],r[6],r[7],r[8]])))
        args=['--db',str(DB),'--primary-tsv',str(tsv),'--sources',
              'Open Scriptures Hebrew Bible (OSHB/WLC)' if lang=='hebrew' else 'SBL Greek New Testament',
              '--backend','chatgpt-plan','--chatgpt-profile',str(PROFILE),str(path)]
        if force:args.append('--force')
        return translator.main(args,raise_errors=True)

def requery_form(book,start,end,display_ref):
    return f'''<form class="chunk-action" method="post" action="/translation">
<input type="hidden" name="action" value="requery"><input type="hidden" name="book" value="{html.escape(book,quote=True)}">
<input type="hidden" name="unit_start" value="{html.escape(start,quote=True)}"><input type="hidden" name="unit_end" value="{html.escape(end,quote=True)}">
<input type="hidden" name="display_ref" value="{html.escape(display_ref,quote=True)}">
<button type="submit">Invalidate and re-query this chunk</button></form>'''

def raw_text_markup(translation_id,raw,visible=False):
    if not raw:return '',''
    panel_id=f'raw-text-{translation_id}'
    state='true' if visible else 'false'
    label='Hide raw text' if visible else 'Show raw text'
    hidden='' if visible else ' hidden'
    button=f'<button type="button" class="raw-toggle" aria-expanded="{state}" aria-controls="{panel_id}">{label}</button>'
    panel=f'<section class="raw-panel" id="{panel_id}"{hidden}><h3>Raw text received</h3><pre class="raw-translation">{html.escape(raw)}</pre></section>'
    return button,panel

def page(book='Gen',ref='',message=''):
    esc=html.escape
    profile=ChatGPTPlan(PROFILE).profile
    auth=(f'<p>Connected to {esc(profile.get("email") or "ChatGPT")} · using your ChatGPT plan.</p>' if profile else
          '<button name="action" value="signin" formnovalidate>Continue with ChatGPT</button>')
    content=f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Scripture Translation</title><style>
body{{font:17px/1.55 system-ui,sans-serif;max-width:850px;margin:36px auto;padding:0 18px;background:#f7f6f0;color:#242820}}
h1{{color:#294737}}form,.card{{background:white;border:1px solid #dddccf;border-radius:14px;padding:18px;margin:16px 0}}.chunk-header{{display:flex;align-items:center;justify-content:space-between;gap:12px}}.chunk-header h2{{margin:0}}.chunk-actions{{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}}.chunk-action{{padding:0;margin:0;border:0;background:transparent;flex:0 0 auto}}.chunk-action button,.raw-toggle{{font-size:.8em;padding:6px 10px}}.raw-panel h3{{font-size:1em;margin:.8em 0 .35em}}.raw-panel[hidden]{{display:none}}
label{{display:block;margin:8px 0}}input,select,button{{font:inherit;padding:9px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white;cursor:pointer}}.muted{{color:#666;font-size:.9em}}.verse-ref{{color:#294737;font-size:.8em;font-weight:700;margin-right:.45em;vertical-align:super}}.verse-row p{{margin:0 0 8px}}.notes-title{{border-top:1px solid #dddccf;padding-top:12px}}.footnotes{{padding-left:0}}.footnote{{padding:4px 0}}.footnote p{{margin:.15em 0}}.footnote:target{{background:#f2f5ef}}blockquote{{border-left:3px solid #91a988;padding-left:12px;color:#666;margin-left:8px}}code{{font-family:monospace;background:#eee;padding:1px 4px}}
.raw-translation{{white-space:pre-wrap;overflow-wrap:anywhere;max-height:32em;overflow:auto;padding:12px;background:#f7f6f0;border-radius:8px;font: .88em/1.45 ui-monospace,monospace}}
</style><h1>Scripture Translation</h1><p class="muted">Sign in with ChatGPT to use your plan. Complete original-language translation units are kept intact.</p>
<p><a href="/">Reader</a></p>
<form id="translation-form" method="post" action="/translation">{auth}
<label>Passage reference <input name="ref" value="{esc(ref)}" placeholder="Gen 1 1-5 · Ps 22-23 · Phil 4:1-5:1 · Jn next" required></label>
<button name="action" value="translate">Get Translations</button></form>
<div id="translation-results" aria-live="polite">{message}</div>
<script>
const results=document.getElementById('translation-results');
function showWaiting(button){{
  if(button){{button.textContent='Waiting for results...';button.disabled=true;}}
  results.querySelectorAll('.waiting-status').forEach(status=>status.remove());
  results.querySelectorAll('.card').forEach(card=>card.hidden=true);
  const status=document.createElement('p');
  status.className='muted waiting-status';status.setAttribute('role','status');
  status.textContent='Waiting for results...';results.append(status);
}}
document.getElementById('translation-form').addEventListener('submit',event=>{{
  const button=event.submitter;
  if(!button||button.name!=='action'||button.value!=='translate')return;
  showWaiting(button);
}});
document.querySelectorAll('.chunk-action').forEach(form=>form.addEventListener('submit',event=>showWaiting(event.submitter)));
document.querySelectorAll('.raw-toggle').forEach(button=>button.addEventListener('click',()=>{{
  const panel=document.getElementById(button.getAttribute('aria-controls'));
  const open=panel.hidden;
  panel.hidden=!open;
  button.setAttribute('aria-expanded',String(open));
  button.textContent=open?'Hide raw text':'Show raw text';
}}));
</script>'''
    return content

def reader_page(book='Gen',chapter=1,initial_verse=None,reference_value=None):
    units,tsv,lang=corpus_for(book)
    refs=[]
    with tsv.open(encoding='utf-8',newline='') as f:
        for row in csv.DictReader(f,delimiter='\t'):
            refs.append(verse(row['ref']))
    chapters=sorted({r[0] for r in refs})
    if chapter not in chapters:raise ValueError(f'{book} has no chapter {chapter}.')
    db=db_open();segments=[];notes=[];covered=[]
    latest=db.execute('''SELECT MAX(id),start_verse,end_verse FROM translations
        WHERE book=? AND status='complete' GROUP BY start_verse,end_verse ORDER BY start_verse''',(book,)).fetchall()
    lo,hi=(chapter,1),(chapter,10**6)
    chapter_units=[]
    for tid,start,end in latest:
        if verse(start)>hi or verse(end)<lo:continue
        spans=coalesce_display_spans(db.execute('SELECT start_verse,end_verse,translated_text FROM spans WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall())
        unit_notes=db.execute('SELECT ordinal,start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall()
        selected_rows=[n for n in unit_notes if verse(n[1])<=hi and verse(n[2])>=lo]
        selected_notes=group_anchored_notes(selected_rows)
        chapter_units.append((tid,spans,selected_notes))
    # Find each note's first marker in the text before assigning chapter-wide
    # display numbers. Database ordinals are local to a unit and may not follow
    # the order in which the terms appear in the translation.
    chapter_note_records=[(min(verse(start) for start,_ in n['anchors']),unit_index,tid,n)
                          for unit_index,(tid,_,selected) in enumerate(chapter_units)
                          for n in selected]
    prepared_units=[];marker_positions={}
    marker_pattern=re.compile(r'\ue000(\d+)\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[([A-Za-z])\]')
    digit_map=str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')
    for unit_index,(tid,spans,selected_notes) in enumerate(chapter_units):
        ordinal_groups={ordinal:n['ordinal'] for n in selected_notes for ordinal in n['ordinals']}
        letter_ordinals={letter:n['ordinal'] for n in selected_notes if (letter:=note_letter(n['term']))}
        explicit=set()
        for s in spans:
            explicit.update(ordinal_groups.get(number,number) for m in marker_pattern.finditer(s[2])
                            if (number:=marker_ordinal(m,letter_ordinals,digit_map)) is not None)
        display_spans=[list(s) for s in spans]
        for n in selected_notes:
            if n['ordinal'] in explicit:continue
            for start,end in n['anchors']:
                place_note_marker(display_spans,start,end,n['term'],n['ordinal'])
        for n in selected_notes:
            for span_index,s in enumerate(display_spans):
                marker=next((m for m in marker_pattern.finditer(s[2])
                             if ordinal_groups.get(marker_ordinal(m,letter_ordinals,digit_map),marker_ordinal(m,letter_ordinals,digit_map))==n['ordinal']),None)
                if marker:
                    marker_positions[(tid,n['ordinal'])]=(verse(s[0]),unit_index,span_index,marker.start())
                    break
        prepared_units.append((tid,spans,selected_notes,display_spans))
    chapter_notes=sorted(chapter_note_records,key=lambda item:marker_positions.get(
        (item[2],item[3]['ordinal']),(item[0],item[1],10**9,item[3]['ordinal'])))
    display_numbers={}
    for i,(_,_,tid,n) in enumerate(chapter_notes,1):
        for ordinal in n['ordinals']:display_numbers[(tid,ordinal)]=i
    for tid,spans,selected_notes,display_spans in prepared_units:
        footnote_map={}
        for n in selected_notes:
            ordinal=n['ordinal']
            entry=(f'reader-note-{tid}-{ordinal}',f'reader-note-ref-{tid}-{ordinal}',display_numbers[(tid,ordinal)],ordinal)
            for source_ordinal in n['ordinals']:footnote_map[source_ordinal]=entry
            if letter:=note_letter(n['term']):footnote_map[f'letter:{letter}']=entry
        counts={}
        for s in display_spans:
            if verse(s[0])<=hi and verse(s[1])>=lo:
                address=verse(s[0]);label=str(address[1]) if address[0]==chapter else f'{address[0]}:{address[1]}'
                verse_key=f'{address[0]}:{address[1]}'
                segments.append((address,f'<div class="verse-row" data-verse="{verse_key}" data-end-verse="{s[1]}">{markdown_html(s[2],prefix=f"<sup class=\"verse-ref\">{label}</sup> ",footnotes=footnote_map,ref_counts=counts)}</div>'))
                a,b=verse(s[0]),verse(s[1])
                if a[0]==b[0]==chapter:covered.extend(range(a[1],b[1]+1))
    for (anchor,_,tid,n) in chapter_notes:
        ordinal=n['ordinal'];num=display_numbers[(tid,ordinal)]
        target=f'reader-note-{tid}-{ordinal}';refid=f'reader-note-ref-{tid}-{ordinal}'
        notes.append(render_note(num,n['term'],n['note'],target,refid).replace('class="footnote"',f'class="footnote" data-verse="{anchor[0]}:{anchor[1]}"',1))
    missing=sorted({v for ch,v in refs if ch==chapter and v not in covered})
    for v in missing:
        label=html.escape(str(v))
        segments.append(((chapter,v),f'<div class="verse-row unavailable" data-verse="{chapter}:{v}" data-end-verse="{chapter}:{v}"><sup class="verse-ref">{label}</sup> <span class="muted">Translation not available yet.</span></div>'))
    segments.sort(key=lambda item:item[0])
    if book=='Ps' and chapter==119:
        alphabet=(('א','Aleph'),('ב','Bet'),('ג','Gimel'),('ד','Dalet'),('ה','He'),('ו','Vav'),
                  ('ז','Zayin'),('ח','Het'),('ט','Tet'),('י','Yod'),('כ','Kaf'),('ל','Lamed'),
                  ('מ','Mem'),('נ','Nun'),('ס','Samekh'),('ע','Ayin'),('פ','Pe'),('צ','Tsadi'),
                  ('ק','Qof'),('ר','Resh'),('ש','Shin'),('ת','Tav'))
        stanza_headers={1+8*i:(letter,name) for i,(letter,name) in enumerate(alphabet)}
        separated=[]
        for address,content in segments:
            if address[0]==119 and address[1] in stanza_headers:
                letter,name=stanza_headers[address[1]]
                separated.append((address,f'<h2 class="psalm-stanza"><span lang="he" dir="rtl">{letter}</span><span>{name}</span></h2>'))
            separated.append((address,content))
        segments=separated
    prev=f'<a href="/reader?book={urllib.parse.quote(book)}&chapter={chapter-1}">← Previous</a>' if chapter-1 in chapters else '<span class="nav-placeholder" aria-disabled="true">← Previous</span>'
    nxt=f'<a href="/reader?book={urllib.parse.quote(book)}&chapter={chapter+1}">Next →</a>' if chapter+1 in chapters else '<span class="nav-placeholder" aria-disabled="true">Next →</span>'
    reference_value=reference_value or f'{book} {chapter}'
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(book)} {chapter} · Reader</title><style>
body{{font:18px/1.65 system-ui,sans-serif;max-width:1200px;margin:24px auto;padding:0 18px;height:calc(100vh - 48px);height:calc(100dvh - 48px);display:flex;flex-direction:column;overflow:hidden;background:#f7f6f0;color:#242820}}
h1,h2,h3{{color:#294737}}.bar,.nav{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
form,.panel{{background:#fff;border:1px solid #dddccf;border-radius:14px;padding:16px}}select,button{{font:inherit;padding:8px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white}}.reader-header{{flex:0 0 auto;gap:8px}}.reader-header h1{{font-size:2em;line-height:1.15;margin:0}}.reader-header>a{{font-size:.86em;white-space:nowrap}}
.reader-navigation{{display:grid;flex:0 0 auto;grid-template-columns:auto minmax(0,24ch) auto;justify-content:space-between;align-items:center;gap:8px;margin-top:8px;padding:0;border:0;border-radius:0;background:transparent}}
.reader-navigation a,.reader-navigation .nav-placeholder{{font-size:.84em;white-space:nowrap;text-decoration:none}}.reader-navigation .nav-placeholder{{opacity:.38;cursor:default}}
.reader-reference-entry{{display:flex;align-items:center;gap:4px;min-width:0;width:100%}}
.reader-navigation input{{flex:1;width:0;min-width:0;padding:5px 8px;font-size:.84em;background:#fff}}.reader-navigation button{{flex:0 0 auto;padding:5px 9px;font-size:.84em}}
.reader-grid{{display:grid;flex:1 1 auto;min-height:0;height:auto;grid-template-columns:minmax(0,1.7fr) minmax(280px,1fr);grid-template-rows:minmax(0,1fr);gap:18px;margin-top:10px;align-items:stretch;overflow:hidden}}
.panel{{min-width:0;min-height:0;overflow:auto;overscroll-behavior:contain}}.verse-row{{scroll-margin-top:8px}}.verse-row p{{display:inline;margin:0}}.verse-row p+p{{display:block;margin-top:.35em}}.verse-ref{{color:#294737;font-size:.7em;font-weight:700;vertical-align:super;margin-right:.35em}}
.psalm-stanza{{display:flex;align-items:baseline;gap:.65em;margin:1rem 0 .35rem;padding:.35rem .55rem;border-block:1px solid #dddccf;background:#f7f6f0;color:#294737;font-size:1em;line-height:1.3}}.psalm-stanza span[lang="he"]{{font-size:1.3em;font-weight:700}}
.reader-notes{{scroll-behavior:smooth}}.footnote{{padding:8px 0;border-bottom:1px solid #eee;scroll-margin-top:8px;font-size:.88em;line-height:1.5}}.footnote p{{margin:.2em 0}}.footnote:target{{background:#f2f5ef}}
@media (orientation:portrait){{body{{font-size:17px;margin:12px auto;height:calc(100vh - 24px);height:calc(100dvh - 24px)}}.reader-navigation{{gap:5px}}.reader-navigation a,.reader-navigation .nav-placeholder{{font-size:.74em}}.reader-navigation input{{font-size:.78em;padding:5px}}.reader-navigation button{{font-size:.78em;padding:5px 7px}}.reader-grid{{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) minmax(0,.8fr);gap:10px}}}}
</style><header class="bar reader-header"><h1>{html.escape(book)} {chapter}</h1><a href="/translation">Translation service</a></header>
<form class="nav reader-navigation" method="get" action="/reader">{prev}<div class="reader-reference-entry"><input type="text" name="ref" aria-label="Passage reference" value="{html.escape(reference_value,quote=True)}" placeholder="Gen 1 1-5 · Ps 22-23 · Phil 4:1-5:1" required><button type="submit">Go</button></div>{nxt}</form>
<main class="reader-grid"><section class="panel" aria-label="Chapter text">{''.join(item[1] for item in segments) or '<p>No translation is available yet.</p>'}</section>
<aside class="panel reader-notes" aria-label="Notes">{''.join(notes) or '<p>No notes for this chapter.</p>'}</aside></main>
<script>
(()=>{{
 const reading=document.querySelector('[aria-label="Chapter text"]');
 const notePane=document.querySelector('.reader-notes');
 const verses=[...reading.querySelectorAll('.verse-row[data-verse]')];
 const noteList=[...notePane.querySelectorAll('.footnote[data-verse]')];
 const initialVerse={initial_verse if initial_verse is not None else 'null'};
 let current=null,frame=0;
 function syncNotes(){{
   frame=0;if(!verses.length||!noteList.length)return;
   const top=reading.getBoundingClientRect().top+reading.clientTop;
   const row=verses.find(item=>item.getBoundingClientRect().bottom>top+1)||verses[verses.length-1];
   const [chapterNo,verseNo]=row.dataset.verse.split(':').map(Number);
   let target=noteList.find(item=>{{const [c,v]=item.dataset.verse.split(':').map(Number);return c===chapterNo&&v>=verseNo;}});
   if(!target){{for(const item of noteList){{const [c,v]=item.dataset.verse.split(':').map(Number);if(c===chapterNo&&v<=verseNo)target=item;}}}}
   if(target&&target!==current){{current=target;notePane.scrollTop+=target.getBoundingClientRect().top-(notePane.getBoundingClientRect().top+notePane.clientTop);}}
 }}
 reading.addEventListener('scroll',()=>{{if(!frame)frame=requestAnimationFrame(syncNotes);}},{{passive:true}});
 window.addEventListener('resize',syncNotes,{{passive:true}});
 if(initialVerse!==null){{const row=verses.find(item=>{{const [c,v]=item.dataset.verse.split(':').map(Number);const [ec,ev]=(item.dataset.endVerse||item.dataset.verse).split(':').map(Number);return (c<{chapter}||(c==={chapter}&&v<=initialVerse))&&(ec>{chapter}||(ec==={chapter}&&ev>=initialVerse));}});if(row)reading.scrollTop+=row.getBoundingClientRect().top-(reading.getBoundingClientRect().top+reading.clientTop);}}
 syncNotes();
}})();
</script>'''

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed=urllib.parse.urlsplit(self.path)
        if parsed.path in ('/','/reader'):
            query=urllib.parse.parse_qs(parsed.query);book=query.get('book',['Gen'])[0]
            try:
                reference=query.get('ref',[''])[0].strip()
                if reference:
                    book,chapter,initial_verse,_=parse_passage_reference(reference)
                else:
                    chapter=int(query.get('chapter',['1'])[0]);initial_verse=None
                if book not in BOOKS:
                    db=db_open()
                    registered=db.execute('SELECT 1 FROM app_books WHERE book=?',(book,)).fetchone()
                    if not registered:
                        raise ValueError(f'{book} is recognized, but original-language text has not been configured for this reader yet.')
                body=reader_page(book,chapter,initial_verse,reference or None)
            except Exception as e:
                body=page(book,message=f'<p class="card">{html.escape(str(e))}</p>')
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body.encode());return
        if parsed.path=='/translation':
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(page().encode());return
        self.send_error(404)
    def do_POST(self):
        form=urllib.parse.parse_qs(self.rfile.read(int(self.headers.get('Content-Length','0'))).decode())
        ref=form.get('ref',[''])[0].strip();book=form.get('book',['Gen'])[0]
        try:
            if form.get('action',['translate'])[0]=='signin':
                ChatGPTPlan(PROFILE).sign_in()
                msg='Signed in with ChatGPT. You can now request translations.'
                body=page(book,ref,f'<p class="card">{html.escape(msg)}</p>').encode()
                self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
            if not ChatGPTPlan(PROFILE).profile: raise ValueError('Sign in with ChatGPT before requesting translations.')
            action=form.get('action',['translate'])[0]
            if action=='requery':
                book=form.get('book',[''])[0]
                if book not in BOOKS:raise ValueError('Choose a supported canonical book for re-query.')
                unit_start=form.get('unit_start',[''])[0];unit_end=form.get('unit_end',[''])[0]
                start,end=verse(unit_start),verse(unit_end)
                if start>end:raise ValueError('Invalid translation unit range.')
                ref=form.get('display_ref',[''])[0]
                units,tsv,lang=corpus_for(book);db=db_open()
                selected_ref=f'{unit_start}-{unit_end}'
                rows=selected_units(db,book,selected_ref)
                if len(rows)!=1 or rows[0][1]!=unit_start or rows[0][2]!=unit_end:
                    raise ValueError('The requested chunk no longer matches one complete translation unit.')
                with db:
                    db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
                        WHERE book=? AND start_verse=? AND end_verse=? AND status='complete' ''',
                        ('Invalidated for re-query.',translator.utc(),book,unit_start,unit_end))
                run_units(book,rows,tsv,lang,force=True)
            else:
                next_match=re.fullmatch(r'(.+?)\s+next\s*',ref,re.IGNORECASE)
                if next_match:
                    book,_,_,_=parse_passage_reference(next_match.group(1)+' 1')
                    corpus_for(book)
                    db=db_open()
                    unit=next_unfinished_unit(db,book)
                    if not unit:raise ValueError(f'All translation units for {book} are complete.')
                    ref=f'{book} {unit[1]}-{unit[2]}'
                book,chapter,start_verse,end=parse_passage_reference(ref)
                if book not in BOOKS:raise ValueError(f'{book} is recognized, but this translation service currently supports only its configured canonical books.')
                units,tsv,lang=corpus_for(book)
                chapter_verses={}
                with tsv.open(encoding='utf-8',newline='') as source:
                    for row in csv.DictReader(source,delimiter='\t'):
                        address=verse(row['ref']);chapter_verses.setdefault(address[0],[]).append(address[1])
                if start_verse is None:
                    if chapter not in chapter_verses:raise ValueError(f'{book} has no chapter {chapter}.')
                    start=(chapter,min(chapter_verses[chapter]))
                    if end is None:end=(chapter,max(chapter_verses[chapter]))
                    elif end[1] is None:
                        if end[0] not in chapter_verses:raise ValueError(f'{book} has no chapter {end[0]}.')
                        end=(end[0],max(chapter_verses[end[0]]))
                else:
                    start=(chapter,start_verse)
                    if end is None:end=start
                    elif end[1] is None:
                        if end[0] not in chapter_verses:raise ValueError(f'{book} has no chapter {end[0]}.')
                        end=(end[0],max(chapter_verses[end[0]]))
                if end[0] not in chapter_verses or end[1] not in chapter_verses[end[0]]:
                    raise ValueError(f'{book} has no verse {end[0]}:{end[1]}.')
                selected_ref=f'{start[0]}:{start[1]}-{end[0]}:{end[1]}'
                db=db_open();rows=selected_units(db,book,selected_ref)
                run_units(book,rows,tsv,lang)
            cards=[]
            for r in rows:
                rec=db.execute('SELECT id,raw_translation,status FROM translations WHERE book=? AND start_verse=? AND end_verse=? AND status=? ORDER BY id DESC LIMIT 1',(book,r[1],r[2],'complete')).fetchone()
                if not rec:
                    problem=db.execute('SELECT id,status,error,raw_translation FROM translations WHERE book=? AND start_verse=? AND end_verse=? ORDER BY id DESC LIMIT 1',(book,r[1],r[2])).fetchone()
                    detail=(problem[2] if problem and problem[2] else (problem[1] if problem else 'not translated'))
                    chapter=verse(r[1])[0]
                    action=requery_form(book,r[1],r[2],ref)
                    raw_button,raw_panel=raw_text_markup(problem[0],problem[3],visible=True) if problem and problem[3] else ('','')
                    cards.append(f'<article class="card"><header class="chunk-header"><h2>{html.escape(book)} {chapter}</h2><div class="chunk-actions">{raw_button}{action}</div></header><p>Translation unavailable: {html.escape(detail)}</p>{raw_panel}</article>')
                    continue
                tid,raw,status=rec
                spans=coalesce_display_spans(db.execute('SELECT start_verse,end_verse,translated_text FROM spans WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall())
                note_rows=db.execute('SELECT start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall()
                notes=group_anchored_notes((i,*n) for i,n in enumerate(note_rows,1))
                digit_map=str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')
                ordinal_groups={ordinal:n['ordinal'] for n in notes for ordinal in n['ordinals']}
                letter_ordinals={letter:n['ordinal'] for n in notes if (letter:=note_letter(n['term']))}
                footnotes={}
                for display,n in enumerate(notes,1):
                    ordinal=n['ordinal']
                    entry=(f'footnote-{tid}-{ordinal}',f'footnote-ref-{tid}-{ordinal}',display,ordinal)
                    for source_ordinal in n['ordinals']:footnotes[source_ordinal]=entry
                    if letter:=note_letter(n['term']):footnotes[f'letter:{letter}']=entry
                explicit=set()
                for s in spans:
                    explicit.update(ordinal_groups.get(int(m.group(0).translate(digit_map)),int(m.group(0).translate(digit_map)))
                                    for m in re.finditer(r'[⁰¹²³⁴⁵⁶⁷⁸⁹]+',s[2]))
                    explicit.update(letter_ordinals[m.group(1).lower()] for m in re.finditer(r'\[([A-Za-z])\]',s[2])
                                    if m.group(1).lower() in letter_ordinals)
                display_spans=[list(s) for s in spans]
                for n in notes:
                    if n['ordinal'] in explicit:continue
                    for start,end in n['anchors']:
                        place_note_marker(display_spans,start,end,n['term'],n['ordinal'])
                ref_counts={}
                verse_parts=[]
                for i,s in enumerate(display_spans):
                    label=s[0].split(':',1)[1] if verse(s[0])[0]==verse(r[1])[0] else s[0]
                    verse_parts.append(f'<div class="verse-row">{markdown_html(s[2],prefix=f"<sup class=\"verse-ref\">{html.escape(label)}</sup> ",footnotes=footnotes,ref_counts=ref_counts)}</div>')
                note_items=''.join(render_note(i+1,n['term'],n['note'],f'footnote-{tid}-{n["ordinal"]}',f'footnote-ref-{tid}-{n["ordinal"]}') for i,n in enumerate(notes))
                chapter=verse(r[1])[0]
                action=requery_form(book,r[1],r[2],ref)
                raw_button,raw_panel=raw_text_markup(tid,raw)
                cards.append(f'<article class="card"><header class="chunk-header"><h2>{html.escape(book)} {chapter}</h2><div class="chunk-actions">{raw_button}{action}</div></header>{raw_panel}{"".join(verse_parts)}{("<h3 class=\"notes-title\">Notes</h3><div class=\"footnotes\">"+note_items+"</div>") if notes else ""}</article>')
            msg=''.join(cards)
        except Exception as e:
            msg=f'<p class="card">{html.escape(str(e))}</p>'
        body=page(book,ref,msg).encode()
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body)
    def log_message(self,*args): pass

if __name__=='__main__':
    print('Open http://127.0.0.1:8765')
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()
