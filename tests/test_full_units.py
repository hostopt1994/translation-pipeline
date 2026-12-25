import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_limit_only_selects_whole_unit_and_uses_chatgpt_plan_for_both_requests(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.csv_file(d, [
                dict(book='Gen', unit='1', start='1:1', end='1:5', boundary_type='p'),
                dict(book='Gen', unit='2', start='1:6', end='1:8', boundary_type='p'),
            ])
            db = Path(d) / 'translations.sqlite'
            source = {(1, i): f'עברית{i}' for i in range(1, 9)}
            client = Mock()
            client.models.return_value=['plan-model']
            client.response.side_effect=[
                'Translated sentence.\nNote: word meaning.',
                json.dumps({'segments':[{'start_verse':'1:1','end_verse':'1:5','text':'Translated sentence.'}],
                            'notes':[{'start_verse':'1:1','end_verse':'1:5','term':'word','note':'word meaning.'}]})]
            with patch.object(app, 'original_text_for_book', return_value=(source, 'OSHB')), \
                 patch.object(app, 'ChatGPTPlan',return_value=client), \
                 redirect_stdout(io.StringIO()):
                app.main([str(path),'--db',str(db),'--limit','1'])
            self.assertEqual(client.response.call_count,2)
            calls=[item.args[0] for item in client.response.call_args_list]
            self.assertTrue(all(x['model']=='plan-model' and x['reasoning']=={'effort':'low'} for x in calls))
            self.assertIn('Do a new translation of Gen 1:1-5 ',calls[0]['input'][0]['content'])
            self.assertNotIn('Do a new translation of Gen 1:1 ',calls[0]['input'][0]['content'])
            self.assertIn('1:5',calls[0]['input'][0]['content'])
            self.assertNotIn('1:6',calls[0]['input'][0]['content'])

if __name__ == '__main__': unittest.main()
