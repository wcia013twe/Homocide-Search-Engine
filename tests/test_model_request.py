import unittest
from unittest.mock import Mock, patch
import requests
from research_app.model_request import invoke_model


class ModelRequestTests(unittest.TestCase):
    def response(self, status, retry_after=None):
        response = Mock(status_code=status, headers={'Retry-After': retry_after} if retry_after else {})
        if status >= 400:
            response.raise_for_status.side_effect = requests.HTTPError(str(status))
        response.json.return_value = {'choices': [], 'usage': {'input_tokens': 10}}
        return response

    def test_rate_limit_retries_same_request_and_records_each_attempt(self):
        client = Mock()
        client.config.host = 'https://example.invalid'
        usage = Mock()
        with patch('research_app.model_request.requests.post', side_effect=[self.response(429, '2'), self.response(200)]) as post, \
             patch('research_app.model_request.sleep') as sleep:
            result = invoke_model(client, 'model', {'messages': []}, usage)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0], post.call_args_list[1])
        self.assertEqual(usage.call_count, 2)
        usage.return_value.assert_called_once_with(usage=result['usage'])
        sleep.assert_called_once_with(2)

    def test_retry_bound_and_nonretryable_errors(self):
        client = Mock()
        client.config.host = 'https://example.invalid'
        for status, header, calls in ((429, None, 3), (429, '120', 1), (401, None, 1), (500, None, 1)):
            with self.subTest(status=status, header=header), \
                 patch('research_app.model_request.requests.post', return_value=self.response(status, header)) as post, \
                 patch('research_app.model_request.sleep'):
                with self.assertRaises(requests.HTTPError):
                    invoke_model(client, 'model', {})
                self.assertEqual(post.call_count, calls)
