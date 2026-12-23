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

# Render-only notices for verses absent from the original-language source
# editions used by this app. These are never written to the translation DB.
SOURCE_OMITTED_VERSES={
    'Matt':{17:(21,),18:(11,),23:(14,)},
    'Mark':{7:(16,),9:(44,46),11:(26,),15:(28,)},
    'Luke':{17:(36,),23:(17,)},
    'John':{5:(4,)},
    'Acts':{8:(37,),15:(34,),24:(7,),28:(29,)},
    'Rom':{16:(24,)},
}

def normalize_book_name(value):
    return re.sub(r'[^a-z0-9]','',value.casefold())

def is_configured_omission(book,address):
    chapter,number=address
    return number in SOURCE_OMITTED_VERSES.get(book,{}).get(chapter,())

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
    superscripts='⁰¹²³⁴⁵⁶⁷⁸⁹'
    def marker_ends(index):
        return (text[index]=='\ue001' or text[index] in superscripts or text[index]==']'
                and re.search(r'\[(?:\d+|[A-Za-z])\]$',text[:index+1]) is not None)
    def has_emphasis_content(start,end):
        content=text[start:end]
        content=re.sub(r'\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\]','',content)
        return bool(content.strip())
    kept=set();i=0
    while i<len(text):
        if text[i]!='*':i+=1;continue
        if text.startswith('**',i):
            close=text.find('**',i+2)
            if (close>i+2 and not text[i+2].isspace() and not text[close-1].isspace()
                    and has_emphasis_content(i+2,close)):
                kept.update((i,i+1,close,close+1));i=close+2;continue
            i+=2;continue
        if i+1<len(text) and not text[i+1].isspace():
            close=i+1
            while close<len(text):
                close=text.find('*',close)
                if close<0:break
                if text.startswith('**',close):close+=2;continue
                if (close>i+1 and (not text[close-1].isspace() or marker_ends(close-1))
                        and has_emphasis_content(i+1,close)):
                    kept.update((i,close));i=close+1;break
                close+=1
            else:close=-1
            if close>=0:continue
        i+=1
    return ''.join(ch for index,ch in enumerate(text) if ch!='*' or index in kept)

def emphasis_text_map(value):
    """Return visible, normalized text and offsets into the original markup."""
    visible=[];offsets=[];i=0
    while i<len(value):
        marker=re.match(r'\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\]',value[i:])
        if marker:
            i+=len(marker.group());continue
        if value[i] in '*_`#':
            i+=1;continue
        visible.append(value[i]);offsets.append(i);i+=1
    normalized=[];mapping=[];space=False
    for char,offset in zip(visible,offsets):
        if char.isspace():
            if normalized and not space:
                normalized.append(' ');mapping.append(offset);space=True
        else:
            folded=char.casefold()
            normalized.extend(folded);mapping.extend([offset]*len(folded));space=False
    if normalized and normalized[-1]==' ':normalized.pop();mapping.pop()
    return ''.join(normalized),mapping

def restore_note_emphasis(raw,notes):
    """Restore italics from the raw notes section into indexed note fields."""
    heading=re.search(r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__)?Notes(?:\*\*|__)?[ \t]*$',raw or '')
    if not heading or not notes:return
    fields=[]
    for note in notes:
        fields.append((str(note['ordinal']),str(note['ordinal']),note['term']))
        fields.append((str(note['ordinal']),str(note['ordinal']),note['note']))
    source=strip_unpaired_asterisks(raw[heading.end():])
    emphasis=re.compile(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)',re.S)
    restored=[list(field) for field in fields]
    cursors=[0]*len(restored)
    for match in emphasis.finditer(source):
        needle,_=emphasis_text_map(match.group(1))
        if not needle:continue
        for index,field in enumerate(restored):
            visible,mapping=emphasis_text_map(field[2])
            start=visible.find(needle,cursors[index])
            if start<0:continue
            end=start+len(needle)
            if end>len(mapping):continue
            first,last=mapping[start],mapping[end-1]+1
            if '*' in field[2][first:last]:
                cursors[index]=end;break
            field[2]=field[2][:first]+'*'+field[2][first:last]+'*'+field[2][last:]
            cursors[index]=end
            break
    restored=[tuple(field) for field in restored]
    for index,note in enumerate(notes):
        note['term']=restored[index*2][2]
        note['note']=restored[index*2+1][2]

def inline_markup(text,footnotes=None,ref_counts=None,allow_bold=True,allow_italic=True):
    footnotes=footnotes or {};ref_counts=ref_counts if ref_counts is not None else {}
    text=strip_unpaired_asterisks(text)
    def escaped_text(value):
        return html.escape(value).replace('\r\n','\n').replace('\r','\n').replace('\n','<br>')
    def escaped_gap(value,attach_marker=False):
        if attach_marker:
            match=re.search(r'[ \t]+$',value)
            if match:return escaped_text(value[:match.start()])+'&nbsp;'
        return escaped_text(value)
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
        if m.group(8) is not None:attach_marker=int(m.group(8).translate(digit_map)) in footnotes
        elif m.group(9) is not None:attach_marker=int(m.group(9)) in footnotes
        elif m.group(10) is not None:attach_marker=int(m.group(10)) in footnotes
        elif m.group(11) is not None:attach_marker='letter:'+m.group(11).lower() in footnotes
        else:attach_marker=False
        out.append(escaped_gap(gap,attach_marker))
        if gap:previous_footnote=False;previous_footnote_number=None
        if m.group(1) is not None:
            previous_footnote=False;previous_footnote_number=None
            out.append(f'<a href="{html.escape(m.group(2),quote=True)}" rel="noreferrer">{html.escape(m.group(1))}</a>')
        elif m.group(3) is not None or m.group(4) is not None:
            previous_footnote=False;previous_footnote_number=None
            content=inline_markup(m.group(3) or m.group(4),footnotes,ref_counts,allow_bold,allow_italic)
            out.append('<strong>'+content+'</strong>' if allow_bold else content)
        elif m.group(5) is not None or m.group(6) is not None:
            previous_footnote=False;previous_footnote_number=None
            content=inline_markup(m.group(5) or m.group(6),footnotes,ref_counts,allow_bold,allow_italic)
            out.append('<em>'+content+'</em>' if allow_italic else content)
        elif m.group(7) is not None: previous_footnote=False;previous_footnote_number=None;out.append('<code>'+html.escape(m.group(7))+'</code>')
        elif m.group(8) is not None:
            number=int(m.group(8).translate(digit_map))
            if number in footnotes:
                if previous_footnote and not gap:out.append('&nbsp;')
                entry=footnotes[number];target,ref_id=entry[:2];display=entry[2] if len(entry)>2 else number
                ref_key=entry[3] if len(entry)>3 else number
                ref_counts[ref_key]=ref_counts.get(ref_key,0)+1
                out.append(f'&#8288;<sup class="footnote-ref"><a href="#{target}" id="{ref_id}-{ref_counts[ref_key]}">{display}</a></sup>')
                previous_footnote=True;previous_footnote_number=number
            else: out.append(html.escape(m.group(8)));previous_footnote=False;previous_footnote_number=None
        if m.group(9) is not None:
            number=int(m.group(9))
            if number in footnotes:
                if previous_footnote and not gap:out.append('&nbsp;')
                entry=footnotes[number];target,ref_id=entry[:2];display=entry[2] if len(entry)>2 else number
                ref_key=entry[3] if len(entry)>3 else number
                ref_counts[ref_key]=ref_counts.get(ref_key,0)+1
                out.append(f'&#8288;<sup class="footnote-ref"><a href="#{target}" id="{ref_id}-{ref_counts[ref_key]}">{display}</a></sup>')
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
                    out.append(f'&#8288;<sup class="footnote-ref"><a href="#{target}" id="{ref_id}-{ref_counts[ref_key]}">{display}</a></sup>')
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
                out.append(f'&#8288;<sup class="footnote-ref"><a href="#{target}" id="{ref_id}-{ref_counts[number]}">{display}</a></sup>')
                previous_footnote=True;previous_footnote_number=number
            else:
                out.append(html.escape(m.group(0)));previous_footnote=False;previous_footnote_number=None
        pos=m.end()+(1 if skip_duplicate_punctuation else 0)
    out.append(escaped_text(text[pos:]));return ''.join(out)

