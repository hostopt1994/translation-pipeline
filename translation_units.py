#!/usr/bin/env python3
"""Create units_<Book>.csv from original-language source texts.

Python 3.10+; standard library only. Source rules:
  OT: OSHB/WLC Hebrew (manuscript-derived pe/samekh), optional OpenLXX Greek.
  NT: SBLGNT Greek (edition paragraphs), optional Robinson-Pierpont Greek.
  Other works: original-language TSV or Perseus Greek TEI, plus optional supplied
  documented boundary TSV. No English/Latin source text or English headings.

The linguistic stage is a transparent, limited heuristic, NOT an ancient-native
speaker's judgment or a comprehensive discourse/syntactic parser.
"""
from __future__ import annotations
import argparse
import csv
import re
import sqlite3
import sys
import tempfile
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path

OT = 'Gen Exod Lev Num Deut Josh Judg Ruth 1Sam 2Sam 1Kgs 2Kgs 1Chr 2Chr Ezra Neh Esth Job Ps Prov Eccl Song Isa Jer Lam Ezek Dan Hos Joel Amos Obad Jonah Mic Nah Hab Zeph Hag Zech Mal'.split()
NT = 'Matt Mark Luke John Acts Rom 1Cor 2Cor Gal Eph Phil Col 1Thess 2Thess 1Tim 2Tim Titus Phlm Heb Jas 1Pet 2Pet 1John 2John 3John Jude Rev'.split()
RP = 'MAT MAR LUK JOH ACT ROM 1CO 2CO GAL EPH PHP COL 1TH 2TH 1TI 2TI TIT PHM HEB JAM 1PE 2PE 1JO 2JO 3JO JUD REV'.split()
RP_CODES = dict(zip(NT,RP))
LXX_CODES = dict(zip(OT,'gen exo lev num deu jos jdg rut 1sa 2sa 1ki 2ki 1ch 2ch ezr neh est job psa pro ecc sng isa jer lam ezk dan hos jol amo oba jon mic nam hab zep hag zec mal'.split()))
SOURCES = {
 'oshb':'https://raw.githubusercontent.com/openscriptures/morphhb/master/wlc/{code}.xml',
 'sbl':'https://raw.githubusercontent.com/Faithlife/SBLGNT/master/data/sblgnt/xml/{code}.xml',
 'rp':'https://raw.githubusercontent.com/byztxt/byzantine-majority-text/master/editions/rp2018-2023/csv/accented/no-variants/{code}.csv',
}

def name(tag): return tag.rsplit('}',1)[-1]
def tidy(s): return re.sub(r'\s+',' ',s or '').strip()
def refkey(s):
 m=re.search(r'(\d+)[.:](\d+)$',str(s))
 if not m: raise ValueError('Invalid chapter:verse reference: '+str(s))
 return (int(m.group(1)),int(m.group(2)))
def fmt(k): return f'{k[0]}:{k[1]}'
def fetch(kind,code):
 url=SOURCES[kind].format(code=code)
 req=urllib.request.Request(url,headers={'User-Agent':'TranslationUnits/1.0'})
 try:
  with urllib.request.urlopen(req,timeout=40) as r: return r.read()
 except Exception as e: raise RuntimeError(f'Cannot retrieve {url}: {e}. Supply a local --{kind}-file.') from e

def parse_oshb(path):
 verses=OrderedDict(); breaks={}; intra=[]
 for v in ET.parse(path).getroot().iter():
  if name(v.tag)!='verse' or not v.get('osisID'):continue
  k=refkey(v.get('osisID')); words=[]; marks=[]
  def walk(node):
   for c in node:
    t=name(c.tag)
    if t=='w': words.append(tidy(''.join(c.itertext()).replace('/','')))
    elif t=='seg':
     typ=c.get('type','')
     if typ in ('x-pe','x-samekh'):marks.append((typ,len(words)))
     elif typ=='x-maqqef':words.append('־')
     elif typ=='x-sof-pasuq':words.append('׃')
    elif t=='note':pass
    else:walk(c)
  walk(v)
  verses[k]=tidy(' '.join(w for w in words if w))
  for typ,at in marks:
   if any(w not in ('׃','־') for w in words[at:]):intra.append(fmt(k))
   else:breaks[k]=('hebrew_manuscript_spacing', 'פ' if typ=='x-pe' else 'ס')
 return verses,breaks,intra

