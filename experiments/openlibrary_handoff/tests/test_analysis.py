"""Metric semantics: deduplicate errors and preserve incomplete/mismatched runs."""
from copy import deepcopy
import unittest

from experiments.openlibrary_handoff.analyze import resource_counts, summarize


class AnalysisTests(unittest.TestCase):
    def test_same_failed_request_is_counted_once_across_layers(self):
        event = {'event_id': 'one', 'type': 'resource.service_called', 'data': {
            'op': 'relink_edition', 'ok': False, 'mutated': False, 'error_code': 'PRECONDITION_FAILED'}}
        counts = resource_counts([event, deepcopy(event), {'type': 'operation.failed'},
                                  {'type': 'tool.returned'}])
        self.assertEqual(counts['requests'], 1)
        self.assertEqual(counts['errors'], 1)
        self.assertEqual(counts['committed_mutations'], {})

    def pair(self):
        a = {'arm': 'normal', 'inputs': {'seed': 'same', 'code': 'same'},
             'business_seconds': 10, 'business_complete': True, 'automatic_checks_passed': True}
        b = {**deepcopy(a), 'arm': 'handoff', 'business_seconds': 15, 'automatic_checks_passed': False}
        return {'pair_id': 'one', 'normal': a, 'handoff': b}

    def test_completed_business_with_failed_process_retains_measured_time(self):
        report = summarize([self.pair()])
        self.assertEqual(report['pairs'][0]['extra_business_seconds'], 5)
        self.assertEqual(report['groups']['handoff']['business_completed'], 1)
        self.assertEqual(report['groups']['handoff']['automatic_checks_passed'], 0)

    def test_mismatched_inputs_do_not_produce_aggregate_comparison(self):
        pair = self.pair()
        pair['handoff']['inputs']['code'] = 'different'
        report = summarize([pair])
        self.assertFalse(report['same_inputs'])
        self.assertEqual(report['groups'], {})
        self.assertIsNone(report['pairs'][0]['extra_business_seconds'])

    def test_missing_completion_is_not_zero_seconds(self):
        pair = self.pair()
        pair['handoff'].update(business_seconds=None, business_complete=False)
        report = summarize([pair])
        self.assertIsNone(report['pairs'][0]['extra_business_seconds'])
        self.assertIsNone(report['groups']['handoff']['mean_business_seconds'])
        self.assertEqual(report['groups']['handoff']['observed_completion_times'], 0)


if __name__ == '__main__':
    unittest.main()
