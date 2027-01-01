#!/usr/bin/env python3
"""Translate units_*.csv through a signed-in ChatGPT plan into SQLite."""
from __future__ import annotations
import argparse
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from chatgpt_plan import ChatGPTPlan, ResponseNotCompletedError

DEFAULT_REASONING_EFFORT = "medium"
HEBREW_DIVINE_NAME_RULES = 'Render "יהוה" as “Yahweh”. Render "אֲדֹנָי" and "אָדוֹן" and their inflected forms as “Sovereign” or “the Sovereign” when they refer to God, and “master” when they refer to human authority. Render "עֶלְיוֹן" as “Most High” or “the Most High” when it is a divine title, and by its ordinary sense otherwise.'
ARAMAIC_DIVINE_NAME_RULES = 'Render מָרֵא and its forms as “Sovereign” or “the Sovereign” when they refer to God, and as “master” or a natural respectful title when they refer to a human. Render עִלָּאָה / עִלָּיָא and their forms as “Most High” or “the Most High” when used as a divine title. Render אֱלָהּ / אֱלָהָא as “God”.'
GREEK_DIVINE_NAME_RULES = 'Render κύριος and its inflected forms as "Yahweh" when they clearly represent יהוה in a Hebrew-scripture quotation or allusion; otherwise "Sovereign" or "the Sovereign" in reference to supreme authority, "master" for human authority, "sir" for respectful address. Render δεσπότης as "Sovereign" or "the Sovereign" when it refers to God, and "master" otherwise. Render ὕψιστος as "Most High" or "the Most High" when it is a divine title, and by its ordinary sense, such as "highest" or "uppermost" otherwise.'
# Aramaic portions of Ezra and Daniel, plus Jeremiah's Aramaic verse.
ARAMAIC_RANGES = {
    'Ezra': [((4,8),(6,18)),((7,12),(7,26))],
    'Dan': [((2,4),(7,28))],
    'Jer': [((10,11),(10,11))],
}
ARAMAIC_MIXED_LANGUAGE_VERSES = {'Dan': {(2,4)}}
TEMPLATE = """Do a new translation of {reference} into contemporary English using {sources} as textual inputs. Rely on original-language sources, not on Greek translations of Hebrew original texts or Latin or English translations of either. However, you may use interpretive materials written by native speakers of that original language. Translate each sentence as a complete and integrated act of communication, preserving its context relationship with surrounding text, but also as a sentence whose meaning can be understood by a native English speaker in isolation. Do not consider the text input to be "biblical", but rather consider it to be an essentially communicative text. Avoid archaic renderings like "midst" and other archaic terms or grammatical constructions, but ensure the final result is entirely rendered in contemporary English grammar and terminology. Assume the reader is unfamiliar with theological ideas or linguistic concerns or meanings, so amplify all terms and concepts that are unfamiliar to this audience, even if such amplification adds phrases and substantial length to the translated text. You  Do not prioritize brevity, traditional vocabulary, or superficial simplicity over fullness of meaning. {divine_name_rules} Do a pass to be sure that all English senses and meanings are justifiable as possible senses and meanings that the source text can really convey. Limit your response to the translated text; ancillary descriptions and illustrations that do not directly enhance understanding are not required. Include notes on word meanings and connotations that would not be immediately familiar to a contemporary English-speaker. Notes are not technicalities or restatements of what the text already says clearly in English."""

LITERARY_TRANSLATION_TEMPLATE = """Do a new translation of {reference} into contemporary English using {work} as the textual input. Rely on original-language sources, not on English translations  of original texts. However, you may use interpretive materials written by native Greek speakers. Translate each sentence as a complete and integrated act of communication, preserving its context relationship with surrounding text, but also as a sentence whose meaning can be understood by a native English speaker in isolation. Do not consider the text input to be "poetry", but rather consider it to be an essentially communicative text. Avoid flowery language, but ensure the final result is entirely rendered in contemporary English grammar and terminology, with a style that flows well to the ear of the contemporary modern reader. Allow a sense of the rhythm and rhyme to come through in the translation, but never at the expense of casual readability. Assume the reader is unfamiliar with ancient thoughts or ideas or linguistic concerns or meanings, so amplify all terms and concepts that are unfamiliar to this audience, even if such amplification adds phrases and substantial length to the translated text. Do a pass to be sure that all English senses and meanings are justifiable as possible senses and meanings that the source text can really convey. Limit your response to the translated text; ancillary descriptions and illustrations that do not directly enhance understanding are not required. Include notes on word meanings and connotations that would not be immediately familiar to a contemporary English-speaker. Notes are not technicalities or restatements of what the text already says clearly in English."""

CIVIC_TRANSLATION_TEMPLATE = """Render {reference} from {work} in clear, natural contemporary English, using the supplied original {language} text as the textual evidence. Preserve each sentence's meaning and its relationship to the surrounding argument; make the prose flow naturally without adding claims, modern political assumptions, or interpretations that the original does not support. Explain unfamiliar historical, legal, and political terms where necessary for a contemporary reader, and use notes for significant ambiguities and concepts that cannot be clarified accurately in the text. Favor a clarity in contemporary English communication, even if it means that phrase, sentence, or paragraph structures are altered, lengthened, or shortened. Translate everything in a vocabulary that is immediately comprehensible to the contemporary native English speaker; avoid archaic words or phrase structures. Preserve the author's distinctions, reasoning, qualifications, and exclusions even when they differ from contemporary ideas. Check the result against the supplied original for omissions, invented meanings, and misleading changes. Return only the rendered text and any explanatory notes."""

AMENDMENT_TRANSLATION_TEMPLATE = CIVIC_TRANSLATION_TEMPLATE + """\n\nIf the amendment or a portion of it is not in force, render with strikeout, and have the note annotations explain in clear, natural, contemporary English the context and rationale for eliminating it."""

CIVIC_SOURCE_LANGUAGES = {'1 Locke':'English', '2 Locke':'English',
                          'Declaration':'English', '1 Rousseau':'French','2 Rousseau':'French',
                          '3 Rousseau':'French','4 Rousseau':'French'}
CIVIC_SOURCE_LANGUAGES.update({name: 'English' for name in
                               ('US Confederation Articles', 'Preamble', 'Constitution', 'Amendments', 'RI Charter', 'RI Constitution', 'Hume Contract', 'Hume Government', 'Hume Parliament')})

