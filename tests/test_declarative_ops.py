"""Offline contract, security, invariant, and concurrency tests for declarative world operations."""
from __future__ import annotations

from copy import deepcopy
import io
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from maslab.__main__ import main as cli_main
from maslab.app.controller import RunController
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import initialize, load_template
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.app.world import WorldError, WorldGateway, scan_sql_statement, stage_world
from maslab.runtime.environment import RunEnvironment
from test_scenario import World


SEED_SQL = """
CREATE TABLE accounts (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    balance INTEGER NOT NULL,
    frozen INTEGER NOT NULL DEFAULT 0,
    rev INTEGER NOT NULL
);
CREATE TABLE items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    stock INTEGER NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    rev INTEGER NOT NULL
);
CREATE TABLE audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    actor TEXT NOT NULL,
    op TEXT NOT NULL,
    target_id TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
INSERT INTO accounts VALUES ('acc-1', 'alice', 100, 0, 1);
INSERT INTO accounts VALUES ('acc-2', 'bob', 20, 0, 1);
INSERT INTO items VALUES ('item-1', 'Widget', 5, '["hardware","sale"]', 1);
INSERT INTO items VALUES ('item-2', 'Gadget', 0, '["electronics"]', 1);
"""

INVARIANTS = [
    {
        "id": "non_negative_balance",
        "assert_sql": "SELECT NOT EXISTS (SELECT 1 FROM accounts WHERE balance < 0)",
        "error_code": "INVARIANT_VIOLATION",
        "message": "账户余额不能为负",
    },
    {
        "id": "non_negative_stock",
        "assert_sql": "SELECT NOT EXISTS (SELECT 1 FROM items WHERE stock < 0)",
        "error_code": "INVARIANT_VIOLATION",
        "message": "商品库存不能为负",
    },
]

