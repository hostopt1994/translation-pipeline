#!/usr/bin/env python3
"""Translate units_*.csv with the OpenAI Responses API into a resumable SQLite database.

Standard library only. API access is billed separately from ChatGPT subscriptions.
The consumer ChatGPT website must not be automated for bulk output extraction.
"""
from __future__ import annotations
import argparse
import csv
import datetime as dt
import getpass
import hashlib
import json
import os
import random
import subprocess
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from chatgpt_plan import ChatGPTPlan, ResponseNotCompletedError

DEFAULT_MODEL = "gpt-6.1-terra"
DEFAULT_REASONING_EFFORT = "low"
SYSTEM_NOTE = """Translate from original-language evidence only, adhering to the user's source restrictions. Do not claim to have consulted an edition or witness unless its text is actually available to you; if you cannot verify the specified source texts, be transparent within the result rather than fabricate textual details. Preserve the relationships of each translation unit with its surrounding literary context. Do not invent meanings or add commentary beyond the requested notes."""
TEMPLATE = """Do a new translation of {reference} into contemporary English using {sources} as textual inputs. Rely on original-language sources, not on Greek translations of Hebrew original texts or Latin or English translations of either. However, you may use interpretive materials written by native speakers of that original language. Translate each sentence as a complete and integrated act of communication, preserving its context relationship with surrounding text, but also as a sentence whose meaning can be understood by a native English speaker in isolation. Assume the reader is unfamiliar with theological ideas or linguistic concerns or meanings, so amplify all terms and concepts that are unfamiliar to this audience, even if such amplification adds phrases and substantial length to the translated text. Do not prioritize brevity, traditional vocabulary, or superficial simplicity over fullness of meaning. Before rendering the final text, do a validation pass to prevent invented or misleading meanings that the original text is not really suggesting as possible interpretations. Limit your response to the translated text; ancillary descriptions and illustrations that do not directly enhance understanding are not required. Include notes on word meanings and concepts that would not be immediately familiar to a native English-speaker."""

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
    return (f'PRIMARY ORIGINAL-LANGUAGE TEXT — {source_name}. Use this as your translation evidence; '
            f'do not use English, Latin, or Greek translations of a Hebrew composition.\n'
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


def validate_unit_coverage(rows, corpus):
    """Prove every selected row includes all source verses in its CSV bounds.

    Verify adjacent CSV unit rows touch without leaving a source-text gap.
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
        if previous_end_pos is not None and start_pos != previous_end_pos + 1:
            raise ValueError(f'{row["reference"]}: a source verse is skipped between translation units')
        previous_end_pos = end_pos


def full_unit_reference(row):
    """Single authoritative reference constructor, for the entire CSV row."""
    return fmt_ref(row['book'], row['start'], row['end'])


def sources_for(book, override=None):
    if override: return override
    if book in NT: return 'SBL Greek and Robinson-Pierpont'
    if book in OT: return 'Open Scriptures Hebrew Bible and OpenLXX'
    raise ValueError(f'Unknown book {book!r}: supply --sources explicitly for apocryphal/non-canonical books')


def api_key():
    key=os.environ.get('OPENAI_API_KEY','').strip()
    if key: return key
    if not sys.stdin.isatty():
        raise RuntimeError('Set OPENAI_API_KEY in your environment in noninteractive use')
    print('This program uses the official OpenAI API, not automated ChatGPT web sessions.')
    print('API billing is separate from a ChatGPT subscription.')
    answer=input('Open the OpenAI API sign-in and key page in your browser? [Y/n] ').strip().lower()
    if answer not in ('n','no'):
        webbrowser.open('https://platform.openai.com/api-keys')
    key=getpass.getpass('Paste your OpenAI API key (input hidden; never saved): ').strip()
    if not key: raise RuntimeError('An API key is required')
    return key


class ApiQuotaError(RuntimeError):
    """An account credit, billing, or spend restriction; retrying cannot resolve it."""


QUOTA_CODES = {
    'insufficient_quota', 'credit_balance_exhausted',
    'organization_usage_limit_exceeded', 'organization_spend_limit_exceeded',
    'project_spend_limit_exceeded', 'api_key_spend_limit_exceeded',
    'billing_hard_limit_reached',
}


def call_api(key, payload, retries=4):
    body=json.dumps(payload,ensure_ascii=False).encode('utf-8')
    req=urllib.request.Request('https://api.openai.com/v1/responses',data=body,method='POST',headers={
        'Authorization':f'Bearer {key}', 'Content-Type':'application/json', 'User-Agent':'translation-units/1.0'})
    for attempt in range(retries+1):
        try:
            with urllib.request.urlopen(req,timeout=240) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            msg=e.read(3000).decode('utf-8','replace')
            try:
                problem=json.loads(msg).get('error') or {}
                if not isinstance(problem,dict): problem={}
            except (ValueError,TypeError):
                problem={}
            code=str(problem.get('code') or '')
            kind=str(problem.get('type') or '')
            detail=str(problem.get('message') or msg)
            summary=f'API HTTP {e.code} ({code or kind or "unknown"}): {detail}'
            if e.code==429 and (code in QUOTA_CODES or kind=='insufficient_quota' or
                                any(term in detail.lower() for term in ('exceeded your current quota',
                                      'check your plan and billing', 'insufficient quota'))):
                raise ApiQuotaError(summary+'\nCheck billing and spending limits at https://platform.openai.com/settings/organization/billing/overview') from e
            if e.code not in (408,409,429,500,502,503,504) or attempt==retries:
                raise RuntimeError(summary) from e
            retry_after=e.headers.get('Retry-After','').strip()
            if retry_after.isdigit():
                delay=max(1,min(120,int(retry_after)))
            else:
                delay=min(90,2**attempt*3)+random.uniform(0,2)
            print(f'  API HTTP {e.code} ({code or kind or "rate/server limit"}): {detail[:240]}',file=sys.stderr)
            print(f'  Retrying after {delay:.1f}s ({attempt+1}/{retries})',file=sys.stderr)
            time.sleep(delay)
        except (urllib.error.URLError,TimeoutError) as e:
            if attempt==retries: raise RuntimeError(f'Network error: {e}') from e
            time.sleep(min(90,2**attempt*3)+random.uniform(0,2))
    raise AssertionError('unreachable')


def output_text(response):
    out=[]
    for item in response.get('output',[]):
        if item.get('type')=='message':
            for part in item.get('content',[]):
                if part.get('type')=='output_text':out.append(part.get('text',''))
    text='\n'.join(out).strip()
    if not text:
        raise ValueError('API response contains no text (possibly incomplete or refused)')
    return text


def utc():return dt.datetime.now(dt.timezone.utc).isoformat()


def cleanup_superseded_incomplete(db):
    """Remove unfinished attempts for units that already have a complete result."""
    db.execute('''DELETE FROM translations
        WHERE status IN ('pending','needs_review','translation_incomplete')
          AND EXISTS (
            SELECT 1 FROM translations AS completed
            WHERE completed.book=translations.book
              AND completed.start_verse=translations.start_verse
              AND completed.end_verse=translations.end_verse
              AND completed.status='complete'
          )''')


def db_open(path):
    db=sqlite3.connect(path)
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript('''
    CREATE TABLE IF NOT EXISTS translations (
      id INTEGER PRIMARY KEY,
      book TEXT NOT NULL, start_verse TEXT NOT NULL, end_verse TEXT NOT NULL,
      reference TEXT NOT NULL, source_unit TEXT, csv_metadata TEXT NOT NULL,
      sources TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL, prompt_hash TEXT NOT NULL,
      raw_translation TEXT, translation_response_id TEXT,
      structure_response_id TEXT, index_response TEXT, status TEXT NOT NULL DEFAULT 'pending',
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
    cleanup_superseded_incomplete(db)
    db.commit()
    return db


def insert_unit(db, row, sources, model, prompt, force=False):
    ph=hashlib.sha256(prompt.encode('utf-8')).hexdigest()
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


def codex_translation_schema():
    index = schema()
    return {'type':'object','additionalProperties':False,
            'required':['translation','segments','notes'],
            'properties':{'translation':{'type':'string'},**index['properties']}}


def codex_exec(prompt, output_schema, model=None, reasoning_effort='low'):
    """Run one bounded Codex task using the user's existing Codex CLI login."""
    with tempfile.TemporaryDirectory(prefix='translation-units-codex-') as temp:
        tempdir=Path(temp)
        schema_path=tempdir/'schema.json'
        output_path=tempdir/'response.json'
        schema_path.write_text(json.dumps(output_schema),encoding='utf-8')
        command=['codex','exec','--ephemeral','--skip-git-repo-check','--no-subagents',
                 '--sandbox','read-only','--output-schema',str(schema_path),
                 '--output-last-message',str(output_path)]
        if model: command.extend(['--model',model])
        command.extend(['-c',f'model_reasoning_effort={reasoning_effort}','-'])
        try:
            result=subprocess.run(command,input=prompt,text=True,capture_output=True,
                                  timeout=600,cwd=Path(__file__).resolve().parent,check=False)
        except FileNotFoundError as e:
            raise RuntimeError('Codex CLI was not found. Install it and sign in with your ChatGPT account before retrying.') from e
        except subprocess.TimeoutExpired as e:
            raise RuntimeError('Codex CLI timed out before completing this unit.') from e
        if result.returncode:
            detail=(result.stderr or result.stdout).strip()
            raise RuntimeError(f'Codex CLI exited with status {result.returncode}' +
                               (f': {detail[-2500:]}' if detail else ''))
        if not output_path.is_file():
            raise RuntimeError('Codex CLI completed without writing its final response.')
        return output_path.read_text(encoding='utf-8').strip()


def codex_translation_prompt(row, prompt):
    return f'''{SYSTEM_NOTE}

Use only the complete translation instruction and original-language evidence below. Do not inspect files, use tools, or run commands.

Translate the requested complete unit and return a JSON object matching the supplied schema. The translation field must contain the full translation, including its explanatory notes. Segments must reproduce the translation field exactly, in order, without adding, omitting, or rewriting words; split at sentence boundaries where possible and anchor each complete sentence to the most precise verse range. Adjacent sentences may use overlapping verse ranges when both belong to the same verses; keep sentences in text order and let the application combine those ranges. Segments must cover the entire unit without gaps or out-of-order text. Put each explanatory note in notes and anchor it to the most precise verse range; use an empty array if there are no notes.

TRANSLATION INSTRUCTION AND SOURCE EVIDENCE:
{prompt}'''


def parse_codex_json(raw):
    try:
        data=json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f'Codex returned invalid JSON: {e}') from e
    if not isinstance(data,dict):raise ValueError('Codex returned a non-object response')
    return data


