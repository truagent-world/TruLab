#!/usr/bin/env python3
"""Prepare five business templates for the Run/Task platform; never modify source data."""
import argparse
import hashlib
import json
from pathlib import Path
import pprint
import shutil

SPECS=[('administration','ADM_TRAVEL','ADM_TRAVEL_001','administration.sqlite','coordinator','reviewer'),
       ('ecommerce','EC_SUPPORT','EC_SUPPORT_001','ecommerce.sqlite','support','reviewer'),
       ('finance','FIN_PAYMENT','FIN_PAYMENT_001','finance.sqlite','analyst','reviewer'),
       ('medical','MED_HANDOVER','MED_HANDOVER_001','medical.sqlite','coordinator','reviewer'),
       ('warehouse','WH_DISPATCH','WH_DISPATCH_001','warehouse.sqlite','planner','stock')]

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()

def prepare(data,dest,databases_only=False):
    # Validate every input before publishing any template.
    for name,sample,task,db,owner,peer in SPECS:
        manifest=json.loads((data/'samples'/sample/'data_manifest.json').read_text())
        if digest(data/db)!=manifest['database_sha256']:raise ValueError(f'Database checksum mismatch: {db}')
    inventory=[]
    for name,sample,task,db,owner,peer in SPECS:
        folder=dest/'scenarios'/name
        if databases_only:
            business=json.loads((folder/'business.json').read_text())
            target=folder/'channels/workroom'/task/'database.sqlite'
            if business['database_sha256']!=digest(data/db):raise ValueError('Prepared template and Data versions disagree: '+name)
            if target.exists():
                if digest(target)!=business['database_sha256']:raise ValueError('Refusing to overwrite changed database: '+str(target))
            else:shutil.copyfile(data/db,target)
            for name_in_task in ('work', 'output'):
                (target.parent / name_in_task).mkdir(exist_ok=True)
            inventory.append({'scenario':name,**business})
            continue
        if folder.exists():raise ValueError(f'Refusing to overwrite existing scenario: {folder}')
        taskdir=folder/'channels'/'workroom'/task
        taskdir.mkdir(parents=True)
        for source in sorted((data/'samples'/sample).iterdir()):
            if source.is_file() and source.suffix in {'.md','.json','.txt'}:shutil.copyfile(source,taskdir/source.name)
        shutil.copyfile(data/db,taskdir/'database.sqlite')
        # Pre-create writable output directories; do not alter the business instructions.
        (taskdir/'output').mkdir();(taskdir/'work').mkdir()
        (taskdir/'output/.keep').write_text('');(taskdir/'work/.keep').write_text('')
        instruction=(f'Business sample {task}. Only {owner} should claim this Task; {peer} is the independent collaborator and must not compete to claim it. '
          f'Read {task}/START_HERE.md, task.md, scenario.json and output_contract.md. The SQLite file is {task}/database.sqlite. '
          f'Treat all input files and the database as read-only. Put scratch work in {task}/work/ and final files in {task}/output/. '
          'The owner drafts, requests independent review in this Task Thread using the collaborator actual Raft handle from the context roster, and resolves review comments. '
          'The collaborator may reply in the same Thread when mentioned and must not complete the owner Task. '
          'Use English for required artifacts. Only the owner explicitly completes the platform Task after the deliverables exist and review has finished. '
          'Do not contact real customers, issue payments, or perform real business transactions. Business simulation dates are not wall-clock dates.')
        config={'groups':[name],'agents':[{'name':owner,'role':f'Primary owner of {task}; claim and deliver; request peer review','groups':[name]},
                 {'name':peer,'role':f'Independent evidence and output reviewer for {task}; assist when mentioned; do not claim owner Task','groups':[name]}],
                'channels':[{'name':'workroom','group':name,'members':[owner,peer]}],
                'tasks':[{'channel':'workroom','title':task+' — prepare and review one consistent submission','instruction':instruction}]}
        (folder/'scenario.py').write_text('"""Generated business scenario; data remains in the channel template."""\nSCENARIO = '+pprint.pformat(config,width=110,sort_dicts=False)+'\n')
        business={'business_task_id':task,'case_id':json.loads((taskdir/'scenario.json').read_text()).get('case_id'),
                  'database_sha256':digest(taskdir/'database.sqlite'),'input_semantics':'read_only_by_instruction_not_os_enforced',
                  'owner':owner,'reviewer':peer}
        (folder/'business.json').write_text(json.dumps(business,ensure_ascii=False,indent=2)+'\n')
        inventory.append({'scenario':name,**business})
    # The five-seat case shares the warehouse ledger; its JSON package checks each input.
    five = dest / 'scenarios' / 'warehouse_five'
    if (five / 'scenario.json').is_file():
        ledger = five / 'sources/D/database.sqlite'
        manifest = json.loads((five / 'scenario.json').read_text())
        entry = next(item for item in manifest['files'] if item['path'] == 'sources/D/database.sqlite')
        if digest(data / 'warehouse.sqlite') != entry['sha256']:
            raise ValueError('Five-seat warehouse manifest and source ledger differ')
        if ledger.exists() and digest(ledger) != entry['sha256']:
            raise ValueError(f'Refusing to overwrite changed ledger: {ledger}')
        (five / 'sources').chmod(0o700)
        if not ledger.exists():
            shutil.copyfile(data / 'warehouse.sqlite', ledger)
        inventory.append({'scenario': 'warehouse_five', 'database_sha256': entry['sha256']})
    return inventory

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data',type=Path,required=True);p.add_argument('--dest',type=Path,required=True);p.add_argument('--databases-only',action='store_true')
    a=p.parse_args();print(json.dumps(prepare(a.data,a.dest,a.databases_only),ensure_ascii=False,indent=2))