def markdown_html(markdown,prefix='',suffix='',footnotes=None,ref_counts=None,allow_bold=True,allow_italic=True):
    footnotes=footnotes or {};ref_counts=ref_counts if ref_counts is not None else {}
    rendered=[];paragraph=[]
    def flush():
        if paragraph:
            rendered.append('<p>'+inline_markup('\n'.join(x.strip() for x in paragraph),footnotes,ref_counts,allow_bold,allow_italic)+'</p>')
            paragraph.clear()
    for raw in markdown.strip().splitlines():
        line=raw.rstrip()
        if not line.strip(): flush();continue
        m=re.match(r'^\s{0,3}(#{1,6})\s+(.+)$',line)
        if m:
            flush();n=len(m.group(1));rendered.append(f'<h{n}>{inline_markup(m.group(2),footnotes,ref_counts,allow_bold,allow_italic)}</h{n}>');continue
        m=re.match(r'^\s*[-*+]\s+(.+)$',line)
        if m: flush();rendered.append('<p class="bullet">•  '+inline_markup(m.group(1),footnotes,ref_counts,allow_bold,allow_italic)+'</p>');continue
        m=re.match(r'^\s*(\d+[.)])\s+(.+)$',line)
        if m: flush();rendered.append('<p>'+html.escape(m.group(1))+'  '+inline_markup(m.group(2),footnotes,ref_counts,allow_bold,allow_italic)+'</p>');continue
        m=re.match(r'^\s*>\s?(.*)$',line)
        if m: flush();rendered.append('<blockquote>'+inline_markup(m.group(1),footnotes,ref_counts,allow_bold,allow_italic)+'</blockquote>');continue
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
    if remove_bare_marker and re.fullmatch(r'(?:\d+[.)]?|[A-Za-z]|[*†‡§¶])',text):return ''
    return text.strip()

def render_note(number,term,body,identifier=None,ref_id=None):
    term=clean_note_text(term,remove_bare_marker=True)
    target=f' id="{html.escape(identifier,quote=True)}"' if identifier else ''
    link_id=f' id="{html.escape(ref_id,quote=True)}"' if ref_id else ''
    link=f'<a href="#{html.escape(ref_id,quote=True)}-1"{link_id}>{number}.</a>' if ref_id else f'{number}.'
    heading=f' <strong>{inline_markup(term)}</strong>' if term else ''
    body=clean_note_text(body)
    if term:
        body=re.sub(r'^\((?:verse|verses)\s+\d+(?:\s*[-–—]\s*\d+)?(?:\s*,\s*\d+)*\)\s*', '', body, flags=re.IGNORECASE)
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
        if book not in ('Ps','Lev','Num','Deut'):return units,path,saved[0]
        if book=='Ps':
            verses=segmenter.parse_tsv(path);breaks={}
        elif book=='Lev':
            source_xml=cache/'Lev.xml'
            if not source_xml.is_file():return units,path,saved[0]
            verses,breaks,_=segmenter.parse_oshb(source_xml)
        elif book=='Deut':
            source_xml=cache/'Deut.xml'
            if not source_xml.is_file():return units,path,saved[0]
            verses,breaks,_=segmenter.parse_oshb(source_xml)
        else:
            verses=segmenter.parse_tsv(path);breaks={}
        rebuilt=segmenter.build_units(verses,breaks,{},saved[0],'greek',450,50,
                                      psalm_units=book=='Ps',book=book)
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
            if book=='Ps':
                db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
                  WHERE book=? AND status!='superseded' AND NOT EXISTS (
                    SELECT 1 FROM app_units u WHERE u.book=translations.book
                      AND u.start=translations.start_verse AND u.end=translations.end_verse)''',
                  ('Replaced by verse-bounded Psalm chunks for oversized chapters.',translator.utc(),book))
            elif book=='Lev':
                for tid,start,end,state in db.execute(
                        "SELECT id,start_verse,end_verse,status FROM translations WHERE book='Lev' AND status!='superseded'").fetchall():
                    if verse(start)<= (18,16) and verse(end)>= (18,6) and (start,end)!=('18:6','18:16'):
                        db.execute("UPDATE translations SET status='superseded',error=?,updated_at=? WHERE id=?",
                                   ('Replaced by the unified Leviticus 18:6–16 translation unit.',translator.utc(),tid))
            elif book=='Num':
                for tid,start,end,state in db.execute(
                        "SELECT id,start_verse,end_verse,status FROM translations WHERE book='Num' AND status!='superseded'").fetchall():
                    census_overlap=verse(start)<= (1,47) and verse(end)>= (1,20)
                    oracle_overlap=verse(start)<= (24,9) and verse(end)>= (24,3)
                    itinerary_overlap=verse(start)<= (33,49) and verse(end)>= (33,1)
                    itinerary_units={('33:1','33:3'),('33:4','33:4'),('33:5','33:15'),
                                     ('33:16','33:36'),('33:37','33:40'),('33:41','33:49')}
                    if ((census_overlap and (start,end)!=('1:20','1:47'))
                            or (oracle_overlap and (start,end)!=('24:3','24:9'))
                            or (itinerary_overlap and (start,end) not in itinerary_units)):
                        reason=('Replaced by the unified Numbers 1:20–47 translation unit.'
                                if census_overlap else
                                'Replaced by the dedicated Numbers 24:3–9 translation unit.'
                                if oracle_overlap else
                                'Replaced by the Numbers 33 itinerary translation units.')
                        db.execute("UPDATE translations SET status='superseded',error=?,updated_at=? WHERE id=?",
                                   (reason,translator.utc(),tid))
            else:
                db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
                  WHERE book='Deut' AND status!='superseded' AND NOT EXISTS (
                    SELECT 1 FROM app_units u WHERE u.book=translations.book
                      AND u.start=translations.start_verse AND u.end=translations.end_verse)''',
                  ('Replaced by source-edition Deuteronomy boundaries, including the unified 27:15–26 unit.',
                   translator.utc()))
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
    units=segmenter.build_units(verses,breaks,{},lang,'greek',450,50,psalm_units=book=='Ps',book=book)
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

def display_verse_label(start,end,current_chapter=None):
    first,last=verse(start),verse(end)
    if first==last:return str(first[1]) if current_chapter in (None,first[0]) else f'{first[0]}:{first[1]}'
    if first[0]==last[0]:
        return f'{first[1]}–{last[1]}' if current_chapter in (None,first[0]) else f'{first[0]}:{first[1]}–{last[1]}'
    return f'{first[0]}:{first[1]}–{last[0]}:{last[1]}'

