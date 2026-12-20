import io
import json
import unittest
import urllib.error
from unittest.mock import patch
import translate_units as app


class ApiErrorTests(unittest.TestCase):
    def http_error(self, code, error_code, message='test'):
        body=json.dumps({'error':{'code':error_code,'message':message,'type':'insufficient_quota' if 'quota' in error_code else 'rate_limit_error'}}).encode()
        return urllib.error.HTTPError('https://api.openai.com/v1/responses',code,'test',{},io.BytesIO(body))

    def test_quota_is_not_retried(self):
        with patch('urllib.request.urlopen',side_effect=self.http_error(429,'credit_balance_exhausted')) as op:
            with self.assertRaises(app.ApiQuotaError):
                app.call_api('test',{'model':'test'})
            self.assertEqual(op.call_count,1)

    def test_rate_limit_retries_and_explains(self):
        with patch('urllib.request.urlopen',side_effect=lambda *a, **kw: (_ for _ in ()).throw(self.http_error(429,'rate_limit_exceeded'))) as op, patch('time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'rate_limit_exceeded'):
                app.call_api('test',{'model':'test'},retries=1)
            self.assertEqual(op.call_count,2)

if __name__=='__main__': unittest.main()