def parse_sbl(path):
 verses=OrderedDict(); starts=[]; current=None
 for p in ET.parse(path).getroot():
  if name(p.tag)!='p':continue
  first=None
  for child in p:
   t=name(child.tag)
   if t=='verse-number':
    current=refkey(child.get('id',''));verses.setdefault(current,'')
    if first is None:first=current
   elif t=='w' and current:
    verses[current]=tidy(verses[current]+' '+tidy(child.text))
   elif t=='suffix' and current:
    verses[current]+=child.text or ''
  if first is not None:starts.append(first)
 keys=list(verses);cuts={}
 for k in starts[1:]:
  pos=keys.index(k)
  if pos: cuts[keys[pos-1]]=('sbl_editorial_paragraph','<p>')
 return verses,cuts,[]

def parse_rp(path):
 verses=OrderedDict()
 with path.open(encoding='utf-8-sig',newline='') as f:
  for r in csv.DictReader(f):
   if not r.get('chapter') or not r.get('verse'):continue
   verses[(int(r['chapter']),int(r['verse']))]=tidy(r.get('text','')).lstrip('¶').strip()
 return verses

def parse_lxx(path,code):
 with sqlite3.connect(f'file:{path.resolve()}?mode=ro',uri=True) as db:
  columns={r[1] for r in db.execute('PRAGMA table_info(verse_text)')}
  if not {'book','chapter','verse','greek'}.issubset(columns):raise ValueError('Unexpected OpenLXX verse_text schema')
  rows=db.execute('SELECT chapter,verse,greek FROM verse_text WHERE lower(book)=? ORDER BY chapter,verse',(code.lower(),)).fetchall()
 if not rows:raise ValueError('No Greek rows found for OpenLXX code '+code)
 result=OrderedDict()
 for ch,v,greek in rows:
  try:result[(int(ch),int(v))]=tidy(greek)
  except (ValueError,TypeError):pass
 return result

def parse_tsv(path):
 result=OrderedDict()
 with path.open(encoding='utf-8-sig',newline='') as f:
  reader=csv.DictReader(f,delimiter='\t')
  if not {'ref','text'}.issubset(reader.fieldnames or []):raise ValueError('TSV needs ref and text columns')
  for row in reader:result[refkey(row['ref'])]=tidy(row['text'])
 return OrderedDict(sorted(result.items()))

