from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from test_run import FakeTaskBoard

from maslab.app.controller import RunController
from maslab.app.registry import RunRegistry, RegistryError
from maslab.app.scenario import initialize, load_scenario, scenario_path
from maslab.app.tasks import Tasks
from maslab.runtime.environment import EnvError, RunEnvironment


class World:
    def __init__(self):
        self.channels={}; self.members={}; self.agents={}; self.roots={}
        self.board = FakeTaskBoard()
        self.sync_native_task = self.board.client.sync_native_task
    def create_channel(self,name,**kwargs):
        cid=f'C{len(self.channels)}'; self.channels[cid]={'id':cid,'name':name,'type':'channel'}; self.members[cid]=set()
        return self.channels[cid]
    def create_agent(self,name,**kwargs):
        aid=f'A{len(self.agents)}'; self.agents[aid]={'id':aid,'name':name}; return self.agents[aid]
    def add_agent(self,cid,aid): self.members[cid].add(aid)
    def remove_agent(self,cid,aid): self.members[cid].discard(aid)
    def agent_members(self,cid): return [{'id':aid} for aid in self.members[cid]]
    def post_message(self,cid,body,random_id):
        message = self.roots.setdefault(random_id,{'id':f'M{len(self.roots)}'})
        self.board.message_channels[message['id']] = cid
        return message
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
        self.config={'groups':['operations'],'agents':[{'name':'alice','role':'coordinator','groups':['operations']}],
                     'channels':[{'name':'office','members':['alice']}],
                     'tasks':[{'channel':'operations','title':'核对订单','instruction':'读取 orders.csv'}]}
        self.template=self.base/'scenarios'/'sample_team'; self.template.mkdir(parents=True)
        self.write_config(self.config)
        for name in ['public','groups/operations','channels/office']:
            p=self.template/name; p.mkdir(parents=True); (p/'orders.csv').write_text('order,units\nA1,10\n')
    def write_config(self,value): (self.template/'scenario.py').write_text('SCENARIO = '+repr(value))

    def test_new_scenario_group_is_one_channel_with_its_own_task_and_files(self):
        initialize(self.c,scenario_path('sample_team',self.template.parent))
        s=self.c.registry.read(); gid=next(iter(s['groups'])); cid=s['groups'][gid]['channel_id']
        self.assertEqual(s['groups'][gid]['default_channels'],[])
        self.assertEqual(len(s['channels']),2)
        self.assertEqual(s['channels'][cid]['kind'],'group')
        self.assertEqual(next(iter(s['tasks'].values()))['channel_id'],cid)
        self.assertEqual(self.c.env.paths(cid).channel_dir,self.root/'groups'/gid)
        self.assertTrue((self.c.env.paths(cid).channel_dir/'orders.csv').exists())
        aid=next(iter(s['agents'])); self.assertIn(aid,self.c.client.members[cid])
        self.c.leave_group(aid,gid)
        self.assertNotIn(aid,self.c.client.members[cid])
        office=next(k for k,v in s['channels'].items() if v['name']=='office')
        self.assertIn(aid,self.c.client.members[office])

    def test_invalid_references_fail_before_external_entities(self):
        cases=[]
        for field,key,value in [('agents','groups',['typo']),('channels','group','typo'),('channels','members',['typo']),('tasks','channel','typo')]:
            cfg=deepcopy(self.config); cfg[field][0][key]=value; cases.append(cfg)
        cfg=deepcopy(self.config); cfg['channels'].append({'name':'operations'}); cases.append(cfg)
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
        gid=next(iter(self.c.registry.read()['groups'])); file=self.root/'groups'/gid/'orders.csv'; file.write_text('Agent edit')
        before=self.c.registry.path.read_bytes()
        with self.assertRaises(RegistryError): initialize(self.c,self.template.parent/'hospital')
        self.assertEqual(self.c.registry.path.read_bytes(),before)
        initialize(self.c,self.template)
        self.assertEqual(file.read_text(),'Agent edit')

    @unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('setfacl'), 'Linux ACL test')
    def test_personal_sources_are_private_readonly_and_follow_the_agent(self):
        self.config['agents'].append({'name': 'bob'})
        self.config['tasks'] = []
        self.write_config(self.config)
        for name in ('alice', 'bob'):
            inbox = self.template / 'sources' / name / 'inbox'
            inbox.mkdir(parents=True)
            (inbox / 'order.txt').write_text(name)
        env = self.c.env
        env._agent_account = lambda aid: {'user': aid, 'gid': 65000 + int(aid[1:])}
        env._sudo_output = Mock(return_value='0 0 -1 -1 original')
        initialize(self.c, self.template)
        agents = self.c.registry.read()['agents']
        for aid, agent in agents.items():
            sources = env.source_path(aid)
            seeded = sources / 'inbox/order.txt'
            self.assertEqual(seeded.read_text(), agent['name'])
            self.assertEqual(seeded.stat().st_mode & 0o022, 0)
            acl = subprocess.check_output(['getfacl', '-ncp', str(sources)], text=True)
            self.assertIn(f"group:{env._agent_account(aid)['gid']}:r-x", acl)
            self.assertIn("other::---", acl)
            for target in ('T1', 'T2'):
                run = env.agent_run('C', target, aid, [])
                self.assertEqual(set(run.add_dirs), {env.data_root / 'public', sources})
                self.assertFalse(sources.is_relative_to(run.dsh_home))
        self.assertEqual(env._sudo_output.call_count, 2)
        alice_copy = env.source_path('A0') / 'inbox/order.txt'
        alice_copy.write_text('kept across restart')  # controller owns the copy
        initialize(self.c, self.template)
        self.assertEqual(alice_copy.read_text(), 'kept across restart')

    def test_unknown_or_exposed_personal_sources_rejected(self):
        inbox = self.template / 'sources' / 'typo'
        inbox.mkdir(parents=True)
        with self.assertRaisesRegex(RegistryError, 'sources/typo'):
            load_scenario(self.template)
        inbox.rename(inbox.with_name('alice'))
        letter = self.template / 'sources/alice/order.txt'
        letter.write_text('original')
        env = self.c.env
        env._agent_account = Mock(return_value={'user': 'bob'})
        env._sudo_output = Mock(return_value=f'1 0 1 1 {letter}')
        with self.assertRaisesRegex(EnvError, 'bob 可直接读取'):
            env.check_source_originals(self.template / 'sources', {'alice': 'A0', 'bob': 'A1'})
        env._agent_account.assert_called_once_with('A1')

    def test_hidden_roots_probed_and_tools_cli_path_prefers_installed_helper(self):
        from maslab.runtime import environment as env_mod
        events_dir = self.template / 'events'
        events_dir.mkdir(parents=True)
        ev_file = events_dir / 'wave.md'
        ev_file.write_text('secret')
        env = self.c.env
        env._agent_account = Mock(return_value={'user': 'alice'})
        env._sudo_output = Mock(return_value=f'1 0 1 1 {ev_file}')
        with self.assertRaisesRegex(EnvError, 'alice 可直接读取敏感目录'):
            env.check_source_originals(self.template / 'sources', {'alice': 'A0'}, extra_hidden_roots=[events_dir])

        with patch.object(env_mod, 'TOOLS_HELPER', self.base / 'missing_tools.py'):
            self.assertEqual(env.tools_cli_path(), env_mod.TOOLS_SOURCE)
        installed_tools = self.base / 'installed_tools.py'
        installed_tools.write_text('#!/usr/bin/python3\n')
        with patch.object(env_mod, 'TOOLS_HELPER', installed_tools):
            self.assertEqual(env.tools_cli_path(), installed_tools)

    def test_failed_copy_has_no_partial_target_and_retries_without_duplicate_tasks(self):
        with patch('maslab.app.scenario.shutil.copyfileobj',side_effect=OSError('disk full')):
            with self.assertRaises(OSError): initialize(self.c,self.template)
        self.assertFalse((self.root/'public'/'orders.csv').exists())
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
        with self.assertRaises(RegistryError): scenario_path('../sample_team',self.template.parent)
        link=self.template/'public'/'link'; link.symlink_to('/etc/passwd')
        with self.assertRaises(RegistryError): initialize(self.c,self.template)
        link.unlink()
        (self.root/'public').symlink_to(self.template/'public',target_is_directory=True)
        with self.assertRaises(RegistryError): initialize(self.c,self.template)

    def test_legacy_group_channels_remain_and_group_mapping_is_idempotent(self):
        with self.c.registry.transaction() as state:
            state['groups']['old']={'name':'operations','default_channels':[]}
        old=self.c.create_channel('operations-general','old')
        with self.c.registry.transaction() as state: state['groups']['old']['default_channels']=[old]
        gid=self.c.create_group('operations'); again=self.c.create_group('operations')
        self.assertEqual(gid,again)
        state=self.c.registry.read(); self.assertIn(old,state['channels'])
        self.assertEqual(len(state['channels']),2)
        self.assertEqual(state['groups']['old']['default_channels'],[old])