def repeat_open_quotes_at_verse_breaks(spans,active=None):
    """Repeat active curly quotation marks when verse spans force a new line."""
    active=list(active or [])
    rendered=[]
    for original in spans:
        span=list(original);text=span[2] or ''
        whitespace_len=len(text)-len(text.lstrip())
        leading=text[whitespace_len:]
        opening_run=''
        for char in leading:
            if char not in '“‘':break
            opening_run+=char
        skip=0
        if active:
            best=None
            for start in range(len(active)):
                length=0
                while (length<len(opening_run) and start+length<len(active)
                       and opening_run[length]==active[start+length]):
                    length+=1
                if length and (best is None or length>best[1]):best=(start,length)
            if best:
                start,length=best
                missing_before=''.join(active[:start])
                missing_after=''.join(active[start+length:])
                skip=len(missing_before)+length+len(missing_after)
                text=(text[:whitespace_len]+missing_before+opening_run[:length]
                      +missing_after+text[whitespace_len+length:])
            else:
                repeat=''.join(active)
                text=text[:whitespace_len]+repeat+text[whitespace_len:]
                skip=len(repeat)
        i=whitespace_len+skip
        paragraph_start=0
        while i<len(text):
            if text.startswith('\n\n',i):
                paragraph_start=i+2;i+=2;continue
            char=text[i]
            paragraph_prefix=text[paragraph_start:i]
            repeated_paragraph_open=(char in '“‘' and not paragraph_prefix.strip()
                                     and char in active)
            if char=='“' and not repeated_paragraph_open:active.append('“')
            elif char=='‘' and not repeated_paragraph_open:active.append('‘')
            elif char=='”':
                opening=next((j for j in range(len(active)-1,-1,-1) if active[j]=='“'),None)
                if opening is not None:del active[opening:]
            elif char=='’' and '‘' in active:
                before=text[i-1] if i else ''
                after=text[i+1] if i+1<len(text) else ''
                j=i+1
                while j<len(text) and text[j].isspace():j+=1
                possessive=bool(before and before.isalnum() and
                                (after.isalnum() or (after.isspace() and j<len(text) and text[j].isalnum())))
                if not possessive:
                    opening=max(j for j,value in enumerate(active) if value=='‘')
                    del active[opening:]
            i+=1
        span[2]=text;rendered.append(span)
    return rendered,active

def add_note_marker(text,term,ordinal,fallback=True):
    gap=r'(?:[^\w]+\w+){0,4}[^\w]+'
    variants=re.split(r'\s*(?:[,;]|\band\b|\bor\b)\s*',term or '',flags=re.IGNORECASE)
    matches=[]
    words=[]
    for variant in variants:
        normalized=re.sub(r"(?<=[\w])[’']s\b",'',variant,flags=re.IGNORECASE)
        phrase_words=re.findall(r'[^\W_]+',normalized,flags=re.UNICODE)
        words.extend(w for w in phrase_words if w.casefold() not in {'a','an','the','of','in','on','for','by','to','and','or','as'})
        if not phrase_words:continue
        pattern=r'\b'+re.escape(phrase_words[0])+r'\b'+''.join(gap+r'\b'+re.escape(w)+r'\b' for w in phrase_words[1:])
        match=re.search(pattern,text,re.IGNORECASE)
        if match:matches.append(match)
    if not matches:
        matches=[match for word in words if (match:=re.search(r'\b'+re.escape(word)+r'\b',text,re.IGNORECASE))]
    match=min(matches,key=lambda item:item.start()) if matches else None
    if not match and not fallback:return None
    pos=match.end() if match else len(text)
    while pos<len(text) and re.match(r'\w',text[pos:],re.UNICODE):pos+=1
    if re.match(r"[’']s\b",text[pos:],re.IGNORECASE):pos+=2
    while pos<len(text) and text[pos] in '.,;:!?…”’\"\')]}':pos+=1
    return text[:pos]+'\ue000'+str(ordinal)+'\ue001'+text[pos:]

def note_letter(term):
    match=re.fullmatch(r'\s*([A-Za-z])\s*',term or '')
    return match.group(1).lower() if match else None

def note_has_association_term(term):
    """Whether a note term contains words that can be matched to passage text."""
    cleaned=clean_note_text(term,remove_bare_marker=True)
    return bool(re.search(r'\w',cleaned,re.UNICODE))

def footnote_symbol_positions(text):
    """Find standalone symbolic footnote markers, excluding Markdown emphasis."""
    protected=[]
    protected.extend(m.span() for m in re.finditer(r'\*\*.*?\*\*',text,re.S))
    protected.extend(m.span() for m in re.finditer(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)',text,re.S))
    positions=[]
    for index,char in enumerate(text):
        if char not in '*†‡§¶' or (char=='*' and
                ((index and text[index-1]=='*') or (index+1<len(text) and text[index+1]=='*'))):
            continue
        if char=='*' and any(start<=index<end for start,end in protected):continue
        before=text[index-1] if index else ''
        after=text[index+1] if index+1<len(text) else ''
        if before and re.match(r'\w',before,re.UNICODE) and (not after or after.isspace() or after in '.,;:!?…”’)]}'):
            positions.append((index,char))
    return positions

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

def omitted_verse_note_rows(book,start,end,available_refs,existing_rows):
    """Build temporary footnotes for configured source omissions in a unit."""
    first,last=verse(start),verse(end)
    used={n[0] for n in existing_rows}
    next_ordinal=max(used,default=0)+1
    rows=[]
    for chapter,omitted_numbers in SOURCE_OMITTED_VERSES.get(book,{}).items():
        for number in omitted_numbers:
            omitted=(chapter,number);previous=(chapter,number-1)
            if omitted in available_refs or previous not in available_refs or not first<=previous<=last:
                continue
            rows.append((next_ordinal,f'{chapter}:{number-1}',f'{chapter}:{number-1}',
                         f'Omitted verse {number}',
                         f'Verse {number}, although present in some later manuscripts, is absent from the most reliable early witnesses. It is not included in this reading.'))
            next_ordinal+=1
    return rows

def marker_ordinal(match,letter_ordinals,digit_map):
    if match.group(1) is not None:return int(match.group(1))
    if match.group(2) is not None:return int(match.group(2))
    if match.group(3) is not None:return letter_ordinals.get(match.group(3).lower())
    return int(match.group().translate(digit_map))

def place_note_marker(spans,start,end,term,ordinal,fallback_start=0):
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
                 if i>=fallback_start and verse(s[0])<=note_start<=verse(s[1])),
                next((i for i in candidates if i>=fallback_start),candidates[0] if candidates else 0))
    spans[target][2]=add_note_marker(spans[target][2],term,ordinal)

def prepare_note_markers(spans,notes,preamble='',preamble_address=None):
    """Insert missing note references and return each note's first text position."""
    display_spans=[list(s) for s in spans]
    display_preamble=[preamble_address,preamble_address,preamble] if preamble and preamble_address else None
    searchable=([display_preamble] if display_preamble else [])+display_spans
    ordinal_groups={ordinal:n['ordinal'] for n in notes for ordinal in n['ordinals']}
    letter_ordinals={letter:n['ordinal'] for n in notes if (letter:=note_letter(n['term']))}
    unassociated=[n for n in notes if not note_has_association_term(n['term'])]
    for index,note in enumerate(unassociated):
        if index<26:letter_ordinals.setdefault(chr(ord('a')+index),note['ordinal'])
    for note in notes:
        if note_has_association_term(note['term']):continue
        for start,end in note['anchors']:
            note_start,note_end=verse(start),verse(end)
            for span in searchable:
                if verse(span[0])>note_end or verse(span[1])<note_start:continue
                markers=footnote_symbol_positions(span[2])
                if markers:
                    marker,symbol=markers[0]
                    span[2]=span[2][:marker]+'\ue000'+str(note['ordinal'])+'\ue001'+span[2][marker+1:]
                    break
    pattern=re.compile(r'\ue000(\d+)\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[(\d+)\]|\[([A-Za-z])\]')
    digit_map=str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')
    explicit=set()
    for span in searchable:
        explicit.update(ordinal_groups.get(number,number) for marker in pattern.finditer(span[2])
                        if (number:=marker_ordinal(marker,letter_ordinals,digit_map)) is not None)
    for note in notes:
        if note['ordinal'] in explicit:continue
        if not note_has_association_term(note['term']):continue
        for start,end in note['anchors']:
            place_note_marker(searchable,start,end,note['term'],note['ordinal'],1 if display_preamble else 0)
    positions={}
    for note in notes:
        found=None
        for span_index,span in enumerate(searchable):
            marker=next((m for m in pattern.finditer(span[2])
                         if (number:=marker_ordinal(m,letter_ordinals,digit_map)) is not None
                         and ordinal_groups.get(number,number)==note['ordinal']),None)
            if marker:
                found=(verse(span[0]),span_index,marker.start())
                break
        if found is None:
            found=(min(verse(start) for start,_ in note['anchors']),len(searchable),note['ordinal'])
        positions[note['ordinal']]=found
    if display_preamble:display_preamble=searchable[0][2]
    return display_spans,positions,display_preamble

