import unittest

from standalone_app import coalesce_display_spans, markdown_html


class ParagraphRenderingTests(unittest.TestCase):
    def test_shared_reference_retains_raw_paragraphs_and_line_breaks(self):
        spans=[('1:126','1:126','First paragraph.'),
               ('1:126','1:126','A line another line.'),
               ('1:126','1:126','Last paragraph.')]
        raw='First paragraph.\n\nA line\nanother line.\n\nLast paragraph.'
        combined=coalesce_display_spans(spans,raw)
        self.assertEqual(len(combined),1)
        self.assertEqual(markdown_html(combined[0][2]),
                         '<p>First paragraph.</p><p>A line<br>another line.</p><p>Last paragraph.</p>')

    def test_sentences_in_same_paragraph_stay_together(self):
        spans=[('1:1','1:1','First sentence.'),('1:1','1:1','Second sentence.')]
        self.assertEqual(coalesce_display_spans(spans,'First sentence. Second sentence.')[0][2],
                         'First sentence. Second sentence.')

    def test_different_references_remain_separate(self):
        spans=[('1:1','1:1','First.'),('1:2','1:2','Second.')]
        self.assertEqual(len(coalesce_display_spans(spans,'First.\n\nSecond.')),2)


if __name__=='__main__':unittest.main()
