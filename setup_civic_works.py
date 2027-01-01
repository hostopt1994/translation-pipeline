#!/usr/bin/env python3
"""Extract the downloaded historic sources into reviewable TSV files."""
import csv
import argparse
import re
import sqlite3
from collections import OrderedDict
from pathlib import Path

from bs4 import BeautifulSoup
import translate_units as translator
import translation_units as segmenter

ROOT = Path(__file__).resolve().parent / 'democracy-sources'


def clean(text):
    return re.sub(r'\s+', ' ', text.replace('\u200b', '')).strip()


def html_body(path):
    soup = BeautifulSoup(path.read_text(encoding='utf-8'), 'html.parser')
    for tag in soup.select('style, script, .pagenum, .ws-noexport'):
        tag.decompose()
    return soup


def locke_first():
    sections = OrderedDict()
    current = None
    chapter = None
    for filename in [*(f'chapter-{i}.html' for i in range(1, 5)), 'book-i.html']:
        doc = html_body(ROOT / 'locke-first' / filename)
        body = doc.select_one('.mw-parser-output')
        if filename.startswith('chapter-'):
            chapter = int(filename.removeprefix('chapter-').removesuffix('.html'))
        for p in body.find_all(['h2','p']):
            text = clean(p.get_text())
            heading = re.match(r'^Chap\.\s*([IVX]+)\.', text)
            if heading: chapter = roman(heading[1])
            pattern = r'^(?:Chap\.\s*[IVX]+\.\s*)?§\s*\.\s*(\d+)\.\s*' if filename != 'book-i.html' else r'^(\d+)\.\s+'
            marker = re.match(pattern, text)
            if marker:
                number = int(marker[1])
                if number in {existing_number for _,existing_number in sections}:
                    continue
                if chapter is None: raise ValueError(f'No Locke chapter for section {number}')
                current = (chapter, number)
                sections[current] = text[marker.end():]
            elif current and text:
                sections[current] += ' ' + text
    if len(sections) != 169:
        raise ValueError('First Treatise sections 1–169 were not all found')
    return sections


def roman(value):
    totals={'I':1,'V':5,'X':10,'L':50,'C':100}
    result=0
    for i,ch in enumerate(value):
        result += -totals[ch] if i+1<len(value) and totals[ch]<totals[value[i+1]] else totals[ch]
    return result


def locke_second():
    source = (ROOT / 'locke-second.txt').read_text(encoding='utf-8-sig')
    start = source.index('CHAPTER. I.')
    end = source.index('*** END OF THE PROJECT GUTENBERG', start)
    source = re.sub(r'</?i>', '', source[start:end])
    chapter_marks=list(re.finditer(r'(?mi)^CHAPTER\.?\s+([IVX]+)\.?\s*$',source))
    matches = list(re.finditer(r'(?m)^Sec(?:t)?[.,]\s*(\d+)\.\s*', source))
    result = OrderedDict()
    for i, match in enumerate(matches):
        number = int(match[1])
        if number != i + 1:
            raise ValueError(f'Unexpected Second Treatise section {number}; expected {i+1}')
        text = source[match.end():matches[i+1].start() if i+1 < len(matches) else len(source)]
        chapter_match=next((h for h in reversed(chapter_marks) if h.start()<match.start()),None)
        if not chapter_match: raise ValueError(f'No Second Treatise chapter for section {number}')
        result[(roman(chapter_match[1]), number)] = clean(text)
    if len(set(ch for ch,_ in result)) != 19:
        raise ValueError(f'Expected 19 Second Treatise chapters, found {len(set(ch for ch,_ in result))}')
    return result


