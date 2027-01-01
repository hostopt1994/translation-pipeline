#!/usr/bin/env python3
"""Small local browser app for original-language Bible translation units."""
from __future__ import annotations
import csv
from bisect import bisect_left, bisect_right
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unicodedata
import urllib.parse

import translate_units as translator
import translation_units as segmenter
from chatgpt_plan import ChatGPTPlan

ROOT=Path(__file__).resolve().parent
DATA=ROOT/'scripture_app_data'
DB=ROOT/'translations.sqlite'
REQUEST_DATABASES=threading.local()
VALIDATION_INVALIDATION_REASON='Invalidated from the validation page.'
PROFILE=DATA/'chatgpt_profile.json'
BOOKS=segmenter.OT+segmenter.NT+['Iliad','Odyssey','AthPol','1 Locke','2 Locke','Declaration',
                                'US Confederation Articles','Preamble','Constitution','Amendments','RI Charter','RI Constitution','Hume Contract','Hume Government','Hume Parliament',
                                '1 Rousseau','2 Rousseau','3 Rousseau','4 Rousseau']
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
    '3John':'3 John','Jude':'Jude','Rev':'Revelation','Iliad':'Iliad','Odyssey':'Odyssey',
    'AthPol':'Constitution of the Athenians',
    '1 Locke':'1 Locke - First Treatise of Government', '2 Locke':'2 Locke - Second Treatise of Government',
    'Declaration':'United States Declaration of Independence', 'US Confederation Articles':'Articles of Confederation',
    'Preamble':'Preamble to the Constitution of the United States', 'Constitution':'Constitution of the United States',
    'Amendments':'Amendments to the Constitution of the United States', 'RI Charter':'Rhode Island Charter of 1663',
    'Hume Contract':'David Hume - Of the Original Contract', 'Hume Government':'David Hume - Of the First Principles of Government',
    'Hume Parliament':'David Hume - Of the Independency of Parliament',
    'RI Constitution':'Rhode Island Constitution of 1842', '1 Rousseau':'The Social Contract - Book I',
    '2 Rousseau':'The Social Contract - Book II','3 Rousseau':'The Social Contract - Book III','4 Rousseau':'The Social Contract - Book IV'
}
BOOK_LIST_NAMES={'Iliad':'Iliad','Odyssey':'Odyssey','AthPol':'Athens Const.',
    '1 Locke':'1 Locke - Govern.','2 Locke':'2 Locke - Govern.',
    '1 Rousseau':'1 Rousseau','2 Rousseau':'2 Rousseau','3 Rousseau':'3 Rousseau','4 Rousseau':'4 Rousseau',
    'Hume Contract':'Hume - Contract','Hume Government':'Hume - Govern.','Hume Parliament':'Hume - Parliam.',
    'Declaration':'US Indep.','US Confederation Articles':'US Confed.','Preamble':'US Preamble',
    'Constitution':'US Const.','Amendments':'US Amend.',
    'RI Charter':'RI Chart.','RI Constitution':'RI Const.'}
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
    aliases['Constitution'].update(map(normalize_book_name,
                                        ('U.S. Constitution','United States Constitution','US Const','USC')))
    aliases['Amendments'].update(map(normalize_book_name,
                                     ('Bill of Rights','U.S. Amendments','Constitution Amendments','US Amend','USA')))
    aliases['Declaration'].update(map(normalize_book_name,
                                      ('US Indep','US Independence','US Declaration','Independence')))
    aliases['AthPol'].update(map(normalize_book_name,
                                 ('Athens','Athcon','Athens Constitution','Constitution of the Athenians')))
    aliases['RI Constitution'].update(map(normalize_book_name,
                                          ('RI Const','Rhode Island Constitution')))
    aliases['RI Charter'].update(map(normalize_book_name,
                                     ('RI Chart','Rhode Island Charter','Rhode Island Royal Charter')))
    aliases['US Confederation Articles'].update(map(normalize_book_name,
        ('Articles','Articles of Confederation','US Confed','US Confederation','US Articles')))
    aliases['Hume Parliament'].update(map(normalize_book_name,('Hume Parl','Hume Parliam','Hume Parliament')))
    aliases['1 Locke'].update(map(normalize_book_name,('1 Locke Government','1 Locke - Government','First Locke Government')))
    aliases['2 Locke'].update(map(normalize_book_name,('2 Locke Government','2 Locke - Government','Second Locke Government')))
    for book in ('1 Rousseau','2 Rousseau','3 Rousseau','4 Rousseau'):
        aliases[book].add(normalize_book_name('Rousseau Book '+book[0]))
    aliases['1John'].add(normalize_book_name('1 Jn'))
    aliases['2John'].add(normalize_book_name('2 Jn'))
    aliases['3John'].add(normalize_book_name('3 Jn'))
    for book in EXTRA_BOOK_NAMES:aliases[book]={normalize_book_name(book)}
    exact={book for book,names in aliases.items() if key in names}
    candidates=exact or {book for book,names in aliases.items() if any(name.startswith(key) for name in names)}
    if not candidates:raise ValueError(f'No book matches “{raw_book}”. Try a longer spelling.')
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

def parse_reader_reference(value):
    """Parse a reader lookup, allowing a book name alone to mean chapter 1."""
    try:
        return parse_passage_reference(value)
    except ValueError:
        # Keep the more capable passage parser unchanged for the translation
        # form. Appending a chapter here also handles numbered names like
        # “1 John” through the same alias resolution as other reader lookups.
        return parse_passage_reference(value.strip()+' 1')

INLINE=re.compile(r'\[([^\]]+)]\(((?:https?://|mailto:)[^)]+)\)|\*\*(.+?)\*\*|__(.+?)__|\*(.+?)\*|_(.+?)_|`([^`]+)`|([⁰¹²³⁴⁵⁶⁷⁸⁹]+)|\ue000(\d+)\ue001|\[(\d+)\]|\[([A-Za-z])\]')

def normalize_markdown_note_references(text):
    """Treat Markdown footnote references and definitions as numbered notes."""
    return re.sub(r'\[\^(\d+)\](?::[ \t]*)?',lambda m:f'[{m.group(1)}]',text or '')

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
    raw=normalize_markdown_note_references(raw)
    heading=re.search(r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__)?Notes(?:\*\*|__)?[ \t]*$',raw or '')
    if not notes:return
    # A single note may be introduced inline rather than under a Notes heading.
    inline_note=re.search(r'(?im)^[ \t]*(?:\*\*|__)?Note(?:\*\*|__)?\s*:(?:\*\*|__)?[ \t]*(\S[^\n]*(?:\n(?!\s*\n)[^\n]+)*)',raw or '')
    if inline_note:
        entry=inline_note.group(1).strip()
        visible=emphasis_text_map(entry)[0]
        for note in notes:
            needle=emphasis_text_map(clean_note_text(note['note']))[0]
            if len(needle)>=12 and needle[:min(80,len(needle))] in visible:
                note['display_note']=entry
    # Match indexed notes to complete raw entries so punctuation, formatting,
    # and paragraph boundaries come from the text the model returned.
    if heading:
        source_notes=(raw or '')[heading.end():]
    else:
        first_note=re.search(r'(?m)^[ \t]*(?:(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\])\s+|[-*+]\s+(?=(?:\*\*|__)\d+:\d+))\S',raw or '')
        if not first_note:return
        source_notes=(raw or '')[first_note.start():]
    entry_marker=re.compile(r'(?m)^[ \t]*(?:[-*+]\s+|\d+[.)]\s+|[⁰¹²³⁴⁵⁶⁷⁸⁹]+\s+|\[\d+\]\s*|(?=(?:\*\*|__)\d+(?:[.)]\s+|:\d+)))')
    entries=list(entry_marker.finditer(source_notes))
    candidates=[source_notes[m.end():entries[i+1].start() if i+1<len(entries) else len(source_notes)].strip()
                for i,m in enumerate(entries)]
    for note in notes:
        needle=emphasis_text_map(clean_note_text(note['note']))[0]
        if len(needle)<12:continue
        matches=[entry for entry in candidates if needle[:min(80,len(needle))] in emphasis_text_map(entry)[0]]
        if len(matches)==1:note['display_note']=matches[0]
    fields=[]
    for note in notes:
        fields.append((str(note['ordinal']),str(note['ordinal']),note['term']))
        fields.append((str(note['ordinal']),str(note['ordinal']),note['note']))
    source=strip_unpaired_asterisks(source_notes)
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
    combined=re.search(r'(?<!\*)\*\*\*(?!\*)(.+?)(?<!\*)\*\*\*(?!\*)|(?<!_)___(?!_)(.+?)(?<!_)___(?!_)',text)
    if combined:
        content=inline_markup(combined.group(1) or combined.group(2),footnotes,ref_counts,allow_bold,allow_italic)
        if allow_italic:content='<em>'+content+'</em>'
        if allow_bold:content='<strong>'+content+'</strong>'
        return (inline_markup(text[:combined.start()],footnotes,ref_counts,allow_bold,allow_italic)
                +content+inline_markup(text[combined.end():],footnotes,ref_counts,allow_bold,allow_italic))
    strike=re.search(r'~~([^\n]+?)~~',text)
    if strike:
        return (inline_markup(text[:strike.start()],footnotes,ref_counts,allow_bold,allow_italic)
                +'<del>'+inline_markup(strike.group(1),footnotes,ref_counts,allow_bold,allow_italic)+'</del>'
                +inline_markup(text[strike.end():],footnotes,ref_counts,allow_bold,allow_italic))
    if allow_italic:
        # Preserve italic markers inside a bold span when cleaning stray stars.
        text=re.sub(r'\*\*(.+?)\*\*',lambda m:'**'+re.sub(r'(?<!\*)\*([^*\n]+)\*(?!\*)',r'_\1_',m.group(1))+'**',text)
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
    rendered=[];paragraph=[];list_items=[];list_kind=None;list_start=1
    # Treat a Markdown quote block as one quoted paragraph with the same
    # line breaks used for explicitly quoted passages in the raw text.
    def normalize_quote_block(match):
        lines=[re.sub(r'^\s*>\s?', '', line).rstrip() for line in match.group().splitlines()]
        if not lines:return match.group()
        has_explicit_opening=lines[0].lstrip().startswith(('“','"','‘'))
        if not has_explicit_opening:lines[0]='“'+lines[0]
        marker_suffix=r'(?:(?:\ue000\d+\ue001)|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])*\s*$'
        if not has_explicit_opening and not re.search(r'[”"’](?='+marker_suffix+')',lines[-1]):
            lines[-1]=append_quote_closers(lines[-1],'”')
        return '\n'.join(lines)
    markdown=re.sub(r'(?m)^[ \t]*>[^\n]*(?:\n[ \t]*>[^\n]*)*',normalize_quote_block,markdown)
    def flush():
        if paragraph:
            rendered.append('<p>'+inline_markup('\n'.join(x.strip() for x in paragraph),footnotes,ref_counts,allow_bold,allow_italic)+'</p>')
            paragraph.clear()
    def flush_list():
        nonlocal list_kind,list_start
        if list_items:
            tag=list_kind
            start_attr=f' start="{list_start}"' if tag=='ol' and list_start!=1 else ''
            rendered.append(f'<{tag} class="translation-list"{start_attr}>'+
                            ''.join('<li>'+item+'</li>' for item in list_items)+f'</{tag}>')
            list_items.clear()
        list_kind=None;list_start=1
    for raw in markdown.strip().splitlines():
        line=raw.rstrip()
        if not line.strip(): flush();flush_list();continue
        m=re.match(r'^\s{0,3}(#{1,6})\s+(.+)$',line)
        if m:
            flush();flush_list();n=len(m.group(1));rendered.append(f'<h{n}>{inline_markup(m.group(2),footnotes,ref_counts,allow_bold,allow_italic)}</h{n}>');continue
        m=re.match(r'^\s*[-*+]\s+(.+)$',line)
        if m:
            flush()
            if list_kind!='ul':flush_list();list_kind='ul'
            list_items.append(inline_markup(m.group(1),footnotes,ref_counts,allow_bold,allow_italic));continue
        m=re.match(r'^\s*(\d+[.)])\s+(.+)$',line)
        if m:
            flush();number=int(m.group(1)[:-1])
            if list_kind!='ol':flush_list();list_kind='ol';list_start=number
            list_items.append(inline_markup(m.group(2),footnotes,ref_counts,allow_bold,allow_italic));continue
        m=re.match(r'^\s*>\s?(.*)$',line)
        if m: flush();flush_list();rendered.append('<blockquote>'+inline_markup(m.group(1),footnotes,ref_counts,allow_bold,allow_italic)+'</blockquote>');continue
        if re.fullmatch(r'\s*(---+|___+|\*\*\*+)\s*',line): flush();flush_list();rendered.append('<hr>');continue
        flush_list()
        paragraph.append(line)
    flush();flush_list()
    if rendered and (prefix or suffix):
        def add_edge(block,value,at_start):
            if re.match(r'<(?:ul|ol)\b',block):
                if at_start:return '<p>'+value+'</p>'+block
                return re.sub(r'</li>(</(?:ul|ol)>)$',lambda m:value+'</li>'+m.group(1),block)
            match=re.match(r'(<(?:p|h[1-6]|blockquote)(?:\s[^>]*)?>)(.*)(</(?:p|h[1-6]|blockquote)>)$',block,re.S)
            if not match:return block
            inner=(value+match.group(2)) if at_start else (match.group(2)+value)
            return match.group(1)+inner+match.group(3)
        if prefix:rendered[0]=add_edge(rendered[0],prefix,True)
        if suffix:rendered[-1]=add_edge(rendered[-1],suffix,False)
    return ''.join(rendered)

def clean_note_text(text,remove_bare_marker=False):
    text=normalize_markdown_note_references(text).strip()
    marker=re.compile(r'^(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\])\s*')
    while True:
        match=marker.match(text)
        if not match:break
        text=text[match.end():].lstrip()
    if remove_bare_marker and re.fullmatch(r'(?:\d+[.)]?|\[[A-Za-z]\]|[A-Za-z]|[*†‡§¶])',text):return ''
    return text.strip()

def verse_only_note_header(text):
    text=clean_note_text(text).strip().strip('*_').strip()
    return bool(re.fullmatch(
        r'(?i)(?:(?:in\s+)?verses?\s+\d+(?::\d+)?(?:\s*[-–—]\s*\d+(?::\d+)?)?(?:\s*,\s*\d+(?::\d+)?)*|'
        r'\d+(?:\s*[-–—]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–—]\s*\d+)?)+|'
        r'\d+\s*[-–—]\s*\d+|'
        r'\d+:\d+(?:\s*[-–—]\s*\d+(?::\d+)?)?)[.:]?',text))

def strip_leading_verse_note_header(text):
    text=(text or '').lstrip()
    # A bold heading made solely of verse numbers can include mixed lists and
    # ranges, such as **11–12, 14:**. Keep ordinary numeric note prose intact.
    bare_address=r'\d+(?::\d+)?(?:\s*[-–—]\s*\d+(?::\d+)?)?'
    bare_list=bare_address+r'(?:\s*,\s*'+bare_address+r')*'
    bare_heading=re.match(r'^(\*\*|__)\s*'+bare_list+r'\s*[:.]?\s*\1\s*[:.\-–—]?\s*',text)
    if bare_heading:return text[bare_heading.end():].lstrip()
    bare_labeled=re.match(r'^(\*\*|__)\s*'+bare_list+r'\s+[-–—]\s+(?=\S)',text)
    if bare_labeled:return bare_labeled.group(1)+text[bare_labeled.end():]
    # References can be bolded alone or share bold formatting with the note
    # heading. Retain any formatting that also applies to the heading.
    reference=r'(?:(?:in\s+)?verses?\s+\d+(?::\d+)?|\d+:\d+|\d+\s*[-–—]\s*\d+)(?:\s*[-–—]\s*\d+(?::\d+)?)?(?:\s*,\s*\d+(?::\d+)?)*'
    bold=re.match(r'^(\*\*|__)('+reference+r')\s*[:.\-–—]?\s*(\1)(?:\s*[:.\-–—]\s*|\s+|$)',text,re.I)
    if bold:return text[bold.end():].lstrip()
    shared=re.match(r'^(\*\*|__)('+reference+r')\s*[:,.\-–—]\s*(?=\S)',text,re.I)
    if shared:return shared.group(1)+text[shared.end():]
    shared_space=re.match(r'^(\*\*|__)('+reference+r')\s+(?=\S)',text,re.I)
    if shared_space:return shared_space.group(1)+text[shared_space.end():]
    plain=re.match(r'^'+reference+r'\s*[:,.\-–—]\s*',text,re.I)
    if plain:return text[plain.end():].lstrip()
    original=text
    wrapped=re.match(r'^(?:\*\*|__)(.+?)(?:\*\*|__)(?=\s|[.:]|$)',text)
    if wrapped:text=wrapped.group(1)+text[wrapped.end():]
    match=re.match(
        r'(?i)^(?:(?:in\s+)?verses?\s+\d+(?::\d+)?(?:\s*[-–—]\s*\d+(?::\d+)?)?(?:\s*,\s*\d+(?::\d+)?)*|'
        r'\d+:\d+(?:\s*[-–—]\s*\d+(?::\d+)?)?)[.:]\s*',text)
    return text[match.end():].lstrip() if match else original

def strip_outer_note_header_quotes(term):
    """Drop one matching quote pair only when it encloses the whole header."""
    value=(term or '').strip()
    for opening,closing in (("“","”"),("‘","’"),("«","»"),("‹","›"),("\"","\""),("&quot;","&quot;")):
        if not value.startswith(opening) or not value.endswith(closing):
            continue
        inner=value[len(opening):len(value)-len(closing)]
        if not inner.strip():
            continue
        if opening in inner or closing in inner:
            continue
        return inner.strip()
    return value

def strip_note_heading_verse_reference(text):
    """Remove a parenthesized verse reference immediately after a heading."""
    address=r'\d+(?::\d+)?(?:\s*[-–—]\s*\d+(?::\d+)?)?'
    reference=r'\(\s*(?:verses?\s+)?'+address+r'(?:\s*,\s*'+address+r')*\s*\)'
    text=re.sub(r'^(\s*(?:\*\*[^\n]*?\*\*|__[^\n]*?__|[^\n:]{1,160}?))\s*'+reference+r'(?=\s*[:.])',
                r'\1',text or '',count=1,flags=re.I)
    chapter_address=r'\d+:\d+(?:\s*[-–—]\s*\d+(?::\d+)?)?'
    parenthetical=r'\(\s*'+chapter_address+r'(?:\s*,\s*'+address+r')*\s*\)'
    return re.sub(r'^(\s*(?:\*\*|__)[^\n]*?)\s*'+parenthetical+r'(?=\s*[:.]?\s*(?:\*\*|__))',
                  r'\1',text,count=1,flags=re.I)

def bold_initial_note_term(text,term):
    """Emphasize an initial italicized indexed term as a note key."""
    key=(term or '').strip().strip('*_').strip().strip('“”‘’"\'')
    if not key:return text
    pattern=r'^(\s*)(\*(?!\*)|_(?!_))('+re.escape(key)+r')\2(?=\W|$)'
    return re.sub(pattern,lambda match:match.group(1)+'**'+match.group(3)+'**',
                  text,count=1,flags=re.I)

def render_note(number,term,body,identifier=None,ref_id=None,raw_note=None,
                footnotes=None,ref_counts=None):
    footnotes=footnotes or {};ref_counts=ref_counts if ref_counts is not None else {}
    term=clean_note_text(term,remove_bare_marker=True)
    term=strip_note_heading_verse_reference(strip_leading_verse_note_header(term))
    term=strip_outer_note_header_quotes(term)
    body=clean_note_text(body)
    if verse_only_note_header(term):term=''
    body=strip_leading_verse_note_header(body)
    if term and emphasis_text_map(term)[0].strip().casefold()==emphasis_text_map(body)[0].strip().casefold():
        term=''
    target=f' id="{html.escape(identifier,quote=True)}"' if identifier else ''
    link_id=f' id="{html.escape(ref_id,quote=True)}"' if ref_id else ''
    link=f'<a href="#{html.escape(ref_id,quote=True)}-1"{link_id}>{number}.</a>' if ref_id else f'{number}.'
    if raw_note:
        # In **1. Heading:** the number labels the note; retain bold on the
        # actual heading after the reader supplies its own number.
        raw_note=re.sub(r'^(\*\*|__)\s*\d+[.)]\s+(?=\S)',r'\1',raw_note)
        raw_note=strip_note_heading_verse_reference(strip_leading_verse_note_header(raw_note))
        raw_note=bold_initial_note_term(raw_note,term)
        return f'<div class="footnote"{target}>{markdown_html(raw_note,prefix=link+" ",footnotes=footnotes,ref_counts=ref_counts)}</div>'
    rendered_term=inline_markup(term,footnotes=footnotes,ref_counts=ref_counts) if term else ''
    heading=f' {rendered_term}' if term else ''
    body=re.sub(r'^\((?:verse|verses)\s+\d+(?::\d+)?(?:\s*[-–—]\s*\d+(?::\d+)?)?(?:\s*,\s*\d+(?::\d+)?(?:\s*[-–—]\s*\d+(?::\d+)?)?)*\)\s*', '', body, flags=re.IGNORECASE)
    if not term:
        content=markdown_html(body,prefix=link+' ',footnotes=footnotes,ref_counts=ref_counts)
        if not content:content=link
        return f'<div class="footnote"{target}>{content}</div>'
    content=markdown_html(body,prefix=link+heading+' ',footnotes=footnotes,ref_counts=ref_counts)
    return f'<div class="footnote"{target}>{content}</div>'

def db_open():
    db=translator.db_open(DB)
    active_connections=getattr(REQUEST_DATABASES,'connections',None)
    if active_connections is not None:active_connections.append(db)
    db.executescript('''CREATE TABLE IF NOT EXISTS app_units(
      book TEXT NOT NULL, unit INTEGER NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
      verses INTEGER NOT NULL, words INTEGER NOT NULL, boundary_type TEXT NOT NULL,
      boundary_evidence TEXT NOT NULL, boundary_note TEXT NOT NULL, status TEXT NOT NULL,
      PRIMARY KEY(book,unit));
      CREATE TABLE IF NOT EXISTS app_books(
      book TEXT PRIMARY KEY, primary_language TEXT NOT NULL, source_file TEXT NOT NULL,
      updated_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS validation_results(
      translation_id INTEGER NOT NULL REFERENCES translations(id) ON DELETE CASCADE,
      check_type TEXT NOT NULL, error_count INTEGER NOT NULL DEFAULT 0,
      overridden INTEGER NOT NULL DEFAULT 0, details_json TEXT NOT NULL DEFAULT '[]',
      checked_at TEXT NOT NULL, check_version TEXT NOT NULL DEFAULT 'v1',
      PRIMARY KEY(translation_id,check_type));''')
    validation_columns={row[1] for row in db.execute('PRAGMA table_info(validation_results)')}
    if 'check_version' not in validation_columns:
        db.execute("ALTER TABLE validation_results ADD COLUMN check_version TEXT NOT NULL DEFAULT 'v1'")
    db.commit()
    return db

def close_request_databases(method):
    """Close every SQLite connection opened while handling one HTTP request."""
    @wraps(method)
    def wrapped(self,*args,**kwargs):
        previous=getattr(REQUEST_DATABASES,'connections',None)
        owned=[]
        REQUEST_DATABASES.connections=owned
        try:
            return method(self,*args,**kwargs)
        finally:
            for connection in reversed(owned):
                try:connection.close()
                except sqlite3.Error:pass
            if previous is None:
                try:del REQUEST_DATABASES.connections
                except AttributeError:pass
            else:REQUEST_DATABASES.connections=previous
    return wrapped