def parse_perseus_tei(path):
 """Read Perseus Greek TEI as book/line, section/subsection, or book/chapter."""
 root=ET.parse(path).getroot(); lines=OrderedDict(); paragraphs=set()
 def content(node):
  pieces=[node.text or '']
  for child in node:
   if name(child.tag) not in ('note','milestone'):pieces.append(content(child))
   pieces.append(child.tail or '')
  return ''.join(pieces)
 # Some TEI works use nested book/chapter/section structure. Group sections
 # within each chapter so existing references remain book:chapter.
 historical_books=[node for node in root.iter() if name(node.tag)=='div'
                   and node.get('subtype')=='book'
                   and any(name(child.tag)=='div' and child.get('subtype')=='chapter'
                           for child in node)]
 if historical_books:
  for book in historical_books:
   if not (book.get('n') or '').isdigit():raise ValueError('Non-numeric Perseus book number: '+str(book.get('n')))
   for chapter in book:
    if name(chapter.tag)!='div' or chapter.get('subtype')!='chapter':continue
    if not (chapter.get('n') or '').isdigit():raise ValueError('Non-numeric Perseus chapter number: '+str(chapter.get('n')))
    key=(int(book.get('n')),int(chapter.get('n')))
    if key in lines:raise ValueError('Duplicate Perseus chapter: '+fmt(key))
    text=tidy(content(chapter))
    if not text:raise ValueError('Empty Perseus chapter: '+fmt(key))
    lines[key]=text;paragraphs.add(key)
  if not lines:raise ValueError('No numbered Perseus chapters found in TEI file')
  return OrderedDict(sorted(lines.items())),paragraphs
 prose_sections=[node for node in root.iter()
                 if name(node.tag)=='div' and node.get('subtype')=='section']
 prose_subsections=[node for node in root.iter()
                    if name(node.tag)=='div' and node.get('subtype')=='subsection']
 if prose_sections and prose_subsections:
  omitted_fragments=[]
  for section in prose_sections:
   section_id=section.get('n','')
   if re.fullmatch(r'frag_\d+',section_id):
    omitted_fragments.append(section_id)
    continue
   if not section_id.isdigit():
    raise ValueError('Non-numeric Perseus section number: '+str(section.get('n')))
   section_number=int(section_id)
   for subsection in section.iter():
    if name(subsection.tag)!='div' or subsection.get('subtype')!='subsection':continue
    if not subsection.get('n') or not subsection.get('n').isdigit():
     raise ValueError('Non-numeric Perseus subsection number: '+str(subsection.get('n')))
    key=(section_number,int(subsection.get('n')))
    if key in lines:raise ValueError('Duplicate Perseus section: '+fmt(key))
    text=tidy(content(subsection))
    if not text:raise ValueError('Empty Perseus section: '+fmt(key))
    lines[key]=text
    paragraphs.add(key)
  if not lines:raise ValueError('No numbered Perseus sections found in TEI file')
  if omitted_fragments:
   print('NOTE: excluded supplementary fragment sections from numbered text: '
         +', '.join(omitted_fragments),file=sys.stderr)
  return OrderedDict(sorted(lines.items())),paragraphs
 for section in root.iter():
  if name(section.tag)!='div' or (section.get('subtype') or '').casefold()!='book':continue
  book=int(section.get('n'))
  for line in section.iter():
   if name(line.tag)!='l' or not line.get('n'):continue
   if not line.get('n').isdigit():raise ValueError('Non-numeric TEI line number: '+line.get('n'))
   key=(book,int(line.get('n')))
   if key in lines:raise ValueError('Duplicate TEI line: '+fmt(key))
   text=tidy(content(line))
   if not text:raise ValueError('Empty TEI line: '+fmt(key))
   lines[key]=text
   if any(name(x.tag)=='milestone' and (x.get('unit') or '').casefold()=='para' for x in line.iter()):paragraphs.add(key)
 if not lines:raise ValueError('No numbered book/line text found in TEI file')
 return OrderedDict(sorted(lines.items())),paragraphs

def build_literary_units(lines,paragraphs,max_words,min_words,book):
 """Choose prose-sized units at edition paragraphs or sentence punctuation."""
 units=[];chapters=OrderedDict()
 for key in lines:chapters.setdefault(key[0],[]).append(key)
 for chapter,keys in chapters.items():
  start=0
  while start<len(keys):
   end=start;words=0
   while end<len(keys) and (words+len(lines[keys[end]].split())<=max_words or end==start):
    words+=len(lines[keys[end]].split());end+=1
   if end<len(keys):
    candidates=[];running=0
    for i in range(start,end):
     running+=len(lines[keys[i]].split())
     if running<min_words:continue
     paragraph=keys[i+1] in paragraphs
     sentence=bool(re.search(r'[.;;?!]\s*[”’»]?$' ,lines[keys[i]]))
     if paragraph or sentence:candidates.append((i+1,paragraph,sentence))
    if candidates:
     target=start+(end-start)*.75
     end,paragraph,sentence=max(candidates,key=lambda x:(int(x[1])*2+int(x[2])-abs(x[0]-target)/max(1,end-start),x[0]))
     kind='editorial_paragraph' if paragraph else 'sentence_punctuation'
     evidence='TEI paragraph marker' if paragraph else 'Greek edition punctuation'
     status='provisional'
    else:kind='size_constrained_low_confidence';evidence='no paragraph or sentence boundary found';status='review_recommended'
   else:kind='book_boundary';evidence=f'end of book {chapter}';status='provisional'
   part=keys[start:end];count=sum(len(lines[k].split()) for k in part)
   if count>max_words:status='oversize_single_verse'
   units.append({'book':book,'unit':len(units)+1,'start':fmt(part[0]),'end':fmt(part[-1]),
    'verses':len(part),'words':count,'primary_language':'greek','secondary_language':'',
    'boundary_type':kind,'boundary_evidence':evidence,'boundary_note':'heuristic; review speech and sentence context',
    'status':status})
   start=end
 return units