def rousseau_parts():
    doc = html_body(ROOT / 'rousseau-contrat-social.html')
    first = doc.find(id='LIVRE_I.')
    if not first:
        raise ValueError('Rousseau book I not found')
    result = {f'{book} Rousseau': OrderedDict() for book in range(1, 5)}
    book = 1
    chapter = 0
    chapter_text = []
    references = {li.get('id'): clean(li.get_text(' '))
                  for li in doc.select('ol.references li[id]')}
    for node in first.find_all_next(['h2', 'h3', 'p']):
        ident = node.get('id', '')
        if ident.startswith('LIVRE_'):
            if chapter and chapter_text:
                result[f'{book} Rousseau'].update({(chapter, v): text
                    for v, text in enumerate(chapter_text, 1)})
            book += 1
            if book > 4: break
            chapter = 0
        elif ident.startswith('CHAPITRE_'):
            if chapter and chapter_text:
                result[f'{book} Rousseau'].update({(chapter, v): text
                    for v, text in enumerate(chapter_text, 1)})
            chapter += 1
            chapter_text = []
        elif node.name == 'p' and not node.find_parent('ol', class_='references'):
            for marker in node.select('sup.reference'):
                link = marker.find('a', href=True)
                note = references.get(link['href'].lstrip('#')) if link else None
                if note:
                    marker.replace_with(' [Source note: ' + note + ']')
            text = clean(node.get_text())
            if text:
                if chapter and not (text.isupper() and len(text) < 120):
                    chapter_text.append(text)
    if chapter and chapter_text:
        result[f'{book} Rousseau'].update({(chapter, v): text
            for v, text in enumerate(chapter_text, 1)})
    expected={1:9,2:12,3:18,4:9}
    for book,name in enumerate(result,1):
        found=sorted(set(ch for ch,v in result[name]))
        if found != list(range(1,expected[book]+1)):
            raise ValueError(f'Unexpected Rousseau structure in book {book}: chapters {found}')
    return result


def declaration():
    doc = html_body(ROOT / 'declaration.html')
    paragraphs = [clean(p.get_text(' ')) for p in doc.find_all('p')]
    start = next(i for i, text in enumerate(paragraphs) if text.startswith('In Congress, July 4, 1776'))
    end = next(i for i, text in enumerate(paragraphs[start:], start)
               if text.startswith('We, therefore, the Representatives'))
    selected = [text for text in paragraphs[start:end+1] if text]
    if not any(text.startswith('We, therefore, the Representatives') for text in selected):
        raise ValueError('Declaration concluding paragraph not found')
    signature = next(p for p in doc.find_all('p') if clean(p.get_text(' ')) == 'John Hancock')
    columns = signature.find_parent('div', class_='ncolumns')
    if columns is None:
        raise ValueError('Declaration signature list not found')
    selected.append('Signers: ' + '; '.join(clean(p.get_text(' ')) for p in columns.find_all('p') if clean(p.get_text(' '))))
    return OrderedDict(((1, i), text) for i, text in enumerate(selected, 1))


ROMAN_VALUES = {'I':1,'V':5,'X':10,'L':50,'C':100}


def roman_number(value):
    value = value.upper().strip()
    total = 0
    for i, char in enumerate(value):
        total += -ROMAN_VALUES[char] if i + 1 < len(value) and ROMAN_VALUES[char] < ROMAN_VALUES[value[i + 1]] else ROMAN_VALUES[char]
    return total


def document_nodes(path):
    doc = html_body(path)
    root = doc.select_one('main') or doc.select_one('#main-content') or doc.body or doc
    return root.find_all(['h1','h2','h3','h4','p'], recursive=True)


