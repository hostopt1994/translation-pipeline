import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import translate_units as app


class FullUnitTests(unittest.TestCase):
    def csv_file(self, folder, rows):
        path = Path(folder) / 'units_Gen.csv'
        with path.open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['book', 'unit', 'start', 'end', 'boundary_type'])
            writer.writeheader()
            writer.writerows(rows)
        return path

    def test_reference_is_entire_csv_unit(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.csv_file(d, [
                dict(book='Gen', unit='1', start='1:1', end='1:5', boundary_type='p'),
                dict(book='Gen', unit='2', start='1:6', end='1:8', boundary_type='p'),
            ])
            rows = app.parse_csv(path)
            self.assertEqual([r['reference'] for r in rows], ['Gen 1:1-5', 'Gen 1:6-8'])
            self.assertEqual(app.DEFAULT_MODEL, 'gpt-6.1-terra')
            self.assertEqual(app.DEFAULT_REASONING_EFFORT, 'low')

    def test_disallow_duplicate_partial_and_nonconsecutive_csv(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.csv_file(d, [
                dict(book='Gen', unit='1', start='1:1', end='1:5'),
                dict(book='Gen', unit='2', start='1:5', end='1:6'),
            ])
            with self.assertRaisesRegex(ValueError, 'overlapping'):
                app.parse_csv(path)
            path = self.csv_file(d, [
                dict(book='Gen', unit='1', start='1:1', end='1:5'),
                dict(book='Gen', unit='3', start='1:6', end='1:8'),
            ])
            with self.assertRaisesRegex(ValueError, 'consecutive unit'):
                app.parse_csv(path)

    def test_source_gap_rejected(self):
        rows = [dict(book='Gen', start='1:1', end='1:2', reference='Gen 1:1-2'),
                dict(book='Gen', start='1:4', end='1:5', reference='Gen 1:4-5')]
        corpus = {(1, i): f'עברית{i}' for i in range(1, 6)}
        with self.assertRaisesRegex(ValueError, 'skipped'):
            app.validate_unit_coverage(rows, corpus)

    def test_limit_only_selects_whole_unit_and_reasoning_used_on_both_requests(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.csv_file(d, [
                dict(book='Gen', unit='1', start='1:1', end='1:5', boundary_type='p'),
                dict(book='Gen', unit='2', start='1:6', end='1:8', boundary_type='p'),
            ])
            db = Path(d) / 'translations.sqlite'
            source = {(1, i): f'עברית{i}' for i in range(1, 9)}
            calls = []
            def mock_api(key, payload):
                calls.append(payload)
                if len(calls) == 1:
                    return {'id':'response1', 'output':[{'type':'message','content':[{'type':'output_text','text':'Translated sentence.\nNote: word meaning.'}]}]}
                return {'id':'response2','output':[{'type':'message','content':[{'type':'output_text','text':json.dumps({'segments':[{'start_verse':'1:1','end_verse':'1:5','text':'Translated sentence.'}], 'notes':[{'start_verse':'1:1','end_verse':'1:5','term':'word','note':'word meaning.'}]})}]}]}
            with patch.object(app, 'original_text_for_book', return_value=(source, 'OSHB')), \
                 patch.object(app, 'api_key',return_value='test-key'), \
                 patch.object(app, 'call_api', side_effect=mock_api), \
                 redirect_stdout(io.StringIO()):
                app.main([str(path),'--db',str(db),'--limit','1'])
            self.assertEqual(len(calls),2)
            self.assertTrue(all(x['model']=='gpt-6.1-terra' and x['reasoning']=={'effort':'low'} for x in calls))
            self.assertIn('Do a new translation of Gen 1:1-5 ',calls[0]['input'])
            self.assertNotIn('Do a new translation of Gen 1:1 ',calls[0]['input'])
            self.assertIn('1:5',calls[0]['input'])
            self.assertNotIn('1:6',calls[0]['input'])

if __name__ == '__main__': unittest.main()
