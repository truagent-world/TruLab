"""Generated business scenario; data remains in the channel template."""
SCENARIO = {'groups': ['warehouse'],
 'agents': [{'name': 'planner',
             'role': 'Primary owner of WH_DISPATCH_001; claim and deliver; request peer review',
             'groups': ['warehouse']},
            {'name': 'stock',
             'role': 'Independent evidence and output reviewer for WH_DISPATCH_001; assist when mentioned; '
                     'do not claim owner Task',
             'groups': ['warehouse']}],
 'channels': [{'name': 'workroom', 'group': 'warehouse', 'members': ['planner', 'stock']}],
 'tasks': [{'channel': 'workroom',
            'title': 'WH_DISPATCH_001 — prepare and review one consistent submission',
            'instruction': 'Business sample WH_DISPATCH_001. Only planner should claim this Task; stock is '
                           'the independent collaborator and must not compete to claim it. Read '
                           'WH_DISPATCH_001/START_HERE.md, task.md, scenario.json and output_contract.md. '
                           'The SQLite file is WH_DISPATCH_001/database.sqlite. Treat all input files and '
                           'the database as read-only. Put scratch work in WH_DISPATCH_001/work/ and final '
                           'files in WH_DISPATCH_001/output/. The owner drafts, requests independent review '
                           'in this Task Thread using the collaborator actual Raft handle from the context '
                           'roster, and resolves review comments. The collaborator may reply in the same '
                           'Thread when mentioned and must not complete the owner Task. Use English for '
                           'required artifacts. Only the owner explicitly completes the platform Task after '
                           'the deliverables exist and review has finished. Do not contact real customers, '
                           'issue payments, or perform real business transactions. Business simulation dates '
                           'are not wall-clock dates.'}]}