def parse_boundary_tsv(path,verses):
 """Require traceable edition evidence; external marks aren't authenticated here."""
 result={}; allowed=set(list(verses)[:-1])
 with path.open(encoding='utf-8-sig',newline='') as f:
  reader=csv.DictReader(f,delimiter='\t')
  if not {'after','kind','mark','evidence'}.issubset(reader.fieldnames or []):raise ValueError('Boundary TSV needs after,kind,mark,evidence')
  for row in reader:
   k=refkey(row['after']);kind=row['kind'].strip()
   if k not in allowed:raise ValueError('Boundary does not end a primary verse: '+fmt(k))
   if kind not in ('manuscript_spacing','editorial_paragraph'):raise ValueError('Unsupported boundary kind: '+kind)
   if not row['evidence'].strip():raise ValueError('Boundary must record source evidence')
   result[k]=('supplied_'+kind,row['mark'].strip()+' '+row['evidence'].strip())
 return result

def normalized(text,lang):
 if lang=='hebrew':
  text=''.join(c for c in text if not (0x0591<=ord(c)<=0x05C7 and unicodedata.category(c)=='Mn'))
  text=text.replace('־',' ')
 else:
  text=''.join(c for c in unicodedata.normalize('NFD',text.lower()) if unicodedata.category(c)!='Mn')
 return re.sub(r'[^\w\s]+',' ',text.lower()).strip()

HEB_OPEN=['אלה תולדות','ואלה תולדות','זה ספר תולדות','ויהי אחרי','ויהי בימי','ויהי ביום','וידבר יהוה','כה אמר יהוה']
GR_OPEN=['μετα δε ταυτα','εγενετο δε','εν δε ταις ημεραις','και εγενετο','ταδε λεγει']
HEB_CONT={'כי','אשר','אם','למען','פן','עד'}
GR_CONT={'οτι','ινα','εαν','ως','επει','διοτι','γαρ','ουν'}

def signals(before,after,lang):
 """Modest, auditable cue model. Scores rank fallback cuts, not confidence."""
 a=normalized(before,lang).split();b=normalized(after,lang).split()
 if not b:return 0,[]
 opening=' '.join(b[:5]);why=[];score=0
 patterns=HEB_OPEN if lang=='hebrew' else GR_OPEN if lang=='greek' else []
 if any(opening==p or opening.startswith(p+' ') for p in patterns):
  score+=7;why.append('opening_formula')
 if b[0] in (HEB_CONT if lang=='hebrew' else GR_CONT if lang=='greek' else set()):
  score-=4;why.append('initial_dependency_cue')
 # In Hebrew, ו often supports narrative sequence AND can begin a new section.
 if lang=='hebrew' and b[0].startswith('ו'):
  score-=1;why.append('initial_waw_ambiguous')
 if lang=='greek' and b[0] in {'και','δε'}:
  score-=1;why.append('initial_connective_ambiguous')
 if a and set(a[-7:])&set(b[:7]):
  common={w for w in set(a[-7:])&set(b[:7]) if len(w)>3}
  if common:score-=1;why.append('cross_boundary_lexical_recurrence')
 # punctuation here is EDITORIAL in these editions, not manuscript proof
 if lang=='greek' and before.rstrip().endswith(('.', '·',';')):
  score+=1;why.append('editorial_terminal_punctuation')
 return score,why

def choose_cuts(keys,verses,secondary,lang,max_words,min_words,second_lang):
 """Split one oversized initial unit by DP, minimizing too-long units.

 Use ONLY between-verse cuts; if a single verse exceeds max_words it stays intact.
 Ranking prefers stronger linguistic cues, while balancing lengths.
 """
 n=len(keys)
 weights=[max(1,len(verses[k].split())) for k in keys]
 total=sum(weights)
 if total<=max_words or n<2:return []
 scores={}; cues={}
 for i in range(1,n):
  score,why=signals(verses[keys[i-1]],verses[keys[i]],lang)
  if keys[i-1] in secondary and keys[i] in secondary:
   s,w=signals(secondary[keys[i-1]],secondary[keys[i]],second_lang)
   score+=0.5*s
   why+=['comparison_'+x for x in w]
  scores[i]=score;cues[i]=why
 prefix=[0]
 for w in weights:prefix.append(prefix[-1]+w)
 best=[float('inf')]*(n+1);prev=[None]*(n+1);best[0]=0
 target=min(max_words, max(min_words,round(max_words*0.70)))
 for j in range(1,n+1):
  for i in range(j-1,-1,-1):
   size=prefix[j]-prefix[i]
   if size>max_words and j-i>1:break
   if size>max_words and j-i==1:penalty=1000+(size-max_words)*4
   else:
    penalty=((size-target)/max_words)**2*5
    if size<min_words and j!=n: penalty+=(min_words-size)/max(1,min_words)*5
   # Reward strong opening; discourage weak and dependency breaks.
   if j<n: penalty+= 3.5 - min(10,max(-6,scores[j]))*1.1
   else: penalty-=1.5
   cost=best[i]+penalty
   if cost<best[j]:best[j]=cost;prev[j]=i
 if prev[n] is None:raise ValueError('Unable to segment verse sequence')
 indices=[];j=n
 while j>0:
  i=prev[j]
  if i is None:raise ValueError('Segmentation traceback failed')
  if i>0:indices.append(i)
  j=i
 indices.reverse()
 return [(keys[i-1],scores[i],cues[i]) for i in indices]

