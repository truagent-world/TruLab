"""Generated business scenario; data remains in the channel template."""
SCENARIO = {'groups': ['administration'],
 'agents': [{'name': 'coordinator',
             'role': 'Primary owner of ADM_TRAVEL_001; claim and deliver; request peer review',
             'groups': ['administration']},
            {'name': 'reviewer',
             'role': 'Independent evidence and output reviewer for ADM_TRAVEL_001; assist when mentioned; do '
                     'not claim owner Task',
             'groups': ['administration']}],
 'channels': [{'name': 'workroom', 'group': 'administration', 'members': ['coordinator', 'reviewer']}],
 'tasks': [{'channel': 'workroom',
            'title': 'ADM_TRAVEL_001 — prepare and review one consistent submission',
            'instruction': 'Business sample ADM_TRAVEL_001. Only coordinator should claim this Task; '
                           'reviewer is the independent collaborator and must not compete to claim it. Read '
                           'ADM_TRAVEL_001/START_HERE.md, task.md, scenario.json and output_contract.md. The '
                           'SQLite file is ADM_TRAVEL_001/database.sqlite. Treat all input files and the '
                           'database as read-only. Put scratch work in ADM_TRAVEL_001/work/ and final files '
                           'in ADM_TRAVEL_001/output/. The owner drafts, requests independent review in this '
                           'Task Thread using the collaborator actual Raft handle from the context roster, '
                           'and resolves review comments. The collaborator may reply in the same Thread when '
                           'mentioned and must not complete the owner Task. Use English for required '
                           'artifacts. Only the owner explicitly completes the platform Task after the '
                           'deliverables exist and review has finished. Do not contact real customers, issue '
                           'payments, or perform real business transactions. Business simulation dates are '
                           'not wall-clock dates.'}]}