REQUESTED_UNIT_OVERRIDES={
    'Gen':[('1:1','1:5'),('1:6','1:8'),('1:9','1:13'),
           ('1:14','1:19'),('1:20','1:23')],
    'John':[('1:1','1:13')],
    'Josh':[('21:1','21:45')],
    '1Sam':[('22:1','22:5'),('25:44','26:9')],
    '1Chr':[('1:1','1:23'),('1:24','1:42'),('2:1','2:20'),
            ('2:27','2:55'),('3:1','3:9'),('5:27','5:41'),
            ('6:1','6:15'),('6:16','6:34'),('6:35','6:66'),
            ('7:1','7:29'),('8:1','8:28'),('9:1','9:32'),
            ('11:26','11:47'),('12:20','12:41'),('14:1','14:17'),
            ('15:1','15:29'),('23:1','23:20'),('27:1','27:34'),
            ('28:1','28:21')],
    '2Chr':[('3:1','3:17'),('4:1','4:22'),('5:1','5:10'),('10:1','10:14'),('10:15','10:19')],
    'Ezra':[('4:8','4:16'),('4:17','4:22'),('5:6','5:17'),('6:1','6:12'),('9:3','10:1')],
    'Job':[('30:28','31:8')],
    'Jer':[('42:18','42:22'),('43:1','43:7'),('43:8','43:13'),('44:1','44:6')],
    'Lam':[('3:1','3:18')],
    'Phlm':[('1:17','1:18'),('1:19','1:19'),('1:20','1:23'),('1:24','1:25')],
}

def apply_requested_unit_overrides(units, source_verses, requested):
    """Apply user-requested translation unit groupings to stored boundaries."""
    result=[]
    ordered_addresses=sorted(source_verses)
    address_positions={address:index for index,address in enumerate(ordered_addresses)}
    def groups(addresses):
        groups=[]
        for address in sorted(addresses):
            if not groups or address_positions[address] != address_positions[groups[-1][-1]]+1:
                groups.append([])
            groups[-1].append(address)
        return groups
    def make_row(start,end,metadata):
        first,last=verse(start),verse(end)
        covered=[(address,text) for address,text in source_verses.items()
                 if first<=address<=last]
        return (0,start,end,len(covered),sum(len(text.split()) for _,text in covered),*metadata)
    for start,end in requested:
        if any(verse(start)<=address<=verse(end) for address in source_verses):
            result.append(make_row(start,end,('custom_translation_unit','requested_unit_boundary',
                                              'user_requested_book_grouping','provisional')))
    for row in units:
        first,last=verse(row[1]),verse(row[2])
        overlaps=any(first<=verse(end) and last>=verse(start) for start,end in requested)
        if not overlaps:
            result.append(row)
            continue
        leftover=[address for address in ordered_addresses if first<=address<=last
                  and not any(verse(start)<=address<=verse(end) for start,end in requested)]
        for refs in groups(leftover):
            result.append(make_row(f'{refs[0][0]}:{refs[0][1]}',
                                   f'{refs[-1][0]}:{refs[-1][1]}',row[5:]))
    covered=set()
    for row in result:
        first,last=verse(row[1]),verse(row[2])
        covered.update(address for address in ordered_addresses if first<=address<=last)
    for refs in groups(set(ordered_addresses)-covered):
        result.append(make_row(f'{refs[0][0]}:{refs[0][1]}',
                               f'{refs[-1][0]}:{refs[-1][1]}',
                               ('custom_translation_unit','recovered_source_gap',
                                'retained_source_verse_outside_requested_ranges','provisional')))
    result.sort(key=lambda row:verse(row[1]))
    return [(i,*row[1:]) for i,row in enumerate(result,1)]

def merge_short_incomplete_units(db,book,units):
    """Fold short uncompleted units backward without changing completed units."""
    if not units:return units
    completed={(start,end) for start,end in db.execute(
        "SELECT start_verse,end_verse FROM translations WHERE book=? AND status='complete'",(book,))}
    groups=[]
    old_ranges={(row[1],row[2]) for row in units}
    for row in units:
        key=(row[1],row[2])
        is_complete=key in completed
        if is_complete:
            groups.append(([row],True))
        elif (row[3] <= 2 and groups and not groups[-1][1]
              and row[5] != 'custom_translation_unit'
              and groups[-1][0][-1][5] != 'custom_translation_unit'):
            groups[-1][0].append(row)
        else:
            groups.append(([row],False))
    merged=[]
    for rows,_fixed in groups:
        first,last=rows[0],rows[-1]
        if len(rows)==1:
            merged.append((0,*first[1:]))
            continue
        start,end=first[1],last[2]
        merged.append((0,start,end,sum(row[3] for row in rows),sum(row[4] for row in rows),
                       'contextual_merge','adjacent_short_units',
                       'one_or_two_verse_unit_joined_to_previous_incomplete_unit','provisional'))
    merged=[(index,*row[1:]) for index,row in enumerate(merged,1)]
    if merged==units:return units
    new_ranges={(row[1],row[2]) for row in merged}
    with db:
        db.execute('DELETE FROM app_units WHERE book=?',(book,))
        db.executemany('INSERT INTO app_units VALUES (?,?,?,?,?,?,?,?,?,?)',[
          (book,*row) for row in merged])
        for start,end in old_ranges-new_ranges:
            db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
              WHERE book=? AND start_verse=? AND end_verse=?
                AND status NOT IN ('complete','superseded')''',
              ('Merged into a preceding short translation unit for added context.',
               translator.utc(),book,start,end))
    return merged

def corpus_for(book):
    DATA.mkdir(exist_ok=True)
    cache=DATA/'sources'; cache.mkdir(exist_ok=True)
    db=db_open()
    saved=db.execute('SELECT primary_language,source_file FROM app_books WHERE book=?',(book,)).fetchone()
    if saved and Path(saved[1]).is_file():
        path=Path(saved[1])
        units=db.execute('SELECT unit,start,end,verses,words,boundary_type,boundary_evidence,boundary_note,status FROM app_units WHERE book=? ORDER BY unit',(book,)).fetchall()
        if book in REQUESTED_UNIT_OVERRIDES:
            source_verses=segmenter.parse_tsv(path)
            requested=list(REQUESTED_UNIT_OVERRIDES[book])
            if book=='2Chr':
                chapter_verses={}
                for chapter,number in source_verses:
                    if chapter>=11:
                        chapter_verses.setdefault(chapter,[]).append(number)
                requested.extend((f'{chapter}:{min(numbers)}',f'{chapter}:{max(numbers)}')
                                 for chapter,numbers in sorted(chapter_verses.items()))
            adjusted=apply_requested_unit_overrides(units,source_verses,requested)
            if adjusted!=units:
                current={(row[1],row[2]) for row in adjusted}
                custom_ranges=set(requested)
                with db:
                    db.execute('DELETE FROM app_units WHERE book=?',(book,))
                    db.executemany('INSERT INTO app_units VALUES (?,?,?,?,?,?,?,?,?,?)',[
                      (book,*row) for row in adjusted])
                    for tid,start,end in db.execute(
                            "SELECT id,start_verse,end_verse FROM translations WHERE book=? AND status!='superseded'",
                            (book,)).fetchall():
                        first,last=verse(start),verse(end)
                        intersects=any(first<=verse(target_end) and last>=verse(target_start)
                                       for target_start,target_end in custom_ranges)
                        if intersects and (start,end) not in current:
                            db.execute("UPDATE translations SET status='superseded',error=?,updated_at=? WHERE id=?",
                                       (f'Replaced by the requested {book} translation units.',translator.utc(),tid))
                units=adjusted
        if book=='2Kgs':
            old_first=('22:3','22:15')
            old_next=('22:16','23:8')
            current={(row[1],row[2]) for row in units}
            if old_first in current and old_next in current:
                source_verses=segmenter.parse_tsv(path)
                changes={old_first:('22:3','22:13'),old_next:('22:14','23:8')}
                updated=[]
                for row in units:
                    start,end=changes.get((row[1],row[2]),(row[1],row[2]))
                    first,last=verse(start),verse(end)
                    contained=[(address,text) for address,text in source_verses.items()
                               if first<=address<=last]
                    updated.append((row[0],start,end,len(contained),
                                    sum(len(text.split()) for _,text in contained),*row[5:]))
                with db:
                    db.execute('DELETE FROM app_units WHERE book=?',(book,))
                    db.executemany('INSERT INTO app_units VALUES (?,?,?,?,?,?,?,?,?,?)',[
                      (book,*row) for row in updated])
                    db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
                      WHERE book='2Kgs' AND status!='superseded'
                        AND (start_verse='22:3' AND end_verse='22:15'
                             OR start_verse='22:16' AND end_verse='23:8')''',
                      ('Replaced by 2 Kings units with 22:14–15 moved into the next chunk.',translator.utc()))
                units=updated
        if book not in ('Ps','Lev','Num','Deut','2Sam','1Kgs',*translator.LITERARY_SOURCES):
            units=merge_short_incomplete_units(db,book,units)
            return units,path,saved[0]
        if book in translator.LITERARY_SOURCES:return units,path,saved[0]
        if book=='Ps':
            verses=segmenter.parse_tsv(path);breaks={}
        elif book=='Lev':
            source_xml=cache/'Lev.xml'
            if not source_xml.is_file():return units,path,saved[0]
            verses,breaks,_=segmenter.parse_oshb(source_xml)
        elif book in ('Deut','2Sam','1Kgs'):
            source_xml=cache/f'{book}.xml'
            if not source_xml.is_file():return units,path,saved[0]
            verses,breaks,_=segmenter.parse_oshb(source_xml)
        else:
            verses=segmenter.parse_tsv(path);breaks={}
        rebuilt=segmenter.build_units(verses,breaks,{},saved[0],'greek',450,50,
                                      psalm_units=book=='Ps',book=book)
        for row in rebuilt:row['book']=book
        expected=[(row['start'],row['end']) for row in rebuilt]
        current=[(row[1],row[2]) for row in units]
        if current==expected:
            units=merge_short_incomplete_units(db,book,units)
            return units,path,saved[0]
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
            elif book=='2Sam':
                for tid,start,end,state in db.execute(
                        "SELECT id,start_verse,end_verse,status FROM translations WHERE book='2Sam' AND status!='superseded'").fetchall():
                    roster_overlap=verse(start)<=(23,38) and verse(end)>=(23,24)
                    if roster_overlap and (start,end)!=('23:24','23:38'):
                        db.execute("UPDATE translations SET status='superseded',error=?,updated_at=? WHERE id=?",
                                   ('Replaced by the unified 2 Samuel 23:24–38 translation unit.',translator.utc(),tid))
            elif book=='1Kgs':
                for tid,start,end,state in db.execute(
                        "SELECT id,start_verse,end_verse,status FROM translations WHERE book='1Kgs' AND status!='superseded'").fetchall():
                    roster_overlap=verse(start)<=(4,19) and verse(end)>=(4,1)
                    chapter_transition_overlap=(verse(start)<=(9,9) and verse(end)>=(8,54))
                    valid_transition_units={('8:54','8:66'),('9:1','9:9')}
                    if ((roster_overlap and (start,end)!=('4:1','4:19'))
                            or (chapter_transition_overlap and (start,end) not in valid_transition_units)):
                        reason=('Replaced by the unified 1 Kings 4:1–19 translation unit.'
                                if roster_overlap else
                                'Replaced by 1 Kings units with 9:1 beginning the 9:1–9:9 chunk.')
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
        units=merge_short_incomplete_units(db,book,units)
        return units,path,saved[0]
    if book in translator.LITERARY_SOURCES:
        raise ValueError(f'{BOOK_FULL_NAMES.get(book,book)} is not registered. Prepare and register its original-language source first.')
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
    rows=[(u['unit'],u['start'],u['end'],u['verses'],u['words'],u['boundary_type'],
           u['boundary_evidence'],u['boundary_note'],u['status']) for u in units]
    return merge_short_incomplete_units(db,book,rows),tsv,lang

def verse(s):
    m=re.fullmatch(r'(\d+):(\d+)',s.strip())
    if not m: raise ValueError('Enter a passage such as 1:1-1:5.')
    return int(m[1]),int(m[2])

def display_verse_label(start,end,current_chapter=None):
    first=start if isinstance(start,tuple) else verse(start)
    last=end if isinstance(end,tuple) else verse(end)
    if first==last:return str(first[1]) if current_chapter in (None,first[0]) else f'{first[0]}:{first[1]}'
    if first[0]==last[0]:
        return f'{first[1]}–{last[1]}' if current_chapter in (None,first[0]) else f'{first[0]}:{first[1]}–{last[1]}'
    return f'{first[0]}:{first[1]}–{last[0]}:{last[1]}'

JOB_SPEAKER_INTRO_RE=re.compile(
    r'^\s*(?:(?:Then|Now)\s+)?(?:Job|Eliphaz|Bildad(?: the Shuhite)?|'
    r'Zophar(?: the Naamathite)?|Elihu|Yahweh|the LORD|God|the accuser|'
    r'his wife|a messenger|the messenger)\b[^:\n]*\b'
    r'(?:answered|replied|responded|said|spoke|began to speak|'
    r'continued(?: his)? (?:discourse|speaking))\b[^:\n]*:',
    re.IGNORECASE)
JOB_SPEECH_END_RE=re.compile(
    r'\b(?:thus|so)\s+(?:ended|concluded|finished)\s+the words of\b|'
    r'\bthe words of\b.*?\b(?:are|were)\s+(?:ended|concluded|finished)\b',
    re.IGNORECASE)
JOB_NESTED_SPEECH_INTRO_RE=re.compile(r'\bI will say to God:\s*$',re.IGNORECASE)
JOB_OUTER_QUOTE_ENDS={(10,22),(14,22),(26,14),(28,28),(31,40),(33,33),(35,16),(37,24),(41,26)}
CONTINUING_QUOTE_CLOSERS={'Jer':{(2,28):'”',(3,17):'’”'}}
CONTINUING_QUOTE_OPENINGS={'Jer':{(3,18):'“‘'}}
QUOTE_BOUNDARY_OVERRIDES={'Jer':{(4,4):None,(4,7):'”',(7,15):None,(7,19):'”',
                                 (8,9):None,(8,15):'”',(8,16):None,
                                 (9,6):None,(29,14):'”',(31,23):None},
                           'Rom':{(3,12):None,(3,14):None,(3,17):None},
                           'Rev':{(2,13):None,(2,17):'”',(2,29):'”',(3,6):'”',(3,13):'”',(3,22):'”'},
                           'Deut':{(1,22):None,(1,23):'”'},
                           'Josh':{(4,7):'”',(4,24):'”'},
                           '1Kgs':{(1,13):None},
                           '2Kgs':{(4,25):None},
                           'Dan':{(2,45):'”',(4,13):None,(4,14):'”',(4,24):'”',(9,27):'”',
                                  (10,21):None},
                           'Hos':{(2,17):None},
                           'Zeph':{(1,9):None},
                           'Zech':{(8,23):None,(12,6):None},
                           'Acts':{(2,21):None,(3,16):None,(3,26):'”',(7,8):None,
                                   (7,53):'”',(10,43):'”',(22,16):None},
                           '1Chr':{(17,10):None},
                           'Song':{(2,14):None,(2,15):'”'},
                           'Odyssey':{(2,128):'”',(3,195):'”'},
                           'Num':{(19,22):'”',(20,24):None,
                                  (23,7):None,(23,10):'”',
                                  (27,11):'”',(27,23):'”',(29,39):'’”',
                                  (35,8):'”',(35,29):None}}

def quote_closers(active):
    return ''.join('’' if opening=='‘' else '”' for opening in reversed(active))

def append_quote_closers(text,closers):
    """Put generated closing quotes before trailing footnote references."""
    marker=re.search(r'((?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])+\s*)$',text)
    if marker:return text[:marker.start()]+closers+text[marker.start():]
    return text+closers

def preserve_continuing_outer_quotes(book,spans):
    """Preserve known nested quote continuity across verse and chunk boundaries."""
    endings=CONTINUING_QUOTE_CLOSERS.get(book,{})
    openings=CONTINUING_QUOTE_OPENINGS.get(book,{})
    if not endings and not openings:return spans
    marker_suffix=r'(?:(?:\ue000\d+\ue001)|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])*\s*$'
    for span in spans:
        closers=endings.get(verse(span[1]))
        if closers:
            span[2]=re.sub(re.escape(closers)+r'(?='+marker_suffix+')','',span[2],count=1)
        opening=openings.get(verse(span[0]))
        if opening:
            leading=len(span[2])-len(span[2].lstrip())
            current=span[2][leading:]
            if not current.startswith(opening):
                if opening.startswith('“‘') and current.startswith('“'):
                    span[2]=span[2][:leading]+'“‘'+current[1:]
                else:span[2]=span[2][:leading]+opening+current
    return spans

def apply_quote_boundary_overrides(book,spans,original_ends=None):
    """Apply explicit editorial quote boundaries before quote-state tracking."""
    overrides=QUOTE_BOUNDARY_OVERRIDES.get(book,{})
    if not overrides:return spans
    for span in spans:
        boundary=verse((original_ends or {}).get(verse(span[0]),span[1]))
        if book=='Rev' and verse(span[0])==(2,18):
            span[2]=re.sub(r'(?m)(^|\n\n)(?=This is what the Son of God says)',r'\1“',span[2],count=1)
        if book=='Rev' and verse(span[0])==(3,1):
            span[2]=re.sub(r'(?m)(^|\n\n)(?=This is what the one who holds the seven spirits)',r'\1“',span[2],count=1)
        if book=='Num' and verse(span[0])==(34,2):
            span[2]=span[2].replace('instructions: When you', 'instructions: ‘When you', 1)
        if book=='Num' and boundary==(34,12):
            span[2]=re.sub(r'”(?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])*\s*$)', '’”', span[2], count=1)
        if book=='Num' and boundary==(35,34):
            span[2]=re.sub(r'”(?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])*\s*$)', '’”', span[2], count=1)
        if book=='Num' and boundary==(28,30):
            span[2]=re.sub(r'’”(?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])*\s*$)', '', span[2], count=1)
        if book=='Jer' and verse(span[0])==(47,7):
            span[2]=re.sub(r'^(\s*)[“‘]', r'\1', span[2], count=1)
        if book=='Jer' and boundary==(17,22):
            span[2]=append_quote_closers(span[2],'”')
        if book=='Jer' and boundary==(17,27):
            span[2]=append_quote_closers(span[2],'”')
        if book=='Jer' and boundary==(26,18):
            span[2]=append_quote_closers(span[2],'’')
        if book=='Jer' and boundary==(27,11):
            span[2]=re.sub(r'”’”(?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\])*\s*$)', '’', span[2], count=1)
        if book=='Jer' and boundary==(27,16):
            span[2]=append_quote_closers(span[2],'”')
        if book=='1Chr' and verse(span[0])==(17,10):
            span[2]=re.sub(r'(?m)^“‘(?=I also declare to you)', '', span[2], count=1)
        if book=='Dan' and verse(span[0])==(3,31):
            span[2]=span[2].replace('earth: May your well-being increase!',
                                    'earth: “May your well-being increase!',1)
        if book=='Jer' and boundary==(29,4):
            text=span[2].lstrip()
            if not text.startswith('“'):text='“'+text
            span[2]=text
        if book=='Jer' and boundary in {(29,5),(29,8)}:
            text=span[2].lstrip()
            if text.startswith('“'):text='‘'+text[1:]
            span[2]=text
        if book=='Jer' and boundary==(29,7):
            span[2]=re.sub(
                r'”(?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])?\s*$)',
                '’',span[2],count=1)
        if book=='Jer' and boundary==(29,9):
            span[2]=re.sub(r'”(?=\s+declares the LORD\.)','’',span[2],count=1)
        if book=='Jer' and boundary==(9,3):
            span[2]=span[2].lstrip()
            if not span[2].startswith('“'):span[2]='“'+span[2]
        if book=='Jer' and boundary==(9,5):
            span[2]=span[2].replace('who I am. This is the declaration',
                                    'who I am.” This is the declaration',1)
        if book=='Jer' and boundary==(9,8):
            text=span[2].lstrip()
            if text.startswith('“'):text=text[1:]
            span[2]=text.replace('“','‘').replace('”','’')
        if book=='Jer' and boundary==(10,19):
            text=span[2].lstrip()
            if text.startswith('“'):text=text[1:]
            span[2]=text.replace('‘This is my suffering, and I must bear it.’',
                                 '“This is my suffering, and I must bear it.”',1)
        if book=='Jer' and boundary==(10,20):
            text=span[2].lstrip()
            if text.startswith('“'):text=text[1:]
            span[2]=re.sub(r'”(?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])*\s*$)','',text,count=1)
        if book=='Jer' and boundary==(7,19):
            for phrase in (
                'But am I the one they are really hurting by provoking me?',
                'Aren’t they hurting themselves, bringing shame upon their own faces?',
            ):
                opening='““' if phrase.startswith('But am I') else '“'
                span[2]=span[2].replace(phrase,opening+phrase+'”',1)
        if book=='Jer' and boundary==(7,20):
            span[2]=span[2].replace('says: Look!','says: “Look!',1)
            if span[2].rstrip().endswith('put out.'):
                span[2]=span[2].rstrip()+'”'
        if book=='Acts' and boundary==(7,32):
            span[2]=span[2].replace(
                '“I am the God of your ancestors, the God of Abraham, Isaac, and Jacob.”',
                '“‘I am the God of your ancestors, the God of Abraham, Isaac, and Jacob.’',1)
            span[2]=re.sub(
                r'\s*Moses began to tremble with fear and did not dare to look\.',
                '\\n\\n“Moses began to tremble with fear and did not dare to look.',
                span[2],count=1)
        if book=='Acts' and verse(span[0])==(13,26) and not span[2].lstrip().startswith('“'):
            leading=len(span[2])-len(span[2].lstrip())
            span[2]=span[2][:leading]+'“'+span[2][leading:]
        if book=='Acts':
            span[2]=span[2].replace('“You are my son;', '‘You are my son;',1)
            span[2]=span[2].replace('today I have become your father.”',
                                    'today I have become your father.’',1)
            span[2]=span[2].replace('“I will give you', '‘I will give you',1)
            span[2]=span[2].replace('blessings promised to David.”',
                                    'blessings promised to David.’',1)
            span[2]=span[2].replace('“You will not let your faithful one experience bodily decay.”',
                                    '‘You will not let your faithful one experience bodily decay.’',1)
            span[2]=span[2].replace('“Look, you who treat this with contempt!',
                                    '‘Look, you who treat this with contempt!',1)
            span[2]=span[2].replace('even if someone explained it fully to you.”',
                                    'even if someone explained it fully to you.’”',1)
        if book=='Acts' and verse(span[0])==(7,51) and not span[2].lstrip().startswith('“'):
            leading=len(span[2])-len(span[2].lstrip())
            span[2]=span[2][:leading]+'“'+span[2][leading:]
        if book=='Acts' and '“Heaven' in span[2]:
            span[2]=span[2].replace('“Heaven', '“‘Heaven',1)
        if book=='Acts' and boundary==(7,50):
            span[2]=span[2].replace('all these things?”','all these things?’',1)
        if boundary not in overrides:continue
        closer=overrides[boundary]
        if closer is None:
            span[2]=re.sub(
                r'[”’](?=(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])*\s*$)',
                '',span[2],count=1)
        elif (not span[2].rstrip().endswith(closer) or boundary in {(7,19),(29,14)}
              or (book=='Dan' and boundary in {(4,14),(4,24)})
              or (book=='Acts' and boundary==(10,43))):
            span[2]=append_quote_closers(span[2],closer)
    return spans

def normalize_quote_boundary_output(book,spans):
    """Render nested speech marks at Jeremiah 7:19 after verse-level repetition."""
    if book!='Jer':return spans
    for span in spans:
        if verse(span[0])==(13,12):
            span[2]=span[2].replace('‘When they say to you', '“When they say to you', 1)
        if verse(span[0])==(27,9):
            span[2]=span[2].replace('‘You will not serve the king of Babylon.’',
                                    '“You will not serve the king of Babylon.”',1)
        if verse(span[0]) in {(27,17),(27,18)}:
            span[2]=re.sub(r'^(\s*)“‘‘', r'\1“‘', span[2], count=1)
        if verse(span[1])!=(7,19):continue
        text=span[2]
        text=text.replace('““But am I','“‘But am I',1)
        text=re.sub(r'me\?”((?:\ue000\d+\ue001)*) declares the LORD\.',
                    r'me?’\1 declares the LORD.',text,count=1)
        text=re.sub(r'(declares the LORD\.(?:\ue000\d+\ue001)*) “Aren’t',
                    r'\1 ‘Aren’t',text,count=1)
        text=re.sub(r'(bringing shame upon their own faces\?)””(?=\s*(?:\ue000\d+\ue001|[⁰¹²³⁴⁵⁶⁷⁸⁹]|\[\d+\]|\[[A-Za-z]\])?\s*$)',
                    r'\1’”',text,count=1)
        span[2]=text
    return spans