def extract_preverse_text(raw,start,spans=None):
    """Preserve any leading non-verse text for a unit, regardless of book."""
    if not raw:return ''
    target=verse(start)[1]
    source_lines=raw.splitlines(keepends=True)
    header_index=next((i for i,line in enumerate(source_lines) if line.strip()),None)
    if header_index is not None:
        header_line=source_lines[header_index].strip()
        header_text=re.sub(r'[*_`#]','',header_line).strip()
        try:
            _,header_chapter,header_verse,header_end=parse_passage_reference(header_text)
        except ValueError:
            header_chapter,header_verse,header_end=None,None,None
        unit_start=verse(start)
        unit_end=max((verse(span[1]) for span in spans),default=unit_start) if spans else unit_start
        if header_verse is None:
            is_book_chapter_header=header_chapter==unit_start[0]
        else:
            header_start=(header_chapter,header_verse)
            header_last=header_end or header_start
            is_book_chapter_header=header_start==unit_start and header_last==unit_end
        if is_book_chapter_header:
            source_lines.pop(header_index)
            if spans:
                first=spans[0]
                prefix=re.match(r'^\s*'+re.escape(header_text)+r'(?=$|\s|[,:;])\s*',first[2],re.I)
                if prefix:spans[0]=(first[0],first[1],first[2][prefix.end():].lstrip())
    raw=''.join(source_lines)
    marker=re.compile(r'^\s*(?:\*\*)?(?:\d+:)?(\d+)(?:\s*[–—-]\s*\d+)?(?:\*\*)?\s+')
    lines=source_lines
    for index,line in enumerate(lines):
        match=marker.match(line)
        if match and int(match.group(1))==target:
            preamble=''.join(lines[:index]).strip()
            if spans and preamble:
                def plain(value):
                    value=re.sub(r'[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\ue000\d+\ue001|\[\d+\]|\[[A-Za-z]\]','',value)
                    return re.sub(r'\s+',' ',re.sub(r'[*_`#]','',value)).strip().casefold()
                title=plain(preamble)
                if title:
                    title_pattern=r'\s+'.join(re.escape(word) for word in title.split())
                    marker_suffix=r'(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\ue000\d+\ue001|\[\d+\]|\[[A-Za-z]\])*'
                    prefix=re.match(r'^\s*'+title_pattern+marker_suffix+r'\s*',spans[0][2],re.IGNORECASE)
                    if prefix:
                        first=spans[0]
                        spans[0]=(first[0],first[1],first[2][prefix.end():].lstrip())
            return preamble
    return ''

def split_spans_by_raw_verses(raw,spans):
    """Split an indexed span at raw verse markers when its text covers them exactly."""
    if not raw or not spans:return spans
    lines=raw.splitlines(keepends=True);body_end=len(lines)
    for index,line in enumerate(lines):
        if (re.match(r'^\s*\*\*Notes\*\*\s*$',line,re.I)
                or re.match(r'^\s*(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])\s+',line)
                or re.match(r'^\s*\*(?!\*)\S',line)):
            body_end=index;break
    body=''.join(lines[:body_end])
    marker=re.compile(r'\*\*(?:(\d+):)?(\d+)(?:\s*[–—-]\s*(?:(\d+):)?(\d+))?\*\*')
    markers=[]
    for match in marker.finditer(body):
        chapter=int(match.group(1)) if match.group(1) else None
        first=int(match.group(2));last=int(match.group(4)) if match.group(4) else first
        end_chapter=int(match.group(3)) if match.group(3) else chapter
        markers.append((match.start(),match.end(),chapter,first,end_chapter or chapter,last))
    bold_ranges=[(m.start(),m.end()) for m in re.finditer(r'\*\*[^*]*\*\*',body)]
    plain_marker=re.compile(r'(?<![\w:])(\d+)(?=\s+[A-Z“‘\"])')
    for match in plain_marker.finditer(body):
        if any(start<=match.start()<end for start,end in bold_ranges):continue
        prefix=body[:match.start()]
        line_prefix=prefix.rsplit('\n',1)[-1].strip()
        before=prefix.rstrip()[-1:] if prefix.rstrip() else ''
        if line_prefix and before not in '.!?;:,':continue
        number=int(match.group(1))
        markers.append((match.start(),match.end(),None,number,None,number))
    markers.sort(key=lambda item:item[0])
    raw_verses=[]
    for index,(_,marker_end,chapter,first,end_chapter,last) in enumerate(markers):
        stop=markers[index+1][0] if index+1<len(markers) else len(body)
        raw_verses.append(((chapter,first),(end_chapter or chapter,last),body[marker_end:stop]))
    if not raw_verses:return spans
    # A single raw marker such as 2–4 is one displayed verse range even when
    # sentence-level indexing divided its prose into separate spans.
    merged_spans=list(spans)
    for raw_start,raw_end,raw_text in raw_verses:
        if raw_start[1]>=raw_end[1] and raw_start[0]==raw_end[0]:continue
        matching=[i for i,(start,end,_) in enumerate(merged_spans)
                  if (verse(start)[0]==(raw_start[0] or verse(start)[0])
                      and (raw_start[0] or verse(start)[0],raw_start[1])<=verse(start)
                      and verse(end)<=(raw_end[0] or verse(end)[0],raw_end[1]))]
        if len(matching)<2 or matching!=list(range(matching[0],matching[-1]+1)):continue
        selected=[merged_spans[i] for i in matching]
        range_start=(raw_start[0] or verse(selected[0][0])[0],raw_start[1])
        range_end=(raw_end[0] or range_start[0],raw_end[1])
        if verse(selected[0][0])!=range_start or verse(selected[-1][1])!=range_end:continue
        combined=''
        for _,_,text in selected:
            joiner='' if not combined or not text or combined[-1].isspace() or text[0].isspace() else ' '
            combined+=joiner+text
        if emphasis_text_map(combined)[0]!=emphasis_text_map(raw_text)[0]:continue
        replacement=(f'{range_start[0]}:{range_start[1]}',f'{range_end[0]}:{range_end[1]}',combined)
        merged_spans[matching[0]:matching[-1]+1]=[replacement]
    spans=merged_spans
    split=[]
    for span_start,span_end,span_text in spans:
        start_ref,end_ref=verse(span_start),verse(span_end)
        leading=re.match(r'^\s*\*\*\s*(?:(\d+):)?(\d+)(?:\s*[–—-]\s*(?:(\d+):)?(\d+))?\s*\*\*\s+',span_text)
        if leading:
            marker_chapter=int(leading.group(1)) if leading.group(1) else start_ref[0]
            marker_start=(marker_chapter,int(leading.group(2)))
            marker_end=((int(leading.group(3)) if leading.group(3) else marker_chapter),
                        int(leading.group(4)) if leading.group(4) else int(leading.group(2)))
            if marker_start==start_ref and marker_end==end_ref:
                span_text=span_text[leading.end():]
        # Indexing can omit an introductory quote when a translation unit
        # itself begins with quoted speech. Restore it from the matching raw
        # verse marker when the indexed words otherwise match the raw prefix.
        raw_opening=next((text for first,last,text in raw_verses
                          if first==start_ref and last>=start_ref
                          and re.match(r'^\s*([“‘])',text)),None)
        if raw_opening and not re.match(r'^\s*[“‘]',span_text):
            opening=re.match(r'^\s*([“‘])',raw_opening)
            raw_words=emphasis_text_map(raw_opening[opening.end():])[0]
            span_words=emphasis_text_map(span_text)[0]
            if span_words and raw_words.startswith(span_words):
                span_text=opening.group(1)+span_text
        candidates=[]
        for raw_start,raw_end,text in raw_verses:
            first=(raw_start[0] or start_ref[0],raw_start[1])
            last=(raw_end[0] or first[0],raw_end[1])
            if start_ref<=first<=last<=end_ref:candidates.append((first,last,text))
        if len(candidates)<2:
            split.append((span_start,span_end,span_text));continue
        visible,offsets=emphasis_text_map(span_text)
        chunks=[];cursor=0;matched=[]
        for first,last,text in candidates:
            needle,_=emphasis_text_map(text)
            if not needle:matched=[];break
            position=visible.find(needle,cursor)
            if position<0:matched=[];break
            matched.append((first,last,position,position+len(needle)))
            cursor=position+len(needle)
        if (not matched or matched[0][2]!=0 or matched[-1][3]!=len(visible)
                or any(matched[i][3]>matched[i+1][2] for i in range(len(matched)-1))):
            split.append((span_start,span_end,span_text));continue
        for index,(first,last,plain_start,plain_end) in enumerate(matched):
            char_start=offsets[plain_start]
            char_end=offsets[plain_end] if plain_end<len(offsets) else len(span_text)
            if index and char_start>chunks[-1][3]:
                previous=chunks[-1];chunks[-1]=(previous[0],previous[1],previous[2]+span_text[previous[3]:char_start],char_start)
            chunks.append((first,last,span_text[char_start:char_end],char_end))
        split.extend((f'{first[0]}:{first[1]}',f'{last[0]}:{last[1]}',text.strip())
                     for first,last,text,_ in chunks)
    return split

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

