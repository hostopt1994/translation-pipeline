import csv
import tempfile
import unittest
from pathlib import Path

import standalone_app as app


class ElyonValidationTests(unittest.TestCase):
    def counts(self,book,rows):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'source.tsv'
            with path.open('w',encoding='utf-8',newline='') as f:
                writer=csv.writer(f,delimiter='\t');writer.writerow(['ref','text']);writer.writerows(rows)
            return app.load_source_terminology(path,book)

    def test_descriptive_occurrences_are_excluded_by_book_and_reference(self):
        for book,refs in app.NON_DIVINE_ELYON_REFERENCES.items():
            rows=[(ref,'עֶלְיוֹן עַ֤ל') for ref in refs]
            counts=self.counts(book,rows)
            self.assertTrue(all(counts[ref]['Elyon']==0 for ref in refs))
        self.assertEqual(self.counts('Gen',[('26:19','עֶלְיוֹן')])['26:19']['Elyon'],1)

    def test_divine_title_before_above_remains_checked(self):
        counts=self.counts('Ps',[('97:9','אַתָּה יְהוָה עֶלְיוֹן עַל כָּל הָאָרֶץ')])
        self.assertEqual(counts['97:9']['Elyon'],1)
        self.assertFalse(app.GOD_NAME_RENDERINGS['Elyon']['allowed'].search('You are exalted above the earth.'))
        self.assertTrue(app.GOD_NAME_RENDERINGS['Elyon']['allowed'].search('You are the Most High.'))

    def test_uppermost_object_is_not_divine_title(self):
        counts=self.counts('Gen',[('40:17','הָעֶלְיוֹן')])
        self.assertEqual(counts['40:17']['Elyon'],0)


if __name__=='__main__':unittest.main()