def job_quote_state_before(db,before):
    """Recover Job's open speech quote state from earlier completed units."""
    rows=db.execute('''SELECT MAX(id),start_verse,end_verse FROM translations
        WHERE book='Job' AND status='complete' GROUP BY start_verse,end_verse''').fetchall()
    rows=sorted((row for row in rows if verse(row[2])<before),key=lambda row:verse(row[1]))
    active=[]
    for translation_id,_,_ in rows:
        spans=db.execute('''SELECT start_verse,end_verse,translated_text FROM spans
            WHERE translation_id=? ORDER BY ordinal''',(translation_id,)).fetchall()
        was_speaking=bool(active) or bool(spans and JOB_SPEAKER_INTRO_RE.match(spans[0][2] or ''))
        _,active=repeat_open_quotes_at_verse_breaks(spans,active,job_mode=True)
        if (was_speaking and not active and spans
                and verse(spans[-1][1]) not in JOB_OUTER_QUOTE_ENDS
                and job_unit_continues_speech(db,translation_id)):
            if spans and (spans[-1][2] or '').rstrip().endswith('”'):
                active=['“']
    return active

def job_spans_after(db,after):
    rows=db.execute('''SELECT MAX(id),start_verse,end_verse FROM translations
        WHERE book='Job' AND status='complete' GROUP BY start_verse,end_verse''').fetchall()
    following=[]
    for translation_id,_,_ in rows:
        for span in db.execute('''SELECT start_verse,end_verse,translated_text FROM spans
                WHERE translation_id=? ORDER BY ordinal''',(translation_id,)).fetchall():
            if verse(span[0])>after:following.append(span)
    return sorted(following,key=lambda span:(verse(span[0]),verse(span[1])))

def job_unit_continues_speech(db,translation_id):
    row=db.execute('SELECT end_verse FROM translations WHERE id=?',(translation_id,)).fetchone()
    if not row:return False
    following=job_spans_after(db,verse(row[0]))
    if not following:return False
    text=following[0][2] or ''
    return not JOB_SPEAKER_INTRO_RE.match(text)

def continue_job_speech_at_chunk_end(db,translation_id,spans,active,was_speaking):
    if active or not was_speaking or not job_unit_continues_speech(db,translation_id) or not spans:
        return active
    if verse(spans[-1][1]) in JOB_OUTER_QUOTE_ENDS:return active
    text=spans[-1][2] or '';trimmed=text.rstrip()
    if not trimmed.endswith('”'):return active
    spans[-1][2]=trimmed[:-1]+text[len(trimmed):]
    return ['“']

def job_quote_ends_at_speaker_change(db,after,active):
    """Whether Job's currently open speech ends at a later speaker cue."""
    if not active:return False
    following=job_spans_after(db,after)
    return bool(following and JOB_SPEAKER_INTRO_RE.match(following[0][2] or ''))

def dan_quote_context(unit_start,spans):
    """Apply Daniel 4's known quote depth at the cross-chunk letter boundary."""
    initial_state=None
    if verse(unit_start) in {(11,1),(11,24),(12,4)}:
        initial_state=['“']
    if verse(unit_start)==(4,14):
        initial_state=['“','‘','“']
        for span in spans:
            if verse(span[0])==(4,14):
                continue
            leading=len(span[2])-len(span[2].lstrip())
            if span[2][leading:].startswith('“'):
                span[2]=span[2][:leading]+'‘'+span[2][leading+1:]
    state_overrides={(4,6):['“','‘']} if any(verse(span[0])==(4,6) for span in spans) else None
    return initial_state,state_overrides

def continuing_quote_state_overrides(book,spans):
    if book=='Rev':
        targets={(2,14),(3,2),(3,8),(3,15)}
        overrides={verse(span[0]):['“'] for span in spans if verse(span[0]) in targets}
        if overrides:return overrides
    return None

def repeat_open_quotes_at_verse_breaks(spans,active=None,job_mode=False,state_overrides=None):
    """Repeat active curly quotation marks when verse spans force a new line."""
    active=list(active or [])
    rendered=[]
    for original in spans:
        span=list(original);text=span[2] or ''
        if state_overrides and verse(span[0]) in state_overrides:
            active=list(state_overrides[verse(span[0])])
        previous_span_introduces_quote=bool(
            job_mode and active and rendered and rendered[-1][2].rstrip().endswith(':'))
        if job_mode and active and JOB_SPEAKER_INTRO_RE.match(text):
            closers=quote_closers(active)
            if rendered:
                rendered[-1][2]=append_quote_closers(rendered[-1][2].rstrip(),closers)
            active=[]
        whitespace_len=len(text)-len(text.lstrip())
        leading=text[whitespace_len:]
        # A Markdown blockquote prefix is layout syntax, not the first text
        # character. Keep repeated quote marks after it so markdown_html can
        # still recognize and render the blockquote.
        blockquote_prefix=re.match(r'(?:>\s*)+',leading)
        opening_start=whitespace_len+(blockquote_prefix.end() if blockquote_prefix else 0)
        leading=text[opening_start:]
        opening_run=''
        for char in leading:
            if char not in '“‘':break
            opening_run+=char
        skip=0
        if active and not (job_mode and previous_span_introduces_quote and opening_run):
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
                text=(text[:opening_start]+missing_before+opening_run[:length]
                      +missing_after+text[opening_start+length:])
            else:
                repeat=''.join(active)
                text=text[:opening_start]+repeat+text[opening_start:]
                skip=len(repeat)
        i=opening_start+skip
        while i<len(text):
            speech_end=JOB_SPEECH_END_RE.match(text,i) if job_mode and active else None
            if speech_end:
                closers=quote_closers(active)
                prefix=text[:i].rstrip()
                separator=text[len(prefix):i]
                text=prefix+closers+separator+text[i:]
                active=[]
                i=len(prefix)+len(closers)+len(separator)
            if text.startswith('\n\n',i):
                i+=2;continue
            char=text[i]
            paragraph_start=text[text.rfind('\n\n',0,i)+2:i].strip()==''
            repeated_active_open=(char in '“‘' and char in active and paragraph_start)
            nested_intro=(JOB_NESTED_SPEECH_INTRO_RE.search(text[:i]) is not None
                          or previous_span_introduces_quote)
            if char=='“' and active and active[-1]=='“' and (not paragraph_start or nested_intro):
                text=text[:i]+'‘'+text[i+1:]
                active.append('‘')
            elif char=='“' and not repeated_active_open:active.append('“')
            elif char=='‘' and not repeated_active_open:
                opening='“' if len(active)%2==0 else '‘'
                if char!=opening:text=text[:i]+opening+text[i+1:]
                active.append(opening)
            elif char=='”':
                if active:
                    closing='’' if active[-1]=='‘' else '”'
                    if char!=closing:text=text[:i]+closing+text[i+1:]
                    active.pop()
            elif char=='’' and active:
                before=text[i-1] if i else ''
                after=text[i+1] if i+1<len(text) else ''
                j=i+1
                while j<len(text) and text[j].isspace():j+=1
                possessive=bool(before and before.isalnum() and
                                (after.isalnum() or (before.lower()=='s' and after.isspace()
                                 and j<len(text) and text[j].isalnum())))
                if not possessive:
                    if active[-1]=='“':text=text[:i]+'”'+text[i+1:]
                    active.pop()
            i+=1
        if job_mode and verse(span[1]) in JOB_OUTER_QUOTE_ENDS and active:
            text=append_quote_closers(text,quote_closers(active))
            active=[]
        span[2]=text;rendered.append(span)
    return rendered,active

def add_note_marker(text,term,ordinal,fallback=True):
    if (term or '').strip().casefold()=='opening fragment':
        opening=re.match(r'^\s*(?:…|\.\.\.)',text)
        if opening:
            pos=opening.end()
            separator=' ' if pos<len(text) and text[pos].isalnum() else ''
            return text[:pos]+'\ue000'+str(ordinal)+'\ue001'+separator+text[pos:]
    # Note markers inserted earlier in this pass contain their own digits.
    # Do not let a later heading such as "Section 1" match the ordinal inside
    # one of those private marker tokens; keep the masked string the same
    # length so any match offsets still address the original text.
    searchable=re.sub(r'\ue000\d+\ue001',lambda marker:' '*len(marker.group()),text)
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
        match=re.search(pattern,searchable,re.IGNORECASE)
        if match:matches.append(match)
    if not matches:
        matches=[match for word in words if (match:=re.search(r'\b'+re.escape(word)+r'\b',searchable,re.IGNORECASE))]
    match=min(matches,key=lambda item:item.start()) if matches else None
    if not match and not fallback:return None
    pos=match.end() if match else len(text)
    while pos<len(searchable) and re.match(r'\w',searchable[pos:],re.UNICODE):pos+=1
    if re.match(r"[’']s\b",searchable[pos:],re.IGNORECASE):pos+=2
    while pos<len(searchable) and searchable[pos] in '.,;:!?…”’\"\')]}':pos+=1
    return text[:pos]+'\ue000'+str(ordinal)+'\ue001'+text[pos:]

def note_letter(term):
    match=re.fullmatch(r'\s*\[?([A-Za-z])\]?\s*',term or '')
    return match.group(1).lower() if match else None

def strip_literary_edition_markers(book,spans):
    """Remove bracketed source-edition footnote numbers from literary texts.

    These numbers belong to the cited print/HTML edition and do not refer to
    notes stored with our translation. Our own literary notes are rendered
    from their indexed letter or number markers.
    """
    cleaned=[list(span) for span in spans]
    if book in {'Hume Contract','Hume Government','Hume Parliament'}:
        for span in cleaned:
            span[2]=re.sub(r'\s*\[(?:\d{1,4})\]', '', span[2])
    return cleaned

def note_reference_number(term):
    """Read an explicit numeric marker stored as a note heading."""
    value=normalize_markdown_note_references(term).strip()
    superscript='⁰¹²³⁴⁵⁶⁷⁸⁹'
    if value and all(char in superscript for char in value):
        return int(value.translate(str.maketrans(superscript,'0123456789')))
    match=re.fullmatch(r'(?:\[(\d+)\]|(\d+)[.)]?)',value)
    return int(match.group(1) or match.group(2)) if match else None

def note_marker_numbers(note):
    """Resolve marker numbers without mistaking verse-only headings for markers."""
    ordinals=set(note.get('ordinals',[note['ordinal']]))
    # Keep leading superscript/bare marker text intact here; clean_note_text()
    # intentionally strips it for display, but it is needed to map [5]/⁵ to
    # the right stored note when duplicate note rows have different ordinals.
    term=(note.get('term') or '').strip().strip('*_').strip()
    if re.fullmatch(r'\d+\s*[-–—]\s*\d+',term):
        return ordinals
    if re.fullmatch(r'\d+',term):
        value=int(term)
        for start,end in note.get('anchors',[]):
            first,last=verse(start),verse(end)
            if first[0]==last[0] and first[1]<=value<=last[1]:
                return ordinals
    marker=note_reference_number(term)
    return {marker} if marker is not None else ordinals

def note_has_association_term(term):
    """Whether a note term contains words that can be matched to passage text."""
    cleaned=clean_note_text(term,remove_bare_marker=True)
    return bool(re.search(r'\w',cleaned,re.UNICODE))

def footnote_symbol_positions(text):
    """Find standalone symbolic footnote markers, excluding Markdown emphasis."""
    protected=[]
    protected.extend(m.span() for m in re.finditer(r'\*\*.*?\*\*',text,re.S))
    # Treat paired single stars as Markdown emphasis only when the opener
    # follows whitespace or starts the text. A bare footnote asterisk follows
    # a word, so it must not hide later note markers in an accidental pair.
    protected.extend(m.span() for m in re.finditer(r'(?<!\S)\*(?!\*)(?=\S)(.+?)(?<!\s)\*(?!\*)',text,re.S))
    positions=[]
    for index,char in enumerate(text):
        if char not in '*†‡§¶' or (char=='*' and
                ((index and text[index-1]=='*') or (index+1<len(text) and text[index+1]=='*'))):
            continue
        if char=='*' and any(start<=index<end for start,end in protected):continue
        before=text[index-1] if index else ''
        after=text[index+1] if index+1<len(text) else ''
        if before and not before.isspace() and (not after or after.isspace() or after in '.,;:!?…”’)]}'):
            positions.append((index,char))
    return positions

def group_anchored_notes(notes):
    """Combine identical note text while retaining every source ordinal and anchor."""
    groups=[];by_content={}
    for ordinal,start,end,term,body in notes:
        term=normalize_markdown_note_references(term)
        key=(body or '').strip() or ('empty',ordinal)
        group=by_content.get(key)
        if group is None:
            group={'ordinal':ordinal,'ordinals':[],'anchors':[],'anchor_terms':[],'term':term or '','note':body or ''}
            by_content[key]=group;groups.append(group)
        if ordinal not in group['ordinals']:group['ordinals'].append(ordinal)
        anchor=(start,end)
        if anchor not in group['anchors']:group['anchors'].append(anchor)
        if (start,end,term) not in group['anchor_terms']:group['anchor_terms'].append((start,end,term))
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

def raw_verse_segments(raw,initial_chapter=None):
    """Extract marked verse text from raw translation, stopping before notes."""
    lines=(raw or '').splitlines(keepends=True);body_end=len(lines)
    for index,line in enumerate(lines):
        if (re.match(r'^\s*\*\*Notes?\*\*\s*$',line,re.I)
                or re.match(r'^\s*(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])\s+',line)
                or re.match(r'^\s*\*(?!\*)\S',line)):
            body_end=index;break
    body=''.join(lines[:body_end])
    marker=re.compile(r'\*\*(?:(\d+)[:.])?(\d+)(?:\s*[–—-]\s*(?:(\d+)[:.])?(\d+))?\*\*')
    found=list(marker.finditer(body));segments=[]
    current_chapter=(initial_chapter[0] if isinstance(initial_chapter,tuple) else
                     verse(initial_chapter)[0] if initial_chapter else None)
    if not found and current_chapter is not None:
        # Civic documents often mark verses as "Section N." instead of
        # repeating the book/chapter address. Use those headings to recover
        # the same raw segment boundaries used by their chapter:section index.
        section_marker=re.compile(
            r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:Article[ \t]+[IVXLCDM]+,[ \t]*)?'
            r'(?:\*\*)?Section[ \t]+(\d+)\.?(?:\*\*)?[ \t]*')
        sections=list(section_marker.finditer(body))
        for index,section in enumerate(sections):
            first=int(section.group(1))
            stop=sections[index+1].start() if index+1<len(sections) else len(body)
            segments.append(((current_chapter,first),(current_chapter,first),
                             body[section.end():stop]))
        if segments:return segments
    for index,match in enumerate(found):
        chapter=int(match.group(1)) if match.group(1) else current_chapter
        if chapter is None:continue
        first=int(match.group(2));end_chapter=int(match.group(3)) if match.group(3) else chapter
        last=int(match.group(4)) if match.group(4) else first
        stop=found[index+1].start() if index+1<len(found) else len(body)
        segments.append(((chapter,first),(end_chapter,last),body[match.end():stop]))
        current_chapter=end_chapter
    return segments

def raw_segments_for_unit(raw,start,end):
    """Read raw verse segments, including an unlabelled single-verse unit."""
    segments=raw_verse_segments(raw,start)
    if segments:return segments
    first=start if isinstance(start,tuple) else verse(start)
    last=end if isinstance(end,tuple) else verse(end)
    if first!=last:return []
    lines=(raw or '').splitlines(keepends=True)
    body_end=len(lines)
    for index,line in enumerate(lines):
        if (re.match(r'^\s*\*\*Notes?\*\*\s*$',line,re.I)
                or re.match(r'^\s*(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])\s+',line)
                or re.match(r'^\s*\*(?!\*)\S',line)):
            body_end=index
            break
    body=''.join(lines[:body_end]).strip()
    return [(first,last,body)] if body else []

def editable_spans_from_raw(raw,unit_start,unit_end,book,source_verses):
    """Build display spans from explicitly marked verses in a manual raw edit."""
    first,last=verse(unit_start),verse(unit_end)
    segments=raw_segments_for_unit(raw,unit_start,unit_end)
    if not segments or segments[0][0]!=first or segments[-1][1]!=last:return None
    prepared=[];previous=None
    for start,end,text in segments:
        if start<first or end>last or start>end or not text.strip():return None
        if previous is not None and start<=previous:return None
        prepared.append((f'{start[0]}:{start[1]}',f'{end[0]}:{end[1]}',text.strip()))
        previous=end
    return prepared