def resolve_translation_range(book,chapter,start_verse,end,chapter_verses):
    """Resolve a requested translation range and clamp only its end to the book."""
    if not chapter_verses:raise ValueError(f'No source verses found for {book}.')
    last_chapter=max(chapter_verses)
    book_end=(last_chapter,max(chapter_verses[last_chapter]))
    if start_verse is None:
        if chapter not in chapter_verses:raise ValueError(f'{book} has no chapter {chapter}.')
        start=(chapter,min(chapter_verses[chapter]))
        if end is None:end=(chapter,max(chapter_verses[chapter]))
    else:
        start=(chapter,start_verse)
        if end is None:end=start
    if start[0] not in chapter_verses or start[1] not in chapter_verses[start[0]]:
        if (is_configured_omission(book,start) and start[1]-1 in chapter_verses[start[0]]):
            start=(start[0],start[1]-1)
        else:raise ValueError(f'{book} has no verse {start[0]}:{start[1]}.')
    end_chapter,end_verse=end
    if end_chapter>last_chapter:
        end=book_end
    elif end_chapter not in chapter_verses:
        raise ValueError(f'{book} has no chapter {end_chapter}.')
    elif end_verse is None or end_verse>max(chapter_verses[end_chapter]):
        end=(end_chapter,max(chapter_verses[end_chapter]))
    if end[1] not in chapter_verses[end[0]]:
        if (is_configured_omission(book,end) and end[1]-1 in chapter_verses[end[0]]):
            end=(end[0],end[1]-1)
        else:raise ValueError(f'{book} has no verse {end[0]}:{end[1]}.')
    if end<start:raise ValueError('The passage end must not come before its start.')
    return start,end

def next_unfinished_unit(db,book):
    return db.execute('''SELECT u.unit,u.start,u.end,u.verses,u.words,u.boundary_type,
        u.boundary_evidence,u.boundary_note,u.status
        FROM app_units u WHERE u.book=? AND NOT EXISTS (
          SELECT 1 FROM translations t WHERE t.book=u.book
            AND t.start_verse=u.start AND t.end_verse=u.end AND t.status='complete')
        ORDER BY u.unit LIMIT 1''',(book,)).fetchone()

