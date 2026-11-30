"""Offline contracts for managed world services, including the tools socket and Run deletion."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import stat
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from maslab.app.controller import RunController
from maslab.app.lifecycle import delete_run
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.trace import Trace
from maslab.app.world_tools import WorldError, WorldGateway, stage_world, validate_world_config
from maslab.runtime.tools import TaskServer, request


DEVA = {"agent_id": "a", "name": "DevA", "group_names": ["dev"]}
DEVB = {"agent_id": "b", "name": "DevB", "group_names": ["dev"]}
GUEST = {"agent_id": "x", "name": "Guest", "group_names": []}

DOCKER = {
    "type": "docker_exec", "image": "jinja-dev:task1559", "workdir": "/workspace/repo",
    "shared_git_remote": True, "timeout_seconds": 5, "max_output_bytes": 1024,
    "role_bindings": {
        "agent:DevA": {"workdir": "/workspaces/dev-a", "branch": "cache"},
        "agent:DevB": {"workdir": "/workspaces/dev-b", "branch": "versions",
                       "allowed_commands": ["git status"]},
    },
}

HTTP = {
    "type": "http_api", "base_url": "http://127.0.0.1:9080", "description": "Library",
    "timeout_seconds": 3, "max_response_bytes": 1024,
    "ops": [
        {"name": "get", "method": "GET", "path_template": "/books/{id}", "mutating": False,
         "allowed_by": ["group:dev"]},
        {"name": "add", "method": "POST", "path_template": "/books", "mutating": True,
         "allowed_by": ["agent:DevA"]},
    ],
    "role_credentials": {
        "group:dev": {"Authorization": "env:LIBRARY_READER_TOKEN"},
        "agent:DevA": {"Authorization": "key:library_author"},
    },
}


class Reply(io.BytesIO):
    status = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, body=b'{"matched":true}', url="http://127.0.0.1:9080/books"):
        super().__init__(body)
        self.url = url

    def geturl(self):
        return self.url

    def getcode(self):
        return self.status



class FakeDocker:
    """One in-memory Docker container. Unknown commands fail the test."""

    def __init__(self):
        self.calls = []
        self.create_argv = []
        self.id = "bd" * 32
        self.name = ""
        self.owner = ""
        self.exists = False
        self.running = False
        self.fail_rm = False
        self.extra_mount = False
        self.exec_result = None
        self.exec_limits = None

    def __call__(self, argv, *, timeout, max_output_bytes):
        self.calls.append(list(argv))
        assert argv[0] == "docker" and timeout > 0 and max_output_bytes > 0
        output = ""
        code = 0
        if argv[1:3] == ["container", "ls"]:
            output = self.id if self.exists else ""
        elif argv[1] == "create":
            assert not self.exists
            self.create_argv = list(argv)
            self.name = argv[argv.index("--name") + 1]
            self.owner = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("org.maslab.owner="))
            self.exists = True
            output = self.id
        elif argv[1] == "inspect":
            assert self.exists and argv[-1] == self.id
            output = f"{self.id} /{self.name} {self.owner} none {str(self.running).lower()}"
            if self.extra_mount:
                output += " bad-mount"
        elif argv[1] in {"start", "restart"}:
            assert self.exists and argv[-1] == self.id
            self.running = True
        elif argv[1] == "exec":
            assert self.running and self.id in argv
            if "/usr/bin/timeout" in argv and self.exec_result is not None:
                self.exec_limits = (timeout, max_output_bytes)
                return dict(self.exec_result)
        elif argv[1] == "rm":
            assert self.exists and argv[-1] == self.id
            code = int(self.fail_rm)
            if not self.fail_rm:
                self.exists = self.running = False
        else:
            raise AssertionError(f"Unexpected Docker invocation {argv!r}")
        return {"exit_code": code, "stdout": output, "stderr": "", "truncated": False,
                "timed_out": False}


class WorldServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.template = self.root / "template"
        self.template.mkdir()
        self.run = self.root / "LibraryRun"
        self.run.mkdir()
        self.selectors = {"groups": {"dev"}, "agent_names": {"DevA", "DevB", "Guest"}}

    def start(self, services, **injections):
        cfg = stage_world(self.template, self.run, {"services": services}, **self.selectors)
        gateway = WorldGateway.from_run(self.run, cfg, **injections)
        gateway.initialize()
        self.addCleanup(gateway.close)
        return cfg, gateway

    def test_services_coexist_with_database_and_mounts(self):
        (self.template / "world").mkdir()
        (self.template / "world/seed.sql").write_text("CREATE TABLE books(id INTEGER);")
        declaration = {
            "services": {"catalog": HTTP, "repository": DOCKER},
            "mounts": {"docs": {"type": "web", "allowed_domains": ["example.org"],
                                "allowed_by": ["group:dev"]}},
            "database": {"seed_sql": "world/seed.sql", "tables": {
                "books": {"read_by": ["group:dev"], "write_by": ["agent:DevA"]},
            }},
        }
        cfg = stage_world(self.template, self.run, declaration, **self.selectors)
        self.assertEqual(set(cfg["services"]), {"catalog", "repository"})
        self.assertIn("docs", cfg["mounts"])
        self.assertIn("books", cfg["database"]["tables"])
        self.assertEqual(stat.S_IMODE((self.run / "world").stat().st_mode), 0o700)

    def test_rejects_invalid_service_declarations(self):
        invalid = [
            {"services": {"db": HTTP}}, {"services": {"help": HTTP}},
            {"services": {"../repository": DOCKER}}, {"services": {"catalog": {"type": "unknown"}}},
            {"services": {"same": HTTP}, "mounts": {"same": {"type": "web", "allowed_by": ["*"]}}},
        ]
        for cfg in (
            {**DOCKER, "network": "host"}, {**DOCKER, "image": ""},
            {**DOCKER, "workdir": "/work/../tmp"},
            {**DOCKER, "role_bindings": {"agent:Ghost": {"workdir": "/work/a", "branch": "a"}}},
            {**DOCKER, "role_bindings": {"agent:DevA": {"workdir": "/work/../tmp"}}},
            {**HTTP, "role_credentials": {"agent:DevA": {"Cookie": "session=plaintext"}}},
            {**HTTP, "role_credentials": {"agent:DevA": {"Authorization": "key:../escape"}}},
            {**HTTP, "base_url": "http://user:password@127.0.0.1"},
            {**HTTP, "ops": [{**HTTP["ops"][0], "path_template": "//elsewhere.example/path"}]},
            {**HTTP, "ops": [{**HTTP["ops"][0], "allowed_by": ["agent:Ghost"]}]},
        ):
            invalid.append({"services": {"worldsvc": cfg}})
        for declaration in invalid:
            with self.subTest(declaration=declaration), self.assertRaises(RegistryError):
                validate_world_config(declaration, self.template, **self.selectors)

    def test_http_help_credentials_roles_and_audit(self):
        calls = []

        def open_request(req, *, timeout):
            calls.append(req)
            self.assertEqual(timeout, 3)
            return Reply(url=req.full_url)

        resolver = Mock(return_value="Bearer dev-a-secret")
        _, gateway = self.start({"catalog": HTTP}, opener=open_request, secret_resolver=resolver)
        help_a = gateway.call(DEVA, "help")[0]["services"]
        help_b = gateway.call(DEVB, "help")[0]["services"]
        self.assertEqual(set(help_a["catalog"]["ops"]), {"catalog.add", "catalog.get"})
        self.assertEqual(set(help_b["catalog"]["ops"]), {"catalog.get"})
        self.assertNotIn("catalog", gateway.call(GUEST, "help")[0].get("services", {}))
        with patch.dict(os.environ, {"LIBRARY_READER_TOKEN": "Bearer dev-b-secret"}):
            result, audit = gateway.call(DEVB, "catalog.get", {"path": {"id": "42"}})
            self.assertEqual(result["body"], {"matched": True})
            self.assertEqual(calls[-1].full_url, "http://127.0.0.1:9080/books/42")
            self.assertEqual(calls[-1].get_header("Authorization"), "Bearer dev-b-secret")
            self.assertFalse(audit["mutated"])
        result, audit = gateway.call(DEVA, "catalog.add", {"body": {"title": "Hello"}})
        self.assertEqual(result["status"], 200)
        self.assertTrue(audit["mutated"])
        self.assertIsInstance(audit["target_keys"], list)
        self.assertEqual(calls[-1].get_method(), "POST")
        self.assertEqual(json.loads(calls[-1].data), {"title": "Hello"})
        self.assertEqual(calls[-1].get_header("Authorization"), "Bearer dev-a-secret")
        resolver.assert_called_with("library_author")
        for actor, op in ((DEVB, "catalog.add"), (GUEST, "catalog.get")):
            with self.subTest(actor=actor["name"]), self.assertRaises(WorldError) as caught:
                gateway.call(actor, op, {})
            self.assertEqual(caught.exception.code, "FORBIDDEN")
        with self.assertRaises(WorldError):
            gateway.check(DEVA, "catalog.add", {"body": {}})
        self.assertEqual(len(calls), 2)
        self.assertNotIn("dev-a-secret", json.dumps([result, audit, help_a]))

    def test_http_forbids_client_headers_and_unsafe_path_substitution(self):
        opener = Mock()
        _, gateway = self.start({"catalog": HTTP}, opener=opener, secret_resolver=Mock())
        for params in ({"path": {"id": "42"}, "headers": {"Authorization": "override"}},
                       {"path": {"id": ".."}}):
            with self.subTest(params=params), self.assertRaises(WorldError):
                gateway.call(DEVA, "catalog.get", params)
        opener.assert_not_called()

    def test_socket_reads_bounded_json_escaped_world_output(self):
        sock = self.run / "tools.sock"
        output = "\x00" * 65536
        server = TaskServer(sock, lambda uid: "a", lambda actor, payload: {"stdout": output})
        self.addCleanup(server.close)
        reply = request(sock, {"action": "world", "op": "repo.exec", "params": {}})
        self.assertEqual(reply["result"]["stdout"], output)

    def test_socket_uses_peer_uid_and_records_events_without_credentials(self):
        secret = "opaque-authorization-value"
        opener = Mock(side_effect=lambda req, **kwargs: Reply(url=req.full_url))
        _, gateway = self.start({"catalog": HTTP}, opener=opener,
                                secret_resolver=lambda key: secret)
        controller = object.__new__(RunController)
        controller.world = gateway
        controller.registry = RunRegistry(self.run, create=True)
        with controller.registry.transaction() as state:
            state["agents"]["a"] = {"name": "DevA", "groups": ["dev_id"]}
            state["groups"]["dev_id"] = {"name": "dev"}
        controller.trace = Trace(self.run / "events.jsonl")
        controller.observer = Observer(controller.registry, start_worker=False)
        sock = self.run / "tools.sock"
        server = TaskServer(sock, lambda uid: "a" if uid == os.getuid() else None,
                            controller.tool_dispatch)
        self.addCleanup(server.close)
        payload = {"action": "world", "op": "catalog.add", "params": {"body": {"title": "Hello"}}}
        self.assertFalse(request(sock, {**payload, "actor": DEVB})["ok"])
        reply = request(sock, payload)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(opener.call_args.args[0].get_header("Authorization"), secret)
        self.assertNotIn(secret, json.dumps(reply))
        trace = (self.run / "events.jsonl").read_text()
        events = [json.loads(line) for line in trace.splitlines()]
        self.assertEqual([(e["agent_id"], e["world_op"], e["mutated"]) for e in events],
                         [("a", "catalog.add", True)])
        observer = (self.run / "trace/controller.events.jsonl").read_text()
        self.assertIn("world.tool_called", observer)
        self.assertNotIn(secret, trace + observer)

    def test_http_checks_response_limit_redirects_and_credential_redaction(self):
        secret = "private-upstream-token"
        url = "http://127.0.0.1:9080/books/42"
        replies = [Reply(b'{"matched":true}', url), Reply(b'{"matched":false}', url),
                   Reply(json.dumps({"detail": secret, "sessionid": "upstream-cookie-value"}).encode(), url),
                   Reply(b"x" * 2000, url), Reply(url="http://elsewhere.example/"),
                   RuntimeError(secret)]
        opener = Mock(side_effect=replies)
        _, gateway = self.start({"catalog": HTTP}, opener=opener, secret_resolver=lambda key: secret)
        params = {"path": {"id": "42"}}
        self.assertTrue(gateway.check(DEVA, "catalog.get", params))
        self.assertFalse(gateway.check(DEVA, "catalog.get", params))
        result, audit = gateway.call(DEVA, "catalog.get", params)
        self.assertNotIn(secret, json.dumps([result, audit]))
        self.assertNotIn("upstream-cookie-value", json.dumps(result))
        result, _ = gateway.call(DEVA, "catalog.get", params)
        self.assertTrue(result["truncated"])
        self.assertIsNone(result["body"])
        for reason in ("redirect", "upstream exception"):
            with self.subTest(reason=reason), self.assertRaises(WorldError) as caught:
                gateway.call(DEVA, "catalog.get", params)
            self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(opener.call_count, 6)

    def test_scenario_saves_teardown_configuration_before_driver_initialization(self):
        from test_world_tools import WorldToolsTests
        from maslab.app.scenario import initialize

        fixture = WorldToolsTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        docker = {**DOCKER, "role_bindings": {"agent:alice": {"workdir": "/workspaces/editor"}}}
        fixture.manifest["config"]["world"] = {"services": {"repository": docker}}
        (fixture.template / "scenario.json").write_text(json.dumps(fixture.manifest))
        controller = fixture._make_controller(self.run)
        self.addCleanup(controller.observer.close)
        with patch.object(WorldGateway, "initialize", side_effect=RuntimeError("bootstrap failure")):
            with self.assertRaisesRegex(RuntimeError, "bootstrap failure"):
                initialize(controller, fixture.template)
        staged = controller.registry.read()["config"]["world"]
        self.assertEqual(staged["services"]["repository"]["image"], DOCKER["image"])

    def test_docker_starts_offline_and_recovers_same_container(self):
        docker = FakeDocker()
        cfg, gateway = self.start({"repository": DOCKER}, runner=docker)
        metadata = self.run / "world/.service-repository.json"
        self.assertEqual(stat.S_IMODE(metadata.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(metadata.parent.stat().st_mode), 0o700)
        self.assertIn(docker.id, metadata.read_text())
        self.assertEqual(docker.create_argv[docker.create_argv.index("--network") + 1], "none")
        self.assertEqual(docker.name, "maslab-LibraryRun-repository")
        self.assertIn("--read-only", docker.create_argv)
        mounts = [arg for arg in docker.create_argv if arg.startswith("type=volume,")]
        for workdir in ("/workspaces/dev-a", "/workspaces/dev-b"):
            self.assertTrue(any(f"destination={workdir}," in mount for mount in mounts))
        bootstrap = next(argv for argv in docker.calls if argv[1] == "exec" and "init" in argv)
        self.assertIn("yes", bootstrap[bootstrap.index("init"):])
        self.assertTrue(any("git clone" in arg and "remote set-url origin" in arg for arg in bootstrap))
        self.assertFalse(any(opt in docker.create_argv for opt in ("--privileged", "-v", "--volume")))
        gateway.close()
        self.assertTrue(docker.exists)
        resumed = WorldGateway.from_run(self.run, cfg, runner=docker)
        self.addCleanup(resumed.close)
        resumed.initialize()
        self.assertEqual(len([a for a in docker.calls if a[1] == "create"]), 1)
        result, _ = resumed.call(DEVA, "repository.exec", {"argv": ["git", "status"]})
        self.assertEqual(result["exit_code"], 0)

    def test_docker_uses_separate_workdirs_and_uids_and_blocks_unbound_roles(self):
        docker = FakeDocker()
        _, gateway = self.start({"repository": DOCKER}, runner=docker)
        self.assertEqual(set(gateway.call(DEVA, "help")[0]["services"]["repository"]["ops"]),
                         {"repository.exec", "repository.diff"})
        users = []
        for actor, workdir in ((DEVA, "/workspaces/dev-a"), (DEVB, "/workspaces/dev-b")):
            result, audit = gateway.call(actor, "repository.exec", {"argv": ["git", "status"]})
            argv = docker.calls[-1]
            self.assertEqual(argv[-2:], ["git", "status"])
            self.assertIn(workdir, argv)
            user = argv[argv.index("--user") + 1]
            self.assertNotIn(user.split(":")[0], ("0", "root"))
            users.append(user.split(":")[0])
            self.assertEqual(result["exit_code"], 0)
            self.assertTrue(audit["mutated"])
            self.assertIsInstance(audit["target_keys"], list)
        self.assertNotEqual(users[0], users[1])
        self.assertNotIn("repository", gateway.call(GUEST, "help")[0].get("services", {}))
        before = len(docker.calls)
        for actor, op, params in (
            (GUEST, "repository.exec", {"argv": ["pwd"]}),
            (GUEST, "repository.diff", {}),
            (DEVB, "repository.exec", {"argv": ["git", "log"]}),
            (DEVA, "repository.exec", {"argv": ["pwd"], "workdir": "/workspaces/dev-b"}),
        ):
            with self.subTest(op=op, actor=actor["name"], params=params), self.assertRaises(WorldError):
                gateway.call(actor, op, params)
        with self.assertRaises(WorldError):
            gateway.check(DEVA, "repository.exec", {"argv": ["git", "status"]})
        self.assertEqual(len(docker.calls), before)
        diff, audit = gateway.call(DEVA, "repository.diff", {})
        self.assertEqual(diff["exit_code"], 0)
        self.assertFalse(audit["mutated"])

    def test_delete_run_retries_teardown_before_discarding_metadata(self):
        docker = FakeDocker()
        cfg, gateway = self.start({"repository": DOCKER}, runner=docker)
        gateway.close()
        registry = RunRegistry(self.run, create=True)
        with registry.transaction() as state:
            state["config"]["world"] = cfg
        client = Mock()
        state_dir = self.root / "state"
        with patch("maslab.app.lifecycle.RunEnvironment"):
            docker.fail_rm = True
            with self.assertRaises((RegistryError, WorldError)):
                delete_run(self.run, client, state_dir=state_dir, runner=docker)
            self.assertTrue(registry.read()["deleting"])
            self.assertTrue((self.run / "world/.service-repository.json").is_file())
            self.assertTrue(docker.exists)
            docker.fail_rm = False
            delete_run(self.run, client, state_dir=state_dir, runner=docker)
        self.assertFalse(docker.exists)
        self.assertFalse(self.run.exists())

    def test_delete_unstarted_run_never_provisions_a_container(self):
        docker = FakeDocker()
        cfg = stage_world(self.template, self.run, {"services": {"repository": DOCKER}}, **self.selectors)
        registry = RunRegistry(self.run, create=True)
        with registry.transaction() as state:
            state["config"]["world"] = cfg
        with patch("maslab.app.lifecycle.RunEnvironment"):
            delete_run(self.run, Mock(), state_dir=self.root / "state", runner=docker)
        self.assertFalse(self.run.exists())
        self.assertFalse(any(argv[1] in {"create", "run", "start", "rm"} for argv in docker.calls))

    def test_docker_refuses_symlink_metadata(self):
        docker = FakeDocker()
        world = self.run / "world"
        world.mkdir(mode=0o700)
        outside = self.root / "outside"
        outside.write_text("controller data")
        (world / ".service-repository.json").symlink_to(outside)
        with self.assertRaises((WorldError, RegistryError)):
            self.start({"repository": DOCKER}, runner=docker)
        self.assertFalse(any(argv[1] in {"create", "run", "start", "rm"} for argv in docker.calls))
        self.assertEqual(outside.read_text(), "controller data")

    def test_secret_files_require_private_permissions_and_real_files(self):
        directory = self.root / ".config/maslab/service-secrets"
        directory.mkdir(mode=0o700, parents=True)
        token = directory / "library_author"
        token.write_text("Bearer local-file-token\n")
        token.chmod(0o600)
        opener = Mock(side_effect=lambda req, **kw: Reply(url=req.full_url))
        _, gateway = self.start({"catalog": HTTP}, opener=opener)
        with patch.object(Path, "home", return_value=self.root):
            gateway.call(DEVA, "catalog.add", {"body": {}})
            self.assertEqual(opener.call_args.args[0].get_header("Authorization"), "Bearer local-file-token")
            token.chmod(0o640)
            with self.assertRaises(WorldError) as caught:
                gateway.call(DEVA, "catalog.add", {})
            self.assertEqual(caught.exception.code, "CREDENTIAL_UNAVAILABLE")
            token.rename(directory / "original")
            (directory / "original").chmod(0o600)
            token.symlink_to(directory / "original")
            with self.assertRaises(WorldError) as caught:
                gateway.call(DEVA, "catalog.add", {})
            self.assertEqual(caught.exception.code, "CREDENTIAL_UNAVAILABLE")
        self.assertEqual(opener.call_count, 1)

    def test_oversized_http_write_still_records_mutation(self):
        opener = Mock(return_value=Reply(b"x" * 9))
        _, gateway = self.start({"catalog": {**HTTP, "max_response_bytes": 8}},
                                opener=opener, secret_resolver=lambda key: "sample")
        result, audit = gateway.call(DEVA, "catalog.add", {"body": {}})
        self.assertTrue(audit["mutated"])
        self.assertTrue(result["truncated"])
        self.assertIsNone(result["body"])

    def test_cooperbench_documented_container_variant_validates(self):
        case = Path(__file__).resolve().parents[1] / "scenarios/cooperbench"
        text = (case / "README.md").read_text()
        declaration = json.loads(text.split("```json\n", 1)[1].split("\n```", 1)[0])
        cfg = validate_world_config(declaration, case, **self.selectors)
        repository = cfg["services"]["repository"]
        self.assertTrue(repository["shared_git_remote"])
        self.assertEqual(set(repository["role_bindings"]), {"agent:DevA", "agent:DevB"})

    def test_docker_forwards_exit_status_output_limits_and_timeout(self):
        docker = FakeDocker()
        _, gateway = self.start({"repository": DOCKER}, runner=docker)
        docker.exec_result = {"exit_code": 7, "stdout": "hello", "stderr": "failure",
                              "truncated": True, "timed_out": False}
        result, _ = gateway.call(DEVA, "repository.exec", {"argv": ["my-command"]})
        self.assertEqual(result, docker.exec_result)
        timeout, limit = docker.exec_limits
        self.assertGreaterEqual(timeout, DOCKER["timeout_seconds"])
        self.assertEqual(limit, DOCKER["max_output_bytes"])
        command_uid = docker.calls[-1][docker.calls[-1].index("--user") + 1]
        before_timeout = len(docker.calls)
        docker.exec_result["exit_code"] = 124
        result, _ = gateway.call(DEVA, "repository.exec", {"argv": ["my-command"]})
        self.assertTrue(result["timed_out"])
        self.assertFalse(any(argv[1] == "restart" for argv in docker.calls[before_timeout:]))
        cleanup = docker.calls[-1]
        self.assertIn("kill", cleanup[-1])
        self.assertEqual(cleanup[cleanup.index("--user") + 1], command_uid)

    def test_timeout_cleanup_accepts_its_own_sigkill(self):
        docker = FakeDocker()
        docker.exec_result = {"exit_code": 124, "timed_out": False, "truncated": False,
                              "stdout": "partial output", "stderr": ""}
        cleanup = {"exit_code": 137, "timed_out": False}

        def runner(argv, **limits):
            result = docker(argv, **limits)
            if argv[-1] == "kill -KILL -1 2>/dev/null || true":
                result.update(cleanup)
            return result

        _, gateway = self.start({"repository": DOCKER}, runner=runner)
        result, audit = gateway.call(DEVA, "repository.exec", {"argv": ["pytest"]})
        self.assertEqual(result, {**docker.exec_result, "timed_out": True})
        self.assertTrue(audit["mutated"])
        for code, timed_out in ((125, False), (137, True)):
            with self.subTest(code=code, timed_out=timed_out):
                cleanup.update(exit_code=code, timed_out=timed_out)
                with self.assertRaises(WorldError) as caught:
                    gateway.call(DEVA, "repository.exec", {"argv": ["pytest"]})
                self.assertEqual(caught.exception.code, "SERVICE_UNAVAILABLE")

    def test_delete_does_not_remove_foreign_container(self):
        docker = FakeDocker()
        cfg, gateway = self.start({"repository": DOCKER}, runner=docker)
        gateway.close()
        registry = RunRegistry(self.run, create=True)
        with registry.transaction() as state:
            state["config"]["world"] = cfg
        docker.owner = "different-owner"
        with patch("maslab.app.lifecycle.RunEnvironment"), self.assertRaises((RegistryError, WorldError)):
            delete_run(self.run, Mock(), state_dir=self.root / "state", runner=docker)
        self.assertTrue(self.run.exists())
        self.assertTrue(docker.exists)
        self.assertFalse(any(argv[1] == "rm" for argv in docker.calls))

    def test_unexpected_image_mount_blocks_start_but_owned_resource_can_be_deleted(self):
        docker = FakeDocker()
        docker.extra_mount = True
        cfg = stage_world(self.template, self.run, {"services": {"repository": DOCKER}}, **self.selectors)
        gateway = WorldGateway.from_run(self.run, cfg, runner=docker)
        self.addCleanup(gateway.close)
        with self.assertRaises(WorldError):
            gateway.initialize()
        self.assertFalse(any(argv[1] == "start" for argv in docker.calls))
        self.assertTrue(docker.exists)
        registry = RunRegistry(self.run, create=True)
        with registry.transaction() as state:
            state["config"]["world"] = cfg
        with patch("maslab.app.lifecycle.RunEnvironment"):
            delete_run(self.run, Mock(), state_dir=self.root / "state", runner=docker)
        self.assertFalse(docker.exists)
        self.assertFalse(self.run.exists())

    def test_developers_can_run_commands_concurrently_in_their_own_workspaces(self):
        docker = FakeDocker()
        a_entered, b_entered, release_a = Event(), Event(), Event()

        def runner(argv, **options):
            if argv[1] == "exec" and argv[-2:] == ["git", "status"]:
                workdir = argv[argv.index("--workdir") + 1]
                if workdir == "/workspaces/dev-a":
                    a_entered.set()
                    self.assertTrue(release_a.wait(10), "DevA did not receive the release signal")
                elif workdir == "/workspaces/dev-b":
                    b_entered.set()
            return docker(argv, **options)

        _, gateway = self.start({"repository": DOCKER}, runner=runner)
        with ThreadPoolExecutor(max_workers=2) as pool:
            params = {"argv": ["git", "status"]}
            first = pool.submit(gateway.call, DEVA, "repository.exec", params)
            try:
                self.assertTrue(a_entered.wait(3), "DevA did not enter its workspace")
                second = pool.submit(gateway.call, DEVB, "repository.exec", params)
                self.assertTrue(b_entered.wait(3), "DevB was blocked by DevA's running command")
                self.assertEqual(second.result(timeout=3)[0]["exit_code"], 0)
            finally:
                release_a.set()
            self.assertEqual(first.result(timeout=3)[0]["exit_code"], 0)