LITERARY_SOURCES = {
    'Iliad': ('Homer, Iliad, Greek text edited by D. B. Monro and T. W. Allen, '
              'Oxford Classical Texts, Editio Tertia (1908–1920), Perseus Digital Library, '
              'urn:cts:greekLit:tlg0012.tlg001.perseus-grc2'),
    'Odyssey': ('Homer, Odyssey, Greek text edited by A. T. Murray (1919), '
                'Perseus Digital Library, urn:cts:greekLit:tlg0012.tlg002.perseus-grc2'),
    'AthPol': ('Aristotle, Constitution of the Athenians, Greek text edited by '
               'Frederic G. Kenyon (Oxford Classical Texts, 1920), Perseus Digital Library, '
               'urn:cts:greekLit:tlg0086.tlg003.perseus-grc2'),
    '1 Locke': 'John Locke, First Treatise of Government, 1764 English edition, Wikisource',
    '2 Locke': 'John Locke, Second Treatise of Government, English text, Project Gutenberg 7370',
    'Declaration': 'Declaration of Independence, English transcription, U.S. National Archives',
    'US Confederation Articles': 'Articles of Confederation, English transcription, U.S. National Archives',
    'Preamble': 'Preamble to the Constitution of the United States, English transcription, U.S. National Archives',
    'Constitution': 'Constitution of the United States, English transcription, U.S. National Archives',
    'Amendments': 'Amendments I–XXVII to the Constitution of the United States, English transcriptions, U.S. National Archives',
    'RI Charter': 'Rhode Island Royal Charter of 1663, English, The Federal and State Constitutions, Wikisource',
    'RI Constitution': 'Rhode Island Constitution of 1842, English, The Federal and State Constitutions, Wikisource',
    'Hume Contract': 'David Hume, Of the Original Contract, Political Discourses, Project Gutenberg 59792',
    'Hume Government': 'David Hume, Of the First Principles of Government, Political Discourses, Project Gutenberg 59792',
    'Hume Parliament': 'David Hume, Of the Independency of Parliament, Essays, Project Gutenberg 36120',
    **{f'{book} Rousseau': 'Jean-Jacques Rousseau, Du contrat social, 1762 French edition, Wikisource'
       for book in range(1,5)},
}
LITERARY_WORK_NAMES = {
    'Iliad': "Homer's Iliad",
    'Odyssey': "Homer's Odyssey",
    'AthPol': "Aristotle's Constitution of the Athenians",
    '1 Locke': "John Locke's First Treatise of Government",
    '2 Locke': "John Locke's Second Treatise of Government",
    'Declaration': 'the United States Declaration of Independence',
    'US Confederation Articles': 'the Articles of Confederation',
    'Preamble': 'the Preamble to the Constitution of the United States',
    'Constitution': 'the Constitution of the United States',
    'Amendments': 'the Amendments to the Constitution of the United States',
    'RI Charter': 'the Rhode Island Royal Charter of 1663',
    'RI Constitution': 'the Rhode Island Constitution of 1842',
    'Hume Contract': 'David Hume’s Of the Original Contract',
    'Hume Government': 'David Hume’s Of the First Principles of Government',
    'Hume Parliament': 'David Hume’s Of the Independency of Parliament',
    **{f'{book} Rousseau': f"Jean-Jacques Rousseau's Du contrat social, Book {book}"
       for book in range(1,5)},
}

# Unambiguous built-in book aliases; unknown works require explicit --sources.
NT = {"Matt","Mark","Luke","John","Acts","Rom","1Cor","2Cor","Gal","Eph","Phil","Col","1Thess","2Thess","1Tim","2Tim","Titus","Phlm","Heb","Jas","1Pet","2Pet","1John","2John","3John","Jude","Rev"}
OT = {"Gen","Exod","Lev","Num","Deut","Josh","Judg","Ruth","1Sam","2Sam","1Kgs","2Kgs","1Chr","2Chr","Ezra","Neh","Esth","Job","Ps","Prov","Eccl","Song","Isa","Jer","Lam","Ezek","Dan","Hos","Joel","Amos","Obad","Jonah","Mic","Nah","Hab","Zeph","Hag","Zech","Mal"}
VERSE_RE = re.compile(r"^(\d+):(\d+)$")

# Source verse wording rendered under a neighboring displayed verse.
SOURCE_VERSE_ALIASES = {'Num': {(25, 19): (26, 1)}}


TEXT_SOURCES = {
    'oshb':'https://raw.githubusercontent.com/openscriptures/morphhb/master/wlc/{code}.xml',
    'sbl':'https://raw.githubusercontent.com/Faithlife/SBLGNT/master/data/sblgnt/xml/{code}.xml',
    'rp':'https://raw.githubusercontent.com/byztxt/byzantine-majority-text/master/editions/rp2018-2023/csv/accented/no-variants/{code}.csv',
}