def run_units(book,rows,tsv,lang,force=False,reindex_id=None,preserve_notes=False):
    with tempfile.TemporaryDirectory(prefix='scripture-app-') as temp:
        path=Path(temp)/'selected.csv'
        fields=['book','unit','start','end','verses','words','primary_language','secondary_language','boundary_type','boundary_evidence','boundary_note','status']
        with path.open('w',encoding='utf-8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            for n,r in enumerate(rows,1):
                w.writerow(dict(zip(fields,[book,n,r[1],r[2],r[3],r[4],lang,'',r[5],r[6],r[7],r[8]])))
        args=['--db',str(DB),'--primary-tsv',str(tsv),'--sources',
              'Open Scriptures Hebrew Bible (OSHB/WLC)' if lang=='hebrew' else 'SBL Greek New Testament',
              '--backend','chatgpt-plan','--chatgpt-profile',str(PROFILE),
              '--index-model','gpt-6-luna','--index-reasoning-effort','high',str(path)]
        if force:args.append('--force')
        if reindex_id is not None:args.extend(['--reindex-id',str(reindex_id)])
        if preserve_notes:args.append('--keep-notes')
        return translator.main(args,raise_errors=True)

def requery_form(book,start,end,display_ref):
    return f'''<form class="chunk-action" method="post" action="/translation">
<input type="hidden" name="action" value="requery"><input type="hidden" name="book" value="{html.escape(book,quote=True)}">
<input type="hidden" name="unit_start" value="{html.escape(start,quote=True)}"><input type="hidden" name="unit_end" value="{html.escape(end,quote=True)}">
<input type="hidden" name="display_ref" value="{html.escape(display_ref,quote=True)}">
<button type="submit">Invalidate and re-query this chunk</button></form>'''

def reindex_form(book,start,end,display_ref):
    return f'''<form class="chunk-action" method="post" action="/translation">
<input type="hidden" name="action" value="reindex"><input type="hidden" name="book" value="{html.escape(book,quote=True)}">
<input type="hidden" name="unit_start" value="{html.escape(start,quote=True)}"><input type="hidden" name="unit_end" value="{html.escape(end,quote=True)}">
<input type="hidden" name="display_ref" value="{html.escape(display_ref,quote=True)}">
<button type="submit">Re-index verse numbers</button></form>'''

def translation_chunk_heading(book,start,end,boundary_type):
    a,b=verse(start),verse(end)
    if book=='Ps' and (a[1]>1 or boundary_type=='alphabetic_stanza_boundary'
                       or boundary_type in ('linguistic_cue','size_constrained_low_confidence')):
        first=f'{a[0]}:{a[1]}';last=str(b[1]) if a[0]==b[0] else f'{b[0]}:{b[1]}'
        return f'{book} {first}–{last}'
    return f'{book} {a[0]}'

def raw_text_markup(translation_id,raw,visible=False):
    panel_id=f'raw-text-{translation_id}'
    state='true' if visible else 'false'
    label='Hide raw text' if visible else 'Show raw text'
    hidden='' if visible else ' hidden'
    button=f'<button type="button" class="raw-toggle" aria-expanded="{state}" aria-controls="{panel_id}">{label}</button>'
    content=(f'<pre class="raw-translation">{html.escape(raw)}</pre>' if raw else
             '<p>No raw text was stored for this response.</p>')
    panel=f'<section class="raw-panel" id="{panel_id}"{hidden}><h3>Raw text received</h3>{content}</section>'
    return button,panel

def indexing_markup(db,translation_id):
    panel_id=f'index-info-{translation_id}'
    row=db.execute('SELECT status,error,structure_response_id,index_response FROM translations WHERE id=?',
                   (translation_id,)).fetchone()
    if not row:return '', ''
    status,error,response_id,index_response=row
    spans=db.execute('''SELECT ordinal,start_verse,end_verse,translated_text FROM spans
                        WHERE translation_id=? ORDER BY ordinal''',(translation_id,)).fetchall()
    notes=db.execute('''SELECT ordinal,start_verse,end_verse,term,note FROM notes
                        WHERE translation_id=? ORDER BY ordinal''',(translation_id,)).fetchall()
    button=f'<button type="button" class="index-toggle" aria-expanded="false" aria-controls="{panel_id}">Show indexing info</button>'
    span_html=('<ol>'+''.join(f'<li><strong>{html.escape(start)}–{html.escape(end)}</strong>'
                              f'<pre class="indexing-data">{html.escape(text)}</pre></li>'
                              for _,start,end,text in spans)+'</ol>'
               if spans else '<p>No verse spans were stored.</p>')
    note_html=('<ol>'+''.join(f'<li><strong>{html.escape(start)}–{html.escape(end)}'
                              f'{(" · "+html.escape(term)) if term else ""}</strong>'
                              f'<pre class="indexing-data">{html.escape(note)}</pre></li>'
                              for _,start,end,term,note in notes)+'</ol>'
               if notes else '<p>No indexed notes were stored.</p>')
    response=(f'<p><strong>Index response ID:</strong> {html.escape(response_id)}</p>' if response_id else '')
    response_body=(f'<h4>Indexer response</h4><pre class="indexing-data">{html.escape(index_response)}</pre>'
                   if index_response else '')
    error_html=(f'<p><strong>Indexing error:</strong> {html.escape(error)}</p>' if error else '')
    missing=('<p>The rejected structured index response was not retained.</p>'
             if status=='needs_review' and not spans and not notes else '')
    panel=(f'<section class="index-panel" id="{panel_id}" hidden><h3>Stored indexing information</h3>'
           f'<p><strong>Status:</strong> {html.escape(status)}</p>{response}{error_html}{missing}'
           f'{response_body}<h4>Verse spans</h4>{span_html}<h4>Notes</h4>{note_html}</section>')
    return button,panel

def page(book='Gen',ref='',message=''):
    esc=html.escape
    profile=ChatGPTPlan(PROFILE).profile
    auth=(f'<p>Connected to {esc(profile.get("email") or "ChatGPT")} · using your ChatGPT plan.</p>' if profile else
          '<button name="action" value="signin" formnovalidate>Continue with ChatGPT</button>')
    content=f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Scripture Translation</title><style>
body{{font:17px/1.55 system-ui,sans-serif;max-width:850px;margin:36px auto;padding:0 18px;background:#f7f6f0;color:#242820}}
h1{{color:#294737}}form,.card{{background:white;border:1px solid #dddccf;border-radius:14px;padding:18px;margin:16px 0}}.chunk-header{{display:flex;align-items:center;justify-content:space-between;gap:12px}}.chunk-header h2{{margin:0}}.chunk-actions{{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}}.chunk-action{{padding:0;margin:0;border:0;background:transparent;flex:0 0 auto}}.chunk-action button,.raw-toggle,.index-toggle{{font-size:.8em;padding:6px 10px}}.raw-panel h3,.index-panel h3{{font-size:1em;margin:.8em 0 .35em}}.raw-panel[hidden],.index-panel[hidden]{{display:none}}.index-panel{{margin-top:12px;padding:12px;background:#f7f6f0;border-radius:8px}}.index-panel h4{{font-size:.9em;margin:.8em 0 .25em}}.index-panel ol{{margin:.2em 0;padding-left:24px}}.indexing-data{{white-space:pre-wrap;overflow-wrap:anywhere;margin:.2em 0 .5em;font: .82em/1.4 ui-monospace,monospace}}
label{{display:block;margin:8px 0}}input,select,button{{font:inherit;padding:9px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white;cursor:pointer}}.muted{{color:#666;font-size:.9em}}.verse-ref{{color:#294737;font-size:.8em;font-weight:700;margin-right:.45em;vertical-align:super}}.verse-row p{{margin:0 0 8px}}.notes-title{{border-top:1px solid #dddccf;padding-top:12px}}.footnotes{{padding-left:0}}.footnote{{padding:4px 0}}.footnote p{{margin:.15em 0}}.footnote strong em,.footnote em strong{{font-style:normal}}.footnote:target{{background:#f2f5ef}}blockquote{{border-left:3px solid #91a988;padding-left:12px;color:#666;margin-left:8px}}code{{font-family:monospace;background:#eee;padding:1px 4px}}
.raw-translation{{white-space:pre-wrap;overflow-wrap:anywhere;max-height:32em;overflow:auto;padding:12px;background:#f7f6f0;border-radius:8px;font: .88em/1.45 ui-monospace,monospace}}.unit-heading{{margin:0 0 .55em;padding:0 0 .35em;border-bottom:1px solid #dddccf}}.unit-heading p{{margin:0 0 .35em}}.unit-heading strong{{font-style:italic;font-weight:400}}.unit-heading sup,.unit-heading sup a,.verse-row sup:not(.verse-ref),.verse-row sup:not(.verse-ref) a{{font-weight:400}}.footnote-ref,.footnote-ref a{{font-style:normal;font-weight:400;white-space:nowrap}}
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
document.querySelectorAll('.index-toggle').forEach(button=>button.addEventListener('click',()=>{{
  const panel=document.getElementById(button.getAttribute('aria-controls'));
  const open=panel.hidden;
  panel.hidden=!open;
  button.setAttribute('aria-expanded',String(open));
  button.textContent=open?'Hide indexing info':'Show indexing info';
}}));
</script>'''
    return content

def reader_page(book='Gen',chapter=1,initial_verse=None,reference_value=None,show_translation_link=True):
    units,tsv,lang=corpus_for(book)
    refs=[]
    with tsv.open(encoding='utf-8',newline='') as f:
        for row in csv.DictReader(f,delimiter='\t'):
            refs.append(verse(row['ref']))
    available_refs=set(refs)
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
        raw=db.execute('SELECT raw_translation FROM translations WHERE id=?',(tid,)).fetchone()[0]
        preamble=extract_preverse_text(raw,start,spans)
        spans=split_spans_by_raw_verses(raw,spans)
        unit_notes=db.execute('SELECT ordinal,start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall()
        selected_rows=[n for n in unit_notes if verse(n[1])<=hi and verse(n[2])>=lo]
        selected_rows.extend(omitted_verse_note_rows(book,start,end,available_refs,selected_rows))
        selected_notes=group_anchored_notes(selected_rows)
        restore_note_emphasis(raw,selected_notes)
        chapter_units.append((tid,spans,selected_notes,preamble,start))
    chapter_units.sort(key=lambda unit:verse(unit[4]))
    # Find each note's first marker in the text before assigning chapter-wide
    # display numbers. Database ordinals are local to a unit and may not follow
    # the order in which the terms appear in the translation.
    chapter_note_records=[(min(verse(start) for start,_ in n['anchors']),unit_index,tid,n)
                          for unit_index,(tid,_,selected,_,_) in enumerate(chapter_units)
                          for n in selected]
    prepared_units=[];marker_positions={}
    for unit_index,(tid,spans,selected_notes,preamble,unit_start) in enumerate(chapter_units):
        display_spans,positions,display_preamble=prepare_note_markers(spans,selected_notes,preamble,unit_start)
        for n in selected_notes:
            position=positions[n['ordinal']]
            marker_positions[(tid,n['ordinal'])]=(position[0],unit_index,position[1],position[2])
        prepared_units.append((tid,spans,selected_notes,display_spans,display_preamble,unit_start))
    quote_state=[];quote_ready=[]
    for tid,spans,selected_notes,display_spans,display_preamble,unit_start in prepared_units:
        display_spans,quote_state=repeat_open_quotes_at_verse_breaks(display_spans,quote_state)
        quote_ready.append((tid,spans,selected_notes,display_spans,display_preamble,unit_start))
    prepared_units=quote_ready
    chapter_notes=sorted(chapter_note_records,key=lambda item:marker_positions.get(
        (item[2],item[3]['ordinal']),(item[0],item[1],10**9,item[3]['ordinal'])))
    display_numbers={}
    for i,(_,_,tid,n) in enumerate(chapter_notes,1):
        for ordinal in n['ordinals']:display_numbers[(tid,ordinal)]=i
    for tid,spans,selected_notes,display_spans,display_preamble,unit_start in prepared_units:
        footnote_map={}
        for n in selected_notes:
            ordinal=n['ordinal']
            entry=(f'reader-note-{tid}-{ordinal}',f'reader-note-ref-{tid}-{ordinal}',display_numbers[(tid,ordinal)],ordinal)
            for source_ordinal in n['ordinals']:footnote_map[source_ordinal]=entry
            if letter:=note_letter(n['term']):footnote_map[f'letter:{letter}']=entry
        counts={}
        if display_preamble:
            address=verse(unit_start)
            segments.append((address,f'<div class="unit-heading" data-verse="{address[0]}:{address[1]}">{markdown_html(display_preamble,footnotes=footnote_map,ref_counts=counts,allow_bold=False,allow_italic=False)}</div>'))
        for s in display_spans:
            if verse(s[0])<=hi and verse(s[1])>=lo:
                address=verse(s[0]);label=display_verse_label(s[0],s[1],chapter)
                verse_key=f'{address[0]}:{address[1]}'
                segments.append((address,f'<div class="verse-row" data-verse="{verse_key}" data-end-verse="{s[1]}">{markdown_html(s[2],prefix=f"<sup class=\"verse-ref\">{label}</sup> ",footnotes=footnote_map,ref_counts=counts,allow_bold=False,allow_italic=False)}</div>'))
                a,b=verse(s[0]),verse(s[1])
                if a[0]==b[0]==chapter:covered.extend(range(a[1],b[1]+1))
    for (anchor,_,tid,n) in chapter_notes:
        ordinal=n['ordinal'];num=display_numbers[(tid,ordinal)]
        target=f'reader-note-{tid}-{ordinal}';refid=f'reader-note-ref-{tid}-{ordinal}'
        notes.append(render_note(num,n['term'],n['note'],target,refid).replace('class="footnote"',f'class="footnote" data-verse="{anchor[0]}:{anchor[1]}"',1))
    alias_covered={source for source,target in translator.SOURCE_VERSE_ALIASES.get(book,{}).items()
                   if source[0]==chapter and any(
                       verse(span[0])<=target<=verse(span[1])
                       for _,_,_,display_spans,_,_ in prepared_units for span in display_spans)}
    missing=sorted({v for ch,v in refs if ch==chapter and v not in covered
                    and (chapter,v) not in alias_covered})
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
    book_title=BOOK_FULL_NAMES.get(book,book)
    translation_link='<a href="/translation">Translation service</a>' if show_translation_link else ''
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(book_title)} {chapter} · Reader</title><style>
body{{font:18px/1.65 system-ui,sans-serif;max-width:1200px;margin:24px auto;padding:0 18px;height:calc(100vh - 48px);height:calc(100dvh - 48px);display:flex;flex-direction:column;overflow:hidden;background:#f7f6f0;color:#242820}}
h1,h2,h3{{color:#294737}}.bar,.nav{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
form,.panel{{background:#fff;border:1px solid #dddccf;border-radius:14px;padding:16px}}select,button{{font:inherit;padding:8px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white}}.reader-header{{flex:0 0 auto;gap:8px}}.reader-header h1{{font-size:2em;line-height:1.15;margin:0}}.reader-header>a{{font-size:.86em;white-space:nowrap}}
.reader-navigation{{display:grid;flex:0 0 auto;grid-template-columns:auto minmax(0,24ch) auto;justify-content:space-between;align-items:center;gap:8px;margin-top:8px;padding:0;border:0;border-radius:0;background:transparent}}
.reader-navigation a,.reader-navigation .nav-placeholder{{font-size:.84em;white-space:nowrap;text-decoration:none}}.reader-navigation .nav-placeholder{{opacity:.38;cursor:default}}
.reader-reference-entry{{display:flex;align-items:center;gap:4px;min-width:0;width:100%}}
.reader-navigation input{{flex:1;width:0;min-width:0;padding:5px 8px;font-size:.84em;background:#fff}}.reader-navigation button{{flex:0 0 auto;padding:5px 9px;font-size:.84em}}
.reader-grid{{display:grid;flex:1 1 auto;min-height:0;height:auto;grid-template-columns:minmax(0,1.7fr) minmax(280px,1fr);grid-template-rows:minmax(0,1fr);gap:18px;margin-top:10px;align-items:stretch;overflow:hidden}}
.panel{{min-width:0;min-height:0;overflow:auto;overscroll-behavior:contain}}.unit-heading{{margin:0 0 .35em}}.unit-heading p{{margin:0}}.unit-heading strong{{font-style:italic;font-weight:400}}.unit-heading sup,.unit-heading sup a,.verse-row sup:not(.verse-ref),.verse-row sup:not(.verse-ref) a{{font-weight:400}}.footnote-ref,.footnote-ref a{{font-style:normal;font-weight:400;white-space:nowrap}}.verse-row{{scroll-margin-top:8px}}.verse-row p{{display:inline;margin:0}}.verse-row p+p{{display:block;margin-top:.35em}}.verse-ref{{color:#294737;font-size:.7em;font-weight:700;vertical-align:super;margin-right:.35em}}
.psalm-stanza{{display:flex;align-items:baseline;gap:.65em;margin:1rem 0 .35rem;padding:.35rem .55rem;border-block:1px solid #dddccf;background:#f7f6f0;color:#294737;font-size:1em;line-height:1.3}}.psalm-stanza span[lang="he"]{{font-size:1.3em;font-weight:700}}
.reader-notes{{scroll-behavior:smooth}}.footnote{{padding:8px 0;border-bottom:1px solid #eee;scroll-margin-top:8px;font-size:.88em;line-height:1.5}}.footnote p{{margin:.2em 0}}.footnote strong em,.footnote em strong{{font-style:normal}}.footnote:target{{background:#f2f5ef}}
@media (orientation:portrait){{body{{font-size:17px;margin:12px auto;height:calc(100vh - 24px);height:calc(100dvh - 24px)}}.reader-navigation{{gap:5px}}.reader-navigation a,.reader-navigation .nav-placeholder{{font-size:.74em}}.reader-navigation input{{font-size:.78em;padding:5px}}.reader-navigation button{{font-size:.78em;padding:5px 7px}}.reader-grid{{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) minmax(0,.8fr);gap:10px}}}}
</style><header class="bar reader-header"><h1>{html.escape(book_title)} {chapter}</h1>{translation_link}</header>
<form class="nav reader-navigation" method="get" action="/reader">{prev}<div class="reader-reference-entry"><input type="text" name="ref" aria-label="Passage reference" value="{html.escape(reference_value,quote=True)}" placeholder="Gen 1 1-5 · Ps 22-23 · Phil 4:1-5:1" required><button type="submit">Go</button></div>{nxt}</form>
<main class="reader-grid"><section class="panel" aria-label="Chapter text">{''.join(item[1] for item in segments) or '<p>No translation is available yet.</p>'}</section>
<aside class="panel reader-notes" aria-label="Notes">{''.join(notes) or '<p>No notes for this chapter.</p>'}</aside></main>
<script>
(()=>{{
 const reading=document.querySelector('[aria-label="Chapter text"]');
 const referenceInput=document.querySelector('.reader-reference-entry input');
 referenceInput.addEventListener('focus',()=>referenceInput.select());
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
            available_refs=set()
            if action=='requery':
                book=form.get('book',[''])[0]
                if book not in BOOKS:raise ValueError('Choose a supported canonical book for re-query.')
                unit_start=form.get('unit_start',[''])[0];unit_end=form.get('unit_end',[''])[0]
                start,end=verse(unit_start),verse(unit_end)
                if start>end:raise ValueError('Invalid translation unit range.')
                ref=form.get('display_ref',[''])[0]
                units,tsv,lang=corpus_for(book);db=db_open()
                with tsv.open(encoding='utf-8',newline='') as source:
                    available_refs={verse(row['ref']) for row in csv.DictReader(source,delimiter='\t')}
                selected_ref=f'{unit_start}-{unit_end}'
                rows=selected_units(db,book,selected_ref)
                if len(rows)!=1 or rows[0][1]!=unit_start or rows[0][2]!=unit_end:
                    raise ValueError('The requested chunk no longer matches one complete translation unit.')
                with db:
                    db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
                        WHERE book=? AND start_verse=? AND end_verse=? AND status='complete' ''',
                        ('Invalidated for re-query.',translator.utc(),book,unit_start,unit_end))
                run_units(book,rows,tsv,lang,force=True)
            elif action=='reindex':
                book=form.get('book',[''])[0]
                if book not in BOOKS:raise ValueError('Choose a supported canonical book for re-indexing.')
                unit_start=form.get('unit_start',[''])[0];unit_end=form.get('unit_end',[''])[0]
                start,end=verse(unit_start),verse(unit_end)
                if start>end:raise ValueError('Invalid translation unit range.')
                ref=form.get('display_ref',[''])[0]
                units,tsv,lang=corpus_for(book);db=db_open()
                with tsv.open(encoding='utf-8',newline='') as source:
                    available_refs={verse(row['ref']) for row in csv.DictReader(source,delimiter='\t')}
                rows=selected_units(db,book,f'{unit_start}-{unit_end}')
                if len(rows)!=1 or rows[0][1]!=unit_start or rows[0][2]!=unit_end:
                    raise ValueError('The requested chunk no longer matches one complete translation unit.')
                stored=db.execute('''SELECT id FROM translations WHERE book=? AND start_verse=? AND end_verse=?
                    AND raw_translation IS NOT NULL AND status NOT IN ('superseded','translation_incomplete') ORDER BY id DESC LIMIT 1''',
                    (book,unit_start,unit_end)).fetchone()
                if not stored:raise ValueError('This chunk has no stored raw translation to re-index.')
                run_units(book,rows,tsv,lang,reindex_id=stored[0],preserve_notes=True)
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
                available_refs={(ch,v) for ch,verses in chapter_verses.items() for v in verses}
                start,end=resolve_translation_range(book,chapter,start_verse,end,chapter_verses)
                selected_ref=f'{start[0]}:{start[1]}-{end[0]}:{end[1]}'
                db=db_open();rows=selected_units(db,book,selected_ref)
                run_units(book,rows,tsv,lang)
            cards=[];quote_state=[]
            for r in rows:
                rec=db.execute('SELECT id,raw_translation,status FROM translations WHERE book=? AND start_verse=? AND end_verse=? AND status=? ORDER BY id DESC LIMIT 1',(book,r[1],r[2],'complete')).fetchone()
                if not rec:
                    problem=db.execute('SELECT id,status,error,raw_translation FROM translations WHERE book=? AND start_verse=? AND end_verse=? ORDER BY id DESC LIMIT 1',(book,r[1],r[2])).fetchone()
                    detail=(problem[2] if problem and problem[2] else (problem[1] if problem else 'not translated'))
                    heading=translation_chunk_heading(book,r[1],r[2],r[5])
                    action=requery_form(book,r[1],r[2],ref)
                    reindex=reindex_form(book,r[1],r[2],ref) if problem and problem[3] and problem[1]!='translation_incomplete' else ''
                    raw_button,raw_panel=raw_text_markup(problem[0],problem[3],visible=bool(problem and problem[3])) if problem else ('','')
                    index_button,index_panel=indexing_markup(db,problem[0]) if problem else ('','')
                    cards.append(f'<article class="card"><header class="chunk-header"><h2>{html.escape(heading)}</h2><div class="chunk-actions">{raw_button}{index_button}{reindex}{action}</div></header><p>Translation unavailable: {html.escape(detail)}</p>{raw_panel}{index_panel}</article>')
                    continue
                tid,raw,status=rec
                spans=coalesce_display_spans(db.execute('SELECT start_verse,end_verse,translated_text FROM spans WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall())
                note_rows=db.execute('SELECT start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall()
                indexed_note_rows=[(i,*n) for i,n in enumerate(note_rows,1)]
                indexed_note_rows.extend(omitted_verse_note_rows(book,r[1],r[2],available_refs,indexed_note_rows))
                notes=group_anchored_notes(indexed_note_rows)
                preamble=extract_preverse_text(raw,r[1],spans)
                spans=split_spans_by_raw_verses(raw,spans)
                restore_note_emphasis(raw,notes)
                display_spans,positions,display_preamble=prepare_note_markers(spans,notes,preamble,r[1])
                display_spans,quote_state=repeat_open_quotes_at_verse_breaks(display_spans,quote_state)
                notes.sort(key=lambda n:positions[n['ordinal']])
                footnotes={}
                for display,n in enumerate(notes,1):
                    ordinal=n['ordinal']
                    entry=(f'footnote-{tid}-{ordinal}',f'footnote-ref-{tid}-{ordinal}',display,ordinal)
                    for source_ordinal in n['ordinals']:footnotes[source_ordinal]=entry
                    if letter:=note_letter(n['term']):footnotes[f'letter:{letter}']=entry
                ref_counts={}
                preamble_html=markdown_html(display_preamble,footnotes=footnotes,ref_counts=ref_counts,allow_bold=False,allow_italic=False) if display_preamble else ''
                verse_parts=[]
                for i,s in enumerate(display_spans):
                    label=display_verse_label(s[0],s[1],verse(r[1])[0])
                    verse_parts.append(f'<div class="verse-row">{markdown_html(s[2],prefix=f"<sup class=\"verse-ref\">{html.escape(label)}</sup> ",footnotes=footnotes,ref_counts=ref_counts,allow_bold=False,allow_italic=False)}</div>')
                note_items=''.join(render_note(i+1,n['term'],n['note'],f'footnote-{tid}-{n["ordinal"]}',f'footnote-ref-{tid}-{n["ordinal"]}') for i,n in enumerate(notes))
                heading=translation_chunk_heading(book,r[1],r[2],r[5])
                action=requery_form(book,r[1],r[2],ref)
                reindex=reindex_form(book,r[1],r[2],ref)
                raw_button,raw_panel=raw_text_markup(tid,raw)
                index_button,index_panel=indexing_markup(db,tid)
                cards.append(f'<article class="card"><header class="chunk-header"><h2>{html.escape(heading)}</h2><div class="chunk-actions">{raw_button}{index_button}{reindex}{action}</div></header>{raw_panel}{index_panel}{("<div class=\"unit-heading\">"+preamble_html+"</div>") if preamble_html else ""}{"".join(verse_parts)}{("<h3 class=\"notes-title\">Notes</h3><div class=\"footnotes\">"+note_items+"</div>") if notes else ""}</article>')
            msg=''.join(cards)
        except Exception as e:
            msg=f'<p class="card">{html.escape(str(e))}</p>'
        body=page(book,ref,msg).encode()
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body)
    def log_message(self,*args): pass

if __name__=='__main__':
    print('Open http://127.0.0.1:8765')
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()
