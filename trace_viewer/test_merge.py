import unittest
from merge_traces import merge


class MergeTests(unittest.TestCase):
    def base(self):
        events=[]
        for kind,t in [('harness.started',1),('harness.session_bound',2),('harness.ended',3)]:
            events.append({'event_id':kind,'run_id':'r','invocation_id':'i','agent_id':'a','channel_id':'c',
                'type':kind,'session_id':'s' if kind!='harness.started' else None,
                'occurred_at':f'2026-01-01T00:00:0{t}+00:00','data':{'attempt_id':'attempt'}})
        return {'events':events}

    def test_exact_session_and_interval(self):
        raw={'type':'step/start','seq':1,'time':1767225602000,'data':{'turn':1,'step':1}}
        result=merge(self.base(),{'s':[raw,raw],'wrong-session':[raw]})
        self.assertEqual(result['merge_stats']['native_events'],1)
        event=next(e for e in result['events'] if e.get('source')=='dsh')
        self.assertEqual(event['invocation_id'],'i')
        self.assertIsNone(event['clock_id'])

    def test_live_observation_dedup_and_experiment_identity(self):
        controller=self.base()
        for e in controller['events']:
            e.update(task_id='task',experiment_id='exp')
        raw={'type':'step/start','seq':1,'time':1767225602000,'data':{'step':1}}
        first=merge(controller,{'s':[raw]})
        native=next(e for e in first['events'] if e.get('source')=='dsh')
        self.assertEqual((native['task_id'],native['experiment_id']),('task','exp'))
        native['data'].update(attempt_id='attempt',observation_semantics='stdout_receipt')
        controller['events'].append(native)
        self.assertEqual(merge(controller,{'s':[raw]})['merge_stats']['native_events'],0)
        # Transport completion never implies all internal native events were streamed.
        controller['events'].append({'event_id':'stream','run_id':'r','invocation_id':'i',
            'type':'harness.stream_ended','occurred_at':'2026-01-01T00:00:03Z',
            'data':{'attempt_id':'attempt','complete':True}})
        self.assertEqual(merge(controller,{'s':[{**raw,'seq':2}]})['merge_stats']['native_events'],1)

    def test_outside_and_ambiguous_not_guessed(self):
        raw={'type':'step/start','seq':1,'time':1767225610000,'data':{}}
        result=merge(self.base(),{'s':[raw]})
        self.assertEqual(result['merge_stats']['unassigned'],1)
        base=self.base();base['events'] += [{**e,'event_id':e['event_id']+'2','invocation_id':'i2'} for e in list(base['events'])]
        raw['time']=1767225602000
        result=merge(base,{'s':[raw]})
        self.assertEqual(result['merge_stats']['native_events'],0)
        self.assertEqual(result['merge_stats']['unassigned'],1)

if __name__=='__main__':unittest.main()