def restore_raw_note_markers(raw,spans,notes,initial_chapter=None):
    """Restore note references omitted by the verse indexer from edited raw text."""
    if not raw or not spans or not notes:return
    span_start=min((verse(span[0]) for span in spans),default=None)
    span_end=max((verse(span[1]) for span in spans),default=None)
    raw_segments=(raw_segments_for_unit(raw,span_start,span_end) if span_start and span_end
                  else raw_verse_segments(raw,initial_chapter))
    if not raw_segments:return
    def place_at(raw_text,marker_position,raw_start,raw_end,note,source_number=None):
        source_visible,_=emphasis_text_map(raw_text[:marker_position])
        if not source_visible:return
        relevant=[span for span in spans
                  if verse(span[0])<=raw_end and verse(span[1])>=raw_start]
        if not relevant:return
        if source_number is not None:
            source_ordinals=note_marker_numbers(note)
            for span in relevant:
                for marker in INLINE.finditer(span[2]):
                    if marker.group(8) is not None:
                        indexed_number=int(marker.group(8).translate(
                            str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')))
                    elif marker.group(9) is not None:indexed_number=int(marker.group(9))
                    elif marker.group(10) is not None:indexed_number=int(marker.group(10))
                    elif marker.group(11) is not None:indexed_number=ord(marker.group(11).lower())-ord('a')+1
                    else:continue
                    if indexed_number in source_ordinals or indexed_number==note['ordinal']:
                        return
        token=f'\ue000{note["ordinal"]}\ue001'
        if any(token in span[2] for span in relevant):return
        pieces=[];ranges=[];cursor=0
        for span in relevant:
            if pieces and pieces[-1] and span[2] and not pieces[-1][-1].isspace() and not span[2][0].isspace():
                pieces.append(' ');cursor+=1
            begin=cursor;pieces.append(span[2]);cursor+=len(span[2])
            ranges.append((begin,cursor,span))
        combined=''.join(pieces);visible,offsets=emphasis_text_map(combined)
        matched=source_visible
        position=visible.find(matched)
        if position<0:
            # Raw verse ranges can contain wording absent from the indexed
            # span. Preserve the closest exact suffix before the marker.
            source_words=list(re.finditer(r"\S+",matched))
            for word_index in range(max(0,len(source_words)-36),len(source_words)):
                candidate=matched[source_words[word_index].start():]
                found=visible.rfind(candidate)
                if found>=0:
                    position=found;matched=candidate;break
        if position<0 or position+len(matched)>len(offsets):return
        original_offset=offsets[position+len(matched)-1]+1
        destination=next(((span,original_offset-begin) for begin,end,span in ranges
                          if begin<=original_offset<=end),None)
        if destination:
            span,local_offset=destination
            if token not in span[2]:span[2]=span[2][:local_offset]+token+span[2][local_offset:]

    for raw_start,raw_end,raw_text in raw_segments:
        anchored=[note for note in notes if not note_has_association_term(note['term'])
                  and any(verse(anchor_start)<=raw_end and verse(anchor_end)>=raw_start
                          for anchor_start,anchor_end in note['anchors'])]
        if not anchored:continue
        assigned=set()
        for match in INLINE.finditer(raw_text):
            if match.group(8) is not None:
                source_number=int(match.group(8).translate(str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')))
            elif match.group(9) is not None:source_number=int(match.group(9))
            elif match.group(10) is not None:source_number=int(match.group(10))
            elif match.group(11) is not None:source_number=ord(match.group(11).lower())-ord('a')+1
            else:continue
            for note in anchored:
                source_ordinals=note_marker_numbers(note)
                if source_number in source_ordinals:
                    place_at(raw_text,match.start(),raw_start,raw_end,note,source_number)
                    assigned.add(note['ordinal']);break
        # A manually placed asterisk or dagger may be absent from the indexed
        # span. Pair such raw symbols with the remaining unassociated notes in
        # their displayed order so the reader and validator use the edit.
        symbols=footnote_symbol_positions(raw_text)
        remaining=[note for note in anchored if note['ordinal'] not in assigned]
        relevant=[span for span in spans
                  if verse(span[0])<=raw_end and verse(span[1])>=raw_start]
        if symbols and not any(footnote_symbol_positions(span[2]) for span in relevant):
            for note,(position,_) in zip(remaining,symbols):
                place_at(raw_text,position,raw_start,raw_end,note)

def prepare_note_markers(spans,notes,preamble='',preamble_address=None,raw=None):
    """Insert missing note references and return each note's first text position."""
    raw=normalize_markdown_note_references(raw)
    preamble=normalize_markdown_note_references(preamble)
    display_spans=[[s[0],s[1],normalize_markdown_note_references(s[2])] for s in spans]
    # Index responses sometimes add or duplicate quote prefixes. Where the raw
    # text explicitly starts the same verse range with quotes, use its prefix
    # before tracking speech across rendered verse breaks.
    raw_prefixes={(first,last):match.group(0) for first,last,text in raw_verse_segments(raw or '',preamble_address)
                  if (match:=re.match(r'[“‘]+',text.lstrip()))}
    for span in display_spans:
        prefix=raw_prefixes.get((verse(span[0]),verse(span[1])))
        if prefix:
            span[2]=re.sub(r'^(\s*)[“‘]+',lambda m:m.group(1)+prefix,span[2],count=1)
    display_preamble=[preamble_address,preamble_address,preamble] if preamble and preamble_address else None
    restore_raw_note_markers(raw,display_spans,notes,preamble_address)
    searchable=([display_preamble] if display_preamble else [])+display_spans
    ordinal_groups={ordinal:n['ordinal'] for n in notes for ordinal in n['ordinals']}
    number_aliases={number:n['ordinal'] for n in notes
                    for number in note_marker_numbers(n)}
    known_ordinals={note['ordinal'] for note in notes}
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
    def canonical_marker(marker):
        if marker.group(1) is not None:
            number=int(marker.group(1))
            return ordinal_groups.get(number,number)
        number=marker_ordinal(marker,letter_ordinals,digit_map)
        if number is None:return None
        return number_aliases.get(number,ordinal_groups.get(number,number))
    explicit=set()
    for span in searchable:
        explicit.update(number for marker in pattern.finditer(span[2])
                        if (number:=canonical_marker(marker)) is not None)
    for note in notes:
        if note['ordinal'] in explicit and len(note['ordinals'])==1:continue
        if not note_has_association_term(note['term']):continue
        for start,end,term in note.get('anchor_terms',[(s,e,note['term']) for s,e in note['anchors']]):
            if any(verse(span[0])<=verse(end) and verse(span[1])>=verse(start)
                   and any(canonical_marker(marker)==note['ordinal'] for marker in pattern.finditer(span[2]))
                   for span in searchable):continue
            place_note_marker(searchable,start,end,term,note['ordinal'],1 if display_preamble else 0)
    def canonicalize_markers(text):
        def replace(marker):
            number=canonical_marker(marker)
            return f'\ue000{number}\ue001' if number in known_ordinals else marker.group(0)
        return pattern.sub(replace,text)
    for span in searchable:
        span[2]=canonicalize_markers(span[2])
    positions={}
    for note in notes:
        found=None
        for span_index,span in enumerate(searchable):
            marker=next((m for m in pattern.finditer(span[2])
                         if canonical_marker(m)==note['ordinal']),None)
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
    marker=re.compile(r'^\s*(?:\*\*)?(?:\d+[:.])?(\d+)(?:\s*[–—-]\s*\d+)?(?:\*\*)?\s+')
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
    raw=normalize_markdown_note_references(raw)
    spans=[(s[0],s[1],normalize_markdown_note_references(s[2])) for s in spans]
    if not raw or not spans:return spans
    lines=raw.splitlines(keepends=True);body_end=len(lines)
    for index,line in enumerate(lines):
        if (re.match(r'^\s*\*\*Notes?\*\*\s*$',line,re.I)
                or re.match(r'^\s*(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\[\d+\]|\[[A-Za-z]\])\s+',line)
                or re.match(r'^\s*\*(?!\*)\S',line)):
            body_end=index;break
    body=''.join(lines[:body_end])
    marker=re.compile(r'\*\*(?:(\d+)[:.])?(\d+)(?:\s*[–—-]\s*(?:(\d+)[:.])?(\d+))?\*\*')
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
    # An index response can leave the next raw verse marker and its opening
    # words at the end of the preceding indexed span, while indexing the rest
    # of that verse as a separate span. Move that marked prefix to the span
    # whose address it names so the verse boundary renders in the right place.
    raw_addresses={(first[0],first[1]) for first,_,_ in raw_verses if first[0] is not None}
    merged_spans=list(spans)
    inline_address=re.compile(r'\*\*(\d+)[:.](\d+)\*\*')
    for index in range(len(merged_spans)-1):
        start,end,text=merged_spans[index]
        next_start,next_end,next_text=merged_spans[index+1]
        next_address=verse(next_start)
        if verse(end)>=next_address:continue
        for found in inline_address.finditer(text):
            address=(int(found.group(1)),int(found.group(2)))
            if address!=next_address or address not in raw_addresses:continue
            prefix=text[:found.start()].rstrip()
            carried=text[found.end():].strip()
            if not carried:continue
            joiner='' if not next_text or carried[-1].isspace() or next_text[0].isspace() else ' '
            merged_spans[index]=(start,end,prefix)
            merged_spans[index+1]=(next_start,next_end,carried+joiner+next_text)
            break
    # A single raw marker such as 2–4 is one displayed verse range even when
    # sentence-level indexing divided its prose into separate spans.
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
        leading=re.match(r'^\s*\*\*\s*(?:(\d+)[:.])?(\d+)(?:\s*[–—-]\s*(?:(\d+)[:.])?(\d+))?\s*\*\*\s+',span_text)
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
                          if (first[0] or start_ref[0],first[1])==start_ref
                          and (last[0] or first[0] or start_ref[0],last[1])>=start_ref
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
            if len(candidates)==1:
                span_text=restore_raw_paragraph_breaks(span_text,candidates[0][2])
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
            chunk_text=restore_raw_paragraph_breaks(
                span_text[char_start:char_end],candidates[index][2])
            chunks.append((first,last,chunk_text,char_end))
        split.extend((f'{first[0]}:{first[1]}',f'{last[0]}:{last[1]}',text.strip())
                     for first,last,text,_ in chunks)
    return split

def restore_raw_paragraph_breaks(indexed_text,raw_text):
    """Carry raw line, paragraph, and Markdown-list boundaries into spans."""
    visible,offsets=emphasis_text_map(indexed_text)
    raw_visible,raw_offsets=emphasis_text_map(raw_text)
    if visible!=raw_visible:return indexed_text
    breaks={}
    for paragraph in re.finditer(r'\r?\n(?:[ \t]*\r?\n)*',raw_text):
        raw_position=next((j for j,offset in enumerate(raw_offsets)
                           if paragraph.start()<=offset<paragraph.end()),None)
        if raw_position is not None and raw_position<len(offsets):
            breaks[offsets[raw_position]]='\n\n' if len(re.findall(r'\n',paragraph.group()))>1 else '\n'
    # Indexing may flatten a Markdown list into one line. Recover each item's
    # line start from the raw response while matching the same visible text.
    for item in re.finditer(r'(?m)^[ \t]*(?:(?:[-*+])[ \t]+|(?:\d+[.)])[ \t]+)',raw_text):
        raw_position=next((j for j,offset in enumerate(raw_offsets) if offset>=item.start()),None)
        if raw_position is not None and raw_position<len(offsets):
            breaks.setdefault(offsets[raw_position],'\n')
    text=indexed_text
    for position,linebreak in sorted(breaks.items(),reverse=True):
        start=position
        while start>0 and text[start-1].isspace():start-=1
        end=position
        while end<len(text) and text[end].isspace():end+=1
        text=text[:start]+linebreak+text[end:]
    return text

def coalesce_display_spans(spans,raw=None):
    """Combine shared verses, retaining line breaks matched in the raw text."""
    merged=[];raw_visible,raw_offsets=emphasis_text_map(raw or '')
    cursor=0;previous_raw_end=None
    for start,end,text in spans:
        separator=None
        if raw_visible:
            visible,_=emphasis_text_map(text)
            position=raw_visible.find(visible,cursor) if visible else -1
            if position>=0:
                raw_start=raw_offsets[position];raw_end=raw_offsets[position+len(visible)-1]+1
                if previous_raw_end is not None:
                    gap=raw[previous_raw_end:raw_start]
                    if re.search(r'\r?\n[ \t]*\r?\n',gap):separator='\n\n'
                    elif '\n' in gap:separator='\n'
                text=restore_raw_paragraph_breaks(text,raw[raw_start:raw_end])
                previous_raw_end=raw_end;cursor=position+len(visible)
            else:previous_raw_end=None
        if merged:
            prior_start,prior_end,prior_text=merged[-1]
            first,last=verse(start),verse(end)
            if verse(prior_start)<=first<=verse(prior_end):
                joiner=separator if separator is not None else ('' if not prior_text or not text or prior_text[-1].isspace() or text[0].isspace() else ' ')
                if separator is not None:prior_text=prior_text.rstrip();text=text.lstrip()
                merged[-1]=(prior_start,end if last>verse(prior_end) else prior_end,prior_text+joiner+text)
                continue
        merged.append((start,end,text))
    return merged

def strip_amendment_section_labels(book,spans):
    if book!='Amendments':return
    for span in spans:
        section=verse(span[0])[1]
        pattern=r'^\s*(?:\*\*|__)?Section\s+'+str(section)+r'\s*\.(?:\*\*|__)?\s*'
        span[2]=re.sub(pattern,'',span[2],count=1,flags=re.IGNORECASE)

def extend_literary_span_coverage(spans,unit_start,unit_end,source_refs):
    """Cover source addresses through the next estimated paragraph start."""
    refs=sorted(source_refs)
    last=verse(unit_end)
    result=[]
    for index,(start,end,text) in enumerate(spans):
        first=verse(start)
        next_start=next((verse(item[0]) for item in spans[index+1:] if verse(item[0])>first),None)
        stop=min(bisect_left(refs,next_start) if next_start else len(refs),bisect_right(refs,last))
        inferred=refs[stop-1] if stop and refs[stop-1]>=first else verse(end)
        coverage_start=unit_start if index==0 and verse(unit_start)<first else start
        result.append((coverage_start,f'{inferred[0]}:{inferred[1]}',text))
    return result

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

READER_CONTENT_GROUPS=(
    ('Torah',('Gen','Exod','Lev','Num','Deut')),
    ('Writings',('Ps','Prov','Job','Song','Ruth','Lam','Eccl','Esth','Dan','Ezra','Neh','1Chr','2Chr')),
    ('Prophets',('Josh','Judg','1Sam','2Sam','1Kgs','2Kgs','Isa','Jer','Ezek','Hos','Joel',
                'Amos','Obad','Jonah','Mic','Nah','Hab','Zeph','Hag','Zech','Mal')),
    ('New Testament Documents and Letters',tuple(segmenter.NT)),
    ('Arguments',('Iliad','Odyssey','1 Locke','2 Locke','1 Rousseau','2 Rousseau','3 Rousseau','4 Rousseau',
                  'Hume Contract','Hume Government','Hume Parliament')),
    ('Charters and Constitutions',('AthPol','Declaration','US Confederation Articles','Preamble','Constitution','Amendments','RI Charter','RI Constitution')),
)

CLEAR_MODERN_CSS='''
:root{color-scheme:light;--reader-page:#ecefee;--reader-surface:#fff;--reader-surface-soft:#f7faf9;--reader-ink:#202724;--reader-muted:#52615d;--reader-accent:#167b76;--reader-accent-strong:#125f5b;--reader-accent-soft:#edf1ef;--reader-border:#dbe3e0;--reader-focus:#51a69f}
body{background:var(--reader-page);color:var(--reader-ink)}
h1,h2,h3{color:var(--reader-accent-strong)}
form,.panel{background:var(--reader-surface);border-color:var(--reader-border);border-radius:16px;box-shadow:0 2px 10px #1d39320a}
.reader-navigation{box-shadow:none}
button{background:var(--reader-accent);border-color:var(--reader-accent);color:#fff;border-radius:9px;cursor:pointer}
button:hover{background:var(--reader-accent-strong);border-color:var(--reader-accent-strong)}
.reader-navigation a,.reader-navigation .nav-placeholder{color:var(--reader-muted)}
.reader-navigation input{border-color:var(--reader-border);border-radius:9px;color:var(--reader-ink)}
.reader-navigation input:focus-visible{outline:2px solid var(--reader-focus);outline-offset:1px}
.reader-navigation .contents-button{background:var(--reader-surface);color:var(--reader-accent-strong);border-color:var(--reader-border)}
.contents-dialog,.reader-note-dialog{background:var(--reader-surface);border-color:var(--reader-border);color:var(--reader-ink)}
.contents-heading .contents-close,.reader-note-close{background:var(--reader-surface-soft);color:var(--reader-accent-strong);border-color:var(--reader-border)}
.contents-groups a{color:var(--reader-accent-strong)}
.reader-grid{gap:16px}
.panel[aria-label="Chapter text"]{padding:20px 22px}
.reader-notes{background:var(--reader-surface-soft)}
.verse-row{font-family:system-ui,sans-serif;font-size:1.08em;line-height:1.72;color:var(--reader-ink)}
.translation-list{margin:.4em 0 .55em;padding-left:1.6em}.translation-list li{padding-left:.15em;margin:.12em 0}
.verse-ref,.footnote-ref,.footnote-ref a{color:var(--reader-accent-strong)}
.verse-ref[role="button"]:hover,.verse-ref[role="button"]:focus-visible{background:var(--reader-accent-soft);outline-color:var(--reader-focus)}
.psalm-stanza{border-color:var(--reader-border);background:var(--reader-surface-soft);color:var(--reader-accent-strong)}
.footnote{border-color:var(--reader-border);color:var(--reader-ink)}
.footnote:target{background:var(--reader-accent-soft)}
.reader-note-mark{background:transparent;color:var(--reader-accent-strong);border-radius:0;font-weight:600}
.reader-note-mark:hover{text-decoration:underline;text-decoration-thickness:1px}.reader-note-mark:focus-visible{outline:2px solid var(--reader-focus);outline-offset:2px}
.reader-personal-note-text{white-space:pre-wrap;overflow-wrap:anywhere}
.reader-translation-notes-content a{display:inline-block;max-width:100%;overflow-x:auto;white-space:nowrap;vertical-align:bottom}
.reader-personal-note-reference{color:var(--reader-muted);font-size:.82em;font-weight:600;white-space:nowrap}
.reader-note-dialog textarea{border-color:var(--reader-border);border-radius:10px;color:var(--reader-ink)}
@media (orientation:portrait){.reader-grid{gap:10px}.panel[aria-label="Chapter text"]{padding:15px 14px}}
'''

CLEAR_MODERN_CONTROLS_CSS='''
/* Clear Modern controls and quiet footnote markers */
.reader-navigation>a,.reader-navigation>.nav-placeholder{display:inline-flex;align-items:center;justify-content:center;min-height:34px;padding:4px 10px;border:1px solid var(--reader-border);border-radius:9px;background:var(--reader-surface);color:var(--reader-accent-strong);font-weight:600;text-decoration:none;box-shadow:0 1px 3px #1d39320a}
.reader-navigation>a:hover,.reader-navigation>a:focus-visible{background:var(--reader-accent-soft);border-color:var(--reader-focus);outline:0}
.reader-navigation>.nav-placeholder{opacity:.48;box-shadow:none}
.footnote-ref{line-height:0}
.footnote-ref a{display:inline;padding:0;border-radius:0;background:transparent;color:var(--reader-accent-strong);font-size:.78em;font-weight:600;line-height:0;text-align:start;text-decoration:none;white-space:nowrap}
.footnote-ref a:hover,.footnote a[id^="reader-note-ref-"]:hover{background:transparent;color:var(--reader-accent-strong);text-decoration:underline;text-decoration-thickness:1px}
.footnote-ref a:focus-visible,.footnote a[id^="reader-note-ref-"]:focus-visible{background:transparent;color:var(--reader-accent-strong);outline:2px solid var(--reader-focus);outline-offset:2px;border-radius:2px}
.footnote a[id^="reader-note-ref-"]{display:inline;margin-right:.35em;padding:0;border-radius:0;background:transparent;color:var(--reader-accent-strong);font-size:.86em;font-weight:600;text-align:start;text-decoration:none;vertical-align:baseline}
.reader-note-mark{display:inline;vertical-align:super;position:relative;z-index:1;border:0;border-radius:0;padding:0;margin:0 0 0 .12em;background:transparent;color:var(--reader-accent-strong);font-size:.78em;font-weight:600;line-height:0;cursor:pointer}
.reader-note-mark:hover{text-decoration:underline;text-decoration-thickness:1px}.reader-note-mark:focus-visible{outline:2px solid var(--reader-focus);outline-offset:2px}
.reader-personal-note-text{white-space:pre-wrap;overflow-wrap:anywhere}
.reader-personal-footnote strong em,.reader-personal-footnote em strong{font-style:italic}
.reader-personal-note-icon{color:var(--reader-accent);font-size:.9em;margin-right:.4em;text-decoration:none}
.reader-personal-note-icon:hover{text-decoration:underline}
.reader-note-format-tools{display:flex;gap:6px;margin:10px 0 2px}
.reader-note-format-tools button{min-width:38px;min-height:34px;padding:4px 9px;background:var(--reader-surface-soft);border-color:var(--reader-border);color:var(--reader-accent-strong)}
.reader-note-format-tools button:hover,.reader-note-format-tools button:focus-visible{background:var(--reader-accent-soft);border-color:var(--reader-focus);outline:0}
.reader-note-format-tools button[aria-pressed="true"]{background:var(--reader-accent-soft);border-color:var(--reader-accent);box-shadow:inset 0 0 0 1px var(--reader-accent);color:var(--reader-accent-strong)}
.reader-header-actions{display:flex;align-items:center;gap:10px}.reader-header-actions>a{font-size:.86em;white-space:nowrap}.reader-menu{position:relative}.reader-menu-toggle{background:transparent;color:var(--reader-ink);border:0;font-size:1.5em;line-height:1;padding:3px 10px}.reader-menu-toggle:hover{background:var(--reader-accent-soft);color:var(--reader-accent-strong)}
.reader-menu-options{position:absolute;right:0;top:100%;z-index:10;min-width:170px;padding:5px;background:var(--reader-surface);border:1px solid var(--reader-border);border-radius:10px;box-shadow:0 6px 20px #0002}.reader-menu-options[hidden]{display:none}.reader-menu-options button{display:block;width:100%;border:0;background:transparent;color:var(--reader-ink);text-align:left;white-space:nowrap;padding:8px}.reader-menu-options button:hover{background:var(--reader-accent-soft)}.reader-menu-options #reader-notes-sync-status{display:block;padding:2px 8px;max-width:270px;font-size:.78em;line-height:1.35;overflow-wrap:anywhere;color:var(--reader-muted)}
.reader-notes-list-dialog{width:min(600px,calc(100vw - 32px));max-height:75dvh;overflow:auto;box-sizing:border-box;border:1px solid var(--reader-border);border-radius:14px;padding:16px;background:var(--reader-surface);color:var(--reader-ink);box-shadow:0 18px 60px #0005}.reader-notes-list-dialog::backdrop{background:#17231d88}.reader-notes-list-close{background:var(--reader-surface-soft);color:var(--reader-accent-strong)}.reader-notes-list-close:hover,.reader-notes-list-close:focus-visible{background:var(--reader-accent-soft);border-color:var(--reader-focus);color:var(--reader-accent-strong);outline:0}.reader-notes-list-instructions{margin:.45em 0 0;color:var(--reader-muted);font-size:.85em}.reader-notes-list{margin-top:10px}.reader-notes-list-entry{display:flex;flex-direction:column;gap:3px;width:100%;padding:10px 4px;text-align:left;background:transparent;color:var(--reader-ink);border:0;border-bottom:1px solid var(--reader-border);border-radius:0}.reader-notes-list-entry:hover{background:var(--reader-accent-soft)}.reader-notes-list-entry strong{color:var(--reader-accent-strong)}.reader-notes-list-entry span{white-space:pre-wrap;overflow-wrap:anywhere}
@media (orientation:portrait){.reader-navigation>a,.reader-navigation>.nav-placeholder{min-height:30px;padding:3px 6px}}
.reader-navigation>a,.reader-navigation>.nav-placeholder,.reader-navigation button,.reader-navigation input{box-sizing:border-box;height:36px;min-height:0;font-family:inherit;font-size:.84em;line-height:1.2}
.reader-navigation>a,.reader-navigation>.nav-placeholder,.reader-navigation button{font-weight:600}
@media (orientation:portrait){.reader-navigation>a,.reader-navigation>.nav-placeholder,.reader-navigation button,.reader-navigation input{height:32px;font-size:.74em}}
'''

def reader_contents_markup(db,final_only=True):
    """Return Contents navigation for books whose current units are all final."""
    if final_only:
        visible={row[0] for row in db.execute('''SELECT b.book FROM app_books b
        WHERE EXISTS (SELECT 1 FROM app_units u WHERE u.book=b.book)
          AND NOT EXISTS (SELECT 1 FROM app_units u WHERE u.book=b.book AND NOT EXISTS (
            SELECT 1 FROM translations t WHERE t.book=u.book AND t.start_verse=u.start
              AND t.end_verse=u.end AND t.status='complete' AND t.final=1))''')}
    else:
        visible={row[0] for row in db.execute('SELECT book FROM app_books')}
    groups=[]
    for heading,books in READER_CONTENT_GROUPS:
        items=''.join(
            f'<li><a href="/reader?book={urllib.parse.quote(book)}&chapter=1">'
            f'{html.escape(BOOK_LIST_NAMES.get(book,BOOK_FULL_NAMES.get(book,book)))}</a></li>'
            for book in books if book in visible)
        if items:
            groups.append(f'<section><h3>{html.escape(heading)}</h3><ul>{items}</ul></section>')
    button=''
    dialog=f'''<dialog id="reader-contents-dialog" class="contents-dialog" aria-labelledby="reader-contents-title">
<header class="contents-heading"><h2 id="reader-contents-title">Contents</h2><button type="button" class="contents-close" aria-label="Close contents">Close</button></header>
<div class="contents-groups">{''.join(groups)}</div></dialog>'''
    return button,dialog

TRANSLATION_NOTES_TEXT = """\
This work is an act of devotion. It freely gives scriptures in common, contemporary language to readers.

The conveyance of meaning of the original texts to the contemporary reader is chosen over the preservation of specific traditional, historical, poetic, or legal forms, as without the conveyance of meaning, there is no communication. Translations that emphasize these other things, as well as the original texts themselves, are already accessible elsewhere for those who want them.

There are specific choices made about how to render divine names in this text. The personal name of God is rendered "Yahweh". "Yahweh" is the English rendering of the most widely-accepted pronounciation of the tetragrammaton YHWH. The English tradition of rendering YHWH "LORD" is archaic, and furthermore does not communicate the personal sense of the name. *Adonai* is rendered "Sovereign" and *Elyon* is rendered "Most High" when referring to the divine. *Elohim* and *Eloah* are rendered "God". Similar translation choices are made for the Greek.

The notes are made specifically to convey meanings of words and text that would not be immediately familiar to the contemporary English speaker.

This work makes use of AI to perform the basic functions of translation and note-making. Without AI, it would have been impossible for an individual to produce the translations and notes you see here. The translation process is fully auditable, having been developed with fully open-source-ecosystem tools and materials. The project is hosted on GitHub, where you can examine the prompts and code used to produce it.

The spiritual lineage of this product comes out of the Reformation. However, the purpose here - to enable people to read in their common, contemporary, native language - is an officially sanctioned purpose. It ought to be, therefore, acceptable to both Catholics and Protestants.

Reader site: [https://common-texts-reader.host-opt-1994.workers.dev](https://common-texts-reader.host-opt-1994.workers.dev)
Email: [host.opt.1994@gmail.com](mailto:host.opt.1994@gmail.com)
GitHub: [https://github.com/hostopt1994/translation-pipeline](https://github.com/hostopt1994/translation-pipeline)

An Android reader app has also been made. Email if you want to try it, as there is no official Play Store version right now.
"""

def reader_notes_browser_ui(book):
    """Browse personal notes stored by the reader on this device."""
    menu='''<div class="reader-menu"><button type="button" class="reader-menu-toggle" aria-label="More options" aria-haspopup="true" aria-expanded="false">⋮</button><div class="reader-menu-options" hidden><button type="button" id="reader-contents-open">Contents</button><button type="button" data-notes-scope="book">Notes - This Book</button><button type="button" data-notes-scope="all">Notes - All</button><button type="button" id="reader-notes-sync">Sync Notes with Google Drive</button><span id="reader-notes-sync-status" aria-live="polite"></span><button type="button" id="reader-translation-notes-open">Translation Notes</button><button type="button" id="reader-about-open">About Common Texts</button></div></div>'''
    dialog='''<dialog id="reader-notes-list-dialog" class="reader-notes-list-dialog" aria-labelledby="reader-notes-list-title"><header class="reader-note-heading"><h2 id="reader-notes-list-title">Notes</h2><button type="button" class="reader-notes-list-close">Close</button></header><p class="reader-notes-list-instructions">(Click on verse/paragraph numbers in the reader to add notes.)</p><div class="reader-notes-list"></div></dialog>'''
    dialog+='''<dialog id="reader-about" class="reader-notes-list-dialog"><header class="reader-note-heading"><h2>Common Texts</h2><button type="button" id="reader-about-close">Close</button></header><p>© 2027 Jonathan Rodriguez, Son of God.</p><p><strong>Project source code:</strong> Licensed under the <a href="https://opensource.org/license/mit/">MIT License</a>. You may use, copy, modify, publish, distribute, sublicense, and sell copies of the code, provided you include the copyright and permission notice with copies or substantial portions. The code is provided without warranty.</p><p><strong>Original translations and built-in explanatory notes:</strong> Licensed under <a href="https://creativecommons.org/licenses/by-sa/4.0/">Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)</a>. You may share and adapt them, including commercially, if you credit Jonathan Rodriguez, Son of God, link to the license, identify changes, and license adaptations under CC BY-SA 4.0 or a compatible license.</p><p>These grants cover only material Common Texts can license. They do not relicense public-domain works, third-party source editions, third-party code, or other material carrying separate notices; preserve each source’s own attribution and license terms. User-created personal notes are not part of the built-in translation and note license.</p><p>This corpus includes Scripture, Homer’s <em>Iliad</em> and <em>Odyssey</em>, Aristotle’s <em>Constitution of the Athenians</em>, political works by Locke, Rousseau, and Hume, and civic documents from the United States and Rhode Island.</p><p>Source editions include the <a href="https://github.com/openscriptures/morphhb">Open Scriptures Hebrew Bible</a>, <a href="https://sblgnt.com/">SBL Greek New Testament</a>, <a href="https://github.com/byztxt/ByzantineTextform">Robinson–Pierpont Greek New Testament</a>, <a href="https://github.com/PerseusDL/canonical-greekLit">Perseus Digital Library</a>, <a href="https://wikisource.org/">Wikisource</a>, <a href="https://www.gutenberg.org/">Project Gutenberg</a>, and the <a href="https://www.archives.gov/">U.S. National Archives</a>. Perseus Greek texts are CC BY-SA 4.0: credit Perseus and the edition, link to the source repository, and offer corrections to Perseus. Other editions have their own attribution and license requirements.</p></dialog>'''
    dialog+=f'''<dialog id="reader-translation-notes" class="reader-notes-list-dialog" aria-labelledby="reader-translation-notes-title"><header class="reader-note-heading"><h2 id="reader-translation-notes-title">Translation Notes</h2><button type="button" id="reader-translation-notes-close" class="reader-notes-list-close">Close</button></header><div class="reader-translation-notes-content">{markdown_html(TRANSLATION_NOTES_TEXT)}</div></dialog>'''
    script=r'''(()=>{
 const currentBook=__BOOK__,bookNames=__NAMES__,bookOrder=__ORDER__;
 const menu=document.querySelector('.reader-menu'),toggle=menu.querySelector('.reader-menu-toggle'),options=menu.querySelector('.reader-menu-options');
 const syncButton=document.getElementById('reader-notes-sync'),syncStatus=document.getElementById('reader-notes-sync-status');
 const dialog=document.getElementById('reader-notes-list-dialog'),title=document.getElementById('reader-notes-list-title'),list=dialog.querySelector('.reader-notes-list');
 function closeMenu(){options.hidden=true;toggle.setAttribute('aria-expanded','false');}
 const contents=document.getElementById('reader-contents-dialog');document.getElementById('reader-contents-open').addEventListener('click',()=>{closeMenu();contents.showModal();});contents.querySelector('.contents-close').addEventListener('click',()=>contents.close());contents.addEventListener('click',event=>{if(event.target===contents)contents.close();});
 const translationNotes=document.getElementById('reader-translation-notes');document.getElementById('reader-translation-notes-open').addEventListener('click',()=>{closeMenu();translationNotes.showModal();});document.getElementById('reader-translation-notes-close').addEventListener('click',()=>translationNotes.close());translationNotes.addEventListener('click',event=>{if(event.target===translationNotes)translationNotes.close();});
 const about=document.getElementById('reader-about');document.getElementById('reader-about-open').addEventListener('click',()=>{closeMenu();about.showModal();});document.getElementById('reader-about-close').addEventListener('click',()=>about.close());
 toggle.addEventListener('click',()=>{options.hidden=!options.hidden;toggle.setAttribute('aria-expanded',String(!options.hidden));});
 document.addEventListener('click',event=>{if(!menu.contains(event.target))closeMenu();});
 document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!options.hidden){closeMenu();toggle.focus();}});
 dialog.querySelector('.reader-notes-list-close').addEventListener('click',()=>dialog.close());
 dialog.addEventListener('click',event=>{if(event.target===dialog)dialog.close();});
 function openList(scope){
   closeMenu();title.textContent=scope==='book'?'Notes - This Book':'Notes - All';list.replaceChildren();
   let saved=window.CommonTextsNoteStore.read();
   const entries=[];
   for(const [key,text] of Object.entries(saved)){
     const match=/^([^|]+)\|(\d+):(\d+)-(\d+):(\d+)$/.exec(key);
     if(!match||typeof text!=='string'||!text.trim()||(scope==='book'&&match[1]!==currentBook))continue;
     entries.push({book:match[1],chapter:Number(match[2]),verse:Number(match[3]),endChapter:Number(match[4]),endVerse:Number(match[5]),text});
   }
   entries.sort((a,b)=>{let ai=bookOrder.indexOf(a.book),bi=bookOrder.indexOf(b.book);if(ai<0)ai=bookOrder.length;if(bi<0)bi=bookOrder.length;return ai-bi||a.book.localeCompare(b.book)||a.chapter-b.chapter||a.verse-b.verse||a.endChapter-b.endChapter||a.endVerse-b.endVerse;});
   if(!entries.length){const empty=document.createElement('p');empty.textContent='No notes found.';list.append(empty);}
   for(const entry of entries){
     const button=document.createElement('button');button.type='button';button.className='reader-notes-list-entry';
     const ref=document.createElement('strong');let address=`${entry.chapter}:${entry.verse}`;
     if(entry.chapter!==entry.endChapter||entry.verse!==entry.endVerse)address+=entry.chapter===entry.endChapter?`–${entry.endVerse}`:`–${entry.endChapter}:${entry.endVerse}`;
     ref.textContent=`${bookNames[entry.book]||entry.book} ${address}`;
     const text=document.createElement('span');text.textContent=entry.text;button.append(ref,text);
     button.addEventListener('click',()=>{dialog.close();const root=window.READER_ROOT;
       if(typeof root==='string')window.location.href=`${root}${encodeURIComponent(entry.book)}/${entry.chapter}.html?verse=${entry.verse}`;
       else window.location.href=`/reader?ref=${encodeURIComponent(`${entry.book} ${entry.chapter}:${entry.verse}`)}`;
     });list.append(button);
   }
   dialog.showModal();
 }
 options.querySelectorAll('[data-notes-scope]').forEach(button=>button.addEventListener('click',()=>openList(button.dataset.notesScope)));
 syncButton.addEventListener('click',async()=>{
   syncButton.disabled=true;syncButton.textContent='Syncing notes…';syncStatus.textContent='';
   const ok=await window.CommonTextsNoteStore.sync();
   syncButton.disabled=false;syncButton.textContent='Sync Notes with Google Drive';
 });
 window.addEventListener('common-texts-sync-status',event=>{syncStatus.textContent=event.detail.message;});
})();'''.replace('__BOOK__',json.dumps(book)).replace('__NAMES__',json.dumps(BOOK_FULL_NAMES,ensure_ascii=False)).replace('__ORDER__',json.dumps(BOOKS))
    return menu,dialog,script

def reader_note_ui(book,chapter):
    """Client-side personal notes anchored to displayed verse spans."""
    markup='''<dialog id="reader-note-dialog" class="reader-note-dialog" aria-labelledby="reader-note-title">
<header class="reader-note-heading"><h2 id="reader-note-title">Add note</h2><button type="button" class="reader-note-close" aria-label="Close note">Close</button></header>
<div class="reader-note-format-tools" role="toolbar" aria-label="Text formatting"><button type="button" id="reader-note-bold" aria-label="Bold" title="Bold" aria-pressed="false"><strong>B</strong></button><button type="button" id="reader-note-italic" aria-label="Italic" title="Italic" aria-pressed="false"><em>I</em></button></div>
<textarea id="reader-note-input" aria-label="Note text" placeholder="Write a note about this verse span"></textarea>
<div class="reader-note-actions"><button type="button" id="reader-note-save">Save note</button><button type="button" id="reader-note-delete" hidden>Delete</button></div>
</dialog>'''
    script=r'''(()=>{
 const book=__BOOK__,storageKey='scripture-reader-span-notes-v1';
 try{localStorage.removeItem('scripture-reader-notes-v1');}catch(_){}
 const dialog=document.getElementById('reader-note-dialog'),title=document.getElementById('reader-note-title');
 const input=document.getElementById('reader-note-input');
 const saveButton=document.getElementById('reader-note-save');
 const deleteButton=document.getElementById('reader-note-delete');
 const boldButton=document.getElementById('reader-note-bold'),italicButton=document.getElementById('reader-note-italic');
 const reading=document.querySelector('[aria-label="Chapter text"]'),notePane=document.querySelector('.reader-notes');
 let editingKey=null;
 function readNotes(){return window.CommonTextsNoteStore.read();}
 function spanKey(row){const start=row.dataset.noteVerse||row.dataset.verse,end=row.dataset.noteEndVerse||row.dataset.endVerse||start;return `${book}|${start}-${end}`;}
 function spanLabel(row){const first=row.dataset.verse,last=row.dataset.endVerse||first;return first===last?first:`${first}–${last}`;}
 function showDialog(){if(!dialog.open)dialog.showModal();}
 function markerAt(value,index){
   const rest=value.slice(index);
   if(rest.startsWith('******'))return{delimiter:'***',styles:['bold','italic'],empty:true};
   if(rest.startsWith('****'))return{delimiter:'**',styles:['bold'],empty:true};
   if(rest.startsWith('**')&&value.indexOf('**',index+2)<0)return{delimiter:'*',styles:['italic'],empty:true};
   if(rest.startsWith('__')&&value.indexOf('__',index+2)<0)return{delimiter:'_',styles:['italic'],empty:true};
   if(rest.startsWith('***'))return{delimiter:'***',styles:['bold','italic']};
   if(rest.startsWith('___'))return{delimiter:'___',styles:['bold','italic']};
   if(rest.startsWith('**'))return{delimiter:'**',styles:['bold']};
   if(rest.startsWith('__'))return{delimiter:'__',styles:['bold']};
   if(value[index]==='*')return{delimiter:'*',styles:['italic']};
   if(value[index]==='_')return{delimiter:'_',styles:['italic']};
   return null;
 }
 function findClosing(value,delimiter,start){
   let close=value.indexOf(delimiter,start);const marker=delimiter[0];
   while(close>=0){
     if(delimiter.length>=3)return close;
     if(delimiter.length===2&&(value[close-1]===marker||value[close+delimiter.length]===marker)||
        delimiter.length===1&&(value[close-1]===marker||value[close+delimiter.length]===marker)){
       close=value.indexOf(delimiter,close+delimiter.length);continue;
     }
     return close;
   }
   return -1;
 }
 function formattingRanges(value,base=0){
   const ranges=[];
   for(let index=0;index<value.length;){
     const marker=markerAt(value,index);
     if(marker){
       const close=marker.empty?index+marker.delimiter.length:findClosing(value,marker.delimiter,index+marker.delimiter.length);
       if(close>=index+marker.delimiter.length){
         const contentStart=index+marker.delimiter.length,contentEnd=close;
         ranges.push({start:base+index,end:base+close+marker.delimiter.length,contentStart:base+contentStart,contentEnd:base+contentEnd,delimiter:marker.delimiter,styles:marker.styles});
         ranges.push(...formattingRanges(value.slice(contentStart,contentEnd),base+contentStart));
         index=close+marker.delimiter.length;continue;
       }
     }
     index++;
   }
   return ranges;
 }
 function appendFormattedText(target,value){
   let plainStart=0,index=0;
   while(index<value.length){
     const marker=markerAt(value,index);
     if(marker){
       const close=marker.empty?index+marker.delimiter.length:findClosing(value,marker.delimiter,index+marker.delimiter.length);
       if(close>=index+marker.delimiter.length){
         if(index>plainStart)target.append(document.createTextNode(value.slice(plainStart,index)));
         const inner=value.slice(index+marker.delimiter.length,close),innerNode=document.createDocumentFragment();
         appendFormattedText(innerNode,inner);
         let formatted=innerNode;
         if(marker.styles.includes('italic')){const em=document.createElement('em');em.append(formatted);formatted=em;}
         if(marker.styles.includes('bold')){const strong=document.createElement('strong');strong.append(formatted);formatted=strong;}
         target.append(formatted);index=close+marker.delimiter.length;plainStart=index;continue;
       }
     }
     index++;
   }
   if(plainStart<value.length)target.append(document.createTextNode(value.slice(plainStart)));
 }
 function enclosingRange(style,start,end){
   return formattingRanges(input.value).filter(range=>range.styles.includes(style)&&range.contentStart<=start&&end<=range.contentEnd)
     .sort((left,right)=>(left.end-left.start)-(right.end-right.start))[0]||null;
 }
 function updateFormattingButtons(){
   const start=input.selectionStart,end=input.selectionEnd;
   for(const [button,style] of [[boldButton,'bold'],[italicButton,'italic']]){
     const active=Boolean(enclosingRange(style,start,end));button.setAttribute('aria-pressed',String(active));button.classList.toggle('is-active',active);
   }
 }
 function replaceFormattingRange(range,delimiter,start,end){
   const inner=input.value.slice(range.contentStart,range.contentEnd);
   const relativeStart=Math.max(0,start-range.contentStart),relativeEnd=Math.max(relativeStart,end-range.contentStart);
   input.setRangeText(delimiter+inner+delimiter,range.start,range.end,'preserve');
   const contentStart=range.start+delimiter.length;
   input.setSelectionRange(contentStart+relativeStart,contentStart+relativeEnd);
 }
 function toggleFormatting(style){
   const start=input.selectionStart,end=input.selectionEnd,selected=input.value.slice(start,end);
   const active=enclosingRange(style,start,end);
   if(active){
     let remaining='';
     if(active.styles.length===2)remaining=style==='bold'?active.delimiter[0]:active.delimiter.slice(0,2);
     replaceFormattingRange(active,remaining,start,end);
   }else{
     const other=enclosingRange(style==='bold'?'italic':'bold',start,end);
     if(other&&start===other.contentStart&&end===other.contentEnd&&other.styles.length===1){
       replaceFormattingRange(other,other.delimiter[0].repeat(3),start,end);
     }else{
       const delimiter=style==='bold'?'**':other&&other.styles.includes('bold')?'_':'*';
       input.setRangeText(delimiter+selected+delimiter,start,end,'preserve');
       input.setSelectionRange(start+delimiter.length,start+delimiter.length+selected.length);
     }
   }
   input.focus();input.dispatchEvent(new Event('input',{bubbles:true}));updateFormattingButtons();
 }
 function openSpanNote(row){
   editingKey=spanKey(row);const body=readNotes()[editingKey]||'';
   title.textContent=`Add note · ${spanLabel(row)}`;input.value=body;input.setCustomValidity('');
   saveButton.textContent=body?'Save changes':'Save note';deleteButton.hidden=!body;
   showDialog();input.focus();updateFormattingButtons();
 }
 function renderNotes(){
   document.querySelectorAll('.reader-note-mark').forEach(mark=>mark.remove());
   notePane.querySelectorAll('.reader-personal-footnote').forEach(note=>note.remove());
   const notes=readNotes();
   const entries=[];
   for(const note of notePane.querySelectorAll('.footnote')){
     const marker=[...reading.querySelectorAll('.footnote-ref a')].find(link=>link.getAttribute('href')===`#${note.id}`);
     entries.push({item:note,marker,number:note.querySelector('a[id^="reader-note-ref-"]')});
   }
   let ordinal=0;
   for(const row of reading.querySelectorAll('.verse-row[data-verse]')){
     const reference=row.querySelector('.verse-ref');if(!reference)continue;
     reference.setAttribute('role','button');reference.setAttribute('tabindex','0');
     reference.setAttribute('aria-label',`Add or view personal note for ${spanLabel(row)}`);
     reference.title='Add or view personal note';
     reference.onclick=()=>openSpanNote(row);
     reference.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();openSpanNote(row);}};
     if(!notes[spanKey(row)])continue;
     const markerId=`reader-personal-marker-${ordinal++}`;
     const marker=document.createElement('button');marker.type='button';marker.id=markerId;marker.className='reader-note-mark';marker.textContent='✎';marker.title=`Open personal note for ${spanLabel(row)}`;marker.setAttribute('aria-label',`Open personal note for ${spanLabel(row)}`);
     marker.addEventListener('click',()=>openSpanNote(row));reference.insertAdjacentElement('afterend',marker);
     const item=document.createElement('div');item.className='footnote reader-personal-footnote';item.dataset.verse=row.dataset.verse;item.dataset.endVerse=row.dataset.endVerse||row.dataset.verse;
     const icon=document.createElement('a');icon.id=`reader-personal-note-ref-${ordinal}`;icon.className='reader-personal-note-icon';icon.href=`#${markerId}`;icon.textContent='✎';icon.setAttribute('aria-label',`Personal note for ${spanLabel(row)}`);icon.addEventListener('click',event=>{event.preventDefault();openSpanNote(row);});
     const body=document.createElement('p');body.className='reader-personal-note-text';const verseLabel=document.createElement('span');verseLabel.className='reader-personal-note-reference';verseLabel.textContent=spanLabel(row);const text=document.createElement('span');appendFormattedText(text,notes[spanKey(row)]);body.append(icon,document.createTextNode(' '),verseLabel,document.createTextNode(' '),text);
     item.append(body);entries.push({item,marker,personal:true});
   }
   entries.sort((left,right)=>{
     if(!left.marker&&!right.marker)return 0;
     if(!left.marker)return 1;if(!right.marker)return -1;
     const relation=left.marker.compareDocumentPosition(right.marker);
     if(relation&Node.DOCUMENT_POSITION_FOLLOWING)return -1;
     if(relation&Node.DOCUMENT_POSITION_PRECEDING)return 1;
     return 0;
   });
   const emptyMessage=[...notePane.children].find(item=>item.tagName==='P'&&item.textContent==='No notes for this chapter.');
   if(entries.length&&emptyMessage)emptyMessage.remove();
   let builtInNumber=0;
   entries.forEach(entry=>{
     if(entry.personal){notePane.appendChild(entry.item);return;}
     const displayNumber=String(++builtInNumber);
     if(entry.number)entry.number.textContent=`${displayNumber}.`;
     for(const link of reading.querySelectorAll('.footnote-ref a'))if(link.getAttribute('href')===`#${entry.item.id}`)link.textContent=displayNumber;
     notePane.appendChild(entry.item);
   });
   if(!entries.length&&!emptyMessage){const empty=document.createElement('p');empty.textContent='No notes for this chapter.';notePane.appendChild(empty);}
   window.dispatchEvent(new Event('reader-notes-updated'));
 }
 dialog.querySelector('.reader-note-close').addEventListener('click',()=>dialog.close());
 boldButton.addEventListener('mousedown',event=>event.preventDefault());
 italicButton.addEventListener('mousedown',event=>event.preventDefault());
 boldButton.addEventListener('click',()=>toggleFormatting('bold'));
 italicButton.addEventListener('click',()=>toggleFormatting('italic'));
 input.addEventListener('input',()=>{input.setCustomValidity('');updateFormattingButtons();});
 input.addEventListener('select',updateFormattingButtons);
 input.addEventListener('keyup',updateFormattingButtons);
 input.addEventListener('click',updateFormattingButtons);
 input.addEventListener('focus',updateFormattingButtons);
 input.addEventListener('pointerup',updateFormattingButtons);
 input.addEventListener('mouseup',updateFormattingButtons);
 input.addEventListener('touchend',updateFormattingButtons);
 document.addEventListener('selectionchange',()=>{if(dialog.open&&document.activeElement===input)updateFormattingButtons();});
 saveButton.addEventListener('click',()=>{
   input.setCustomValidity('');
   const body=input.value.trim();if(!body){input.focus();return;}
   try{window.CommonTextsNoteStore.write(editingKey,body);}catch(_){input.setCustomValidity('Could not save this note in local browser storage.');input.reportValidity();return;}
   dialog.close();renderNotes();
 });
 deleteButton.addEventListener('click',()=>{
   if(!editingKey)return;
   try{window.CommonTextsNoteStore.write(editingKey,'',true);}catch(_){input.setCustomValidity('Could not update local browser storage.');input.reportValidity();return;}
   dialog.close();renderNotes();
 });
 window.addEventListener('common-texts-notes-changed',renderNotes);
 renderNotes();
})();'''.replace('__BOOK__',json.dumps(book))
    return markup,script

def reader_notes_sync_script():
    source=Path(__file__).with_name('reader_notes_sync.js').read_text(encoding='utf-8')
    client_id=os.environ.get('COMMON_TEXTS_GOOGLE_CLIENT_ID','')
    if not client_id:
        config=Path(__file__).resolve().parent/'scripture_app_data'/'google_drive_oauth.json'
        try:client_id=json.loads(config.read_text(encoding='utf-8')).get('web_client_id','')
        except (OSError,ValueError,AttributeError):pass
    return 'window.COMMON_TEXTS_GOOGLE_CLIENT_ID='+json.dumps(client_id)+';'+source

def next_unfinished_unit(db,book):
    return db.execute('''SELECT u.unit,u.start,u.end,u.verses,u.words,u.boundary_type,
        u.boundary_evidence,u.boundary_note,u.status
        FROM app_units u WHERE u.book=? AND NOT EXISTS (
          SELECT 1 FROM translations t WHERE t.book=u.book
            AND t.start_verse=u.start AND t.end_verse=u.end AND t.status='complete')
        ORDER BY u.unit LIMIT 1''',(book,)).fetchone()

def invalidated_units(db,book):
    """Return units whose latest record was explicitly invalidated by a user."""
    return db.execute('''SELECT u.unit,u.start,u.end,u.verses,u.words,u.boundary_type,
        u.boundary_evidence,u.boundary_note,u.status
        FROM app_units u WHERE u.book=? AND EXISTS (
          SELECT 1 FROM translations t WHERE t.book=u.book
            AND t.start_verse=u.start AND t.end_verse=u.end
            AND t.id=(SELECT MAX(latest.id) FROM translations latest
              WHERE latest.book=t.book AND latest.start_verse=t.start_verse
                AND latest.end_verse=t.end_verse)
            AND t.status='superseded' AND t.error=?)
        ORDER BY u.unit''',(book,VALIDATION_INVALIDATION_REASON)).fetchall()

def run_units(book,rows,tsv,lang,force=False,reindex_id=None,preserve_notes=False,allow_gaps=False):
    with tempfile.TemporaryDirectory(prefix='scripture-app-') as temp:
        path=Path(temp)/'selected.csv'
        fields=['book','unit','start','end','verses','words','primary_language','secondary_language','boundary_type','boundary_evidence','boundary_note','status']
        with path.open('w',encoding='utf-8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            for n,r in enumerate(rows,1):
                w.writerow(dict(zip(fields,[book,n,r[1],r[2],r[3],r[4],lang,'',r[5],r[6],r[7],r[8]])))
        source=translator.sources_for(book) if book in translator.LITERARY_SOURCES else (
              'Open Scriptures Hebrew Bible (OSHB/WLC)' if lang=='hebrew' else 'SBL Greek New Testament')
        args=['--db',str(DB),'--primary-tsv',str(tsv),'--sources',source,
              '--chatgpt-profile',str(PROFILE),
              '--index-model','gpt-6-luna','--index-reasoning-effort','high',str(path)]
        if force:args.append('--force')
        if allow_gaps:args.append('--allow-gaps')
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
    if book in ('1 Locke','2 Locke'):
        label=BOOK_FULL_NAMES[book]
        last=str(b[1]) if a[0]==b[0] else f'{b[0]}:{b[1]}'
        return f'{label} {a[0]}:{a[1]}' + (f'–{last}' if a!=b else '')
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

VALIDATION_CHECKS={
    'footnote_missing_reference':'Footnote reference missing from text',
    'note_no_text_anchor':'Note has no text anchor',
    'footnote_unindexed_reference':'Text reference has no note',
    'footnote_duplicate_index':'Duplicate indexed footnote reference',
    'footnote_duplicate_render':'Duplicate rendered footnote reference',
    'term_yhwh':'YHWH must render as Yahweh',
    'term_adonai':'Adonai must render as Sovereign',
    'term_elyon':'Elyon must render as Most High',
    'term_source_unavailable':'Original-language source unavailable',
}
VALIDATION_CHECK_VERSION='v18'

# These source-edition references use elyon descriptively, not as God's title:
# a people above nations, a king above kings, or a building formerly exalted.
NON_DIVINE_ELYON_REFERENCES={
    'Deut':{'26:19','28:1'}, 'Ps':{'89:28'},
    '1Kgs':{'9:8'}, '2Chr':{'7:21'},
}

GOD_NAME_RENDERINGS={
    'YHWH':{
        'check':'term_yhwh','english':'Yahweh',
        'allowed':re.compile(r"\bYahweh(?:[’']s)?\b",re.IGNORECASE),
        'archaic':re.compile(r"\b(?:the\s+)?(?:LORD|Lord|Jehovah)\b"),
    },
    'Adonai':{
        'check':'term_adonai','english':'Sovereign',
        'allowed':re.compile(r"\b(?:(?:the\s+)?Sovereign(?:[’']s)?|master)\b",re.IGNORECASE),
        'archaic':re.compile(r"\b(?:the\s+)?(?:LORD|Lord|Adonai)\b"),
    },
    'Elyon':{
        'check':'term_elyon','english':'Most High',
        'allowed':re.compile(r"\b(?:the\s+)?Most\s+High\b",re.IGNORECASE),
        'archaic':re.compile(r"\b(?:the\s+)?Highest\b"),
    },
}

def inline_reference_counts(texts):
    counts={}
    for text in texts:
        for match in INLINE.finditer(text or ''):
            raw=(match.group(8) if match.group(8) is not None else
                 match.group(9) if match.group(9) is not None else match.group(10))
            if raw is None:continue
            try:number=int(raw.translate(str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹','0123456789')))
            except ValueError:continue
            counts[number]=counts.get(number,0)+1
    return counts

def load_source_terminology(source_tsv,book=None):
    counts={}
    with Path(source_tsv).open(encoding='utf-8',newline='') as source:
        for row in csv.DictReader(source,delimiter='\t'):
            ref=row.get('ref','')
            verse_counts={'YHWH':0,'Adonai':0,'Elyon':0}
            for token in re.findall(r'[\u05d0-\u05ea\u0591-\u05c7]+',row.get('text','')):
                token=''.join(ch for ch in unicodedata.normalize('NFD',token)
                              if not 0x0591<=ord(ch)<=0x05AF)
                unpointed=''.join(ch for ch in token if unicodedata.category(ch)!='Mn')
                # Elyon is also an ordinary adjective meaning “upper/uppermost.”
                # The definite form (e.g. ha-elyon in “the uppermost basket,”
                # Gen 40:17) is not the divine title and must not trigger the
                # Most High rendering check.
                definite_elyon_adjective=bool(re.fullmatch(r'(?:ו)?העליון',unpointed))
                verse_counts['YHWH']+=int('יהוה' in unpointed)
                # Require the complete Adonai ending. Forms such as אֲדֹנָיו
                # (“his masters”) share the same initial letters but are not
                # the divine title and must not trigger its rendering check.
                verse_counts['Adonai']+=int(unpointed.endswith('אדני'))
                non_divine=ref in NON_DIVINE_ELYON_REFERENCES.get(book,set())
                verse_counts['Elyon']+=int('עֶלְיוֹן' in token and not definite_elyon_adjective and not non_divine)
            counts[ref]=verse_counts
    return counts

def note_has_raw_text_anchor(note,raw_segments):
    """Whether the note has a marker or a matchable heading in its anchored verses."""
    anchors=[(verse(start),verse(end)) for start,end in note['anchors']]
    candidates=[text for first,last,text in raw_segments
                if any(first<=anchor_end and last>=anchor_start
                       for anchor_start,anchor_end in anchors)]
    if not candidates:return False
    if note_has_association_term(note['term']):
        if any(add_note_marker(text,note['term'],note['ordinal'],fallback=False) is not None
               for text in candidates):
            return True
    reference_counts=inline_reference_counts(candidates)
    reference_numbers=note_marker_numbers(note)
    if any(reference_counts.get(number,0) for number in reference_numbers):
        return True
    if any(re.search(r'\[(?:\d+|[A-Za-z])\]|[⁰¹²³⁴⁵⁶⁷⁸⁹]+',text) or footnote_symbol_positions(text)
           for text in candidates):
        return True
    return False

def collect_validation_findings(db,translation_id,raw,source_counts=None,lang='hebrew'):
    """Return failing checks and their individual details for one translation."""
    failures={key:[] for key in VALIDATION_CHECKS}
    spans=db.execute('''SELECT start_verse,end_verse,translated_text FROM spans
        WHERE translation_id=? ORDER BY ordinal''',(translation_id,)).fetchall()
    unit=db.execute('SELECT start_verse,end_verse FROM translations WHERE id=?',(translation_id,)).fetchone()
    notes=group_anchored_notes(db.execute('''SELECT ordinal,start_verse,end_verse,term,note FROM notes
        WHERE translation_id=? ORDER BY ordinal''',(translation_id,)).fetchall())
    raw_segments=(raw_segments_for_unit(raw or '',unit[0],unit[1]) if unit else [])
    anchored_notes={note['ordinal']:note_has_raw_text_anchor(note,raw_segments) for note in notes}
    indexed_spans=[(start,end,text) for start,end,text in spans]
    display_spans=split_spans_by_raw_verses(raw or '',indexed_spans)
    book_row=db.execute('SELECT book FROM translations WHERE id=?',(translation_id,)).fetchone()
    if book_row:display_spans=strip_literary_edition_markers(book_row[0],display_spans)
    restore_note_emphasis(raw or '',notes)
    start=unit[0] if unit else (display_spans[0][0] if display_spans else None)
    preamble=extract_preverse_text(raw or '',start,display_spans) if start else ''
    display_spans,positions,display_preamble=prepare_note_markers(
        display_spans,notes,preamble,start,raw=raw or '')
    # Count references through the same Markdown renderer used by the reader.
    # A private marker between paired asterisks can be swallowed by a flat
    # regex scan as italic text even though inline rendering recurses into it
    # and emits the footnote link correctly.
    notes.sort(key=lambda note:positions[note['ordinal']])
    footnotes={}
    for display,note in enumerate(notes,1):
        ordinal=note['ordinal']
        entry=(f'validation-footnote-{ordinal}',f'validation-footnote-ref-{ordinal}',display,ordinal)
        footnotes[ordinal]=entry
        if letter:=note_letter(note['term']):
            footnotes[f'letter:{letter}']=entry
    rendered_counts={}
    if display_preamble:
        markdown_html(display_preamble,footnotes=footnotes,ref_counts=rendered_counts,
                      allow_bold=False,allow_italic=False)
    for _,_,text in display_spans:
        markdown_html(text,footnotes=footnotes,ref_counts=rendered_counts,
                      allow_bold=False,allow_italic=False)
    # Multiple indexed entries with the same text/term can be grouped into one
    # displayed note. That note keeps one canonical ordinal and may have several
    # text anchors, so validate the canonical rendered marker only.
    for display,number in enumerate((note['ordinal'] for note in notes),1):
        rendered=rendered_counts.get(number,0)>0
        if not rendered and anchored_notes.get(number):
            failures['footnote_missing_reference'].append(
                f'Note {display}: its text anchor did not produce a numbered reference in the rendered text.')
        elif not rendered:
            failures['note_no_text_anchor'].append(
                f'Note {display}: no numbered reference is present after preparing the text for display.')

    if lang=='hebrew':
        if source_counts is None:
            failures['term_source_unavailable'].append('The Hebrew source file could not be read for terminology checks.')
        else:
            for start,end,text in display_spans:
                lo,hi=verse(start),verse(end)
                source_here={name:0 for name in GOD_NAME_RENDERINGS}
                for ref,counts in source_counts.items():
                    address=verse(ref)
                    if lo<=address<=hi:
                        for name in source_here:source_here[name]+=counts[name]
                for name,rule in GOD_NAME_RENDERINGS.items():
                    if not source_here[name]:continue
                    allowed=bool(rule['allowed'].search(text or ''))
                    archaic=rule['archaic'].search(text or '')
                    if not allowed or archaic:
                        problems=[]
                        if not allowed:problems.append(f'no allowed “{rule["english"]}” form is present')
                        if archaic:problems.append(f'disallowed competing form “{archaic.group(0)}” is present')
                        failures[rule['check']].append(
                            f'Hebrew source contains {name} at {start}–{end}, but '+ ' and '.join(problems)+'.')
    return {key:items for key,items in failures.items() if items}

def refresh_validation_records(db,force_ids=None,only_ids=None):
    """Persist check counts for the latest completed version of every chunk."""
    force_ids=set(force_ids or ())
    only_ids=set(only_ids or ())
    check_types=tuple(VALIDATION_CHECKS)
    placeholders=','.join('?' for _ in check_types)
    # Old check names can remain after a check is renamed or removed. Clear
    # them before counting rows so they cannot break rendering or suppress a
    # fresh validation pass for the current check set.
    db.execute(f'DELETE FROM validation_results WHERE check_type NOT IN ({placeholders})',check_types)
    db.commit()
    records_query='''SELECT t.id,t.book,t.start_verse,t.end_verse,t.raw_translation,
          b.primary_language,b.source_file,t.updated_at
        FROM translations t LEFT JOIN app_books b ON b.book=t.book
        WHERE t.status='complete' AND EXISTS (SELECT 1 FROM app_units u
          WHERE u.book=t.book AND u.start=t.start_verse AND u.end=t.end_verse)
          AND t.id=(SELECT MAX(latest.id) FROM translations latest
          WHERE latest.book=t.book AND latest.start_verse=t.start_verse
            AND latest.end_verse=t.end_verse AND latest.status='complete')
        '''
    params=()
    if only_ids:
        records_query+=' AND t.id IN ('+','.join('?' for _ in only_ids)+')'
        params=tuple(sorted(only_ids))
    records=db.execute(records_query+' ORDER BY t.book,t.start_verse',params).fetchall()
    source_cache={}
    for tid,book,start,end,raw,lang,source_file,translation_updated_at in records:
        stored=db.execute('''SELECT COUNT(*),MIN(check_version),MAX(check_version),MIN(checked_at)
            FROM validation_results WHERE translation_id=?''',(tid,)).fetchone()
        if (tid not in force_ids and stored[0]==len(VALIDATION_CHECKS) and stored[1]==VALIDATION_CHECK_VERSION
                and stored[2]==VALIDATION_CHECK_VERSION
                and stored[3] and stored[3]>=translation_updated_at):
            continue
        source_counts=None
        if lang=='hebrew' or (not lang and book in segmenter.OT):
            path=Path(source_file) if source_file else None
            if path and path.is_file():
                cache_key=(book,str(path.resolve()))
                if cache_key not in source_cache:
                    source_cache[cache_key]=load_source_terminology(path,book)
                source_counts=source_cache[cache_key]
        effective_lang=lang or ('hebrew' if book in segmenter.OT else 'greek')
        failures=collect_validation_findings(db,tid,raw,source_counts,effective_lang)
        with db:
            for check_type in VALIDATION_CHECKS:
                details=failures.get(check_type,[])
                details_json=json.dumps(details,ensure_ascii=False)
                previous=db.execute('''SELECT error_count,overridden,details_json FROM validation_results
                    WHERE translation_id=? AND check_type=?''',(tid,check_type)).fetchone()
                overridden=int(bool(previous and previous[1] and previous[0]==len(details)
                                    and previous[2]==details_json and details))
                db.execute('''INSERT INTO validation_results
                    (translation_id,check_type,error_count,overridden,details_json,checked_at,check_version)
                    VALUES (?,?,?,?,?,?,?) ON CONFLICT(translation_id,check_type) DO UPDATE SET
                    error_count=excluded.error_count,overridden=excluded.overridden,
                    details_json=excluded.details_json,checked_at=excluded.checked_at,
                    check_version=excluded.check_version''',
                    (tid,check_type,len(details),overridden,details_json,translator.utc(),VALIDATION_CHECK_VERSION))

def validation_page(show_overridden=False,message='',book_filter=''):
    db=db_open()
    refresh_validation_records(db)
    rows=db.execute('''SELECT t.id,t.book,t.start_verse,t.end_verse,r.check_type,
          r.error_count,r.overridden,r.details_json
        FROM validation_results r JOIN translations t ON t.id=r.translation_id
        WHERE r.error_count>0 AND t.status='complete'
          AND EXISTS (SELECT 1 FROM app_units u
            WHERE u.book=t.book AND u.start=t.start_verse AND u.end=t.end_verse)
          AND t.id=(SELECT MAX(latest.id) FROM translations latest
            WHERE latest.book=t.book AND latest.start_verse=t.start_verse
              AND latest.end_verse=t.end_verse AND latest.status='complete')
          AND (? OR r.overridden=0) AND (?='' OR t.book=?)''',
        (int(show_overridden),book_filter,book_filter)).fetchall()
    book_order={book:index for index,book in enumerate(BOOKS)}
    rows=sorted(rows,key=lambda row:(book_order.get(row[1],len(book_order)),verse(row[2]),row[0],row[5]))
    chunks={}
    for tid,book,start,end,check_type,count,overridden,details_json in rows:
        if check_type not in VALIDATION_CHECKS:
            continue
        chunks.setdefault(tid,{'book':book,'start':start,'end':end,'checks':[]})['checks'].append(
            (check_type,count,bool(overridden),json.loads(details_json or '[]')))
    cards=[]
    for tid,item in chunks.items():
        def address(value):
            ch,v=verse(value);return f'{ch}:{v}'
        display_book=BOOK_FULL_NAMES[item['book']] if item['book'] in ('1 Locke','2 Locke') else item['book']
        ref=f'{display_book} {address(item["start"])}'
        if item['end']!=item['start']:ref+=f'–{address(item["end"])}'
        checks=[]
        for check_type,count,overridden,details in item['checks']:
            title=VALIDATION_CHECKS[check_type]
            detail_html=''.join(f'<li>{html.escape(detail)}</li>' for detail in details)
            state='<strong class="override-state">Overridden</strong>' if overridden else ''
            desired=0 if overridden else 1
            action='Restore review' if overridden else 'Override this check'
            form=f'''<form method="post" action="/validation" class="override-form">
<input type="hidden" name="action" value="set_validation_override">
<input type="hidden" name="translation_id" value="{tid}">
<input type="hidden" name="check_type" value="{html.escape(check_type,quote=True)}">
<input type="hidden" name="overridden" value="{desired}">
<input type="hidden" name="show_overridden" value="{int(show_overridden)}">
<input type="hidden" name="book" value="{html.escape(book_filter,quote=True)}">
<button type="submit">{action}</button></form>'''
            retry_form=''
            if check_type=='note_no_text_anchor':
                retry_form=requery_form(item['book'],item['start'],item['end'],
                                        f'{item["book"]} {item["start"]}-{item["end"]}')
                retry_form=retry_form.replace('class="chunk-action"','class="validation-requery-form"')
            checks.append(f'<li class="failed-check"><div class="failed-check-heading"><strong>{html.escape(title)}</strong>'
                          f'<span>{count} error(s)</span>{state}{form}</div><ul>{detail_html}</ul>{retry_form}</li>')
        rerun_form=f'''<form method="post" action="/validation" class="validation-rerun-form">
<input type="hidden" name="action" value="rerun_validation">
<input type="hidden" name="translation_id" value="{tid}">
<input type="hidden" name="show_overridden" value="{int(show_overridden)}">
<input type="hidden" name="book" value="{html.escape(book_filter,quote=True)}">
<button type="submit">Re-run validation</button></form>'''
        invalidate_form=f'''<form method="post" action="/validation" class="validation-invalidate-form" onsubmit="return confirm('Invalidate this translation chunk? It will no longer be treated as complete.');">
<input type="hidden" name="action" value="invalidate_chunk">
<input type="hidden" name="translation_id" value="{tid}">
<input type="hidden" name="show_overridden" value="{int(show_overridden)}">
<input type="hidden" name="book" value="{html.escape(book_filter,quote=True)}">
<button type="submit">Invalidate chunk</button></form>'''
        cards.append(f'<article class="validation-card"><header class="validation-card-header"><h2>{html.escape(ref)}</h2>'
                     f'<div class="validation-card-actions">{rerun_form}{invalidate_form}'
                     f'<button type="button" class="chunk-preview-button" data-translation-id="{tid}">Show exact chunk</button></div></header>'
                     f'<ul class="failed-checks">{"".join(checks)}</ul></article>')
    show_value='0' if show_overridden else '1'
    show_query=urllib.parse.urlencode({'book':book_filter,'show_overridden':show_value})
    show_link=('<a href="/validation?'+show_query+'">Hide overridden checks</a>' if show_overridden else
               '<a href="/validation?'+show_query+'">Show overridden checks</a>')
    books=db.execute('''SELECT DISTINCT t.book FROM translations t WHERE t.status='complete'
        AND t.id=(SELECT MAX(latest.id) FROM translations latest WHERE latest.book=t.book
          AND latest.start_verse=t.start_verse AND latest.end_verse=t.end_verse AND latest.status='complete')
        ORDER BY t.book''').fetchall()
    options=['<option value="">All books</option>']
    for (book,) in books:
        selected=' selected' if book==book_filter else ''
        label=BOOK_FULL_NAMES.get(book,book)
        options.append(f'<option value="{html.escape(book,quote=True)}"{selected}>{html.escape(label)}</option>')
    filter_form=(f'<form class="validation-filter" method="get" action="/validation">'
                 f'<label>Book <select name="book">{"".join(options)}</select></label>'
                 f'<input type="hidden" name="show_overridden" value="{int(show_overridden)}">'
                 '<button type="submit">Filter</button></form>')
    empty=('No failed validation checks were found.' if show_overridden else
           'No unoverridden validation failures were found.')
    content=''.join(cards) if cards else f'<p class="empty-state">{empty}</p>'
    chunk_dialog='''<dialog id="validation-chunk-dialog" class="validation-chunk-dialog" aria-labelledby="validation-chunk-title">
<header><h2 id="validation-chunk-title">Translation chunk</h2><button type="button" class="validation-chunk-close">Close</button></header>
<div id="validation-chunk-content" aria-live="polite"><p>Select “Show exact chunk” to load it here.</p></div></dialog>
<script>
(()=>{
 const dialog=document.getElementById('validation-chunk-dialog');
 const content=document.getElementById('validation-chunk-content');
 const title=document.getElementById('validation-chunk-title');
 let activeRequest=0;
 async function loadChunk(id,request){
   title.textContent='Translation chunk';content.innerHTML='<p>Loading chunk…</p>';
   try{
     const response=await fetch(`/validation/chunk?id=${encodeURIComponent(id)}&fragment=1`);
     if(!response.ok)throw new Error(`Request failed (${response.status}).`);
     const markup=await response.text();
     if(request!==activeRequest)return;
     content.innerHTML=markup;
     const heading=content.querySelector('[data-chunk-title]');
     if(heading)title.textContent=heading.textContent;
     const editButton=content.querySelector('.raw-edit-toggle');
     const editForm=content.querySelector('.raw-edit-form');
     if(editButton&&editForm)editButton.addEventListener('click',()=>{
       editForm.hidden=!editForm.hidden;editButton.setAttribute('aria-expanded',String(!editForm.hidden));
       if(!editForm.hidden)editForm.querySelector('textarea').focus();
     });
     if(editForm)editForm.addEventListener('submit',async event=>{
       event.preventDefault();
       const saveButton=editForm.querySelector('[type="submit"]');
       saveButton.disabled=true;saveButton.textContent='Saving…';
       try{
         const saved=await fetch('/validation',{method:'POST',body:new URLSearchParams(new FormData(editForm))});
         if(!saved.ok)throw new Error((await saved.text())||`Save failed (${saved.status}).`);
         const spansUpdated=saved.headers.get('X-Rendered-Spans-Updated')==='1';
         await loadChunk(id,request);
         const notice=document.createElement('p');notice.className='message';notice.textContent=spansUpdated?'Raw text and rendered verse text saved.':'Raw text saved; no complete verse-marker sequence was found for the display update.';content.prepend(notice);
       }catch(error){saveButton.disabled=false;saveButton.textContent='Save raw text';let alert=editForm.querySelector('[role="alert"]');if(!alert){alert=document.createElement('p');alert.setAttribute('role','alert');editForm.prepend(alert);}alert.textContent=error.message;}
     });
   }catch(error){if(request===activeRequest)content.innerHTML=`<p role="alert">${error.message}</p>`;}
 }
 document.querySelectorAll('.chunk-preview-button').forEach(button=>button.addEventListener('click',async()=>{
   const request=++activeRequest,id=button.dataset.translationId;
   dialog.showModal();await loadChunk(id,request);
 }));
 dialog.querySelector('.validation-chunk-close').addEventListener('click',()=>dialog.close());
 dialog.addEventListener('click',event=>{if(event.target===dialog)dialog.close();});
})();
</script>'''
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Translation validation</title><style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:960px;margin:28px auto;padding:0 18px;background:#f7f6f0;color:#242820}}
h1,h2{{color:#294737}}.validation-nav{{display:flex;justify-content:space-between;align-items:center;gap:14px}}
.validation-nav a{{color:#294737}}.validation-card{{background:white;border:1px solid #dddccf;border-radius:12px;padding:14px 18px;margin:12px 0}}
.validation-card-header{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}.validation-card h2{{font-size:1.15em;margin:0}}.validation-card-actions{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}.validation-rerun-form,.validation-invalidate-form{{margin:0}}.validation-invalidate-form button{{background:#7b3d36}}
.validation-filter{{display:flex;align-items:end;gap:9px;flex-wrap:wrap;margin:12px 0;padding:10px;background:#fff;border:1px solid #dddccf;border-radius:10px}}
.validation-filter label{{display:flex;align-items:center;gap:8px}}.validation-filter select{{font:inherit;padding:6px 9px;border:1px solid #aaa;border-radius:7px}}
.failed-checks,.failed-check ul{{padding-left:22px;margin:8px 0}}
.failed-check{{margin:10px 0}}.failed-check-heading{{display:flex;align-items:center;gap:12px;flex-wrap:wrap}}
.failed-check-heading>span,.override-state{{color:#7b3d36;font-size:.9em}}.override-state{{color:#4f6a45}}
.override-form{{margin:0 0 0 auto}}.validation-requery-form{{margin:8px 0}}.validation-requery-form button{{background:#5f4930}}
.validation-card-header button,.validation-chunk-dialog button{{font:inherit;padding:5px 9px;border:1px solid #aaa;border-radius:7px;background:#294737;color:white;cursor:pointer}}
.validation-chunk-dialog{{width:min(900px,calc(100vw - 28px));max-height:88dvh;overflow:auto;border:1px solid #c9c8bb;border-radius:14px;padding:16px;background:#f7f6f0;color:#242820;box-shadow:0 18px 60px #0005}}
.validation-chunk-dialog::backdrop{{background:#17231dcc}}.validation-chunk-dialog>header{{display:flex;align-items:center;justify-content:space-between;gap:12px;position:sticky;top:-16px;padding:8px 0;background:#f7f6f0}}
.validation-chunk-dialog h2{{margin:0}}.validation-chunk-dialog .chunk-view{{background:white;border:1px solid #dddccf;border-radius:12px;padding:16px;margin:12px 0}}
.validation-chunk-dialog .verse-ref{{color:#294737;font-size:.8em;font-weight:700;margin-right:.4em;vertical-align:super}}.validation-chunk-dialog .verse-row{{margin:0 0 8px}}
.validation-chunk-dialog .footnote{{padding:5px 0}}.validation-chunk-dialog .footnote p{{margin:.15em 0}}
.raw-edit-toggle{{margin-top:10px}}.raw-edit-form[hidden]{{display:none}}.raw-edit-form{{margin-top:10px}}.raw-edit-form p{{font-size:.88em;color:#52615d;margin:.3em 0}}.raw-edit-form textarea{{display:block;box-sizing:border-box;width:100%;min-height:16em;margin:8px 0;padding:10px;font: .88em/1.45 ui-monospace,monospace;white-space:pre;overflow:auto}}
button{{font:inherit;padding:5px 9px;border:1px solid #aaa;border-radius:7px;background:#294737;color:white;cursor:pointer}}
.empty-state{{padding:14px;background:white;border-radius:10px}}.message{{padding:10px;background:#edf2e9;border-radius:8px}}
</style><header class="validation-nav"><h1>Translation validation</h1><nav><a href="/translation">Translation service</a> · {show_link}</nav></header>
<p>Only chunks with failed checks are listed. Overrides mark a finding as accepted without changing the text or check count.</p>
{filter_form}{f'<p class="message">{html.escape(message)}</p>' if message else ''}{content}{chunk_dialog}'''

def validation_chunk_page(translation_id,fragment=False):
    db=db_open()
    row=db.execute('''SELECT t.id,t.book,t.start_verse,t.end_verse,t.raw_translation
        FROM translations t WHERE t.id=? AND t.status='complete'
          AND t.id=(SELECT MAX(latest.id) FROM translations latest
            WHERE latest.book=t.book AND latest.start_verse=t.start_verse
              AND latest.end_verse=t.end_verse AND latest.status='complete')''',
        (translation_id,)).fetchone()
    if not row:
        if fragment:return '<p role="alert">This completed chunk is no longer current.</p>'
        return '<!doctype html><meta charset="utf-8"><title>Chunk unavailable</title><p>This completed chunk is no longer current.</p><p><a href="/validation">Back to validation</a></p>'
    tid,book,start,end,raw=row
    spans=[tuple(item) for item in db.execute('''SELECT start_verse,end_verse,translated_text FROM spans
        WHERE translation_id=? ORDER BY ordinal''',(tid,)).fetchall()]
    note_rows=[(i,*item) for i,item in enumerate(db.execute('''SELECT start_verse,end_verse,term,note
        FROM notes WHERE translation_id=? ORDER BY ordinal''',(tid,)).fetchall(),1)]
    book_source=db.execute('SELECT source_file FROM app_books WHERE book=?',(book,)).fetchone()
    available_refs=set()
    if book_source and Path(book_source[0]).is_file():
        with Path(book_source[0]).open(encoding='utf-8',newline='') as source:
            available_refs={verse(item['ref']) for item in csv.DictReader(source,delimiter='\t')}
    note_rows.extend(omitted_verse_note_rows(book,start,end,available_refs,note_rows))
    notes=group_anchored_notes(note_rows)
    preamble=extract_preverse_text(raw or '',start,spans)
    spans=split_spans_by_raw_verses(raw or '',spans)
    spans=strip_literary_edition_markers(book,spans)
    restore_note_emphasis(raw or '',notes)
    display_spans,positions,display_preamble=prepare_note_markers(spans,notes,preamble,start,raw=raw or '')
    strip_amendment_section_labels(book,display_spans)
    apply_quote_boundary_overrides(book,display_spans)
    quote_state=(job_quote_state_before(db,verse(start)) if book=='Job' else [])
    dan_state,dan_state_overrides=(dan_quote_context(start,display_spans) if book=='Dan' else (None,None))
    if dan_state is not None:quote_state=dan_state
    continued_states=continuing_quote_state_overrides(book,display_spans)
    if continued_states:dan_state_overrides=continued_states
    was_speaking=bool(quote_state) or bool(display_spans and JOB_SPEAKER_INTRO_RE.match(display_spans[0][2] or ''))
    display_spans,quote_state=repeat_open_quotes_at_verse_breaks(
        display_spans,quote_state,job_mode=book=='Job',state_overrides=dan_state_overrides)
    normalize_quote_boundary_output(book,display_spans)
    preserve_continuing_outer_quotes(book,display_spans)
    if book=='Job':
        quote_state=continue_job_speech_at_chunk_end(db,tid,display_spans,quote_state,was_speaking)
    notes.sort(key=lambda note:positions[note['ordinal']])
    footnotes={}
    for number,note in enumerate(notes,1):
        entry=(f'chunk-footnote-{tid}-{note["ordinal"]}',f'chunk-footnote-ref-{tid}-{note["ordinal"]}',number,note['ordinal'])
        for source_ordinal in note['ordinals']:footnotes[source_ordinal]=entry
        if letter:=note_letter(note['term']):footnotes[f'letter:{letter}']=entry
    refs={}
    preamble_html=markdown_html(display_preamble,footnotes=footnotes,ref_counts=refs,
                                allow_bold=False,allow_italic=False) if display_preamble else ''
    verse_html=[]
    for span in display_spans:
        label=display_verse_label(span[0],span[1],verse(start)[0])
        verse_html.append(f'<div class="verse-row">{markdown_html(span[2],prefix=f"<sup class=\"verse-ref\">{html.escape(label)}</sup> ",footnotes=footnotes,ref_counts=refs,allow_bold=False,allow_italic=False)}</div>')
    note_html=''.join(render_note(i+1,note['term'],note['note'],
                      f'chunk-footnote-{tid}-{note["ordinal"]}',
                      f'chunk-footnote-ref-{tid}-{note["ordinal"]}',note.get('display_note'),
                      footnotes=footnotes,ref_counts=refs)
                      for i,note in enumerate(notes))
    ch1,v1=verse(start);ch2,v2=verse(end)
    label=f'{BOOK_FULL_NAMES.get(book,book)} {ch1}:{v1}'
    if (ch1,v1)!=(ch2,v2):label+=f'–{ch2}:{v2}'
    validation_url='/validation?'+urllib.parse.urlencode({'book':book})
    preamble_block=f'<div class="unit-heading">{preamble_html}</div>' if preamble_html else ''
    notes_block=f'<h2>Notes</h2>{note_html}' if notes else ''
    raw_editor=(f'<button type="button" class="raw-edit-toggle" aria-expanded="false">Edit raw text</button>'
                f'<form method="post" action="/validation" class="raw-edit-form" hidden>'
                f'<input type="hidden" name="action" value="save_raw_translation">'
                f'<input type="hidden" name="translation_id" value="{tid}">'
                f'<input type="hidden" name="book" value="{html.escape(book,quote=True)}">'
                f'<p>Saving updates the rendered verse text when explicit verse markers are present. Existing note details and anchors are kept.</p>'
                f'<textarea name="raw_translation" aria-label="Raw translation text" spellcheck="false">{html.escape(raw or "")}</textarea>'
                f'<button type="submit">Save raw text</button></form>')
    chunk_markup=(f'<h3 data-chunk-title>{html.escape(label)}</h3>'
                  f'<section class="chunk-view">{preamble_block}{"".join(verse_html)}{notes_block}</section>'
                  f'{raw_editor}')
    if fragment:return chunk_markup
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(label)} · Translation chunk</title><style>
body{{font:17px/1.6 system-ui,sans-serif;max-width:900px;margin:28px auto;padding:0 18px;background:#f7f6f0;color:#242820}}
h1,h2{{color:#294737}}nav{{margin-bottom:16px}}nav a{{color:#294737}}.chunk-view{{background:white;border:1px solid #dddccf;border-radius:12px;padding:16px;margin:12px 0}}
.verse-ref{{color:#294737;font-size:.8em;font-weight:700;margin-right:.4em;vertical-align:super}}.verse-row{{margin:0 0 8px}}
.unit-heading{{padding-bottom:10px;margin-bottom:10px;border-bottom:1px solid #dddccf}}.unit-heading p{{margin:0 0 6px}}
.footnote{{padding:5px 0}}.footnote p{{margin:.15em 0}}
</style><nav><a href="{validation_url}">← Back to {html.escape(BOOK_FULL_NAMES.get(book,book))} validation</a> · <a href="/validation">All validation</a></nav>
<h1>{html.escape(label)}</h1>{chunk_markup}'''

def page(book='Gen',ref='',message=''):
    esc=html.escape
    profile=ChatGPTPlan(PROFILE).profile
    auth=(f'<p>Connected to {esc(profile.get("email") or "ChatGPT")} · using your ChatGPT plan.</p>' if profile else
          '<button name="action" value="signin" formnovalidate>Continue with ChatGPT</button>')
    content=f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Common Texts · Translation</title><style>
body{{font:17px/1.55 system-ui,sans-serif;max-width:850px;margin:36px auto;padding:0 18px;background:#f7f6f0;color:#242820}}
h1{{color:#294737}}form,.card{{background:white;border:1px solid #dddccf;border-radius:14px;padding:18px;margin:16px 0}}.chunk-header{{display:flex;align-items:center;justify-content:space-between;gap:12px}}.chunk-header h2{{margin:0}}.chunk-actions{{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}}.chunk-action{{padding:0;margin:0;border:0;background:transparent;flex:0 0 auto}}.chunk-action button,.raw-toggle,.index-toggle,.validation-toggle{{font-size:.8em;padding:6px 10px}}.raw-panel h3,.index-panel h3,.validation-panel h3{{font-size:1em;margin:.8em 0 .35em}}.raw-panel[hidden],.index-panel[hidden],.validation-panel[hidden]{{display:none}}.index-panel,.validation-panel{{margin-top:12px;padding:12px;background:#f7f6f0;border-radius:8px}}.index-panel h4{{font-size:.9em;margin:.8em 0 .25em}}.index-panel ol{{margin:.2em 0;padding-left:24px}}.indexing-data{{white-space:pre-wrap;overflow-wrap:anywhere;margin:.2em 0 .5em;font: .82em/1.4 ui-monospace,monospace}}.validation-panel>p{{margin:.2em 0 .6em;font-size:.86em;color:#555}}.validation-table-wrap{{overflow-x:auto}}.validation-table{{border-collapse:collapse;width:100%;font-size:.84em}}.validation-table th,.validation-table td{{padding:5px 8px;border-bottom:1px solid #dddccf;text-align:left;vertical-align:top}}.validation-table th:nth-child(2),.validation-table th:nth-child(3),.validation-table th:nth-child(4),.validation-table td:nth-child(2),.validation-table td:nth-child(3),.validation-table td:nth-child(4){{text-align:center;width:1%}}
label{{display:block;margin:8px 0}}input,select,button{{font:inherit;padding:9px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white;cursor:pointer}}.muted{{color:#666;font-size:.9em}}.verse-ref{{color:#294737;font-size:.8em;font-weight:700;margin-right:.45em;vertical-align:super}}.verse-row p{{margin:0 0 8px}}.notes-title{{border-top:1px solid #dddccf;padding-top:12px}}.footnotes{{padding-left:0}}.footnote{{padding:4px 0}}.footnote p{{margin:.15em 0}}.footnote:target{{background:#f2f5ef}}blockquote{{border-left:3px solid #91a988;padding-left:12px;color:#666;margin-left:8px}}code{{font-family:monospace;background:#eee;padding:1px 4px}}
.raw-translation{{white-space:pre-wrap;overflow-wrap:anywhere;max-height:32em;overflow:auto;padding:12px;background:#f7f6f0;border-radius:8px;font: .88em/1.45 ui-monospace,monospace}}.unit-heading{{margin:0 0 .55em;padding:0 0 .35em;border-bottom:1px solid #dddccf}}.unit-heading p{{margin:0 0 .35em}}.unit-heading strong{{font-style:italic;font-weight:400}}.unit-heading sup,.unit-heading sup a,.verse-row sup:not(.verse-ref),.verse-row sup:not(.verse-ref) a{{font-weight:400}}.footnote-ref,.footnote-ref a{{font-style:normal;font-weight:400;white-space:nowrap}}
</style><h1>Common Texts · Translation</h1><p class="muted">Sign in with ChatGPT to use your plan. Complete original-language translation units are kept intact.</p>
<p><a href="/">Reader</a> · <a href="/validation">Validation</a></p>
<form id="translation-form" method="post" action="/translation">{auth}
<label>Passage reference <input name="ref" value="{esc(ref)}" placeholder="Gen 1 1-5 · Ps 22-23 · Phil 4:1-5:1 · Jn next · Gen invalid" required></label>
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

LOCKE_CHAPTER_TITLES={
    '1 Locke':('Introduction','Paternal and Royal Power',
        'Adam’s Claim to Sovereignty by Creation',
        'Adam’s Claim to Sovereignty by God’s Gift',
        'Adam’s Claim to Sovereignty through Eve’s Subjection',
        'Adam’s Claim to Sovereignty by Fatherhood',
        'Fatherhood and Property as Sources of Sovereignty',
        'The Transfer of Adam’s Sovereign Monarchical Power',
        'Monarchy by Inheritance from Adam',
        'The Heir to Adam’s Monarchical Power','Who Is the Heir?'),
    '2 Locke':('The Origin, Extent, and Purpose of Civil Government',
        'The State of Nature','The State of War','Slavery','Property',
        'Father’s Power','Political or Civil Society',
        'The Beginning of Political Societies',
        'The Purposes of Political Society and Government',
        'Forms of Political Community','The Extent of Legislative Power',
        'The Legislative, Executive, and Federative Powers',
        'The Subordination of the Powers of the Commonwealth',
        'Prerogative','Paternal, Political, and Despotic Power',
        'Conquest','Usurpation','Tyranny','How Government Is Dissolved'),
}

def reader_page(book='Gen',chapter=1,initial_verse=None,reference_value=None,show_translation_link=True,export_context=None):
    if export_context is None:
        units,tsv,lang=corpus_for(book)
        refs=[]
        with tsv.open(encoding='utf-8',newline='') as f:
            for row in csv.DictReader(f,delimiter='\t'):
                refs.append(verse(row['ref']))
    else:
        refs=export_context['refs']
    available_refs=set(refs)
    chapters=sorted({r[0] for r in refs})
    if chapter not in chapters:raise ValueError(f'{book} has no chapter {chapter}.')
    db=export_context['db'] if export_context is not None else db_open();segments=[];notes=[];covered=[]
    latest=export_context['latest'] if export_context is not None else db.execute('''SELECT MAX(id),start_verse,end_verse FROM translations
        WHERE book=? AND status='complete' GROUP BY start_verse,end_verse ORDER BY start_verse''',(book,)).fetchall()
    lo,hi=(chapter,1),(chapter,10**6)
    chapter_units=[];literary_labels={};literary_display_starts={};literary_note_ends={}
    for tid,start,end in latest:
        if verse(start)>hi or verse(end)<lo:continue
        raw=db.execute('SELECT raw_translation FROM translations WHERE id=?',(tid,)).fetchone()[0]
        spans=coalesce_display_spans(db.execute('SELECT start_verse,end_verse,translated_text FROM spans WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall(),raw)
        preamble=extract_preverse_text(raw,start,spans)
        spans=split_spans_by_raw_verses(raw,spans)
        spans=strip_literary_edition_markers(book,spans)
        if book in translator.LITERARY_SOURCES:
            literary_labels[tid]={first:last for first,last,_ in raw_verse_segments(raw,start)}
            original_starts=[verse(span[0]) for span in spans]
            original_ends=[span[1] for span in spans]
            spans=extend_literary_span_coverage(spans,start,end,available_refs)
            literary_display_starts[tid]={verse(span[0]):original for span,original in zip(spans,original_starts)}
            literary_note_ends[tid]={verse(span[0]):original for span,original in zip(spans,original_ends)}
        unit_notes=db.execute('SELECT ordinal,start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall()
        selected_rows=[n for n in unit_notes if verse(n[1])<=hi and verse(n[2])>=lo]
        selected_rows.extend(omitted_verse_note_rows(book,start,end,available_refs,selected_rows))
        selected_notes=group_anchored_notes(selected_rows)
        restore_note_emphasis(raw,selected_notes)
        chapter_units.append((tid,spans,selected_notes,preamble,start,raw))
    chapter_units.sort(key=lambda unit:verse(unit[4]))
    # Find each note's first marker in the text before assigning chapter-wide
    # display numbers. Database ordinals are local to a unit and may not follow
    # the order in which the terms appear in the translation.
    chapter_note_records=[(min(verse(start) for start,_ in n['anchors']),unit_index,tid,n)
                          for unit_index,(tid,_,selected,_,_,_) in enumerate(chapter_units)
                          for n in selected]
    prepared_units=[];marker_positions={}
    for unit_index,(tid,spans,selected_notes,preamble,unit_start,raw) in enumerate(chapter_units):
        display_spans,positions,display_preamble=prepare_note_markers(
            spans,selected_notes,preamble,unit_start,raw=raw)
        strip_amendment_section_labels(book,display_spans)
        for n in selected_notes:
            position=positions[n['ordinal']]
            marker_positions[(tid,n['ordinal'])]=(position[0],unit_index,position[1],position[2])
        prepared_units.append((tid,spans,selected_notes,display_spans,display_preamble,unit_start))
    quote_state=(job_quote_state_before(db,min(verse(unit[5]) for unit in prepared_units))
                 if book=='Job' and prepared_units else [])
    if book=='Num' and chapter==29:
        quote_state=['“','‘']
    quote_ready=[]
    for tid,spans,selected_notes,display_spans,display_preamble,unit_start in prepared_units:
        apply_quote_boundary_overrides(book,display_spans,literary_note_ends.get(tid))
        dan_state,dan_state_overrides=(dan_quote_context(unit_start,display_spans) if book=='Dan' else (None,None))
        if dan_state is not None:quote_state=dan_state
        continued_states=continuing_quote_state_overrides(book,display_spans)
        if continued_states:dan_state_overrides=continued_states
        was_speaking=bool(quote_state) or bool(display_spans and JOB_SPEAKER_INTRO_RE.match(display_spans[0][2] or ''))
        display_spans,quote_state=repeat_open_quotes_at_verse_breaks(
            display_spans,quote_state,job_mode=book=='Job',
            state_overrides=dan_state_overrides)
        normalize_quote_boundary_output(book,display_spans)
        preserve_continuing_outer_quotes(book,display_spans)
        if book=='Job':
            quote_state=continue_job_speech_at_chunk_end(db,tid,display_spans,quote_state,was_speaking)
        quote_ready.append((tid,spans,selected_notes,display_spans,display_preamble,unit_start))
    prepared_units=quote_ready
    if book=='Job' and quote_state:
        chapter_end=max((verse(end) for unit in prepared_units for start,end,_ in unit[3]
                         if verse(start)[0]<=chapter and verse(start)<=hi),default=None)
        if chapter_end and job_quote_ends_at_speaker_change(db,chapter_end,quote_state):
            for unit in reversed(prepared_units):
                target=next((span for span in reversed(unit[3])
                             if verse(span[0])[0]<=chapter and verse(span[0])<=hi),None)
                if target:
                    target[2]=append_quote_closers(target[2].rstrip(),quote_closers(quote_state))
                    break
            quote_state=[]
    chapter_notes=sorted(chapter_note_records,key=lambda item:marker_positions.get(
        (item[2],item[3]['ordinal']),(item[0],item[1],10**9,item[3]['ordinal'])))
    display_numbers={}
    for i,(_,_,tid,n) in enumerate(chapter_notes,1):
        for ordinal in n['ordinals']:display_numbers[(tid,ordinal)]=i
    chapter_footnotes={}
    for _,_,tid,n in chapter_notes:
        footnote_map=chapter_footnotes.setdefault(tid,{})
        ordinal=n['ordinal']
        entry=(f'reader-note-{tid}-{ordinal}',f'reader-note-ref-{tid}-{ordinal}',
               display_numbers[(tid,ordinal)],ordinal)
        for source_ordinal in n['ordinals']:footnote_map[source_ordinal]=entry
        if letter:=note_letter(n['term']):footnote_map[f'letter:{letter}']=entry
    chapter_ref_counts={}
    last_rendered_address=None
    for tid,spans,selected_notes,display_spans,display_preamble,unit_start in prepared_units:
        footnote_map=chapter_footnotes.get(tid,{})
        counts=chapter_ref_counts
        if display_preamble:
            address=verse(unit_start)
            segments.append((address,f'<div class="unit-heading" data-verse="{address[0]}:{address[1]}">{markdown_html(display_preamble,footnotes=footnote_map,ref_counts=counts,allow_bold=False,allow_italic=False)}</div>'))
        for s in display_spans:
            if verse(s[0])<=hi and verse(s[1])>=lo:
                address=verse(s[0])
                label_start=s[0]
                label_end=s[1]
                if book in translator.LITERARY_SOURCES:
                    original=literary_display_starts.get(tid,{}).get(address,address)
                    label_start=f'{original[0]}:{original[1]}'
                    explicit_end=literary_labels.get(tid,{}).get(original,original)
                    label_end=f'{explicit_end[0]}:{explicit_end[1]}'
                elif verse(label_start)[0]<chapter<=verse(label_end)[0]:
                    label_start=f'{chapter}:1'
                label=display_verse_label(label_start,label_end,chapter)
                verse_key=f'{address[0]}:{address[1]}'
                note_key=(f' data-note-verse="{label_start}" data-note-end-verse="{literary_note_ends[tid][address]}"'
                          if book in translator.LITERARY_SOURCES else '')
                prefix='' if address==last_rendered_address else f'<sup class="verse-ref">{label}</sup> '
                segments.append((address,f'<div class="verse-row" data-verse="{verse_key}" data-end-verse="{s[1]}"{note_key}>{markdown_html(s[2],prefix=prefix,footnotes=footnote_map,ref_counts=counts,allow_bold=False,allow_italic=False)}</div>'))
                last_rendered_address=address
                a,b=verse(s[0]),verse(s[1])
                covered.extend(v for ch,v in refs if ch==chapter and a<=(ch,v)<=b)
    for (anchor,_,tid,n) in chapter_notes:
        ordinal=n['ordinal'];num=display_numbers[(tid,ordinal)]
        target=f'reader-note-{tid}-{ordinal}';refid=f'reader-note-ref-{tid}-{ordinal}'
        notes.append(render_note(num,n['term'],n['note'],target,refid,n.get('display_note'),
                                 footnotes=chapter_footnotes.get(tid,{}),ref_counts=chapter_ref_counts)
                      .replace('class="footnote"',f'class="footnote" data-verse="{anchor[0]}:{anchor[1]}"',1))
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
    titles=LOCKE_CHAPTER_TITLES.get(book,())
    if 1<=chapter<=len(titles):
        segments.insert(0,((chapter,0),f'<h2 class="unit-heading">{chapter}. {html.escape(titles[chapter-1])}</h2>'))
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
    reference_value=reference_value or f'{BOOK_FULL_NAMES[book] if book in ("1 Locke","2 Locke") else book} {chapter}'
    book_title=BOOK_FULL_NAMES.get(book,book)
    translation_link='<a href="/translation">Translation service</a>' if show_translation_link else ''
    contents_button,contents_dialog=(export_context['contents'] if export_context is not None
                                     else reader_contents_markup(db,final_only=not show_translation_link))
    personal_notes_markup,personal_notes_script=reader_note_ui(book,chapter)
    notes_menu,notes_list_dialog,notes_list_script=reader_notes_browser_ui(book)
    notes_sync_script=reader_notes_sync_script()
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(book_title)} {chapter} · Common Texts</title><style>
body{{font:18px/1.65 system-ui,sans-serif;max-width:1200px;margin:24px auto calc(24px + var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));padding:0 18px;height:calc(100vh - 48px - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));height:calc(100dvh - 48px - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));display:flex;flex-direction:column;overflow:hidden;background:#f7f6f0;color:#242820}}
h1,h2,h3{{color:#294737}}.bar,.nav{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
form,.panel{{background:#fff;border:1px solid #dddccf;border-radius:14px;padding:16px}}select,button{{font:inherit;padding:8px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white}}.reader-header{{flex:0 0 auto;gap:8px}}.reader-header h1{{font-size:2em;line-height:1.15;margin:0}}.reader-header>a{{font-size:.86em;white-space:nowrap}}
.reader-navigation{{display:grid;flex:0 0 auto;grid-template-columns:auto minmax(0,24ch) auto;justify-content:space-between;align-items:center;gap:8px;margin-top:8px;padding:0;border:0;border-radius:0;background:transparent}}
.reader-navigation a,.reader-navigation .nav-placeholder{{font-size:.84em;white-space:nowrap;text-decoration:none}}.reader-navigation .nav-placeholder{{opacity:.38;cursor:default}}
.reader-reference-entry{{display:flex;align-items:center;gap:4px;min-width:0;width:100%}}
.reader-navigation input{{flex:1;width:0;min-width:0;padding:5px 8px;font-size:.84em;background:#fff}}.reader-navigation button{{flex:0 0 auto;padding:5px 9px;font-size:.84em}}
.reader-navigation .contents-button{{background:#fff;color:#294737}}.contents-dialog{{position:fixed;inset-block:calc(var(--reader-top-gap,env(safe-area-inset-top,0px)) + 12px) calc(var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) + 12px);inset-inline:0;margin:auto;width:min(760px,calc(100vw - 32px));max-height:calc(100dvh - var(--reader-top-gap,env(safe-area-inset-top,0px)) - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) - 24px);box-sizing:border-box;overflow:auto;border:1px solid #c9c8bb;border-radius:14px;padding:18px 20px;background:#fff;color:#242820;box-shadow:0 18px 60px #0004}}
.contents-dialog::backdrop{{background:#17231dcc}}.contents-heading{{display:flex;align-items:center;justify-content:space-between;gap:12px}}.contents-heading h2{{margin:0;color:#294737}}
.contents-heading .contents-close{{background:#f7f6f0;color:#294737}}.contents-groups{{columns:2;column-gap:24px;margin-top:12px}}.contents-groups section{{display:inline-block;width:100%;break-inside:avoid;margin-bottom:12px}}
.contents-groups h3{{font-size:1em;margin:.3em 0}}.contents-groups ul{{list-style:none;margin:0;padding:0;columns:2;column-gap:12px}}.contents-groups li{{break-inside:avoid;margin-bottom:3px}}
.contents-groups a{{color:#294737;text-decoration:none}}.contents-groups a:hover{{text-decoration:underline}}
.reader-grid{{display:grid;flex:1 1 auto;min-height:0;height:auto;grid-template-columns:minmax(0,1.7fr) minmax(280px,1fr);grid-template-rows:minmax(0,1fr);gap:18px;margin-top:10px;align-items:stretch;overflow:hidden}}
.panel{{min-width:0;min-height:0;overflow:auto;overscroll-behavior:contain}}.unit-heading{{margin:0 0 .35em}}.unit-heading p{{margin:0}}.unit-heading strong{{font-style:italic;font-weight:400}}.unit-heading sup,.unit-heading sup a,.verse-row sup:not(.verse-ref),.verse-row sup:not(.verse-ref) a{{font-weight:400}}.footnote-ref,.footnote-ref a{{font-style:normal;font-weight:400;white-space:nowrap}}.verse-row{{scroll-margin-top:8px}}.verse-row p{{display:inline;margin:0}}.verse-row p+p{{display:block;margin-top:.35em}}.verse-ref{{color:#294737;font-size:.7em;font-weight:700;vertical-align:super;margin-right:.35em;cursor:pointer;border-radius:2px}}.verse-ref[role="button"]:hover,.verse-ref[role="button"]:focus-visible{{background:#e7eee6;outline:2px solid #91a988;outline-offset:2px}}
@media (min-width:768px) and (pointer:fine){{.panel[aria-label="Chapter text"]{{font-size:16px}}}}
.psalm-stanza{{display:flex;align-items:baseline;gap:.65em;margin:1rem 0 .35rem;padding:.35rem .55rem;border-block:1px solid #dddccf;background:#f7f6f0;color:#294737;font-size:1em;line-height:1.3}}.psalm-stanza span[lang="he"]{{font-size:1.3em;font-weight:700}}
.reader-notes{{scroll-behavior:smooth}}.footnote{{padding:8px 0;border-bottom:1px solid #eee;scroll-margin-top:8px;font-size:.88em;line-height:1.5}}.footnote:last-child{{border-bottom:0;padding-bottom:0}}.footnote p{{margin:.2em 0}}.footnote:last-child p:last-child{{margin-bottom:0}}.footnote:target{{background:#f2f5ef}}
.verse-row,.unit-heading,.footnote{{user-select:text;-webkit-user-select:text}}
.reader-note-mark{{display:inline;vertical-align:super;position:relative;z-index:1;border:0;border-radius:0;padding:0;margin:0 0 0 .12em;background:transparent;color:#125f5b;font-size:.78em;font-weight:600;line-height:0;cursor:pointer}}
.reader-note-dialog{{position:fixed;inset: max(18px,env(safe-area-inset-top,0px)) 0 auto;margin:0 auto;width:min(560px,calc(100vw - 32px));max-height:48dvh;overflow:auto;border:1px solid #c9c8bb;border-radius:14px;padding:16px;background:#fff;color:#242820;box-shadow:0 18px 60px #0005}}
.reader-note-dialog::backdrop{{background:#17231d88}}.reader-note-heading{{display:flex;align-items:center;justify-content:space-between;gap:12px}}.reader-note-heading h2{{font-size:1.15em;margin:0;color:#294737}}.reader-note-close{{background:#f7f6f0;color:#294737;padding:5px 9px}}
.reader-note-dialog textarea{{display:block;width:100%;box-sizing:border-box;min-height:6em;max-height:25dvh;margin:12px 0;resize:vertical;font:inherit;padding:9px;border:1px solid #aaa;border-radius:8px;background:#fff;color:#242820}}
.reader-note-display{{white-space:pre-wrap;overflow-wrap:anywhere;margin:12px 0}}.reader-note-actions{{display:flex;gap:8px;flex-wrap:wrap}}.reader-note-actions button{{padding:6px 10px;font-size:.86em}}.reader-note-actions #reader-note-delete{{background:#7b3d36}}
@media (orientation:portrait){{body{{--reader-top-gap:max(28px,env(safe-area-inset-top,0px));font-size:17px;margin:var(--reader-top-gap) auto calc(12px + var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));height:calc(100vh - var(--reader-top-gap) - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) - 12px);height:calc(100dvh - var(--reader-top-gap) - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) - 12px)}}.reader-navigation{{gap:5px}}.reader-navigation a,.reader-navigation .nav-placeholder{{font-size:.74em}}.reader-navigation input{{font-size:.78em;padding:5px}}.reader-navigation button{{font-size:.78em;padding:5px 7px}}.contents-groups{{columns:1}}.reader-grid{{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) minmax(0,.55fr);gap:10px}}}}
{CLEAR_MODERN_CSS}{CLEAR_MODERN_CONTROLS_CSS}</style><header class="bar reader-header"><h1>{html.escape(book_title)} {chapter}</h1><div class="reader-header-actions">{translation_link}{notes_menu}</div></header>
<form class="nav reader-navigation" method="get" action="/reader">{prev}<div class="reader-reference-entry"><input type="text" name="ref" aria-label="Passage reference" value="{html.escape(reference_value,quote=True)}" placeholder="Gen 1 1-5 · Ps 22-23 · Phil 4:1-5:1" required><button type="submit">Go</button></div>{contents_button}{nxt}</form>
<main class="reader-grid"><section class="panel" aria-label="Chapter text">{''.join(item[1] for item in segments) or '<p>No translation is available yet.</p>'}</section>
<aside class="panel reader-notes" aria-label="Notes">{''.join(notes) or '<p>No notes for this chapter.</p>'}</aside></main>{contents_dialog}{notes_list_dialog}
<script>
(()=>{{
 const reading=document.querySelector('[aria-label="Chapter text"]');
 const referenceInput=document.querySelector('.reader-reference-entry input');
 referenceInput.addEventListener('focus',()=>referenceInput.select());
 const notePane=document.querySelector('.reader-notes');
 const verses=[...reading.querySelectorAll('.verse-row[data-verse]')];
 const initialVerse={initial_verse if initial_verse is not None else 'null'};
 let current=null,frame=0;
 function syncNotes(){{
   frame=0;if(!verses.length)return;
   const noteList=[...notePane.querySelectorAll('.footnote[data-verse]')];if(!noteList.length)return;
   const top=reading.getBoundingClientRect().top+reading.clientTop;
   const row=verses.find(item=>item.getBoundingClientRect().bottom>top+1)||verses[verses.length-1];
   const [chapterNo,verseNo]=row.dataset.verse.split(':').map(Number);
   let target=noteList.find(item=>{{const [c,v]=item.dataset.verse.split(':').map(Number);return c===chapterNo&&v>=verseNo;}});
   if(!target){{for(const item of noteList){{const [c,v]=item.dataset.verse.split(':').map(Number);if(c===chapterNo&&v<=verseNo)target=item;}}}}
   if(target&&target!==current){{current=target;notePane.scrollTop+=target.getBoundingClientRect().top-(notePane.getBoundingClientRect().top+notePane.clientTop);}}
 }}
 reading.addEventListener('scroll',()=>{{if(!frame)frame=requestAnimationFrame(syncNotes);}},{{passive:true}});
 window.addEventListener('resize',syncNotes,{{passive:true}});
 window.addEventListener('reader-notes-updated',()=>{{current=null;syncNotes();}});
 if(initialVerse!==null){{const row=verses.find(item=>{{if(!item.dataset.verse)return false;const [c,v]=item.dataset.verse.split(':').map(Number);const [ec,ev]=(item.dataset.endVerse||item.dataset.verse).split(':').map(Number);return (c<{chapter}||(c==={chapter}&&v<=initialVerse))&&(ec>{chapter}||(ec==={chapter}&&ev>=initialVerse));}});if(row)reading.scrollTop+=row.getBoundingClientRect().top-(reading.getBoundingClientRect().top+reading.clientTop);}}
 syncNotes();
}})();
</script><script>{notes_sync_script}</script>{personal_notes_markup}<script>{personal_notes_script}</script><script>{notes_list_script}</script>'''

def reader_error_page(book,chapter,reference_value,message):
    """Keep the reader layout intact and show a lookup error in its text pane."""
    safe_reference=html.escape(reference_value or '',quote=True)
    safe_message=html.escape(str(message))
    book_title=BOOK_FULL_NAMES.get(book,book)
    contents_button,contents_dialog=reader_contents_markup(db_open())
    notes_menu,notes_list_dialog,notes_list_script=reader_notes_browser_ui(book)
    notes_sync_script=reader_notes_sync_script()
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(book_title)} {chapter} · Common Texts</title><style>
body{{font:18px/1.65 system-ui,sans-serif;max-width:1200px;margin:24px auto calc(24px + var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));padding:0 18px;height:calc(100vh - 48px - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));height:calc(100dvh - 48px - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));display:flex;flex-direction:column;overflow:hidden;background:#f7f6f0;color:#242820}}
h1{{color:#294737}}.bar,.nav{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
form,.panel{{background:#fff;border:1px solid #dddccf;border-radius:14px;padding:16px}}input,button{{font:inherit;padding:8px;border:1px solid #aaa;border-radius:8px}}
button{{background:#294737;color:white;cursor:pointer}}.reader-header{{flex:0 0 auto;gap:8px}}.reader-header h1{{font-size:2em;line-height:1.15;margin:0}}.reader-header>a{{font-size:.86em;white-space:nowrap}}
.reader-navigation{{display:grid;flex:0 0 auto;grid-template-columns:auto minmax(0,24ch) auto;justify-content:space-between;align-items:center;gap:8px;margin-top:8px;padding:0;border:0;border-radius:0;background:transparent}}
.reader-navigation .nav-placeholder{{font-size:.84em;white-space:nowrap;opacity:.38;cursor:default}}.reader-reference-entry{{display:flex;align-items:center;gap:4px;min-width:0;width:100%}}
.reader-navigation input{{flex:1;width:0;min-width:0;padding:5px 8px;font-size:.84em;background:#fff}}.reader-navigation button{{flex:0 0 auto;padding:5px 9px;font-size:.84em}}.reader-navigation .contents-button{{background:#fff;color:#294737}}
.contents-dialog{{position:fixed;inset-block:calc(var(--reader-top-gap,env(safe-area-inset-top,0px)) + 12px) calc(var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) + 12px);inset-inline:0;margin:auto;width:min(760px,calc(100vw - 32px));max-height:calc(100dvh - var(--reader-top-gap,env(safe-area-inset-top,0px)) - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) - 24px);box-sizing:border-box;overflow:auto;border:1px solid #c9c8bb;border-radius:14px;padding:18px 20px;background:#fff;color:#242820;box-shadow:0 18px 60px #0004}}.contents-dialog::backdrop{{background:#17231dcc}}
.contents-heading{{display:flex;align-items:center;justify-content:space-between;gap:12px}}.contents-heading h2{{margin:0;color:#294737}}.contents-heading .contents-close{{background:#f7f6f0;color:#294737}}
.contents-groups{{columns:2;column-gap:24px;margin-top:12px}}.contents-groups section{{display:inline-block;width:100%;break-inside:avoid;margin-bottom:12px}}.contents-groups h3{{font-size:1em;margin:.3em 0}}.contents-groups ul{{list-style:none;margin:0;padding:0;columns:2;column-gap:12px}}.contents-groups li{{break-inside:avoid;margin-bottom:3px}}.contents-groups a{{color:#294737;text-decoration:none}}
.reader-grid{{display:grid;flex:1 1 auto;min-height:0;height:auto;grid-template-columns:minmax(0,1.7fr) minmax(280px,1fr);grid-template-rows:minmax(0,1fr);gap:18px;margin-top:10px;align-items:stretch;overflow:hidden}}
.panel{{min-width:0;min-height:0;overflow:auto;overscroll-behavior:contain}}.reader-error{{padding:14px 16px;border:1px solid #c9b9a5;border-radius:12px;background:#fff}}.reader-error p{{margin:0}}
@media (orientation:portrait){{body{{--reader-top-gap:max(28px,env(safe-area-inset-top,0px));font-size:17px;margin:var(--reader-top-gap) auto calc(12px + var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)));height:calc(100vh - var(--reader-top-gap) - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) - 12px);height:calc(100dvh - var(--reader-top-gap) - var(--reader-bottom-gap,env(safe-area-inset-bottom,0px)) - 12px)}}.reader-navigation{{gap:5px}}.reader-navigation .nav-placeholder{{font-size:.74em}}.reader-navigation input{{font-size:.78em;padding:5px}}.reader-navigation button{{font-size:.78em;padding:5px 7px}}.contents-groups{{columns:1}}.reader-grid{{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) minmax(0,.55fr);gap:10px}}}}
{CLEAR_MODERN_CSS}{CLEAR_MODERN_CONTROLS_CSS}</style><header class="bar reader-header"><h1>{html.escape(book_title)} {chapter}</h1><div class="reader-header-actions"><a href="/translation">Translation service</a>{notes_menu}</div></header>
<form class="nav reader-navigation" method="get" action="/reader"><span class="nav-placeholder" aria-disabled="true">← Previous</span><div class="reader-reference-entry"><input type="text" name="ref" aria-label="Passage reference" value="{safe_reference}" placeholder="Gen 1 1-5 · Ps 22-23 · Phil 4:1-5:1" required><button type="submit">Go</button></div>{contents_button}<span class="nav-placeholder" aria-disabled="true">Next →</span></form>
<main class="reader-grid"><section class="panel" aria-label="Chapter text"><div class="reader-error" role="alert"><p>{safe_message}</p></div></section><aside class="panel reader-notes" aria-label="Notes"></aside></main>{contents_dialog}{notes_list_dialog}
<script>{notes_sync_script}</script><script>{notes_list_script}</script>'''

class Handler(BaseHTTPRequestHandler):
    @close_request_databases
    def do_GET(self):
        parsed=urllib.parse.urlsplit(self.path)
        if parsed.path in ('/','/reader'):
            query=urllib.parse.parse_qs(parsed.query);book=query.get('book',['Gen'])[0]
            chapter=1
            try:
                reference=query.get('ref',[''])[0].strip()
                if reference:
                    book,chapter,initial_verse,_=parse_reader_reference(reference)
                else:
                    chapter=int(query.get('chapter',['1'])[0]);initial_verse=None
                if book not in BOOKS:
                    db=db_open()
                    registered=db.execute('SELECT 1 FROM app_books WHERE book=?',(book,)).fetchone()
                    if not registered:
                        raise ValueError(f'{book} is recognized, but original-language text has not been configured for this reader yet.')
                body=reader_page(book,chapter,initial_verse,reference or None)
            except Exception as e:
                body=reader_error_page(book,chapter,reference,str(e))
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body.encode());return
        if parsed.path=='/translation':
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(page().encode());return
        if parsed.path=='/validation':
            query=urllib.parse.parse_qs(parsed.query)
            show_overridden=query.get('show_overridden',['0'])[0]=='1'
            book_filter=query.get('book',[''])[0]
            body=validation_page(show_overridden,book_filter=book_filter).encode()
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
        if parsed.path=='/validation/chunk':
            query=urllib.parse.parse_qs(parsed.query)
            try:translation_id=int(query.get('id',['0'])[0])
            except ValueError:translation_id=0
            fragment=query.get('fragment',['0'])[0]=='1'
            body=validation_chunk_page(translation_id,fragment=fragment).encode()
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
        self.send_error(404)
    @close_request_databases
    def do_POST(self):
        form=urllib.parse.parse_qs(self.rfile.read(int(self.headers.get('Content-Length','0'))).decode())
        ref=form.get('ref',[''])[0].strip();book=form.get('book',['Gen'])[0]
        try:
            action=form.get('action',['translate'])[0]
            if action=='invalidate_chunk':
                translation_id=int(form.get('translation_id',['0'])[0])
                show_overridden=form.get('show_overridden',['0'])[0]=='1'
                book_filter=form.get('book',[''])[0]
                db=db_open()
                with db:
                    current=db.execute('''SELECT book FROM translations t
                        WHERE t.id=? AND t.status='complete' AND EXISTS (SELECT 1 FROM app_units u
                          WHERE u.book=t.book AND u.start=t.start_verse AND u.end=t.end_verse)
                          AND t.id=(SELECT MAX(latest.id) FROM translations latest
                            WHERE latest.book=t.book AND latest.start_verse=t.start_verse
                              AND latest.end_verse=t.end_verse AND latest.status='complete')''',
                        (translation_id,)).fetchone()
                    if not current:
                        raise ValueError('This completed chunk is no longer current; reload validation.')
                    db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=? WHERE id=?''',
                               (VALIDATION_INVALIDATION_REASON,translator.utc(),translation_id))
                body=validation_page(show_overridden,'Chunk invalidated. It can now be translated again from the Translation service.',book_filter).encode()
                self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
            if action=='rerun_validation':
                translation_id=int(form.get('translation_id',['0'])[0])
                show_overridden=form.get('show_overridden',['0'])[0]=='1'
                book_filter=form.get('book',[''])[0]
                db=db_open()
                current=db.execute('''SELECT book FROM translations t
                    WHERE t.id=? AND t.status='complete' AND EXISTS (SELECT 1 FROM app_units u
                      WHERE u.book=t.book AND u.start=t.start_verse AND u.end=t.end_verse)
                      AND t.id=(SELECT MAX(latest.id) FROM translations latest
                        WHERE latest.book=t.book AND latest.start_verse=t.start_verse
                          AND latest.end_verse=t.end_verse AND latest.status='complete')''',
                    (translation_id,)).fetchone()
                if not current:
                    raise ValueError('This completed chunk is no longer current; reload validation.')
                refresh_validation_records(db,force_ids={translation_id},only_ids={translation_id})
                body=validation_page(show_overridden,'Validation re-run for this chunk.',book_filter).encode()
                self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
            if action=='set_validation_override':
                translation_id=int(form.get('translation_id',['0'])[0])
                check_type=form.get('check_type',[''])[0]
                overridden=int(form.get('overridden',['0'])[0])
                show_overridden=form.get('show_overridden',['0'])[0]=='1'
                if check_type not in VALIDATION_CHECKS or overridden not in (0,1):
                    raise ValueError('Invalid validation override request.')
                db=db_open()
                with db:
                    db.execute('''UPDATE validation_results SET overridden=?
                        WHERE translation_id=? AND check_type=? AND error_count>0''',
                        (overridden,translation_id,check_type))
                book_filter=form.get('book',[''])[0]
                body=validation_page(show_overridden,'Validation override saved.',book_filter).encode()
                self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
            if action=='save_raw_translation':
                translation_id=int(form.get('translation_id',['0'])[0])
                raw_text=form.get('raw_translation',[''])[0]
                submitted_book=form.get('book',[''])[0]
                if not raw_text.strip():
                    raise ValueError('Raw text cannot be empty.')
                db=db_open()
                current=db.execute('''SELECT t.book,t.start_verse,t.end_verse,b.source_file
                    FROM translations t LEFT JOIN app_books b ON b.book=t.book
                    WHERE t.id=? AND t.status='complete'
                      AND t.id=(SELECT MAX(latest.id) FROM translations latest
                        WHERE latest.book=t.book AND latest.start_verse=t.start_verse
                          AND latest.end_verse=t.end_verse AND latest.status='complete')''',
                    (translation_id,)).fetchone()
                if not current or current[0]!=submitted_book:
                    raise ValueError('This completed chunk is no longer current; reload validation and open it again.')
                source_verses=None
                if current[3] and Path(current[3]).is_file():
                    with Path(current[3]).open(encoding='utf-8',newline='') as source:
                        source_verses={verse(row['ref']) for row in csv.DictReader(source,delimiter='\t')}
                display_spans=editable_spans_from_raw(
                    raw_text,current[1],current[2],current[0],source_verses)
                with db:
                    current_now=db.execute('''SELECT book FROM translations t
                        WHERE t.id=? AND t.status='complete'
                          AND t.id=(SELECT MAX(latest.id) FROM translations latest
                            WHERE latest.book=t.book AND latest.start_verse=t.start_verse
                              AND latest.end_verse=t.end_verse AND latest.status='complete')''',
                        (translation_id,)).fetchone()
                    if not current_now or current_now[0]!=submitted_book:
                        raise ValueError('This completed chunk is no longer current; reload validation and open it again.')
                    db.execute('UPDATE translations SET raw_translation=?,updated_at=? WHERE id=?',
                               (raw_text,translator.utc(),translation_id))
                    if display_spans is not None:
                        db.execute('DELETE FROM spans WHERE translation_id=?',(translation_id,))
                        for ordinal,(start,end,text) in enumerate(display_spans,1):
                            cursor=db.execute('''INSERT INTO spans
                                (translation_id,ordinal,start_verse,end_verse,translated_text)
                                VALUES (?,?,?,?,?)''',(translation_id,ordinal,start,end,text))
                            for chapter,verse_number in translator.verse_range(
                                    start,end,source_verses,current[0],include_aliases=True):
                                db.execute('INSERT INTO span_verses VALUES (?,?,?,?)',
                                           (cursor.lastrowid,current[0],chapter,verse_number))
                refresh_validation_records(db,force_ids={translation_id},only_ids={translation_id})
                self.send_response(204)
                self.send_header('X-Rendered-Spans-Updated','1' if display_spans is not None else '0')
                self.end_headers();return
            if form.get('action',['translate'])[0]=='signin':
                ChatGPTPlan(PROFILE).sign_in()
                msg='Signed in with ChatGPT. You can now request translations.'
                body=page(book,ref,f'<p class="card">{html.escape(msg)}</p>').encode()
                self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body);return
            if not ChatGPTPlan(PROFILE).profile: raise ValueError('Sign in with ChatGPT before requesting translations.')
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
                invalid_match=re.fullmatch(r'(.+?)\s+invalid\s*',ref,re.IGNORECASE)
                if invalid_match:
                    book,_,_,_=parse_passage_reference(invalid_match.group(1)+' 1')
                    if book not in BOOKS:
                        raise ValueError(f'{book} is recognized, but this translation service currently supports only its configured canonical books.')
                    _,tsv,lang=corpus_for(book)
                    db=db_open();rows=invalidated_units(db,book)
                    if not rows:raise ValueError(f'No chunks marked invalid for {book}.')
                    with tsv.open(encoding='utf-8',newline='') as source:
                        available_refs={verse(row['ref']) for row in csv.DictReader(source,delimiter='\t')}
                    run_units(book,rows,tsv,lang,force=True,allow_gaps=True)
                else:
                    next_match=re.fullmatch(r'(.+?)\s+next\s*',ref,re.IGNORECASE)
                    if next_match:
                        book,_,_,_=parse_passage_reference(next_match.group(1)+' 1')
                        corpus_for(book)
                        db=db_open()
                        unit=next_unfinished_unit(db,book)
                        if not unit:raise ValueError(f'All translation units for {book} are complete.')
                        display_book=BOOK_FULL_NAMES[book] if book in ('1 Locke','2 Locke') else book
                        ref=f'{display_book} {unit[1]}-{unit[2]}'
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
            cards=[]
            quote_state=(job_quote_state_before(db,min(verse(row[1]) for row in rows))
                         if book=='Job' and rows else [])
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
                spans=coalesce_display_spans(db.execute('SELECT start_verse,end_verse,translated_text FROM spans WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall(),raw)
                note_rows=db.execute('SELECT start_verse,end_verse,term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)).fetchall()
                indexed_note_rows=[(i,*n) for i,n in enumerate(note_rows,1)]
                indexed_note_rows.extend(omitted_verse_note_rows(book,r[1],r[2],available_refs,indexed_note_rows))
                notes=group_anchored_notes(indexed_note_rows)
                preamble=extract_preverse_text(raw,r[1],spans)
                spans=split_spans_by_raw_verses(raw,spans)
                spans=strip_literary_edition_markers(book,spans)
                restore_note_emphasis(raw,notes)
                display_spans,positions,display_preamble=prepare_note_markers(
                    spans,notes,preamble,r[1],raw=raw)
                strip_amendment_section_labels(book,display_spans)
                apply_quote_boundary_overrides(book,display_spans)
                dan_state,dan_state_overrides=(dan_quote_context(r[1],display_spans) if book=='Dan' else (None,None))
                if dan_state is not None:quote_state=dan_state
                continued_states=continuing_quote_state_overrides(book,display_spans)
                if continued_states:dan_state_overrides=continued_states
                was_speaking=bool(quote_state) or bool(display_spans and JOB_SPEAKER_INTRO_RE.match(display_spans[0][2] or ''))
                display_spans,quote_state=repeat_open_quotes_at_verse_breaks(
                    display_spans,quote_state,job_mode=book=='Job',state_overrides=dan_state_overrides)
                normalize_quote_boundary_output(book,display_spans)
                preserve_continuing_outer_quotes(book,display_spans)
                if book=='Job':
                    quote_state=continue_job_speech_at_chunk_end(
                        db,tid,display_spans,quote_state,was_speaking)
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
                note_items=''.join(render_note(i+1,n['term'],n['note'],f'footnote-{tid}-{n["ordinal"]}',f'footnote-ref-{tid}-{n["ordinal"]}',n.get('display_note'),footnotes=footnotes,ref_counts=ref_counts) for i,n in enumerate(notes))
                heading=translation_chunk_heading(book,r[1],r[2],r[5])
                action=requery_form(book,r[1],r[2],ref)
                reindex=reindex_form(book,r[1],r[2],ref)
                raw_button,raw_panel=raw_text_markup(tid,raw)
                index_button,index_panel=indexing_markup(db,tid)
                cards.append(f'<article class="card"><header class="chunk-header"><h2>{html.escape(heading)}</h2><div class="chunk-actions">{raw_button}{index_button}{reindex}{action}</div></header>{raw_panel}{index_panel}{("<div class=\"unit-heading\">"+preamble_html+"</div>") if preamble_html else ""}{"".join(verse_parts)}{("<h3 class=\"notes-title\">Notes</h3><div class=\"footnotes\">"+note_items+"</div>") if notes else ""}</article>')
            msg=''.join(cards)
        except Exception as e:
            if form.get('action',[''])[0]=='save_raw_translation':
                body=str(e).encode()
                self.send_response(400);self.send_header('Content-Type','text/plain; charset=utf-8');self.end_headers();self.wfile.write(body);return
            msg=f'<p class="card">{html.escape(str(e))}</p>'
        body=page(book,ref,msg).encode()
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(body)
    def log_message(self,*args): pass

if __name__=='__main__':
    print('Open http://127.0.0.1:8765')
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()
