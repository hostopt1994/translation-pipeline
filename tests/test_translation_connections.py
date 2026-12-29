import csv
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import translate_units as translator


class TranslationConnectionTests(unittest.TestCase):
    def test_sequential_runs_release_database_and_commit_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); database=root/'translations.sqlite'; source={(1,1):'א', (1,2):'ב'}
            client=Mock(); client.models.return_value=['model']
            def response(payload):
                text=payload['input'][0]['content']
                if 'text' not in payload:return 'Translation.'
                address='1:1' if 'Gen 1:1' in text else '1:2'
                return json.dumps({'segments':[{'start_verse':address,'end_verse':address,'text':'Translation.'}],'notes':[]})
            client.response.side_effect=response
            with patch.object(translator,'ChatGPTPlan',return_value=client), \
                 patch.object(translator,'original_text_for_book',return_value=(source,'source')), \
                 redirect_stdout(io.StringIO()):
                for number in (1,2):
                    path=root/f'{number}.csv'
                    with path.open('w',newline='') as f:
                        writer=csv.DictWriter(f,fieldnames=['book','unit','start','end'])
                        writer.writeheader();writer.writerow({'book':'Gen','unit':1,'start':f'1:{number}','end':f'1:{number}'})
                    translator.main([str(path),'--db',str(database)],raise_errors=True)
                    with sqlite3.connect(database,timeout=.2) as connection:
                        connection.execute('BEGIN IMMEDIATE')
                        if number==1:
                            connection.execute('''INSERT INTO translations
                                (book,start_verse,end_verse,reference,csv_metadata,sources,model,prompt,prompt_hash,status,created_at,updated_at)
                                SELECT book,start_verse,end_verse,reference,csv_metadata,sources,model,prompt,
                                       'stale','pending','2000-01-01','2000-01-01'
                                FROM translations WHERE status='complete' LIMIT 1''')
                with sqlite3.connect(database) as connection:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM translations WHERE status='complete'").fetchone()[0],2)
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM translations WHERE prompt_hash='stale'").fetchone()[0],0)


if __name__=='__main__':unittest.main()