def build_units(verses,initial,secondary,lang,second_lang,max_words,min_words,psalm_units=False,book=None):
 if psalm_units:
  grouped=OrderedDict()
  for key,text in verses.items():grouped.setdefault(key[0],[]).append((key,text))
  units=[]
  hebrew_letters=('aleph','bet','gimel','dalet','he','vav','zayin','het','tet','yod','kaf',
                  'lamed','mem','nun','samekh','ayin','pe','tsadi','qof','resh','shin','tav')
  for chapter,items in grouped.items():
   oversized_chapter=chapter!=119 and sum(len(text.split()) for _,text in items)>max_words
   if chapter==119:
    sections=[(items[i:i+8],None) for i in range(0,len(items),8)]
   elif not oversized_chapter:
    sections=[(items,None)]
   else:
    keys=[key for key,_ in items]
    cut_info={key:(score,cues) for key,score,cues in
              choose_cuts(keys,verses,secondary,lang,max_words,min_words,second_lang)}
    sections=[];section_start=0
    for i,(key,_) in enumerate(items):
     if key in cut_info or i==len(items)-1:
      sections.append((items[section_start:i+1],cut_info.get(key)))
      section_start=i+1
   for section_index,(section,cut) in enumerate(sections):
    original=' '.join(text for _,text in section)
    if chapter==119:
     letter=hebrew_letters[section_index] if section_index<len(hebrew_letters) else f'section {section_index+1}'
     boundary_type='alphabetic_stanza_boundary'
     evidence=f'Psalm 119 Hebrew acrostic: {letter}'
     note='Psalm 119 is an alphabetic acrostic with one eight-verse stanza per Hebrew letter.'
    elif cut:
      score,cues=cut
      boundary_type='linguistic_cue' if score>=3 else 'size_constrained_low_confidence'
      evidence=f'Psalm {chapter} verse boundary after {section[-1][0][1]}; '+(','.join(cues) or 'no strong linguistic cue')
      note=f'Psalm {chapter} exceeds the {max_words}-word unit limit and is split into verse-bounded translation chunks.'
    else:
      boundary_type='chapter_boundary';evidence=f'chapter {chapter}'
      if chapter==119:note='Psalm 119 is divided into eight-verse Hebrew-alphabet stanzas.'
      elif oversized_chapter and len(sections)>1:note=f'Final chunk of Psalm {chapter}; earlier portions were split because the chapter exceeds {max_words} words.'
      elif oversized_chapter:note=f'Psalm {chapter} exceeds {max_words} words, but verse boundaries did not allow further size-based cuts.'
      else:note=f'Psalm {chapter} fits within the {max_words}-word unit limit and remains one chapter unit.'
    word_count=len(original.split())
    status=('oversize_single_verse' if len(section)==1 else 'oversize_chapter_unit') if word_count>max_words else (
      'review_recommended' if boundary_type=='size_constrained_low_confidence' else 'provisional')
    units.append({'book':'','unit':len(units)+1,'start':fmt(section[0][0]),'end':fmt(section[-1][0]),
     'verses':len(section),'words':word_count,'primary_language':lang,
     'secondary_language':second_lang if any(key in secondary for key,_ in section) else '',
     'boundary_type':boundary_type,'boundary_evidence':evidence,'boundary_note':note,
     'status':status})
  return units
 keys=list(verses);initial=dict(initial)
 if book=='Num':
  # Numbers 1:20–47 is one census unit in the source text. Keep its internal
  # verse boundaries out of the heuristic splitter, regardless of source marks.
  for verse_number in range(20,47):initial.pop((1,verse_number),None)
  if (1,19) in keys[:-1]:initial[(1,19)]=('editorial_paragraph','Numbers 1 census section boundary')
  if (1,47) in keys[:-1]:initial[(1,47)]=('editorial_paragraph','Numbers 1 census section boundary')
  # Balaam's third oracle, Numbers 24:3–9, is its own translation unit.
  for verse_number in range(3,9):initial.pop((24,verse_number),None)
  if (24,2) in keys[:-1]:initial[(24,2)]=('editorial_paragraph','Numbers 24:3–9 oracle boundary')
  if (24,9) in keys[:-1]:initial[(24,9)]=('editorial_paragraph','Numbers 24:3–9 oracle boundary')
  # Keep the travel-list opening and divide the longer itinerary into manageable units.
  for verse_number in range(5,49):initial.pop((33,verse_number),None)
  if (33,1) in keys:
   first_itinerary=keys.index((33,1))
   if first_itinerary>0:
    initial[keys[first_itinerary-1]]=('editorial_paragraph','Numbers 33 itinerary start boundary')
  for verse_number in (3,4,15,36,40,49):
   if (33,verse_number) in keys[:-1]:
    initial[(33,verse_number)]=('editorial_paragraph','Numbers 33 itinerary section boundary')
 if book=='Deut':
  # The statement in 2:16 introduces the following unit.
  initial.pop((2,16),None)
  if (2,15) in keys[:-1]:initial[(2,15)]=('editorial_paragraph','Deuteronomy 2:16 begins the following unit')
  # Deuteronomy 27:15–26 is a single sequence of covenant curses.
  for verse_number in range(15,26):initial.pop((27,verse_number),None)
  if (27,14) in keys[:-1]:initial[(27,14)]=('editorial_paragraph','Deuteronomy 27:15–26 covenant curse section boundary')
  if (27,26) in keys[:-1]:initial[(27,26)]=('editorial_paragraph','Deuteronomy 27:15–26 covenant curse section boundary')
 if book=='Lev':
  # Leviticus 18:6–16 is one continuous unit; ignore the OSHB spacing marks
  # between its individual prohibitions while retaining the boundary after 18:16.
  for verse_number in range(6,16):initial.pop((18,verse_number),None)
 if book=='2Sam':
  # The concluding roster in 2 Samuel 23:24–38 is one continuous unit.
  for verse_number in range(24,38):initial.pop((23,verse_number),None)
  if (23,23) in keys[:-1]:initial[(23,23)]=('editorial_paragraph','2 Samuel 23:24–38 unit start')
  if (23,38) in keys[:-1]:initial[(23,38)]=('editorial_paragraph','2 Samuel 23:24–38 unit end')
 if book=='1Kgs':
  # The administrative roster in 1 Kings 4:1–19 is one translation unit.
  for verse_number in range(1,19):initial.pop((4,verse_number),None)
  if (3,28) in keys[:-1]:initial[(3,28)]=('editorial_paragraph','1 Kings 4:1–19 unit start')
  if (4,19) in keys[:-1]:initial[(4,19)]=('editorial_paragraph','1 Kings 4:1–19 unit end')
  # Keep 1 Kings 9:1 with the following unit, not the end of chapter 8.
  for verse_number in range(54,66):initial.pop((8,verse_number),None)
  initial.pop((9,1),None)
  if (8,66) in keys[:-1]:initial[(8,66)]=('editorial_paragraph','1 Kings 9:1 starts the following unit')
 cut_map={k:(kind,mark,'documented_or_editorial') for k,(kind,mark) in initial.items() if k in keys[:-1]}
 spans=[];start=0
 for i,k in enumerate(keys):
  if k in cut_map or i==len(keys)-1:
   spans.append(keys[start:i+1]);start=i+1
 for span in spans:
  if book=='Num' and ((span[0]==(1,20) and span[-1]==(1,47))
                      or (span[0]==(24,3) and span[-1]==(24,9))
                      or (span[0]==(33,5) and span[-1]==(33,15))
                      or (span[0]==(33,16) and span[-1]==(33,36))
                      or (span[0]==(33,37) and span[-1]==(33,40))
                      or (span[0]==(33,41) and span[-1]==(33,49))):continue
  if book=='Deut' and span[0]==(27,15) and span[-1]==(27,26):continue
  for k,score,cues in choose_cuts(span,verses,secondary,lang,max_words,min_words,second_lang):
   level='linguistic_cue' if score>=3 else 'size_constrained_low_confidence'
   cut_map[k]=(level,','.join(cues) or 'no_strong_cue',f'heuristic_score={score:g}')
 units=[];start=0
 for i,k in enumerate(keys):
  if k not in cut_map and i<len(keys)-1:continue
  part=keys[start:i+1];original=' '.join(verses[x] for x in part)
  cut=cut_map.get(k,('end_of_book','',''))
  units.append({'book':'','unit':len(units)+1,'start':fmt(part[0]),'end':fmt(part[-1]),
   'verses':len(part),'words':len(original.split()),'primary_language':lang,
   'secondary_language':second_lang if any(x in secondary for x in part) else '',
   'boundary_type':cut[0],'boundary_evidence':cut[1],
   'boundary_note':cut[2],
   'status':'oversize_single_verse' if len(original.split())>max_words else
     ('review_recommended' if cut[0]=='size_constrained_low_confidence' else 'provisional')})
  start=i+1
 return units