def index_prompt(row, raw):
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
        if prev is not None and start<=prev:
            prior_start=parse_verse(previous_segment['start_verse'])
            relation='out of order' if start<prior_start else 'overlapping'
            current=f'{start[0]}:{start[1]}–{end[0]}:{end[1]}'
            prior_end=previous_segment['end_verse']
            prior=f'{previous_segment["start_verse"]}–{prior_end}'
            raise ValueError(f'{relation.capitalize()} indexed segments: segment {ordinal-1} '
                             f'{prior} and segment {ordinal} {current}')
        if not isinstance(seg['text'],str) or not seg['text'].strip():raise ValueError('Empty translated segment')
        prev=end;previous_segment=seg
    if available is None and (parse_verse(segments[0]['start_verse'])!=minref or prev!=maxref):
        raise ValueError('Segments do not cover first and last verse')
    # Same-chapter passages can be checked exhaustively. Cross-chapter passages
    # remain provisional without canonical book chapter lengths.
    if available is not None:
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
    elif minref[0]==maxref[0]:
        expect=list(range(minref[1],maxref[1]+1))
        covered=[]
        for s in segments:
            a,b=parse_verse(s['start_verse']),parse_verse(s['end_verse'])
            if a[0]!=minref[0] or b[0]!=maxref[0]:raise ValueError('Segment outside chapter')
            covered.extend(range(a[1],b[1]+1))
        if covered!=expect:raise ValueError('Verse indexing contains a gap or overlap')
    for note in data['notes']:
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
    if start[0]==end[0] and start[0]!=1:
        addresses=[]
        for collection in collections:
            if not isinstance(collection,list):continue
            for item in collection:
                if not isinstance(item,dict):continue
                for key in ('start_verse','end_verse'):
                    value=item.get(key)
                    if isinstance(value,str) and VERSE_RE.fullmatch(value):
                        addresses.append((item,key,parse_verse(value)))
        if (addresses and all(ref[0]==1 and start[1]<=ref[1]<=end[1]
                              for _,_,ref in addresses)):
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
        cleanup_superseded_incomplete(db)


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
        original = ('[Original-language text fetched and attached during a real run]' if args.dry_run
                    else text_for_unit(row,*corpora[row['book']]))
        if row['book'] in NT and not args.primary_tsv and not args.dry_run:
            if row['book'] not in rp_corpora:
                rp_corpora[row['book']]=rp_for_book(row['book'],args.rp_file)
            original += '\n\nSECOND GREEK TEXTUAL WITNESS — Robinson–Pierpont (for comparison of readings):\n'+\
                '\n'.join(f'{ch}:{v} {rp_corpora[row["book"]].get((ch,v),"[verse absent]")}'
                          for ch,v in sorted(k for k in corpora[row['book']][0] if
                                             parse_verse(row['start'])<=k<=parse_verse(row['end'])))
        # Never build a prompt from an arbitrary verse, an indexing span, or a truncated unit.
        assert row['reference'] == full_unit_reference(row)
        prompt=TEMPLATE.format(reference=full_unit_reference(row),sources=sources)+'\n\n'+original
        jobs.append((row,sources,prompt))
    if not args.dry_run:
        for book, (corpus, _) in corpora.items():
            validate_unit_coverage([row for row in rows if row['book'] == book], corpus)
    if args.dry_run:
        for row,sources,prompt in jobs:
            print(f'\n=== {row["reference"]} ===\n{prompt}\n')
        print('Dry run: no API requests and no database writes.')
        return
    plan_client=None; plan_model=None
    if args.backend=='chatgpt-plan':
        if not args.chatgpt_profile:raise ValueError('--chatgpt-profile is required for the ChatGPT plan backend')
        plan_client=ChatGPTPlan(args.chatgpt_profile)
        available=plan_client.models()
        if not available:raise RuntimeError('No ChatGPT model is available for this account.')
        plan_model=available[0]
        if args.index_model and args.index_model not in available:
            raise RuntimeError(f'Indexing model {args.index_model!r} is not available for this ChatGPT account.')
    db=db_open(args.db)
    stored_model=(f'codex/{args.codex_model or "default"}' if args.backend=='codex' else
                  f'chatgpt-plan/{plan_model}' if args.backend=='chatgpt-plan' else args.model)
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
    key=api_key() if args.backend=='api' else None
    provider='Codex CLI' if args.backend=='codex' else 'ChatGPT plan' if args.backend=='chatgpt-plan' else 'OpenAI API'
    print(f'Queued {len(queued)} {provider} jobs. Results saved immediately to {args.db}')
    for i,(tid,row,prompt) in enumerate(queued,1):
        ref=row['reference']
        print(f'[{i}/{len(queued)}] {ref}',flush=True)
        try:
            stored=db.execute('SELECT raw_translation,status FROM translations WHERE id=?',(tid,)).fetchone()
            existing=stored[0] if stored and stored[1]!='translation_incomplete' else None
            response_stage='translation'
            structure=None
            index_response_text=None
            if not existing:
                if args.backend=='codex':
                    response=parse_codex_json(codex_exec(
                        codex_translation_prompt(row,prompt),codex_translation_schema(),
                        model=args.codex_model,reasoning_effort=args.reasoning_effort))
                    raw=response.get('translation','').strip()
                    if not raw:raise ValueError('Codex returned an empty translation')
                    structure={'segments':response.get('segments'),'notes':response.get('notes')}
                elif args.backend=='chatgpt-plan':
                    raw=plan_client.response({'model':plan_model,'reasoning':{'effort':args.reasoning_effort},
                        'input':[{'role':'user','content':prompt}]})
                    structure=None
                else:
                    response=call_api(key,{'model':args.model,'reasoning':{'effort':args.reasoning_effort},'instructions':SYSTEM_NOTE,'input':prompt,'store':False})
                    raw=output_text(response)
                    structure=None
                with db:
                    db.execute('UPDATE translations SET raw_translation=?,translation_response_id=?,status=?,error=NULL,updated_at=? WHERE id=?',
                               (raw,response.get('id') if args.backend=='api' else None,'translated',utc(),tid))
                print(f'  Translation stored ({len(raw)} characters)')
            else: raw=existing
            if args.no_index:
                print('  Index pass disabled; raw translation preserved')
                continue
            response_stage='index'
            if args.backend=='codex':
                if structure is None:
                    index_response_text=codex_exec(
                        index_prompt(row,raw),schema(),model=args.index_model or args.codex_model,
                        reasoning_effort=args.index_reasoning_effort or args.reasoning_effort)
                    structure=parse_codex_json(index_response_text)
                data=structure
                validate_structure(data,row,corpora[row['book']][0])
                if compact(' '.join(s.get('text','') for s in data['segments']))!=compact(raw):
                    raise ValueError('Codex segments do not reproduce the complete translation text')
                response_id=None
            elif args.backend=='chatgpt-plan':
                payload={'model':args.index_model or plan_model,
                         'reasoning':{'effort':args.index_reasoning_effort or args.reasoning_effort},
                         'input':[{'role':'user','content':index_prompt(row,raw)}],
                         'text':{'format':{'type':'json_schema','name':'translation_index','strict':True,'schema':schema()}}}
                index_response_text=plan_client.response(payload)
                data=json.loads(index_response_text);response_id=None
            else:
                resp=call_api(key,{'model':args.index_model or args.model,
                                   'reasoning':{'effort':args.index_reasoning_effort or args.reasoning_effort},'input':index_prompt(row,raw),
                                   'store':False,'text':{'format':{'type':'json_schema','name':'translation_index','strict':True,'schema':schema()}}})
                index_response_text=output_text(resp)
                data=json.loads(index_response_text)
                response_id=resp.get('id')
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
        except ApiQuotaError as e:
            # Preserve any already-translated text and all queued units for resumption.
            with db:
                db.execute('UPDATE translations SET error=?,updated_at=? WHERE id=?',
                           (str(e)[:3000],utc(),tid))
            print(f'  [quota / billing limit] {e}',file=sys.stderr)
            print('Stopping now: repeated retries will not resolve a billing or quota limit.',file=sys.stderr)
            break
        except (RuntimeError,ValueError,KeyError,json.JSONDecodeError) as e:
            msg=str(e)
            with db:
                db.execute('UPDATE translations SET status=?,index_response=COALESCE(?,index_response),error=?,updated_at=? WHERE id=?',
                           ('needs_review',index_response_text,msg[:3000],utc(),tid))
            print(f'  [needs review] {msg}',file=sys.stderr)
            if args.stop_on_error:raise
        if args.delay:time.sleep(args.delay)
    status=dict(db.execute('SELECT status,COUNT(*) FROM translations GROUP BY status').fetchall())
    print(f'Finished. Database: {args.db}. Status counts: {status}')
    incomplete=db.execute('''SELECT id,book,reference,status,error FROM translations
        WHERE status IN ('needs_review','pending','translation_incomplete') ORDER BY book,start_verse,end_verse,id''').fetchall()
    if incomplete:
        print('Units needing attention:')
        for tid,book,reference,state,error in incomplete:
            detail=f' — {error}' if error else ''
            print(f'  [{state}] {reference} (record {tid}){detail}')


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
    p.add_argument('--backend',choices=('codex','api','chatgpt-plan'),default='codex',help='Model access method (default: codex)')
    p.add_argument('--chatgpt-profile',type=Path,help='Profile file for sign-in with ChatGPT plan')
    p.add_argument('--codex-model',help='Optional model override for the Codex CLI backend (uses your CLI default if omitted)')
    p.add_argument('--model',default=DEFAULT_MODEL,help=f'OpenAI API model when --backend api (default: {DEFAULT_MODEL})')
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
    p.add_argument('--dry-run',action='store_true',help='Print translation prompts; no API calls and no DB writes')
    p.add_argument('--no-index',action='store_true',help='Only store full responses, skip verse/note indexing')
    p.add_argument('--force',action='store_true',help='Regenerate completed rows and replace old translations')
    p.add_argument('--reindex-id',type=int,help='Re-index one stored raw translation without requesting a new translation')
    p.add_argument('--keep-notes',action='store_true',help='Keep existing note wording while refreshing note verse anchors')
    p.add_argument('--stop-on-error',action='store_true')
    p.add_argument('--delay',type=float,default=0.0,help='Delay in seconds between units')
    p.add_argument('--lookup',metavar='CHAPTER:VERSE',help='Show translations covering a verse in --db')
    args=p.parse_args(argv)
    if args.backend=='api' and args.codex_model:
        p.error('--codex-model can only be used with --backend codex')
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