def constitution_parts():
    """Return the preamble separately and Articles I–VII with section addresses."""
    preamble = []
    articles = OrderedDict()
    article = section = None
    current = []
    saw_article = False
    saw_title = False
    for node in document_nodes(ROOT / 'constitution.html'):
        text = clean(node.get_text(' '))
        if node.name == 'h1' and text == 'The Constitution of the United States: A Transcription':
            saw_title = True
            continue
        if not text:
            continue
        article_match = re.fullmatch(r'Article\.?\s+([IVX]+)\.?', text, re.I) if node.name in ('h2','h3','h4') else None
        section_match = re.fullmatch(r'Section\.?\s+(\d+)\.?', text, re.I) if node.name in ('h2','h3','h4') else None
        if article_match:
            if article is not None and section is not None:
                articles[(article, section)] = '\n\n'.join(current)
            article = roman_number(article_match[1]); section = None; current = []; saw_article = True
        elif section_match and article is not None:
            if section is not None:
                articles[(article, section)] = '\n\n'.join(current)
            section = int(section_match[1]); current = []
        elif node.name in ('h2','h3','h4'):
            continue
        elif not saw_article:
            # Keep transcription paragraphs after the title; ignore site navigation.
            if saw_title and not text.startswith('Note:'):
                preamble.append(text)
        elif article is not None:
            if section is None:
                section = 1
            if not text.startswith(('Note:', 'Amendment ')):
                current.append(text)
    if article is not None and section is not None:
        articles[(article, section)] = '\n\n'.join(current)
    if not preamble or sorted(set(ch for ch, _ in articles)) != list(range(1, 8)):
        raise ValueError('Could not extract the Constitution preamble and all seven articles')
    if any(not text for text in articles.values()):
        raise ValueError('A Constitution section was found without text')
    return OrderedDict([((1, 1), '\n\n'.join(preamble))]), articles


def articles_of_confederation():
    """Use original Article numbers as chapters and source paragraphs as verses."""
    paragraphs = []
    active = False
    for node in document_nodes(ROOT / 'articles-of-confederation.html'):
        text = clean(node.get_text(' '))
        if text == 'Transcript':
            active = True
            continue
        if active and text.startswith((
                'This page was last reviewed', 'Contact Us · Accessibility ·',
                'The U.S. National Archives and Records Administration')):
            break
        if active and node.name == 'p' and text:
            paragraphs.append(text)
    result = OrderedDict()
    article = None
    verse_no = 0
    opening = []
    for text in paragraphs:
        match = re.match(r'^Article\s+([IVX]+)\.?\s*', text, re.I)
        if match:
            article = roman_number(match[1])
            verse_no = 0
            text = text[match.end():].strip()
        if not text:
            continue
        if article is None:
            opening.append(text)
            continue
        if article == 1 and opening:
            result[(1, 1)] = '\n\n'.join(opening)
            opening = []
            verse_no = 1
        verse_no += 1
        result[(article, verse_no)] = text
    if sorted(set(ch for ch, _ in result)) != list(range(1, 14)):
        raise ValueError('Could not extract Articles I–XIII of Confederation')
    return result


def amendments():
    """Combine the Archives Bill of Rights and Amendments 11–27 transcriptions."""
    result = OrderedDict()
    for filename, first, last in (('bill-of-rights.html', 1, 10), ('amendments-11-27.html', 11, 27)):
        active = filename == 'amendments-11-27.html'
        amendment = section = None
        current = []
        for node in document_nodes(ROOT / filename):
            text = clean(node.get_text(' '))
            if not text:
                continue
            if filename == 'bill-of-rights.html' and node.name in ('h2','h3','h4') and text.casefold() == 'the u.s. bill of rights':
                active = True
                continue
            if not active:
                continue
            heading = re.fullmatch(r'Amendment\s+([IVX]+)', text, re.I) if node.name in ('h2','h3','h4') else None
            if heading:
                if amendment is not None:
                    result[(amendment, section or 1)] = '\n\n'.join(current)
                amendment = roman_number(heading[1]); section = None; current = []
                continue
            section_heading = re.fullmatch(r'Section\.?\s+(\d+)\.?', text, re.I) if node.name in ('h2','h3','h4') else None
            if section_heading and amendment is not None:
                if current:
                    result[(amendment, section or 1)] = '\n\n'.join(current)
                section = int(section_heading[1]); current = []
                continue
            if node.name in ('h1','h2','h3','h4'):
                continue
            if amendment is None or text.startswith(('Passed by Congress', 'Originally proposed', 'Note: ', '*')):
                continue
            if first <= amendment <= last:
                current.append(text)
        if amendment is not None:
            result[(amendment, section or 1)] = '\n\n'.join(current)
    result = OrderedDict(sorted(result.items()))
    found = sorted(set(ch for ch, _ in result))
    if found != list(range(1, 28)):
        raise ValueError(f'Expected amendments 1–27, found amendment chapters {found}')
    if any(not text for text in result.values()):
        raise ValueError('An amendment section was found without text')
    return result


