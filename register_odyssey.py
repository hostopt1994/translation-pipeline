#!/usr/bin/env python3
"""Register locally prepared Odyssey source text and translation units."""
import csv
import sqlite3
from pathlib import Path

import translate_units as translator
import translation_units as segmenter

ROOT=Path(__file__).resolve().parent
SOURCE=ROOT/'odyssey'/'odyssey-greek.tsv'
UNITS=ROOT/'odyssey'/'units_Odyssey.csv'
DB=ROOT/'translations.sqlite'

def main():
    corpus=segmenter.parse_tsv(SOURCE)
    rows=translator.parse_csv(UNITS)
    if any(row['book']!='Odyssey' for row in rows):
        raise ValueError('The units file contains a different work.')
    translator.validate_unit_coverage(rows,corpus)
    if (translator.parse_verse(rows[0]['start'])!=min(corpus)
            or translator.parse_verse(rows[-1]['end'])!=max(corpus)):
        raise ValueError('The units do not cover the complete source.')
    with UNITS.open(encoding='utf-8-sig',newline='') as source:
        data=list(csv.DictReader(source))
    records=[]
    for item in data:
        first,last=segmenter.refkey(item['start']),segmenter.refkey(item['end'])
        if sum(first<=key<=last for key in corpus)!=int(item['verses']):
            raise ValueError(f"Incorrect line count in unit {item['unit']}.")
        records.append(('Odyssey',int(item['unit']),item['start'],item['end'],
                        int(item['verses']),int(item['words']),item['boundary_type'],
                        item['boundary_evidence'],item['boundary_note'],item['status']))
    db=sqlite3.connect(DB,timeout=30,isolation_level=None)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM app_books WHERE book='Odyssey'").fetchone():
            raise ValueError('Odyssey is already registered; existing data was not replaced.')
        db.execute('INSERT INTO app_books(book,primary_language,source_file,updated_at) VALUES(?,?,?,?)',
                   ('Odyssey','greek',str(SOURCE),translator.utc()))
        db.executemany('''INSERT INTO app_units
            (book,unit,start,end,verses,words,boundary_type,boundary_evidence,boundary_note,status)
            VALUES(?,?,?,?,?,?,?,?,?,?)''',records)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    print(f'Registered {len(records)} Odyssey units covering {len(corpus)} source lines.')

if __name__=='__main__':
    main()