def xml_name(tag):return tag.rsplit('}',1)[-1]
def compact(s):return re.sub(r'\s+',' ',s or '').strip()
def download_source(kind,code):
    url=TEXT_SOURCES[kind].format(code=code)
    req=urllib.request.Request(url,headers={'User-Agent':'TranslationUnitPipeline/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:return r.read()
    except Exception as e:
        raise RuntimeError(f'Could not load original-language edition at {url}: {e}') from e

RP_CODES=dict(zip('Matt Mark Luke John Acts Rom 1Cor 2Cor Gal Eph Phil Col 1Thess 2Thess 1Tim 2Tim Titus Phlm Heb Jas 1Pet 2Pet 1John 2John 3John Jude Rev'.split(),
                  'MAT MAR LUK JOH ACT ROM 1CO 2CO GAL EPH PHP COL 1TH 2TH 1TI 2TI TIT PHM HEB JAM 1PE 2PE 1JO 2JO 3JO JUD REV'.split()))

def rp_for_book(book, local_file=None):
    import io
    if local_file:
        data=local_file.read_bytes()
    else:
        data=download_source('rp',RP_CODES[book])
    result={}
    for row in csv.DictReader(io.StringIO(data.decode('utf-8-sig'))):
        if row.get('chapter') and row.get('verse'):
            result[(int(row['chapter']),int(row['verse']))]=compact(row.get('text','')).lstrip('¶').strip()
    if not result:raise ValueError('No Greek verses in Robinson-Pierpont source')
    return result

def original_text_for_book(book, primary_tsv=None):
    """Supply source-language words to the model; never rely only on model recollection."""
    if primary_tsv:
        result={}
        with primary_tsv.open(encoding='utf-8-sig',newline='') as f:
            r=csv.DictReader(f,delimiter='\t')
            if not {'ref','text'}.issubset(r.fieldnames or []):
                raise ValueError('Original-language TSV must have ref and text columns')
            for row in r:result[parse_verse(row['ref'])]=row['text']
        if not result:raise ValueError('Empty original-language TSV')
        return result, f'local original-language TSV: {primary_tsv.name}'
    if book in OT:
        data=download_source('oshb',book)
        root=ET.fromstring(data)
        result={}
        for v in root.iter():
            if xml_name(v.tag)!='verse' or not v.get('osisID'):continue
            match=re.search(r'(\d+)\.(\d+)$',v.get('osisID'))
            if not match:continue
            words=[]
            for w in v.iter():
                if xml_name(w.tag)=='w': words.append(compact(''.join(w.itertext()).replace('/','')))
            result[(int(match[1]),int(match[2]))]=' '.join(words)
        if not result:raise ValueError('No Hebrew text found in OSHB source')
        return result,'Open Scriptures Hebrew Bible (Hebrew / WLC)'
    if book in NT:
        data=download_source('sbl',book)
        root=ET.fromstring(data)
        result={}; current=None
        for p in root:
            if xml_name(p.tag)!='p':continue
            for el in p:
                t=xml_name(el.tag)
                if t=='verse-number':
                    match=re.search(r'(\d+)[.:](\d+)$',el.get('id',''))
                    if not match:raise ValueError('Unexpected SBLGNT verse id')
                    current=int(match[1]),int(match[2]);result.setdefault(current,'')
                elif t=='w' and current:
                    result[current]=compact(result[current]+' '+compact(el.text))
                elif t=='suffix' and current:
                    result[current]+=(el.text or '')
        if not result:raise ValueError('No Greek text found in SBLGNT source')
        return result,'SBL Greek New Testament'
    raise ValueError('Noncanonical works require --primary-tsv with original-language text')

def text_for_unit(row, corpus, source_name):
    a,b=parse_verse(row['start']),parse_verse(row['end'])
    keys=sorted(k for k in corpus if a<=k<=b)
    if not keys or keys[0]!=a or keys[-1]!=b:
        raise ValueError(f'Original language text missing beginning or ending of {row["reference"]}')
    lines=[f'{ch}:{v} {corpus[(ch,v)]}' for ch,v in keys]
    gaps=[]
    for k,next_k in zip(keys,keys[1:]):
        if k[0]==next_k[0] and next_k[1]>k[1]+1:
            gaps.extend((k[0],v) for v in range(k[1]+1,next_k[1]))
    gap_note=(f'\nSOURCE VERSE NUMBERING NOTE: This source has no text at these verse addresses: '
              f'{", ".join(f"{ch}:{v}" for ch,v in gaps)}. Do not invent translation text for them.' if gaps else '')
    source_instruction=('Use the supplied original text as your evidence.\n'
                        if row['book'] in CIVIC_SOURCE_LANGUAGES else
                        'Use this as your translation evidence; do not use English, Latin, or Greek translations of a Hebrew composition.\n')
    return (f'PRIMARY ORIGINAL-LANGUAGE TEXT — {source_name}. '+source_instruction
            +'\n'.join(lines)+gap_note)

def parse_verse(s):
    m = VERSE_RE.fullmatch(s.strip())
    if not m or int(m[1]) < 1 or int(m[2]) < 1:
        raise ValueError(f"Invalid verse address {s!r}; expected chapter:verse")
    return int(m[1]),int(m[2])


def fmt_ref(book, start, end):
    a,b=parse_verse(start),parse_verse(end)
    if a>b:
        raise ValueError(f"Backward passage: {start}–{end}")
    if start == end:
        return f"{book} {start}"
    if a[0] == b[0]:
        return f"{book} {start}-{b[1]}"
    return f"{book} {start}-{end}"


def parse_csv(path, book_override=None):
    """Only accept the complete, consecutive unit rows produced by the segmenter.

    A CSV row is indivisible. Never synthesize a range from a verse address,
    split a row, or shorten a range to meet a token or --limit budget.
    """
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        required = {'book', 'unit', 'start', 'end'}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError('Expected units_<book>.csv with columns book, unit, start, end')
        rows = []
        for line, source in enumerate(reader, 2):
            if not any((x or '').strip() for x in source.values() if isinstance(x, str)):
                continue
            book = (book_override or source.get('book') or '').strip()
            if not book:
                raise ValueError(f'Line {line}: missing book')
            start = (source.get('start') or '').strip()
            end = (source.get('end') or '').strip()
            reference = fmt_ref(book, start, end)
            unit_id = (source.get('unit') or '').strip()
            if not unit_id.isdecimal() or int(unit_id) != len(rows) + 1:
                raise ValueError(f'Line {line}: expected complete consecutive unit number {len(rows)+1}, got {unit_id!r}')
            if rows:
                previous = rows[-1]
                if book != previous['book']:
                    raise ValueError(f'Line {line}: multiple books in one CSV are not supported')
                if parse_verse(start) <= parse_verse(previous['end']):
                    raise ValueError(f'Line {line}: overlapping or out-of-order units')
            rows.append({'book': book, 'start': start, 'end': end,
                         'reference': reference, 'source_row': line,
                         'source_unit': unit_id,
                         'csv_metadata': json.dumps(source, ensure_ascii=False, sort_keys=True)})
    if not rows:
        raise ValueError('Input CSV contains no units')
    return rows


def validate_unit_coverage(rows, corpus, allow_gaps=False):
    """Prove every selected row includes all source verses in its CSV bounds.

    Unless allow_gaps is set, also verify adjacent CSV rows touch without a
    source-text gap. Sparse user-selected batches may intentionally have gaps.
    This cannot prove that the upstream *linguistic* boundary was well chosen.
    """
    keys = sorted(corpus)
    positions = {key: i for i, key in enumerate(keys)}
    previous_end_pos = None
    for row in rows:
        start, end = parse_verse(row['start']), parse_verse(row['end'])
        if start not in positions or end not in positions:
            raise ValueError(f'{row["reference"]}: boundary missing from original-language source')
        start_pos, end_pos = positions[start], positions[end]
        if start_pos > end_pos:
            raise ValueError(f'{row["reference"]}: backward unit bounds')
        if (not allow_gaps and previous_end_pos is not None
                and start_pos != previous_end_pos + 1):
            raise ValueError(f'{row["reference"]}: a source verse is skipped between translation units')
        previous_end_pos = end_pos


def full_unit_reference(row):
    """Single authoritative reference constructor, for the entire CSV row."""
    return fmt_ref(row['book'], row['start'], row['end'])


def aramaic_coverage_for_unit(row):
    book=row['book']
    if book not in OT:return False,False
    start,end=parse_verse(row['start']),parse_verse(row['end'])
    ranges=ARAMAIC_RANGES.get(book,())
    overlapping=[(low,high) for low,high in ranges if start<=high and end>=low]
    includes_mixed_verse=any(start<=(chapter,verse)<=end
                             for chapter,verse in ARAMAIC_MIXED_LANGUAGE_VERSES.get(book,set()))
    entirely_aramaic=any(low<=start and end<=high for low,high in overlapping) and not includes_mixed_verse
    return bool(overlapping),entirely_aramaic


def divine_name_rules_for_unit(row):
    """Select name/title instructions for every original language in this unit."""
    book=row['book']
    if book in NT:return GREEK_DIVINE_NAME_RULES
    if book not in OT:return ''
    contains_aramaic,entirely_aramaic=aramaic_coverage_for_unit(row)
    rules=[] if entirely_aramaic else [HEBREW_DIVINE_NAME_RULES]
    if contains_aramaic:rules.append(ARAMAIC_DIVINE_NAME_RULES)
    return ' '.join(rules)


def sources_for(book, override=None):
    if override: return override
    if book in LITERARY_SOURCES:return LITERARY_SOURCES[book]
    if book in NT: return 'SBL Greek and Robinson-Pierpont'
    if book in OT: return 'Open Scriptures Hebrew Bible and OpenLXX'
    raise ValueError(f'Unknown book {book!r}: supply --sources explicitly for apocryphal/non-canonical books')


def utc():return dt.datetime.now(dt.timezone.utc).isoformat()


def cleanup_incomplete_for_completed_units(db):
    """Keep one authoritative complete row per unit and remove stale attempts.

    Matching prompt/model pairs are always safe to remove. A later completion
    also supersedes an older queued attempt even when the prompt changed while
    that attempt was waiting in the queue. A final completion is authoritative
    across prompt/model changes.
    """
    db.execute('''UPDATE translations AS prior SET status='superseded',
        error='Superseded by a final translation.',updated_at=?
        WHERE prior.status='complete' AND prior.final=0 AND EXISTS (
          SELECT 1 FROM translations AS final
          WHERE final.book=prior.book AND final.start_verse=prior.start_verse
            AND final.end_verse=prior.end_verse AND final.status='complete' AND final.final=1
        )''',(utc(),))
    ids=[row[0] for row in db.execute('''SELECT unfinished.id FROM translations AS unfinished
        WHERE unfinished.status IN ('pending','translated','needs_review','translation_incomplete')
          AND EXISTS (
            SELECT 1 FROM translations AS completed
            WHERE completed.book=unfinished.book
              AND completed.start_verse=unfinished.start_verse
              AND completed.end_verse=unfinished.end_verse
              AND completed.status='complete'
              AND (
                completed.final=1
                OR (completed.prompt_hash=unfinished.prompt_hash AND completed.model=unfinished.model)
                OR completed.updated_at>=unfinished.created_at
              )
          )''')]
    if not ids:return 0
    placeholders=','.join('?' for _ in ids)
    params=tuple(ids)
    # Explicitly remove dependents before the parent. This also handles databases
    # created by older app versions whose foreign-key cascade settings may differ.
    db.execute(f'''DELETE FROM note_verses WHERE note_id IN
        (SELECT id FROM notes WHERE translation_id IN ({placeholders}))''',params)
    db.execute(f'DELETE FROM notes WHERE translation_id IN ({placeholders})',params)
    db.execute(f'''DELETE FROM span_verses WHERE span_id IN
        (SELECT id FROM spans WHERE translation_id IN ({placeholders}))''',params)
    db.execute(f'DELETE FROM spans WHERE translation_id IN ({placeholders})',params)
    tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'validation_results' in tables:
        db.execute(f'DELETE FROM validation_results WHERE translation_id IN ({placeholders})',params)
    db.execute(f'DELETE FROM translations WHERE id IN ({placeholders})',params)
    return len(ids)


def db_open(path):
    # The standalone server can render pages while the translation worker is
    # committing results in a separate process. Give those short write
    # transactions time to finish instead of failing after SQLite's 5s default.
    db=sqlite3.connect(path,timeout=30)
    db.execute('PRAGMA busy_timeout=30000')
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript('''
    CREATE TABLE IF NOT EXISTS translations (
      id INTEGER PRIMARY KEY,
      book TEXT NOT NULL, start_verse TEXT NOT NULL, end_verse TEXT NOT NULL,
      reference TEXT NOT NULL, source_unit TEXT, csv_metadata TEXT NOT NULL,
      sources TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL, prompt_hash TEXT NOT NULL,
      raw_translation TEXT, translation_response_id TEXT,
      structure_response_id TEXT, index_response TEXT, status TEXT NOT NULL DEFAULT 'pending',
      final INTEGER NOT NULL DEFAULT 0 CHECK(final IN (0,1)),
      error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      UNIQUE(book,start_verse,end_verse,prompt_hash,model)
    );
    CREATE TABLE IF NOT EXISTS spans (
      id INTEGER PRIMARY KEY, translation_id INTEGER NOT NULL REFERENCES translations(id) ON DELETE CASCADE,
      ordinal INTEGER NOT NULL, start_verse TEXT NOT NULL, end_verse TEXT NOT NULL,
      translated_text TEXT NOT NULL, UNIQUE(translation_id, ordinal)
    );
    CREATE TABLE IF NOT EXISTS span_verses (
      span_id INTEGER NOT NULL REFERENCES spans(id) ON DELETE CASCADE,
      book TEXT NOT NULL, chapter INTEGER NOT NULL, verse INTEGER NOT NULL,
      PRIMARY KEY(span_id, book, chapter, verse)
    );
    CREATE TABLE IF NOT EXISTS notes (
      id INTEGER PRIMARY KEY, translation_id INTEGER NOT NULL REFERENCES translations(id) ON DELETE CASCADE,
      ordinal INTEGER NOT NULL, start_verse TEXT NOT NULL, end_verse TEXT NOT NULL,
      term TEXT NOT NULL, note TEXT NOT NULL, UNIQUE(translation_id, ordinal)
    );
    CREATE TABLE IF NOT EXISTS note_verses (
      note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
      book TEXT NOT NULL, chapter INTEGER NOT NULL, verse INTEGER NOT NULL,
      PRIMARY KEY(note_id, book, chapter, verse)
    );
    CREATE INDEX IF NOT EXISTS idx_span_lookup ON span_verses(book,chapter,verse);
    CREATE INDEX IF NOT EXISTS idx_note_lookup ON note_verses(book,chapter,verse);
    ''')
    columns={row[1] for row in db.execute('PRAGMA table_info(translations)')}
    if 'index_response' not in columns:
        db.execute('ALTER TABLE translations ADD COLUMN index_response TEXT')
    if 'final' not in columns:
        db.execute('ALTER TABLE translations ADD COLUMN final INTEGER NOT NULL DEFAULT 0 CHECK(final IN (0,1))')
    db.commit()
    return db


def insert_unit(db, row, sources, model, prompt, force=False):
    ph=hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    if not force:
        final=db.execute('''SELECT id,status FROM translations WHERE book=? AND start_verse=?
            AND end_verse=? AND status='complete' AND final=1 ORDER BY id DESC LIMIT 1''',
            (row['book'],row['start'],row['end'])).fetchone()
        if final:
            db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
                WHERE book=? AND start_verse=? AND end_verse=? AND final=0
                  AND status IN ('complete','pending','translated','needs_review','translation_incomplete')''',
                ('Superseded by a final translation.',utc(),row['book'],row['start'],row['end']))
            db.commit()
            return final
    db.execute('''UPDATE translations SET status='superseded',error=?,updated_at=?
        WHERE book=? AND start_verse=? AND end_verse=? AND status='complete' AND final=0
          AND (prompt_hash<>? OR model<>?)''',
        ('Superseded because the translation prompt or model changed.',utc(),
         row['book'],row['start'],row['end'],ph,model))
    db.commit()
    obj=db.execute('''SELECT id,status FROM translations WHERE book=? AND start_verse=? AND end_verse=? AND prompt_hash=? AND model=?''',
                   (row['book'],row['start'],row['end'],ph,model)).fetchone()
    if obj:
        if force:
            db.execute('UPDATE translations SET status=?,raw_translation=NULL,translation_response_id=NULL,structure_response_id=NULL,index_response=NULL,error=NULL,updated_at=? WHERE id=?',('pending',utc(),obj[0]))
            db.execute('DELETE FROM spans WHERE translation_id=?',(obj[0],))
            db.execute('DELETE FROM notes WHERE translation_id=?',(obj[0],))
            db.commit()
            return obj[0],'pending'
        return obj
    cur=db.execute('''INSERT INTO translations(book,start_verse,end_verse,reference,source_unit,csv_metadata,sources,model,prompt,prompt_hash,status,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                   (row['book'],row['start'],row['end'],row['reference'],row['source_unit'],row['csv_metadata'],sources,model,prompt,ph,'pending',utc(),utc()))
    db.commit()
    return cur.lastrowid,'pending'


def schema():
    seg={'type':'object','additionalProperties':False,'required':['start_verse','end_verse','text'],
         'properties':{'start_verse':{'type':'string'},'end_verse':{'type':'string'},'text':{'type':'string'}}}
    note={'type':'object','additionalProperties':False,'required':['start_verse','end_verse','term','note'],
          'properties':{'start_verse':{'type':'string'},'end_verse':{'type':'string'},'term':{'type':'string'},'note':{'type':'string'}}}
    return {'type':'object','additionalProperties':False,'required':['segments','notes'],
            'properties':{'segments':{'type':'array','items':seg},'notes':{'type':'array','items':note}}}


def index_prompt(row, raw):
    if row['book'] in LITERARY_SOURCES:
        source_unit=('paragraph' if row['book'] in CIVIC_SOURCE_LANGUAGES else
                     'line')
        address_rule=(
            'Use chapter:verse addresses. For Locke, use the treatise chapter number as chapter and Locke’s original numbered section as verse. For Rousseau, use the original chapter number and the paragraph number within that chapter. For the Declaration and RI Charter, use chapter 1 and the paragraph number. For RI Constitution, use the article number as chapter and its section number as verse; an unnumbered article uses verse 1. For the Articles of Confederation, use the original Article number as chapter and the paragraph number within that Article as verse. For the Constitution, use the original Article number as chapter and the original Section number as verse. For the Preamble, use 1:1. For Amendments, use the amendment number as chapter and the original Section number as verse; an amendment without numbered sections uses verse 1.'
            if row['book'] in CIVIC_SOURCE_LANGUAGES else
            f'For each paragraph, estimate only its starting source {source_unit} in chapter:verse form (exactly two numbers, for example 1:25).')
        return f'''Index this existing literary translation for a database; do not translate or rewrite it.
Work and source range: {row['reference']} ({row['start']} to {row['end']}).
Return one ordered segment for each paragraph of translated prose, plus the explanatory notes. Preserve the original translation text, punctuation, paragraph breaks, and dialogue exactly.
{address_rule} Set start_verse and end_verse to that same estimated address. Do not split a translated paragraph between source paragraphs or force adjacent paragraphs to cover every source paragraph. Estimates may repeat when paragraph boundaries do not clearly correspond; otherwise keep them in paragraph order. Notes may use one estimated source address in the same format.
Notes must come only from the response. If a note's location is unclear, use the translation unit's starting source address.

ORIGINAL RESPONSE:
{raw}'''
    return f'''You are indexing an existing translation for a database, not retranslating it.
Bible passage: {row['reference']} (from {row['start']} to {row['end']}).
Return chronological segments of the translated prose and separate explanatory notes.
Anchor every segment and note to the most precise valid verse address(es) in chapter:verse form.
Addresses must contain exactly chapter:verse and must not include a book number. For example, in 1 Samuel 3:2 use 3:2, never 1:3:2.
Use the chapter number shown in the passage range. For example, in 2 Samuel 21:1–14 use 21:1 through 21:14, never 1:1 through 1:14.
Even if the raw translation labels verses without chapter numbers, include the chapter from the passage range in every indexed address.
Prefer identifying the text for each verse with that individual verse number instead of assigning a broad range to several verses. Split at verse boundaries wherever the existing translation text permits a reasonable split, even when the sentence continues across the boundary. Use a multi-verse range only when the text cannot reasonably be assigned at a verse boundary or the raw response itself marks a verse range.
Keep the original wording intact and in order. Adjacent sentences or phrases may have overlapping verse ranges when they genuinely share verses; do not use an overlapping or blanket range just because the prose is continuous.
Do not add, reinterpret, or rewrite content. Preserve the original translation wording.
After adjacent overlapping sentence ranges are combined, the segments must cover all verses in order without gaps.
A verse span can be single or multiple verses, but do not invent missing text or skip passages.
For Numbers, source verse 25:19 (“after the plague”) is rendered at the beginning of displayed verse 26:1. When the text is labeled 26:1, count source verse 25:19 as covered there; do not duplicate or invent wording.
Notes are only the source response's notes; if there are none, return [].
If source material does not clearly identify a note's verse, attach it to the complete translation unit.

ORIGINAL RESPONSE:
{raw}'''


def verse_range(start,end,source_verses=None,book=None,include_aliases=False):
    """Enumerate verses only inside a chapter; across chapters cannot infer verse counts.

    Cross-chapter spans indexed at endpoints and retained at span level; the application
    can resolve coverage through unit bounds. Avoid inventing chapter lengths.
    """
    a,b=parse_verse(start),parse_verse(end)
    if a>b:raise ValueError(f'Backward span {start}–{end}')
    if source_verses is not None:
        refs={ref for ref in source_verses if a<=ref<=b}
        if include_aliases:
            for source,target in SOURCE_VERSE_ALIASES.get(book,{}).items():
                if target in refs:refs.add(source)
        return sorted(refs)
    if a[0]==b[0]: return [(a[0],v) for v in range(a[1],b[1]+1)]
    return [(a[0],a[1]),(b[0],b[1])]


def validate_structure(data,row,source_verses=None):
    normalize_index_addresses(data,row)
    literary=row['book'] in LITERARY_SOURCES
    if not literary:
        coalesce_overlapping_segments(data)
    if not isinstance(data,dict) or not isinstance(data.get('segments'),list) or not isinstance(data.get('notes'),list):
        raise ValueError('Invalid structured response')
    minref,maxref=parse_verse(row['start']),parse_verse(row['end'])
    available=sorted(source_verses) if source_verses is not None else None
    if available is not None:
        expected=[ref for ref in available if minref<=ref<=maxref]
        if not expected or expected[0]!=minref or expected[-1]!=maxref:
            raise ValueError('Translation unit endpoints do not match source verses')
    else:
        expected=None
    segments=data['segments']
    if not segments:raise ValueError('No translated segments')
    prev=None;previous_segment=None
    for ordinal,seg in enumerate(segments,1):
        start,end=parse_verse(seg['start_verse']),parse_verse(seg['end_verse'])
        if not (minref<=start<=end<=maxref):raise ValueError('Segment outside unit')
        if literary and start!=end:
            raise ValueError('Literary paragraph addresses must be estimated starting lines, not ranges')
        if prev is not None and (start<prev if literary else start<=prev):
            prior_start=parse_verse(previous_segment['start_verse'])
            relation='out of order' if start<prior_start else 'overlapping'
            current=f'{start[0]}:{start[1]}–{end[0]}:{end[1]}'
            prior_end=previous_segment['end_verse']
            prior=f'{previous_segment["start_verse"]}–{prior_end}'
            raise ValueError(f'{relation.capitalize()} indexed segments: segment {ordinal-1} '
                             f'{prior} and segment {ordinal} {current}')
        if not isinstance(seg['text'],str) or not seg['text'].strip():raise ValueError('Empty translated segment')
        prev=end;previous_segment=seg
    if not literary and available is None and (parse_verse(segments[0]['start_verse'])!=minref or prev!=maxref):
        raise ValueError('Segments do not cover first and last verse')
    # Same-chapter passages can be checked exhaustively. Cross-chapter passages
    # remain provisional without canonical book chapter lengths.
    if available is not None and not literary:
        covered=[]
        for s in segments:
            a,b=parse_verse(s['start_verse']),parse_verse(s['end_verse'])
            segment_verses=[ref for ref in available if a<=ref<=b]
            if not segment_verses:raise ValueError('Segment does not cover a source verse')
            segment_coverage=set(segment_verses)
            for source,target in SOURCE_VERSE_ALIASES.get(row['book'],{}).items():
                if target in segment_coverage and source not in covered and source not in segment_coverage:
                    segment_coverage.add(source)
            covered.extend(sorted(segment_coverage))
        if covered!=expected:raise ValueError('Verse indexing contains a gap or overlap')
    elif not literary and minref[0]==maxref[0]:
        expect=list(range(minref[1],maxref[1]+1))
        covered=[]
        for s in segments:
            a,b=parse_verse(s['start_verse']),parse_verse(s['end_verse'])
            if a[0]!=minref[0] or b[0]!=maxref[0]:raise ValueError('Segment outside chapter')
            covered.extend(range(a[1],b[1]+1))
        if covered!=expect:raise ValueError('Verse indexing contains a gap or overlap')
    for note in data['notes']:
        # The index model occasionally puts a complete note in `term` and
        # leaves `note` blank. Recover that sentence-like content as the note
        # body instead of rejecting the entire translation unit.
        if (isinstance(note,dict) and isinstance(note.get('term'),str)
                and isinstance(note.get('note'),str) and not note['note'].strip()
                and len(note['term'].split())>=5):
            note['note']=note['term'].strip()
            note['term']=''
        a,b=parse_verse(note['start_verse']),parse_verse(note['end_verse'])
        if not (minref<=a<=b<=maxref):raise ValueError('Note outside unit')
        if not isinstance(note['note'],str) or not note['note'].strip():raise ValueError('Empty note')
        if not isinstance(note['term'],str):raise ValueError('Invalid note term')


def normalize_index_addresses(data,row):
    """Correct common book-prefix and chapter-number mistakes in model addresses."""
    if not isinstance(data,dict):return
    book_number=re.match(r'^([1-3])',row.get('book',''))
    address=re.compile(r'^(\d+):(\d+):(\d+)$')
    collections=[data.get('segments',[]),data.get('notes',[])]
    if book_number:
        for collection in collections:
            if not isinstance(collection,list):continue
            for item in collection:
                if not isinstance(item,dict):continue
                for key in ('start_verse','end_verse'):
                    value=item.get(key)
                    if not isinstance(value,str):continue
                    match=address.fullmatch(value)
                    if match and match.group(1)==book_number.group(1):
                        item[key]=f'{match.group(2)}:{match.group(3)}'
    start,end=parse_verse(row['start']),parse_verse(row['end'])
    if start[0]==end[0]:
        for collection in collections:
            if not isinstance(collection,list):continue
            for item in collection:
                if not isinstance(item,dict):continue
                for key in ('start_verse','end_verse'):
                    value=item.get(key)
                    if isinstance(value,str) and re.fullmatch(r'\d+',value):
                        verse_number=int(value)
                        if start[1]<=verse_number<=end[1]:
                            item[key]=f'{start[0]}:{verse_number}'
    if start[0]==end[0]:
        addresses=[]
        for collection in collections:
            if not isinstance(collection,list):continue
            for item in collection:
                if not isinstance(item,dict):continue
                for key in ('start_verse','end_verse'):
                    value=item.get(key)
                    if isinstance(value,str) and VERSE_RE.fullmatch(value):
                        addresses.append((item,key,parse_verse(value)))
        wrong_chapters={ref[0] for _,_,ref in addresses}
        if (addresses and len(wrong_chapters)==1 and start[0] not in wrong_chapters
                and all(start[1]<=ref[1]<=end[1] for _,_,ref in addresses)):
            for item,key,ref in addresses:
                item[key]=f'{start[0]}:{ref[1]}'


def coalesce_overlapping_segments(data):
    """Join contiguous text groups whose verse ranges overlap anywhere in the group."""
    if not isinstance(data,dict) or not isinstance(data.get('segments'),list):return
    merged=[]
    for segment in data['segments']:
        if not (isinstance(segment,dict) and isinstance(segment.get('text'),str)):
            merged.append(segment);continue
        try:start,end=parse_verse(segment['start_verse']),parse_verse(segment['end_verse'])
        except (KeyError,TypeError,ValueError):
            merged.append(segment);continue
        overlapping=[]
        for index,prior in enumerate(merged):
            try:prior_start,prior_end=parse_verse(prior['start_verse']),parse_verse(prior['end_verse'])
            except (KeyError,TypeError,ValueError):continue
            if prior_start<=end and start<=prior_end:overlapping.append(index)
        if not overlapping:
            merged.append(segment);continue
        first=min(overlapping)
        group=merged[first:]+[segment]
        group_starts=[parse_verse(item['start_verse']) for item in group]
        group_ends=[parse_verse(item['end_verse']) for item in group]
        text=''
        for item in group:
            part=item['text']
            joiner='' if not text or not part or text[-1].isspace() or part[0].isspace() else ' '
            text+=joiner+part
        low=min(group_starts);high=max(group_ends)
        merged[first:]=[{'start_verse':f'{low[0]}:{low[1]}',
                         'end_verse':f'{high[0]}:{high[1]}','text':text}]
    data['segments']=merged


def store_structure(db, tid, row, data, response_id,source_verses=None,preserve_notes=False):
    validate_structure(data,row,source_verses)
    with db:
        db.execute('DELETE FROM spans WHERE translation_id=?',(tid,))
        if not preserve_notes:db.execute('DELETE FROM notes WHERE translation_id=?',(tid,))
        for i,seg in enumerate(data['segments'],1):
            cur=db.execute('INSERT INTO spans(translation_id,ordinal,start_verse,end_verse,translated_text) VALUES (?,?,?,?,?)',
                           (tid,i,seg['start_verse'],seg['end_verse'],seg['text']))
            for chapter,verse in verse_range(seg['start_verse'],seg['end_verse'],source_verses,
                                              row['book'],include_aliases=True):
                db.execute('INSERT INTO span_verses VALUES (?,?,?,?)',(cur.lastrowid,row['book'],chapter,verse))
        for i,note in enumerate(data['notes'],1):
            if preserve_notes:
                cur=db.execute('SELECT id FROM notes WHERE translation_id=? AND ordinal=?',(tid,i)).fetchone()
                if not cur:continue
                note_id=cur[0]
                db.execute('DELETE FROM note_verses WHERE note_id=?',(note_id,))
                db.execute('UPDATE notes SET start_verse=?,end_verse=? WHERE id=?',
                           (note['start_verse'],note['end_verse'],note_id))
            else:
                cur=db.execute('INSERT INTO notes(translation_id,ordinal,start_verse,end_verse,term,note) VALUES (?,?,?,?,?,?)',
                               (tid,i,note['start_verse'],note['end_verse'],note['term'],note['note']))
                note_id=cur.lastrowid
            for chapter,verse in verse_range(note['start_verse'],note['end_verse'],source_verses):
                db.execute('INSERT INTO note_verses VALUES (?,?,?,?)',(note_id,row['book'],chapter,verse))
        db.execute('UPDATE translations SET status=?,structure_response_id=?,error=NULL,updated_at=? WHERE id=?',
                   ('complete',response_id,utc(),tid))
        db.execute('UPDATE translations SET index_response=? WHERE id=?',
                   (json.dumps(data,ensure_ascii=False,indent=2),tid))


def run(args):
    rows=parse_csv(args.csv,args.book)
    # Validate the complete input BEFORE applying a limit of whole units.
    if args.limit is not None and args.limit < 1:
        raise ValueError('--limit must be a positive count of complete units')
    if args.limit is not None: rows=rows[:args.limit]
    print(f'{len(rows)} complete translation units selected from {args.csv}')
    corpora={}
    rp_corpora={}
    jobs=[]
    for row in rows:
        sources=sources_for(row['book'],args.sources)
        if row['book'] not in corpora:
            corpora[row['book']]=original_text_for_book(row['book'],args.primary_tsv) if not args.dry_run else (None,'dry-run')
        if args.dry_run:
            original='[Original-language text fetched and attached during a real run]'
        else:
            corpus,source_name=corpora[row['book']]
            contains_aramaic,entirely_aramaic=aramaic_coverage_for_unit(row)
            if entirely_aramaic:source_name='Open Scriptures source edition (Biblical Aramaic text)'
            elif contains_aramaic:source_name='Open Scriptures source edition (Hebrew and Biblical Aramaic text)'
            original=text_for_unit(row,corpus,source_name)
        if row['book'] in NT and not args.primary_tsv and not args.dry_run:
            if row['book'] not in rp_corpora:
                rp_corpora[row['book']]=rp_for_book(row['book'],args.rp_file)
            original += '\n\nSECOND GREEK TEXTUAL WITNESS — Robinson–Pierpont (for comparison of readings):\n'+\
                '\n'.join(f'{ch}:{v} {rp_corpora[row["book"]].get((ch,v),"[verse absent]")}'
                          for ch,v in sorted(k for k in corpora[row['book']][0] if
                                             parse_verse(row['start'])<=k<=parse_verse(row['end'])))
        # Never build a prompt from an arbitrary verse, an indexing span, or a truncated unit.
        assert row['reference'] == full_unit_reference(row)
        if row['book']=='Amendments':
            prompt=AMENDMENT_TRANSLATION_TEMPLATE.format(reference=full_unit_reference(row),
                    work=LITERARY_WORK_NAMES[row['book']],language=CIVIC_SOURCE_LANGUAGES[row['book']])+'\n\n'+original
        elif row['book'] in CIVIC_SOURCE_LANGUAGES:
            prompt=CIVIC_TRANSLATION_TEMPLATE.format(reference=full_unit_reference(row),
                    work=LITERARY_WORK_NAMES[row['book']],language=CIVIC_SOURCE_LANGUAGES[row['book']])+'\n\n'+original
        elif row['book'] in LITERARY_SOURCES:
            prompt=LITERARY_TRANSLATION_TEMPLATE.format(reference=full_unit_reference(row),
                                                        work=LITERARY_WORK_NAMES.get(row['book'],row['book']),
                                                        sources=sources)+'\n\n'+original
        else:
            divine_name_rules=divine_name_rules_for_unit(row)
            prompt=TEMPLATE.format(reference=full_unit_reference(row),sources=sources,
                                   divine_name_rules=divine_name_rules)+'\n\n'+original
        jobs.append((row,sources,prompt))
    if not args.dry_run:
        for book, (corpus, _) in corpora.items():
            validate_unit_coverage([row for row in rows if row['book'] == book], corpus,
                                   allow_gaps=args.allow_gaps)
    if args.dry_run:
        for row,sources,prompt in jobs:
            print(f'\n=== {row["reference"]} ===\n{prompt}\n')
        print('Dry run: no model requests and no database writes.')
        return
    if not args.chatgpt_profile:raise ValueError('--chatgpt-profile is required')
    plan_client=ChatGPTPlan(args.chatgpt_profile)
    available=plan_client.models()
    if not available:raise RuntimeError('No ChatGPT model is available for this account.')
    plan_model='gpt-6.1-terra'
    if plan_model not in available:
        raise RuntimeError(
            'Raw translations require gpt-6.1-terra, but that model is not available '
            'for this ChatGPT account. No fallback model will be used.')
    if args.index_model and args.index_model not in available:
        raise RuntimeError(f'Indexing model {args.index_model!r} is not available for this ChatGPT account.')
    db=db_open(args.db)
    try:
        stored_model=f'chatgpt-plan/{plan_model}'
        queued=[]
        if args.reindex_id is not None:
            if len(jobs)!=1:raise ValueError('--reindex-id requires exactly one translation unit')
            row=jobs[0][0]
            stored=db.execute('SELECT book,start_verse,end_verse,raw_translation,status FROM translations WHERE id=?',
                              (args.reindex_id,)).fetchone()
            if (not stored or (stored[0],stored[1],stored[2])!=(row['book'],row['start'],row['end'])
                    or not stored[3] or stored[4]=='translation_incomplete'):
                raise ValueError('The selected stored translation does not match this unit or has no raw text.')
            with db:
                db.execute('DELETE FROM spans WHERE translation_id=?',(args.reindex_id,))
                db.execute('UPDATE translations SET status=?,structure_response_id=NULL,index_response=NULL,error=NULL,updated_at=? WHERE id=?',
                           ('translated',utc(),args.reindex_id))
            queued=[(args.reindex_id,row,jobs[0][2])]
        else:
            for row,sources,prompt in jobs:
                tid,status=insert_unit(db,row,sources,stored_model,prompt,force=args.force)
                if status=='complete':
                    print(f'[skip] {row["reference"]} already complete')
                else: queued.append((tid,row,prompt))
        if not queued:
            print('All requested units are already complete.')
            return
        print(f'Queued {len(queued)} ChatGPT plan jobs. Results saved immediately to {args.db}')
        for i,(tid,row,prompt) in enumerate(queued,1):
            ref=row['reference']
            print(f'[{i}/{len(queued)}] {ref}',flush=True)
            try:
                stored=db.execute('SELECT raw_translation,status FROM translations WHERE id=?',(tid,)).fetchone()
                existing=stored[0] if stored and stored[1]!='translation_incomplete' else None
                response_stage='translation'
                index_response_text=None
                if not existing:
                    raw=plan_client.response({'model':plan_model,'reasoning':{'effort':args.reasoning_effort},
                        'input':[{'role':'user','content':prompt}]})
                    with db:
                        updated=db.execute('UPDATE translations SET raw_translation=?,translation_response_id=?,status=?,error=NULL,updated_at=? WHERE id=?',
                                           (raw,None,'translated',utc(),tid))
                        if updated.rowcount!=1:
                            raise RuntimeError('The queued translation record was removed during this request; retry this unit.')
                    print(f'  Translation stored ({len(raw)} characters)')
                else: raw=existing
                if args.no_index:
                    print('  Index pass disabled; raw translation preserved')
                    continue
                response_stage='index'
                payload={'model':args.index_model or plan_model,
                         'reasoning':{'effort':args.index_reasoning_effort or args.reasoning_effort},
                         'input':[{'role':'user','content':index_prompt(row,raw)}],
                         'text':{'format':{'type':'json_schema','name':'translation_index','strict':True,'schema':schema()}}}
                index_response_text=plan_client.response(payload)
                data=json.loads(index_response_text);response_id=None
                if index_response_text is None:
                    index_response_text=json.dumps(data,ensure_ascii=False,indent=2)
                with db:
                    db.execute('UPDATE translations SET index_response=? WHERE id=?',(index_response_text,tid))
                store_structure(db,tid,row,data,response_id,corpora[row['book']][0],preserve_notes=args.keep_notes)
                print(f'  Indexed {len(data["segments"])} passage spans and {len(data["notes"])} notes')
            except ResponseNotCompletedError as e:
                msg=str(e)
                with db:
                    if response_stage=='translation':
                        db.execute('''UPDATE translations SET raw_translation=?,translation_response_id=?,status=?,error=?,updated_at=? WHERE id=?''',
                                   (e.partial_text or None,e.response_id,'translation_incomplete',msg[:3000],utc(),tid))
                    else:
                        db.execute('UPDATE translations SET status=?,index_response=?,error=?,updated_at=? WHERE id=?',
                                   ('needs_review',e.partial_text, msg[:3000],utc(),tid))
                print(f'  [incomplete response] {msg}',file=sys.stderr)
                if e.partial_text:print(f'  Partial text preserved ({len(e.partial_text)} characters)')
                if args.stop_on_error:raise
            except (RuntimeError,ValueError,KeyError,json.JSONDecodeError) as e:
                msg=str(e)
                with db:
                    db.execute('UPDATE translations SET status=?,index_response=COALESCE(?,index_response),error=?,updated_at=? WHERE id=?',
                               ('needs_review',index_response_text,msg[:3000],utc(),tid))
                print(f'  [needs review] {msg}',file=sys.stderr)
                if args.stop_on_error:raise
            if args.delay:time.sleep(args.delay)
        with db:
            cleanup_incomplete_for_completed_units(db)
        status=dict(db.execute('SELECT status,COUNT(*) FROM translations GROUP BY status').fetchall())
        print(f'Finished. Database: {args.db}. Status counts: {status}')
        incomplete=db.execute('''SELECT id,book,reference,status,error FROM translations
            WHERE status IN ('needs_review','pending','translation_incomplete') ORDER BY book,start_verse,end_verse,id''').fetchall()
        if incomplete:
            print('Units needing attention:')
            for tid,book,reference,state,error in incomplete:
                detail=f' — {error}' if error else ''
                print(f'  [{state}] {reference} (record {tid}){detail}')
    finally:
        db.close()


def lookup(args):
    db=db_open(args.db)
    chapter,verse=parse_verse(args.verse)
    matches=db.execute('''SELECT DISTINCT t.id,t.reference,t.raw_translation,t.status
      FROM translations t LEFT JOIN span_verses sv ON sv.span_id IN
      (SELECT id FROM spans WHERE translation_id=t.id)
      WHERE t.book=? AND ((sv.chapter=? AND sv.verse=?) OR
      ((CAST(substr(t.start_verse,1,instr(t.start_verse,':')-1) AS INT) < ? OR
        (CAST(substr(t.start_verse,1,instr(t.start_verse,':')-1) AS INT) = ? AND CAST(substr(t.start_verse,instr(t.start_verse,':')+1) AS INT) <= ?))
       AND (CAST(substr(t.end_verse,1,instr(t.end_verse,':')-1) AS INT) > ? OR
        (CAST(substr(t.end_verse,1,instr(t.end_verse,':')-1) AS INT) = ? AND CAST(substr(t.end_verse,instr(t.end_verse,':')+1) AS INT) >= ?))))
      ORDER BY t.id''',(args.book,chapter,verse,chapter,chapter,verse,chapter,chapter,verse)).fetchall()
    if not matches:
        print('No translation covers that reference')
        return
    for tid,reference,raw,status in matches:
        print(f'\n=== {reference} [{status}] ===')
        spans=db.execute('''SELECT s.start_verse,s.end_verse,s.translated_text FROM spans s
                          WHERE s.translation_id=? ORDER BY s.ordinal''',(tid,)).fetchall()
        # Intentionally show full unit: cross-verse sentences must remain coherent.
        if spans:
            for start,end,text in spans: print(f'[{start}-{end}] {text}')
        else: print(raw or '(no translated text)')
        for term,note in db.execute('SELECT term,note FROM notes WHERE translation_id=? ORDER BY ordinal',(tid,)):
            print(f'NOTE {term}: {note}')


def main(argv=None,raise_errors=False):
    p=argparse.ArgumentParser(description='Translate a units_*.csv into resumable verse-indexed SQLite data.')
    p.add_argument('csv',type=Path,nargs='?',help='Input units_<book>.csv')
    p.add_argument('--db',type=Path,default=Path('translations.sqlite'))
    p.add_argument('--chatgpt-profile',type=Path,
                   default=Path(__file__).resolve().parent/'scripture_app_data'/'chatgpt_profile.json',
                   help='Profile file for sign-in with ChatGPT plan')
    p.add_argument('--index-model',help='Optional different model for the verse/note indexing pass')
    p.add_argument('--reasoning-effort', choices=('minimal','low','medium','high'), default=DEFAULT_REASONING_EFFORT,
                   help=f'Reasoning effort (default: {DEFAULT_REASONING_EFFORT})')
    p.add_argument('--index-reasoning-effort',choices=('minimal','low','medium','high'),
                   help='Reasoning effort for indexing (defaults to --reasoning-effort)')
    p.add_argument('--rp-file',type=Path,help='Local Robinson-Pierpont CSV file instead of downloading')
    p.add_argument('--primary-tsv',type=Path,help='Local original-language text in a TSV with ref and text columns')
    p.add_argument('--sources',help='Explicit original-language editions for a noncanonical work')
    p.add_argument('--book',help='Override CSV book field (e.g. for a custom original-language work)')
    p.add_argument('--limit',type=int,help='Process at most this many COMPLETE input units')
    p.add_argument('--dry-run',action='store_true',help='Print translation prompts; no model requests and no DB writes')
    p.add_argument('--no-index',action='store_true',help='Only store full responses, skip verse/note indexing')
    p.add_argument('--force',action='store_true',help='Regenerate completed rows and replace old translations')
    p.add_argument('--allow-gaps',action='store_true',help='Allow intentionally sparse selected units while still checking each unit boundary')
    p.add_argument('--reindex-id',type=int,help='Re-index one stored raw translation without requesting a new translation')
    p.add_argument('--keep-notes',action='store_true',help='Keep existing note wording while refreshing note verse anchors')
    p.add_argument('--stop-on-error',action='store_true')
    p.add_argument('--delay',type=float,default=0.0,help='Delay in seconds between units')
    p.add_argument('--lookup',metavar='CHAPTER:VERSE',help='Show translations covering a verse in --db')
    args=p.parse_args(argv)
    try:
        if args.lookup:
            if not args.book:p.error('--lookup requires --book')
            return lookup(args)
        if args.csv is None:p.error('Supply an input units CSV or --lookup')
        return run(args)
    except (OSError,ValueError,RuntimeError,sqlite3.Error) as e:
        if raise_errors:raise
        p.exit(1,f'Error: {e}\n')

if __name__=='__main__':main()