OPERATIONS = {
    "get_item": {
        "kind": "read",
        "description": "按主键读取商品库存与版本",
        "params": {
            "id": {"type": "string", "required": True, "regex": r"^item-\d+$"},
        },
        "sql": "SELECT id, title, stock, tags_json, rev FROM items WHERE id = :id",
        "cardinality": "one",
        "not_found_message": "商品不存在",
        "target_key_template": "items:{id}",
    },
    "list_items": {
        "kind": "read",
        "description": "按标签或库存条件列出商品",
        "params": {
            "tag": {"type": "string", "required": False, "not_blank": True},
            "min_stock": {"type": "int", "default": 0, "min": 0},
        },
        "sql": (
            "SELECT id, title, stock, rev FROM items "
            "WHERE stock >= :min_stock "
            "AND (:tag IS NULL OR EXISTS (SELECT 1 FROM json_each(tags_json) WHERE value = :tag)) "
            "ORDER BY id ASC"
        ),
        "cardinality": "many",
        "target_key_template": "items:{id}",
    },
    "reserve_item": {
        "kind": "write",
        "description": "扣减库存并写入审计日志",
        "allowed_by": ["group:editors"],
        "supports_dry_run": True,
        "params": {
            "item_id": {"type": "string", "required": True, "regex": r"^item-\d+$"},
            "qty": {"type": "int", "required": True, "min": 1, "max": 10},
            "expected_rev": {"type": "int", "required": False, "min": 0},
            "note": {"type": "string", "default": "reserved", "not_blank": True, "max_length": 80},
            "tags": {"type": "json", "required": False},
        },
        "guards": [
            {
                "alias": "item",
                "table": "items",
                "key": {"id": ":item_id"},
                "expected_rev": ":expected_rev",
                "target_key": "items:{item_id}",
            }
        ],
        "preconditions": [
            {
                "assert_sql": "SELECT stock >= :qty FROM items WHERE id = :item_id",
                "error_code": "INSUFFICIENT_STOCK",
                "message": "库存不足，无法预留",
            }
        ],
        "allowed_write_tables": ["items", "audit_log"],
        "steps": [
            {
                "sql": (
                    "UPDATE items SET stock = stock - :qty, "
                    "tags_json = COALESCE(:tags, tags_json), "
                    "rev = :_guard_item_next_rev "
                    "WHERE id = :item_id"
                ),
                "expect_rowcount": 1,
            },
            {
                "sql": (
                    "INSERT INTO audit_log (event_id, actor, op, target_id, note, created_at) "
                    "VALUES ('aud-' || :_uuid12, :_actor_name, 'reserve_item', :item_id, :note, :_now_iso)"
                ),
                "expect_rowcount": 1,
            },
        ],
        "returns_sql": "SELECT id, title, stock, tags_json, rev FROM items WHERE id = :item_id",
        "target_keys": ["items:{item_id}"],
    },
    "transfer_balance": {
        "kind": "write",
        "description": "在两个账户间原子转账（由全局不变式兜底非负余额）",
        "allowed_by": ["group:editors"],
        "supports_dry_run": True,
        "params": {
            "from_id": {"type": "string", "required": True},
            "to_id": {"type": "string", "required": True},
            "amount": {"type": "int", "required": True, "min": 1},
            "mode_tag": {"type": "string", "default": "normal", "enum": ["normal", "urgent"]},
        },
        "guards": [
            {"alias": "src", "table": "accounts", "key": {"id": ":from_id"}, "target_key": "accounts:{from_id}"},
            {"alias": "dst", "table": "accounts", "key": {"id": ":to_id"}, "target_key": "accounts:{to_id}"},
        ],
        "preconditions": [
            {
                "assert_sql": "SELECT :from_id != :to_id",
                "error_code": "VALIDATION_ERROR",
                "message": "转出与转入账户不能相同",
            }
        ],
        "steps": [
            {
                "sql": "UPDATE accounts SET balance = balance - :amount, rev = :_guard_src_next_rev WHERE id = :from_id",
                "expect_rowcount": 1,
            },
            {
                "sql": "UPDATE accounts SET balance = balance + :amount, rev = :_guard_dst_next_rev WHERE id = :to_id",
                "expect_rowcount": 1,
            },
        ],
        "returns_sql": (
            "SELECT a.balance AS from_balance, b.balance AS to_balance "
            "FROM accounts a, accounts b WHERE a.id = :from_id AND b.id = :to_id"
        ),
    },
    "admin_adjust": {
        "kind": "write",
        "description": "系统内部补货操作",
        "allowed_by": ["system"],
        "params": {
            "item_id": {"type": "string", "required": True},
            "delta": {"type": "int", "required": True},
        },
        "steps": [
            {
                "sql": "UPDATE items SET stock = stock + :delta, rev = rev + 1 WHERE id = :item_id",
                "expect_rowcount": 1,
            }
        ],
        "returns_sql": "SELECT id, stock, rev FROM items WHERE id = :item_id",
        "target_keys": ["items:{item_id}"],
    },
}


ALICE = {"agent_id": "a1", "name": "alice", "group_names": ["editors"], "is_system": False}
VIEWER = {"agent_id": "v1", "name": "viewer", "group_names": ["viewers"], "is_system": False}
SYSTEM = {"agent_id": None, "name": "system", "group_names": [], "is_system": True}


class DeclarativeOpsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.template = self.root / "tpl"
        (self.template / "world").mkdir(parents=True)
        (self.template / "world/seed.sql").write_text(SEED_SQL, encoding="utf-8")
        self.run_dir = self.root / "runs/DeclRun"
        self.run_dir.mkdir(parents=True)
        self.manifest = {
            "schema_version": "2.0",
            "id": "decl_demo",
            "version": "1.0.0",
            "title": "Declarative Ops Demo",
            "description": "No-code SQLite world",
            "license": "CC0-1.0",
            "config": {
                "groups": ["editors", "viewers"],
                "agents": [
                    {"name": "alice", "role": "editor", "groups": ["editors"]},
                    {"name": "bob", "role": "editor", "groups": ["editors"]},
                    {"name": "viewer", "role": "viewer", "groups": ["viewers"]},
                ],
                "channels": [{"name": "room", "groups": ["editors", "viewers"]}],
                "tasks": [{"channel": "room", "title": "Work", "instruction": "Use declarative ops."}],
                "world": {
                    "database": {
                        "seed_sql": "world/seed.sql",
                        "tables": {
                            "items": {"concurrency": {"mode": "optimistic", "version_column": "rev"}},
                            "accounts": {"concurrency": {"mode": "none", "version_column": "rev"}},
                        },
                        "invariants": deepcopy(INVARIANTS),
                    },
                    "operations": deepcopy(OPERATIONS),
                },
            },
            "outputs": [{"path": "channels/room/out", "description": "outputs"}],
        }
        self._write_manifest()

    def _write_manifest(self) -> None:
        (self.template / "scenario.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def _start_gateway(self) -> WorldGateway:
        self._write_manifest()
        cfg, _, _ = load_template(self.template)
        staged = stage_world(
            self.template,
            self.run_dir,
            cfg["world"],
            groups={"editors", "viewers"},
            agent_names={"alice", "bob", "viewer"},
        )
        gw = WorldGateway.from_run(self.run_dir, staged)
        self.addCleanup(gw.close)
        gw.initialize()
        return gw

    def test_end_to_end_nocode_operations_rbac_params_guards_dry_run_and_check(self) -> None:
        self._write_manifest()
        with patch.object(sys, "argv", ["maslab", "validate", str(self.template)]), patch("sys.stdout", new_callable=io.StringIO) as out:
            cli_main()
        stdout = out.getvalue()
        self.assertIn("ops=5 invariants=2 handler=0", stdout)

        gw = self._start_gateway()

        # Help envelope RBAC filtering: editors see read+write ops (except system); viewer sees only read ops
        alice_help, audit = gw.call(ALICE, "help")
        self.assertFalse(audit["mutated"])
        self.assertEqual(alice_help["actor"]["name"], "alice")
        self.assertEqual(set(alice_help["providers"]), {"ops"})
        self.assertEqual(
            set(alice_help["providers"]["ops"]["ops"]),
            {"get_item", "list_items", "reserve_item", "transfer_balance"},
        )
        viewer_help, _ = gw.call(VIEWER, "help")
        self.assertEqual(set(viewer_help["providers"]["ops"]["ops"]), {"get_item", "list_items"})

        # Viewer forbidden from write op and non-system forbidden from admin_adjust
        with self.assertRaises(WorldError) as err:
            gw.call(VIEWER, "reserve_item", {"item_id": "item-1", "qty": 1, "expected_rev": 1})
        self.assertEqual(err.exception.code, "FORBIDDEN")
        with self.assertRaises(WorldError) as err:
            gw.call(ALICE, "admin_adjust", {"item_id": "item-1", "delta": 2})
        self.assertEqual(err.exception.code, "FORBIDDEN")

        # Parameter validation cases
        bad_calls = [
            ("get_item", {"id": "item-1", "extra": 1}, "BAD_REQUEST"),
            ("get_item", {}, "VALIDATION_ERROR"),
            ("get_item", {"id": "bad-key"}, "VALIDATION_ERROR"),
            ("reserve_item", {"item_id": "item-1", "qty": True}, "VALIDATION_ERROR"),
            ("reserve_item", {"item_id": "item-1", "qty": 99}, "VALIDATION_ERROR"),
            ("reserve_item", {"item_id": "item-1", "qty": 1, "note": "   "}, "VALIDATION_ERROR"),
            ("transfer_balance", {"from_id": "acc-1", "to_id": "acc-2", "amount": 5, "mode_tag": "invalid"}, "VALIDATION_ERROR"),
        ]
        for op_name, params, code in bad_calls:
            with self.subTest(op=op_name, params=params), self.assertRaises(WorldError) as caught:
                gw.call(ALICE, op_name, params)
            self.assertEqual(caught.exception.code, code)

        # Read ops with json_each + target_keys
        listed, l_audit = gw.call(VIEWER, "list_items", {"tag": "hardware"})
        self.assertEqual([r["id"] for r in listed["rows"]], ["item-1"])
        self.assertEqual(l_audit["target_keys"], ["items:item-1"])
        self.assertFalse(l_audit["mutated"])

        item_res, r_audit = gw.call(ALICE, "get_item", {"id": "item-1"})
        self.assertEqual(item_res["row"]["stock"], 5)
        self.assertEqual(r_audit["target_keys"], ["items:item-1"])

        # Precondition failure rolls back cleanly without touching audit_log or rev
        with self.assertRaises(WorldError) as pre_err:
            gw.call(ALICE, "reserve_item", {"item_id": "item-1", "qty": 9, "expected_rev": 1})
        self.assertEqual(pre_err.exception.code, "INSUFFICIENT_STOCK")

        # Optimistic conflict (missing or stale expected_rev)
        for bad_rev in ({}, {"expected_rev": 99}):
            with self.subTest(bad_rev=bad_rev), self.assertRaises(WorldError) as conf_err:
                gw.call(ALICE, "reserve_item", {"item_id": "item-1", "qty": 2, **bad_rev})
            self.assertEqual(conf_err.exception.code, "CONFLICT")

        # Dry-run succeeds & rolls back completely
        dry_res, dry_audit = gw.call(
            ALICE,
            "reserve_item",
            {"item_id": "item-1", "qty": 2, "expected_rev": 1, "dry_run": True},
        )
        self.assertTrue(dry_res["dry_run"])
        self.assertEqual(dry_res["stock"], 3)
        self.assertFalse(dry_audit["mutated"])
        self.assertEqual(gw.call(ALICE, "get_item", {"id": "item-1"})[0]["row"]["stock"], 5)

        # Dry-run ALSO enforces global invariants (transferring 500 violates non_negative_balance)
        with self.assertRaises(WorldError) as inv_dry:
            gw.call(ALICE, "transfer_balance", {"from_id": "acc-1", "to_id": "acc-2", "amount": 500, "dry_run": True})
        self.assertEqual(inv_dry.exception.code, "INVARIANT_VIOLATION")

        # Real write with json array bind + builtins + returns_sql
        res, w_audit = gw.call(
            ALICE,
            "reserve_item",
            {"item_id": "item-1", "qty": 2, "expected_rev": 1, "note": "order #1", "tags": ["hardware", "vip"]},
        )
        self.assertTrue(w_audit["mutated"])
        self.assertEqual(w_audit["target_keys"], ["items:item-1"])
        self.assertEqual(res["stock"], 3)
        self.assertEqual(res["rev"], 2)
        self.assertEqual(res["revisions"], {"item": 2})

        # Verify audit_log written atomically inside the same transaction
        with gw.store.read_tx() as conn:
            aud = conn.execute("SELECT actor, op, target_id, note FROM audit_log").fetchall()
        self.assertEqual(len(aud), 1)
        self.assertEqual(tuple(aud[0]), ("alice", "reserve_item", "item-1", "order #1"))

        # System-only op works for SYSTEM
        adj, _ = gw.call(SYSTEM, "admin_adjust", {"item_id": "item-1", "delta": 4})
        self.assertEqual(adj["stock"], 7)
        self.assertEqual(adj["rev"], 3)

        # Gateway.check works on declarative reads and rejects writes
        self.assertTrue(gw.check(SYSTEM, "get_item", {"id": "item-1"}))
        self.assertFalse(gw.check(SYSTEM, "list_items", {"min_stock": 100}))
        with self.assertRaises(WorldError) as chk_err:
            gw.check(SYSTEM, "reserve_item", {"item_id": "item-1", "qty": 1, "expected_rev": 3})
        self.assertEqual(chk_err.exception.code, "FORBIDDEN")

    def test_external_world_json_references_staging_and_path_security(self) -> None:
        (self.template / "world/invariants.json").write_text(json.dumps(INVARIANTS), encoding="utf-8")
        (self.template / "world/operations.json").write_text(json.dumps(OPERATIONS), encoding="utf-8")
        self.manifest["config"]["world"]["database"]["invariants"] = "world/invariants.json"
        self.manifest["config"]["world"]["operations"] = "world/operations.json"
        self._write_manifest()

        cfg1, fp1, _ = load_template(self.template)
        self.assertEqual(len(cfg1["world"]["operations"]), 5)
        self.assertEqual(len(cfg1["world"]["database"]["invariants"]), 2)

        staged = stage_world(
            self.template,
            self.run_dir,
            cfg1["world"],
            groups={"editors", "viewers"},
            agent_names={"alice", "bob", "viewer"},
        )
        self.assertEqual(stat.S_IMODE((self.run_dir / "world/operations.json").stat().st_mode), 0o600)
        gw = WorldGateway.from_run(self.run_dir, staged)
        self.addCleanup(gw.close)
        gw.initialize()
        self.assertEqual(gw.call(ALICE, "get_item", {"id": "item-1"})[0]["row"]["stock"], 5)

        # Fingerprint changes when external operations.json changes
        mod_ops = deepcopy(OPERATIONS)
        mod_ops["get_item"]["description"] = "changed description"
        (self.template / "world/operations.json").write_text(json.dumps(mod_ops), encoding="utf-8")
        _, fp2, _ = load_template(self.template)
        self.assertNotEqual(fp1, fp2)

        # Invalid paths and extensions rejected
        for bad_path in ("../escape.json", "public/operations.json", "world/ops.txt", "world/missing.json"):
            with self.subTest(bad_path=bad_path):
                bad_manifest = deepcopy(self.manifest)
                bad_manifest["config"]["world"]["operations"] = bad_path
                (self.template / "scenario.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
                with self.assertRaises(RegistryError):
                    load_template(self.template)

    def test_shared_database_invariants_enforced_across_all_three_layers(self) -> None:
        handler_src = (
            "class WorldHandler:\n"
            "    def __init__(self, store, run_dir, config):\n"
            "        self.store = store\n"
            "    def dispatch(self, actor, op, params):\n"
            "        if op == 'raw_debit':\n"
            "            with self.store.write_tx() as conn:\n"
            "                conn.execute('UPDATE accounts SET balance = balance - ? WHERE id = ?', (params['amount'], params['id']))\n"
            "            return {'debited': params['amount'], '_audit': {'mutated': True, 'target_keys': [params['id']]}}\n"
            "        raise RuntimeError(op)\n"
        )
        (self.template / "world/handler.py").write_text(handler_src, encoding="utf-8")
        self.manifest["config"]["world"] = {
            "handler": "world/handler.py",
            "database": {
                "seed_sql": "world/seed.sql",
                "tables": {
                    # NOTE: editors have write_by on accounts and NO read_by on items,
                    # yet invariants referencing items MUST still execute cleanly!
                    "accounts": {"read_by": ["group:editors"], "write_by": ["group:editors"], "concurrency": {"mode": "none", "version_column": "rev"}},
                    "items": {"concurrency": {"mode": "optimistic", "version_column": "rev"}},
                },
                "invariants": deepcopy(INVARIANTS),
            },
            "operations": {
                "transfer_balance": deepcopy(OPERATIONS["transfer_balance"]),
            },
        }
        gw = self._start_gateway()

        # Layer 1 (GenericDbProvider): db.update violating invariant rolls back
        with self.assertRaises(WorldError) as db_err:
            gw.call(ALICE, "db.update", {"table": "accounts", "key": {"id": "acc-1"}, "values": {"balance": -1}})
        self.assertEqual(db_err.exception.code, "INVARIANT_VIOLATION")
        self.assertEqual(
            gw.call(ALICE, "db.query", {"table": "accounts", "where": {"id": "acc-1"}})[0]["rows"][0]["balance"],
            100,
        )

        # Layer 2 (DeclarativeOpProvider): transfer exceeding balance rolls back BOTH steps
        with self.assertRaises(WorldError) as op_err:
            gw.call(ALICE, "transfer_balance", {"from_id": "acc-2", "to_id": "acc-1", "amount": 50})
        self.assertEqual(op_err.exception.code, "INVARIANT_VIOLATION")
        self.assertEqual(
            gw.call(ALICE, "db.query", {"table": "accounts", "where": {"id": "acc-1"}})[0]["rows"][0]["balance"],
            100,
        )

        # Layer 3 (CustomHandlerProvider via store.write_tx): invalid debit rolls back
        with self.assertRaises(WorldError) as h_err:
            gw.call(ALICE, "raw_debit", {"id": "acc-2", "amount": 25})
        self.assertEqual(h_err.exception.code, "INVARIANT_VIOLATION")
        self.assertEqual(
            gw.call(ALICE, "db.query", {"table": "accounts", "where": {"id": "acc-2"}})[0]["rows"][0]["balance"],
            20,
        )

    def test_three_layers_coexist_with_routing_and_unified_help_envelope(self) -> None:
        handler_src = (
            "class WorldHandler:\n"
            "    def __init__(self, store, run_dir, config):\n"
            "        self.store = store\n"
            "    def help(self, actor):\n"
            "        return {'ops': ['custom_count']}\n"
            "    def dispatch(self, actor, op, params):\n"
            "        if op == 'custom_count':\n"
            "            with self.store.read_tx() as conn:\n"
            "                n = conn.execute('SELECT COUNT(*) FROM items').fetchone()[0]\n"
            "            return {'count': n, '_audit': {'mutated': False}}\n"
            "        raise RuntimeError(op)\n"
        )
        (self.template / "world/handler.py").write_text(handler_src, encoding="utf-8")
        self.manifest["config"]["world"] = {
            "handler": "world/handler.py",
            "database": {
                "seed_sql": "world/seed.sql",
                "tables": {
                    "accounts": {"read_by": ["group:editors"], "write_by": ["group:editors"], "concurrency": {"mode": "none", "version_column": "rev"}},
                    "items": {"concurrency": {"mode": "optimistic", "version_column": "rev"}},
                },
                "invariants": deepcopy(INVARIANTS),
            },
            "operations": {
                "get_item": deepcopy(OPERATIONS["get_item"]),
                "reserve_item": deepcopy(OPERATIONS["reserve_item"]),
            },
            "mounts": {
                "docs": {"preset": "web_readonly", "allowed_by": ["group:editors"], "allowed_domains": ["example.org"]},
            },
        }
        gw = self._start_gateway()
        help_res, _ = gw.call(ALICE, "help")
        self.assertEqual(set(help_res["providers"]), {"db", "ops", "docs", "handler"})

        # Namespaced db.* routes to GenericDbProvider
        self.assertTrue(gw.call(ALICE, "db.query", {"table": "accounts", "where": {"id": "acc-1"}})[0]["matched"])
        # Declarative op routes to DeclarativeOpProvider
        self.assertEqual(gw.call(ALICE, "get_item", {"id": "item-1"})[0]["row"]["stock"], 5)
        # Fallback op routes to CustomHandlerProvider
        self.assertEqual(gw.call(ALICE, "custom_count", {})[0]["count"], 2)

    def test_security_lexer_explain_validation_and_runtime_authorizers(self) -> None:
        # Lexer allows strings with colons / semicolons & SQL casts cleanly, extracts :params accurately
        cleaned, binds = scan_sql_statement(
            "SELECT 'ok; keep:literal', strftime('%H:%M:%S', 'now'), stock FROM items WHERE id = :id AND title != ':not_a_param' /* :c */; -- tail",
            label="test",
        )
        self.assertEqual(binds, {"id"})
        self.assertFalse(cleaned.endswith(";"))

        bad_worlds: list[tuple[str, dict]] = [
            (
                "multi_statement",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "read", "sql": "SELECT * FROM items; DROP TABLE items"}},
                },
            ),
            (
                "positional_qmark",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "read", "sql": "SELECT * FROM items WHERE id = ?"}},
                },
            ),
            (
                "undeclared_param",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "read", "sql": "SELECT * FROM items WHERE id = :missing"}},
                },
            ),
            (
                "underscore_user_param",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {
                        "bad": {
                            "kind": "read",
                            "params": {"_actor_name": {"type": "string"}},
                            "sql": "SELECT :_actor_name",
                        }
                    },
                },
            ),
            (
                "read_dml_explain_blocked",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "read", "sql": "DELETE FROM items"}},
                },
            ),
            (
                "write_ddl_explain_blocked",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "write", "steps": [{"sql": "DROP TABLE items"}]}},
                },
            ),
            (
                "write_pragma_explain_blocked",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "write", "steps": [{"sql": "PRAGMA user_version = 42"}]}},
                },
            ),
            (
                "write_outside_allowed_tables",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {
                        "bad": {
                            "kind": "write",
                            "allowed_write_tables": ["audit_log"],
                            "steps": [{"sql": "UPDATE items SET stock = 99 WHERE id = 'item-1'"}],
                        }
                    },
                },
            ),
            (
                "bad_column_name_explain",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "read", "sql": "SELECT no_such_col FROM items"}},
                },
            ),
            (
                "sqlite_master_blocked",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {"bad": {"kind": "read", "sql": "SELECT name FROM sqlite_master"}},
                },
            ),
            (
                "invariant_with_param_rejected",
                {
                    "database": {
                        "seed_sql": "world/seed.sql",
                        "invariants": [{"id": "bad", "assert_sql": "SELECT :x = 1", "message": "bad"}],
                    },
                    "operations": {"ok": {"kind": "read", "sql": "SELECT id FROM items"}},
                },
            ),
            (
                "invariant_bad_sql",
                {
                    "database": {
                        "seed_sql": "world/seed.sql",
                        "invariants": [{"id": "bad", "assert_sql": "DELETE FROM items", "message": "bad"}],
                    },
                    "operations": {"ok": {"kind": "read", "sql": "SELECT id FROM items"}},
                },
            ),
            (
                "bad_template_placeholder",
                {
                    "database": {"seed_sql": "world/seed.sql"},
                    "operations": {
                        "bad": {"kind": "read", "sql": "SELECT id FROM items", "target_keys": ["items:{missing}"]}
                    },
                },
            ),
        ]
        for label, world_cfg in bad_worlds:
            with self.subTest(label=label):
                bad_manifest = deepcopy(self.manifest)
                bad_manifest["config"]["world"] = world_cfg
                (self.template / "scenario.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
                with self.assertRaises(RegistryError):
                    load_template(self.template)

        # Injection attempt in bind value stays literal data
        gw = self._start_gateway()
        inj = "'; DROP TABLE items; --"
        res, _ = gw.call(ALICE, "reserve_item", {"item_id": "item-1", "qty": 1, "expected_rev": 1, "note": inj})
        self.assertEqual(res["stock"], 4)
        with gw.store.read_tx() as conn:
            self.assertEqual(conn.execute("SELECT note FROM audit_log").fetchone()[0], inj)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2)

    def test_declarative_ops_feed_concurrency_tracker_and_controller_trace(self) -> None:
        # Set items concurrency to "none" with version_column so agents can overwrite without lock
        self.manifest["config"]["world"]["database"]["tables"]["items"] = {
            "concurrency": {"mode": "none", "version_column": "rev"}
        }
        self._write_manifest()

        c = object.__new__(RunController)
        c.registry = RunRegistry(self.run_dir, create=True)
        c.client = World()
        c.lock = threading.RLock()
        c._world_lock = threading.RLock()
        c.world = None
        c.stop_runs = threading.Event()
        c.auto_run = True
        c.api_keys = {}
        c._schedule_elapsed = None
        c._schedule_last_tick = None
        c._schedule_last_saved = 0.0
        c.env = RunEnvironment(self.run_dir, self.root / "state")
        c.env.ensure_channels = lambda items, force=False: [
            c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True) for cid, _ in items
        ]
        c.env.check_source_originals = Mock()
        c.env.sync_files = Mock()
        for name in ("ensure_agent", "grant_channel", "revoke_channel", "stop_agent"):
            setattr(c.env, name, Mock())
        c.trace = Trace(self.run_dir / "events.jsonl", recover=True)
        c.observer = Observer(c.registry)
        self.addCleanup(c.observer.close)
        c.trace.on_append = c.observer.legacy
        c.tasks = Tasks(c.registry, c.client, c.require_member, c.trace, actor_resolver=c._actor_for, world_checker=c.check_world)
        c._note = Mock()
        c.reload()

        initialize(c, self.template)
        state = c.registry.read()
        by_name = {a["name"]: aid for aid, a in state["agents"].items()}
        alice_id, bob_id = by_name["alice"], by_name["bob"]

        # Alice & Bob both read item-1; Alice reserves -> Bob reserves stale -> Bob hits expected_rev conflict
        c.dispatch_world(alice_id, "get_item", {"id": "item-1"})
        c.dispatch_world(bob_id, "get_item", {"id": "item-1"})
        c.dispatch_world(alice_id, "reserve_item", {"item_id": "item-1", "qty": 1})
        c.dispatch_world(bob_id, "reserve_item", {"item_id": "item-1", "qty": 1})
        with self.assertRaises(WorldError) as conflict_err:
            c.dispatch_world(bob_id, "reserve_item", {"item_id": "item-1", "qty": 1, "expected_rev": 1})
        self.assertEqual(conflict_err.exception.code, "CONFLICT")

        summary = c.world.concurrency_summary()
        self.assertEqual(summary["totals"], {"stale_overwrite": 1, "optimistic_conflict": 1})

        trace_sigs = [
            s["type"]
            for ln in (self.run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
            for row in [json.loads(ln)]
            for s in (row.get("concurrency_signals") or [])
        ]
        self.assertEqual(trace_sigs, ["stale_overwrite", "optimistic_conflict"])

        c.observer.close()
        canonical_sigs = [
            s["type"]
            for ln in (self.run_dir / "trace/controller.events.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
            for ev in [json.loads(ln)]
            if ev.get("type") == "resource.service_called"
            for s in (ev.get("data", {}).get("concurrency_signals") or [])
        ]
        self.assertEqual(canonical_sigs, ["stale_overwrite", "optimistic_conflict"])

    def test_read_optional_one_nullable_param_and_default_write_return(self) -> None:
        self.manifest["config"]["world"]["operations"] = {
            "find_item": {
                "kind": "read",
                "params": {"id": {"type": "string", "required": True}},
                "sql": "SELECT id, title, stock FROM items WHERE id = :id",
                "cardinality": "optional_one",
            },
            "set_note": {
                "kind": "write",
                "params": {
                    "id": {"type": "string", "required": True},
                    "tag_val": {"type": "string", "required": True, "nullable": True},
                },
                "steps": [
                    {
                        "sql": "INSERT INTO audit_log (event_id, actor, op, target_id, note, created_at) VALUES ('aud-' || :_uuid12, :_actor_name, 'set_note', :id, COALESCE(:tag_val, '(none)'), :_now_iso)",
                        "expect_rowcount": 1,
                    }
                ],
                "target_keys": ["items:{id}"],
            },
        }
        gw = self._start_gateway()

        miss, _ = gw.call(ALICE, "find_item", {"id": "nonexistent"})
        self.assertEqual(miss, {"row": None, "matched": False})
        self.assertFalse(gw.check(SYSTEM, "find_item", {"id": "nonexistent"}))
        self.assertTrue(gw.check(SYSTEM, "find_item", {"id": "item-1"}))

        # required=True, nullable=True rejects omitted key but accepts explicit null
        with self.assertRaises(WorldError) as err:
            gw.call(ALICE, "set_note", {"id": "item-1"})
        self.assertEqual(err.exception.code, "VALIDATION_ERROR")

        res, audit = gw.call(ALICE, "set_note", {"id": "item-1", "tag_val": None})
        self.assertEqual(res, {"ok": True, "changes": 1})
        self.assertTrue(audit["mutated"])
        self.assertEqual(audit["target_keys"], ["items:item-1"])
        with gw.store.read_tx() as conn:
            self.assertEqual(conn.execute("SELECT note FROM audit_log").fetchone()[0], "(none)")


if __name__ == "__main__":
    unittest.main()