def rhode_island_charter():
    body=html_body(ROOT/'rhode-island-charter.html').select_one('.mw-parser-output')
    paragraphs=[clean(p.get_text(' ')) for p in body.find_all('p')]
    start=next(i for i,p in enumerate(paragraphs) if p.startswith('Charles the Second'))
    end=next(i for i,p in enumerate(paragraphs[start:],start) if p.startswith('By the King:'))
    texts=[p for p in paragraphs[start:end+2] if p]
    if len(texts)<10:raise ValueError('Incomplete Rhode Island charter')
    return OrderedDict(((1,i),text) for i,text in enumerate(texts,1))

def rhode_island_constitution():
    body=html_body(ROOT/'rhode-island-constitution-1842.html').select_one('.mw-parser-output')
    result=OrderedDict();chapter=None;section=None;opening=[]
    for node in body.find_all('p'):
        text=clean(node.get_text(' '))
        if text.startswith('We, the people of the State of Rhode Island'):opening.append(text);continue
        if text.startswith('Done in convention,'):break
        article=re.match(r'^Article\s+([IVX]+)\s+of\b|^Article\s+([IVX]+)\s+declaration\b',text,re.I)
        if article:
            if chapter is not None and section is None and opening:
                result[(chapter,1)]='\n\n'.join(opening);opening=[]
            chapter=roman(article.group(1) or article.group(2));section=None;continue
        if chapter is None:continue
        match=re.match(r'^(?:Section|Sec)\s*\.?\s*(\d+)\s*\.\s*',text,re.I)
        if match:
            section=int(match.group(1));key=(chapter,section)
            if key in result:raise ValueError(f'Duplicate Rhode Island section {key}')
            result[key]='\n\n'.join(opening+[text[match.end():]]) if opening else text[match.end():]
            opening=[]
        elif text:
            if section is None:opening.append(text)
            else:result[(chapter,section)]+='\n\n'+text
    if sorted({ch for ch,_ in result})!=list(range(1,15)):raise ValueError('Incomplete Rhode Island constitution')
    return result

