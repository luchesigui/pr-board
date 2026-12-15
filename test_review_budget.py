import unittest
from unittest.mock import patch

from review_budget import quota_ok, review_model


class ReviewBudgetTests(unittest.TestCase):
    def setUp(self):
        self.small = dict(state='OPEN', isDraft=False, changedFiles=1, additions=12,
                          deletions=5, files=[{'path': 'docs/style-guide.md'}],
                          title='Tidy docs', body='', headRefName='docs/style-guide',
                          commits=[{'messageHeadline': 'Tidy docs', 'messageBody': ''}])

    def test_small_plain_docs_use_sonnet(self):
        self.assertEqual(review_model(self.small), 'sonnet')

    def test_risky_or_unknown_stays_on_opus(self):
        for change in (
            {'files': [{'path': 'docs/example.tsx'}]},
            {'files': [{'path': 'docs/payment.md'}]},
            {'files': [{'path': 'packages/shared/README.md'}]},
            {'files': [{'path': 'docs/CLAUDE.md'}]},
            {'additions': 46}, {'changedFiles': 2}, {'files': []},
            {'body': 'AB#42'}, {'title': 'Please match the Figma design'},
            {'commits': [{'messageBody': 'Acceptance criteria'}]},
            {'isDraft': True}, {'state': 'CLOSED'},
        ):
            with self.subTest(change=change):
                self.assertEqual(review_model(self.small | change), 'opus')
        self.assertEqual(review_model(None), 'opus')

    def test_quota_thresholds(self):
        self.assertTrue(quota_ok({'session': 80, 'weekly': 85}))
        self.assertFalse(quota_ok({'session': 81, 'weekly': 1}))
        self.assertFalse(quota_ok({'session': 1, 'weekly': 86}))
        self.assertFalse(quota_ok({'session': 1}))
        self.assertFalse(quota_ok({'session': -1, 'weekly': 50}))
        self.assertFalse(quota_ok({'session': float('nan'), 'weekly': 50}))

    def test_live_quota_json_shapes(self):
        from review_budget import claude_usage, codex_usage
        from pathlib import Path
        with patch('review_budget.command_json', return_value={
            'result': 'Current session: 79% used\nCurrent week (Sonnet only): 5% used\nCurrent week (all models): 84% used',
            'local_command': '/usage', 'is_error': False, 'total_cost_usd': 0,
        }):
            self.assertTrue(quota_ok(claude_usage(Path('/test/claude'))))
        with patch('review_budget.command_json', return_value={
            'provider': 'openai-codex', 'windows': [{'label': 'Session', 'used_percent': 10},
                                                     {'label': 'Weekly', 'used_percent': 95}],
        }):
            self.assertFalse(quota_ok(codex_usage(Path('/test/hermes'))))


if __name__ == '__main__':
    unittest.main()