def main(argv=None):
 p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
 p.add_argument('book',nargs='?',help='Gen, John, etc.; for other works use --primary-tsv or --primary-lxx-code')
 p.add_argument('--list-books',action='store_true',help='List all built-in books; with --lxx-db also list database books')
 p.add_argument('--out',type=Path,default=None,help='Output CSV file (default units_<Book>.csv)')
 p.add_argument('--max-words',type=int,default=450,help='Maximum primary-language word count per unit; default 450')
 p.add_argument('--min-words',type=int,default=50,help='Soft lower bound when subdividing; default 50')
 p.add_argument('--oshb-file',type=Path)
 p.add_argument('--sbl-file',type=Path)
 p.add_argument('--rp-file',type=Path)
 p.add_argument('--lxx-db',type=Path,help='Local OpenLXX gsb.sqlite')
 p.add_argument('--lxx-code',help='Override OpenLXX code for OT comparison')
 p.add_argument('--primary-lxx-code',help='Use OpenLXX book as primary (deuterocanonical and other Greek works)')
 p.add_argument('--primary-tsv',type=Path,help='Original-language TSV with ref and text columns')
 p.add_argument('--perseus-tei',type=Path,help='Local Perseus Greek TEI XML with book/line or section/subsection addresses')
 p.add_argument('--export-primary-tsv',type=Path,help='Write extracted original-language book/line text to TSV')
 p.add_argument('--primary-language',choices=['hebrew','greek','aramaic','geez','syriac','other'],help='Required for --primary-tsv')
 p.add_argument('--secondary-tsv',type=Path,help='Optional same-reference original-language comparison TSV')
 p.add_argument('--secondary-language',choices=['hebrew','greek','aramaic','geez','syriac','other'],default='greek')
 p.add_argument('--boundary-tsv',type=Path,help='Optional sourced section boundaries TSV: after,kind,mark,evidence')
 p.add_argument('--no-secondary',action='store_true',help='Skip RP companion for NT')
 args=p.parse_args(argv)
 if args.list_books:
  print('Built-in Old Testament (OSHB):')
  print(' '.join(OT))
  print('\nBuilt-in New Testament (SBLGNT, optionally Robinson-Pierpont):')
  print(' '.join(NT))
  if args.lxx_db:
   try:
    with sqlite3.connect(f'file:{args.lxx_db.resolve()}?mode=ro',uri=True) as db:
     books=[row[0] for row in db.execute('SELECT DISTINCT book FROM verse_text ORDER BY book') if row[0] is not None]
    print('\nAvailable OpenLXX database book codes (use --primary-lxx-code CODE):')
    print(' '.join(str(x) for x in books) or '(none)')
   except sqlite3.Error as e:p.error(f'Cannot list OpenLXX books: {e}')
  print('\nAdditional original-language works: supply --primary-tsv and --primary-language; any book label is supported.')
  return
 if not args.book:p.error('book is required unless --list-books is specified')
 if args.out is None:
  safe_book=re.sub(r'[^A-Za-z0-9_-]+','_',args.book).strip('_')
  if not safe_book:p.error('book must contain a valid filename character')
  args.out=Path(f'units_{safe_book}.csv')
 if args.max_words<1 or args.min_words<1:p.error('--max-words and --min-words must be positive')
 if sum(bool(x) for x in (args.primary_tsv,args.primary_lxx_code,args.perseus_tei))>1:p.error('Choose one custom primary source')
 if args.export_primary_tsv and not args.perseus_tei:p.error('--export-primary-tsv requires --perseus-tei')
 with tempfile.TemporaryDirectory(prefix='original_language_sources_') as temp:
  tmp=Path(temp)
  def local(kind,code,path):
   if path:return path
   dest=tmp/(kind+('.csv' if kind=='rp' else '.xml'))
   dest.write_bytes(fetch(kind,code));return dest
  paragraphs=set()
  if args.perseus_tei:
   verses,paragraphs=parse_perseus_tei(args.perseus_tei);breaks={};intra=[];lang='greek'
   if args.export_primary_tsv:
    args.export_primary_tsv.parent.mkdir(parents=True,exist_ok=True)
    with args.export_primary_tsv.open('w',encoding='utf-8',newline='') as f:
     writer=csv.writer(f,delimiter='\t');writer.writerow(['ref','text'])
     writer.writerows((fmt(k),v) for k,v in verses.items())
  elif args.primary_tsv:
   if not args.primary_language:p.error('--primary-language required with --primary-tsv')
   verses=parse_tsv(args.primary_tsv);breaks={};intra=[];lang=args.primary_language
  elif args.primary_lxx_code:
   if not args.lxx_db:p.error('--primary-lxx-code requires --lxx-db')
   verses=parse_lxx(args.lxx_db,args.primary_lxx_code);breaks={};intra=[];lang='greek'
  elif args.book in OT:
   verses,breaks,intra=parse_oshb(local('oshb',args.book,args.oshb_file));lang='hebrew'
  elif args.book in NT:
   verses,breaks,intra=parse_sbl(local('sbl',args.book,args.sbl_file));lang='greek'
  else:p.error('Unknown book; supply --primary-tsv or --primary-lxx-code for additional works')
  if not verses:raise ValueError('No verses found in the primary text')
  if args.boundary_tsv:breaks.update(parse_boundary_tsv(args.boundary_tsv,verses))
  second={};second_lang=args.secondary_language
  if args.secondary_tsv:second=parse_tsv(args.secondary_tsv)
  elif args.book in NT and not (args.primary_tsv or args.primary_lxx_code or args.no_secondary):
   second=parse_rp(local('rp',RP_CODES[args.book],args.rp_file));second_lang='greek'
  elif args.book in OT and args.lxx_db and not (args.primary_tsv or args.primary_lxx_code):
   second=parse_lxx(args.lxx_db,args.lxx_code or LXX_CODES[args.book]);second_lang='greek'
  units=(build_literary_units(verses,paragraphs,args.max_words,args.min_words,args.book)
         if args.perseus_tei else
         build_units(verses,breaks,second,lang,second_lang,args.max_words,args.min_words,
                     psalm_units=args.book=='Ps',book=args.book))
  for u in units:u['book']=args.book
  if args.out.is_dir():raise ValueError('--out must be a CSV filename, not a directory')
  args.out.parent.mkdir(parents=True,exist_ok=True)
  with args.out.open('w',encoding='utf-8',newline='') as f:
   writer=csv.DictWriter(f,fieldnames=list(units[0]));writer.writeheader();writer.writerows(units)
  suspect=sum(u['boundary_type']=='size_constrained_low_confidence' for u in units)
  print(f'{args.book}: {len(verses)} verses, {len(units)} units -> {args.out}; low-confidence size cuts: {suspect}',file=sys.stderr)
  if intra:print(f'NOTE: {len(intra)} intra-verse manuscript divisions are not cut; verse-level limitation.',file=sys.stderr)
  if lang=='hebrew' and not second:print('NOTE: No Greek comparison; provide --lxx-db for OpenLXX.',file=sys.stderr)

if __name__=='__main__':
 try:main()
 except (ValueError,OSError,RuntimeError,sqlite3.Error,ET.ParseError) as e:sys.exit('ERROR: '+str(e))