def hume_essay(filename,selector):
    doc=html_body(ROOT/filename)
    heading=doc.select_one(selector)
    if not heading:raise ValueError(f'Hume essay heading missing: {selector}')
    if heading.name not in ('h2','h3'):heading=heading.find_parent(['h2','h3'])
    paragraphs=[];source_notes=[]
    for node in heading.find_all_next(['p','h2','h3']):
        if node.name in ('h2','h3'):break
        if node.find_parent(class_='footnote'):
            text=clean(node.get_text(' '))
            if text:source_notes.append(text)
            continue
        for marker in node.select('.fnanchor, .pagenum, sup'):
            marker.decompose()
        text=clean(node.get_text(' '))
        if text:paragraphs.append(text)
    if len(paragraphs)<4:raise ValueError(f'Incomplete Hume essay: {selector}')
    if source_notes:paragraphs[-1]+='\n\nSource edition notes:\n'+'\n'.join(source_notes)
    return OrderedDict(((1,i),text) for i,text in enumerate(paragraphs,1))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remap-locke', action='store_true',
                        help='Replace the current Locke section boundaries with one section per chapter.')
    parser.add_argument('--remap-rousseau', action='store_true',
                        help='Replace the old Rousseau structure with four books and actual chapters.')
    parser.add_argument('--founding-docs', action='store_true',
                        help='Also extract and register the U.S. Confederation Articles, Constitution Preamble, Constitution, and Amendments.')
    parser.add_argument('--rhode-island', action='store_true', help='Extract and register the 1663 charter and 1842 constitution.')
    parser.add_argument('--hume', action='store_true', help='Extract and register three Hume political essays.')
    args = parser.parse_args()
    works = [('1 Locke', locke_first(), 'english'), ('2 Locke', locke_second(), 'english'),
             ('Declaration', declaration(), 'english')]
    works.extend((name, corpus, 'french') for name, corpus in rousseau_parts().items())
    if args.founding_docs:
        preamble, constitution = constitution_parts()
        works.extend((name, corpus, 'english') for name, corpus in (
            ('US Confederation Articles', articles_of_confederation()), ('Preamble', preamble),
            ('Constitution', constitution), ('Amendments', amendments())))
    if args.rhode_island:
        works.extend((name,corpus,'english') for name,corpus in (
            ('RI Charter',rhode_island_charter()),('RI Constitution',rhode_island_constitution())))
    if args.hume:
        works.extend((name,hume_essay(filename,selector),'english') for name,filename,selector in (
            ('Hume Contract','hume-political-discourses.html','#h213'),
            ('Hume Government','hume-political-discourses.html','#h219'),
            ('Hume Parliament','hume-essays.html','#OF_THE_INDEPENDENCY_OF_PARLIAMENT1')))
    prepared = works
    db = sqlite3.connect(ROOT.parent / 'translations.sqlite', timeout=30)
    try:
      for name, corpus, language in prepared:
        existing = db.execute('SELECT 1 FROM app_books WHERE book=?', (name,)).fetchone()
        remap = existing and args.remap_locke and name in ('1 Locke', '2 Locke')
        if name=='1 Rousseau' and args.remap_rousseau:
            legacy=db.execute("SELECT 1 FROM app_books WHERE book='Rousseau'").fetchone()
            if legacy:
                with db:
                    db.execute("UPDATE translations SET status='superseded',error=?,updated_at=? WHERE book='Rousseau' AND status!='superseded'",
                               ('Replaced by Rousseau book/chapter/paragraph references.',translator.utc()))
                    db.execute("DELETE FROM app_units WHERE book='Rousseau'")
                    db.execute("DELETE FROM app_books WHERE book='Rousseau'")
        if existing and not remap:
            print(f'{name}: already registered; existing data left intact')
            continue
        path = ROOT / f'{name}-source.tsv'
        with path.open('w', encoding='utf-8', newline='') as out:
            writer = csv.writer(out, delimiter='\t')
            writer.writerow(('ref', 'text'))
            writer.writerows((f'{a}:{b}', text) for (a, b), text in corpus.items())
        print(f'{name}: {len(corpus)} source sections written to {path}')
        units = segmenter.build_literary_units(corpus, set(corpus), 450, 50, name)
        for unit in units:
            unit['primary_language'] = language
            unit['boundary_evidence'] = ('source section or paragraph boundary'
                                         if unit['boundary_type'] != 'book_boundary'
                                         else 'end of source chapter')
        unit_path = ROOT / f'units_{name}.csv'
        fields = ['book','unit','start','end','verses','words','primary_language','secondary_language',
                  'boundary_type','boundary_evidence','boundary_note','status']
        with unit_path.open('w', encoding='utf-8', newline='') as out:
            writer = csv.DictWriter(out, fieldnames=fields)
            writer.writeheader()
            writer.writerows(units)
        translator.validate_unit_coverage(translator.parse_csv(unit_path), corpus)
        with db:
            if remap:
                db.execute("UPDATE translations SET status='superseded',error=?,updated_at=? WHERE book=? AND status!='superseded'",
                           ('Replaced by Locke sections addressed as chapters.', translator.utc(), name))
                db.execute('DELETE FROM app_units WHERE book=?', (name,))
                db.execute('UPDATE app_books SET source_file=?,updated_at=? WHERE book=?',
                           (str(path), translator.utc(), name))
            else:
                db.execute('INSERT INTO app_books(book,primary_language,source_file,updated_at) VALUES(?,?,?,?)',
                           (name, language, str(path), translator.utc()))
            db.executemany('INSERT INTO app_units VALUES (?,?,?,?,?,?,?,?,?,?)',
                           [(name,u['unit'],u['start'],u['end'],u['verses'],u['words'],
                             u['boundary_type'],u['boundary_evidence'],u['boundary_note'],u['status'])
                            for u in units])
        print(f'{name}: registered {len(units)} translation units')
    finally:
        db.close()


if __name__ == '__main__':
    main()
