from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from maslab.app.controller import RunController
from maslab.app.registry import RunRegistry, RegistryError
from maslab.app.scenario import initialize, load_scenario, scenario_path
from maslab.app.tasks import Tasks
from maslab.runtime.environment import RunEnvironment


class World:
    def __init__(self):
        self.channels={}; self.members={}; self.agents={}; self.roots={}
    def create_channel(self,name,**kwargs):
        cid=f'C{len(self.channels)}'; self.channels[cid]={'id':cid,'name':name,'type':'channel'}; self.members[cid]=set()
        return self.channels[cid]
    def create_agent(self,name,**kwargs):
        aid=f'A{len(self.agents)}'; self.agents[aid]={'id':aid,'name':name}; return self.agents[aid]
    def add_agent(self,cid,aid): self.members[cid].add(aid)
    def remove_agent(self,cid,aid): self.members[cid].discard(aid)
    def agent_members(self,cid): return [{'id':aid} for aid in self.members[cid]]
    def post_message(self,cid,body,random_id):
        return self.roots.setdefault(random_id,{'id':f'M{len(self.roots)}'})
    def create_thread(self,cid,rid):
        tid='T'+rid
        self.channels[tid]={'id':tid,'type':'thread','parentChannelId':cid,'parentMessageId':rid}
        return {'threadChannelId':tid}
    def get_channel(self,cid): return self.channels[cid]


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name).resolve(); self.root=self.base/'runs'/'R'
        c=self.c=object.__new__(RunController)
        c.registry=RunRegistry(self.root,create=True); c.client=World(); c.lock=threading.RLock()
        c.env=RunEnvironment(self.root,self.base/'state')
        def ensure_groups(gid): ((self.root/'groups'/gid).resolve()).mkdir(parents=True,exist_ok=True)
        def ensure_channels(items,force=False):
            (self.root/'public').mkdir(exist_ok=True)
            for cid,_ in items:
                c.env.paths(cid).channel_dir.mkdir(parents=True,exist_ok=True)
        c.env.ensure_group=ensure_groups; c.env.ensure_channels=ensure_channels
        for name in ['ensure_agent','grant_channel','grant_group','revoke_group','revoke_channel','stop_agent']:
            setattr(c.env,name,Mock())
        c.tasks=Tasks(c.registry,c.client,c.require_member); c.reload(); c._note=Mock()
        self.config={'groups':['teachers'],'agents':[{'name':'alice','role':'teacher','groups':['teachers']}],
                     'channels':[{'name':'office','members':['alice']}],
                     'tasks':[{'channel':'teachers','title':'整理课程','instruction':'读取 roster.csv'}]}
        self.template=self.base/'scenarios'/'demo_school'; self.template.mkdir(parents=True)
        self.write_config(self.config)
        for name in ['public','groups/teachers','channels/office']:
            p=self.template/name; p.mkdir(parents=True); (p/'roster.csv').write_text('student,course\nS1,math\n')
    def write_config(self,value): (self.template/'scenario.py').write_text('SCENARIO = '+repr(value))

    def test_new_scenario_group_is_one_channel_with_its_own_task_and_files(self):
        initialize(self.c,scenario_path('demo_school',self.template.parent))
        s=self.c.registry.read(); gid=next(iter(s['groups'])); cid=s['groups'][gid]['channel_id']
        self.assertEqual(s['groups'][gid]['default_channels'],[])
        self.assertEqual(len(s['channels']),2)
        self.assertEqual(s['channels'][cid]['kind'],'group')
        self.assertEqual(next(iter(s['tasks'].values()))['channel_id'],cid)
        self.assertEqual(self.c.env.paths(cid).channel_dir,self.root/'groups'/gid)
        self.assertTrue((self.c.env.paths(cid).channel_dir/'roster.csv').exists())
        aid=next(iter(s['agents'])); self.assertIn(aid,self.c.client.members[cid])
        self.c.leave_group(aid,gid)
        self.assertNotIn(aid,self.c.client.members[cid])
        office=next(k for k,v in s['channels'].items() if v['name']=='office')
        self.assertIn(aid,self.c.client.members[office])

    def test_invalid_references_fail_before_external_entities(self):
        cases=[]
        for field,key,value in [('agents','groups',['typo']),('channels','group','typo'),('channels','members',['typo']),('tasks','channel','typo')]:
            cfg=deepcopy(self.config); cfg[field][0][key]=value; cases.append(cfg)
        cfg=deepcopy(self.config); cfg['channels'].append({'name':'teachers'}); cases.append(cfg)
        for cfg in cases:
            self.write_config(cfg)
            with self.assertRaises(RegistryError): initialize(self.c,self.template)
            self.assertEqual(self.c.client.channels,{})
        self.write_config(self.config)
        (self.template/'groups'/'typo').mkdir()
        with self.assertRaises(RegistryError): initialize(self.c,self.template)
        self.assertEqual(self.c.client.channels,{})

    def test_wrong_scenario_is_rejected_and_resume_preserves_agent_files(self):
        initialize(self.c,self.template)
        gid=next(iter(self.c.registry.read()['groups'])); file=self.root/'groups'/gid/'roster.csv'; file.write_text('Agent edit')
        before=self.c.registry.path.read_bytes()
        with self.assertRaises(RegistryError): initialize(self.c,self.template.parent/'hospital')
        self.assertEqual(self.c.registry.path.read_bytes(),before)
        initialize(self.c,self.template)
        self.assertEqual(file.read_text(),'Agent edit')

    def test_failed_copy_has_no_partial_target_and_retries_without_duplicate_tasks(self):
        with patch('maslab.app.scenario.shutil.copyfileobj',side_effect=OSError('disk full')):
            with self.assertRaises(OSError): initialize(self.c,self.template)
        self.assertFalse((self.root/'public'/'roster.csv').exists())
        self.assertEqual(list(self.root.rglob('.seed-*')),[])
        initialize(self.c,self.template)
        initialize(self.c,self.template)
        self.assertEqual(len(self.c.registry.read()['tasks']),1)

    def test_changed_partial_template_is_rejected(self):
        with patch('maslab.app.scenario.shutil.copyfileobj',side_effect=OSError('disk full')):
            with self.assertRaises(OSError): initialize(self.c,self.template)
        self.config['agents'][0]['role']='changed'; self.write_config(self.config)
        with self.assertRaisesRegex(RegistryError,'模板已改变'): initialize(self.c,self.template)

    def test_source_and_target_symlinks_are_rejected(self):
        with self.assertRaises(RegistryError): scenario_path('../demo_school',self.template.parent)
        link=self.template/'public'/'link'; link.symlink_to('/etc/passwd')
        with self.assertRaises(RegistryError): initialize(self.c,self.template)
        link.unlink()
        (self.root/'public').symlink_to(self.template/'public',target_is_directory=True)
        with self.assertRaises(RegistryError): initialize(self.c,self.template)

    def test_legacy_group_channels_remain_and_group_mapping_is_idempotent(self):
        with self.c.registry.transaction() as state:
            state['groups']['old']={'name':'teachers','default_channels':[]}
        old=self.c.create_channel('teachers-general','old')
        with self.c.registry.transaction() as state: state['groups']['old']['default_channels']=[old]
        gid=self.c.create_group('teachers'); again=self.c.create_group('teachers')
        self.assertEqual(gid,again)
        state=self.c.registry.read(); self.assertIn(old,state['channels'])
        self.assertEqual(len(state['channels']),2)
        self.assertEqual(state['groups']['old']['default_channels'],[old])
