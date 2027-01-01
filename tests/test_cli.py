from __future__ import annotations

import argparse
import hashlib
import inspect
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from xian_accounts import Ed25519Account
from xian_py import XianAsync, XianClientConfig
from xian_py.exception import TxTimeoutError
from xian_py.models import IndexedBlock, IndexedTransaction, TransactionReceipt
from xian_runtime_types.decimal import ContractingDecimal
from xian_runtime_types.time import Datetime

import xian_cli
import xian_cli.client.handlers as client_handlers
import xian_cli.output as cli_output
from xian_cli.cli import main
from xian_cli.config_repo import resolve_configs_dir, resolve_network_manifest_path
from xian_cli.models import read_network_manifest
from xian_cli.parser import build_parser
from xian_cli.runtime import resolve_stack_dir

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_LOCAL_MANIFEST = WORKSPACE_ROOT / "xian-configs" / "networks" / "local" / "manifest.json"


class ParserUxTests(unittest.TestCase):
    def test_invalid_submission_options_are_refused_before_any_wallet_work(self) -> None:
        parser = build_parser()
        send = ["client", "tx", "send", "currency", "transfer"]
        upgrade = ["client", "wallet", "upgrade", "--out", "test-folder"]
        for command, option, bad_values in (
            (send, "--timeout-seconds", ("nan", "inf", "0", "-1")),
            (upgrade, "--timeout-seconds", ("NaN", "1e999", "0", "-1")),
            (send, "--poll-interval-seconds", ("nan", "inf", "-0.1")),
            (send, "--chi", ("-1",)),
            (send, "--nonce", ("-1",)),
        ):
            for value in bad_values:
                with self.subTest(command=command, option=option, value=value):
                    error = io.StringIO()
                    with redirect_stderr(error), self.assertRaises(SystemExit) as failure:
                        parser.parse_args([*command, option, value])
                    self.assertEqual(failure.exception.code, 2)
                    self.assertIn(option, error.getvalue())

        args = parser.parse_args(
            [*send, "--timeout-seconds", "0.5", "--poll-interval-seconds", "0", "--nonce", "0"]
        )
        self.assertEqual(
            (args.timeout_seconds, args.poll_interval_seconds, args.nonce), (0.5, 0, 0)
        )

    def test_top_level_version_flag_reports_package_version(self) -> None:
        expected_version = version("xian-tech-cli")
        self.assertEqual(xian_cli.__version__, expected_version)
        stdout = io.StringIO()

        with redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as exc:
                main(["--version"])

        self.assertEqual(exc.exception.code, 0)
        self.assertEqual(stdout.getvalue().strip(), f"xian {expected_version}")


def _manifest_payload(
    *,
    name: str = "canonical",
    chain_id: str = "xian-canonical-1",
    genesis: dict | None = None,
    **overrides,
) -> dict:
    payload = {
        "schema_version": 1,
        "name": name,
        "chain_id": chain_id,
        "genesis": genesis or {"kind": "source", "source": "./genesis.json"},
    }
    payload.update(overrides)
    return payload


RECIPIENT = "ab" * 32


class _FakeContextClient:
    def __init__(self, **responses):
        self.responses = responses
        self.send_tx_calls = []
        self.submit_contract_calls = []
        self.call_calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get_balance(self, address: str, contract: str = "currency"):
        return self.responses["balance"]

    def get_tx(self, tx_hash: str):
        return self.responses["tx"]

    def get_indexed_tx(self, tx_hash: str):
        return self.responses["indexed_tx"]

    def list_txs_by_sender(self, sender: str, *, limit: int = 100, offset: int = 0):
        return self.responses["txs_by_sender"]

    def list_txs_by_contract(self, contract: str, *, limit: int = 100, offset: int = 0):
        return self.responses["txs_by_contract"]

    def get_block(self, height: int):
        return self.responses["block"]

    def get_block_by_hash(self, block_hash: str):
        return self.responses["block"]

    def call(self, contract: str, function: str, kwargs: dict):
        self.call_calls.append((contract, function, kwargs))
        return self.responses["call"]

    def simulate(self, contract: str, function: str, kwargs: dict):
        return self.responses["simulate"]

    def get_contract_source(self, contract: str):
        # The node reads the first path segment, so it would also find "con_deployed/x".
        return "source" if contract.split("/")[0] == "con_deployed" else None

    def send_tx(self, **kwargs):
        self.send_tx_calls.append(kwargs)
        return self.responses["send_tx"]

    def submit_contract(self, name, code, args=None, **kwargs):
        self.submit_contract_calls.append(
            {
                "name": name,
                "code": code,
                "args": args,
                **kwargs,
            }
        )
        return self.responses["submit_contract"]


def _write_source(test: unittest.TestCase) -> str:
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    path = Path(directory.name) / "con_token.s.py"
    path.write_text("@export\ndef ping():\n    return 1\n", encoding="utf-8")
    return str(path)


class ClientCommandTests(unittest.TestCase):
    def test_resolve_node_url_prefers_argument(self) -> None:
        args = argparse.Namespace(node_url="http://node.example")
        self.assertEqual(
            client_handlers._resolve_node_url(args),
            "http://node.example",
        )

    def test_resolve_node_url_uses_environment(self) -> None:
        args = argparse.Namespace(node_url=None)
        with patch.dict("os.environ", {"XIAN_NODE_URL": "http://env-node"}):
            self.assertEqual(
                client_handlers._resolve_node_url(args),
                "http://env-node",
            )

    def test_resolve_node_url_requires_value(self) -> None:
        args = argparse.Namespace(node_url=None)
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "node URL is required"):
                client_handlers._resolve_node_url(args)

    def test_resolve_node_url_refuses_what_is_no_rpc_base_url(self) -> None:
        for url in ("x", "localhost:26657", "http://", "ftp://node", "http://node/?a=b"):
            with self.subTest(url=url):
                args = argparse.Namespace(node_url=url)
                with self.assertRaisesRegex(ValueError, "HTTP.*RPC base URL.*" + re.escape(url)):
                    client_handlers._resolve_node_url(args)

    def test_resolve_chain_id_uses_environment(self) -> None:
        args = argparse.Namespace(chain_id=None)
        with patch.dict("os.environ", {"XIAN_CHAIN_ID": "xian-local-1"}):
            self.assertEqual(
                client_handlers._resolve_chain_id(args),
                "xian-local-1",
            )

    def test_load_private_key_from_file(self) -> None:
        account = Ed25519Account.generate()
        with tempfile.TemporaryDirectory() as tmp_dir:
            key_path = Path(tmp_dir) / "wallet.key"
            key_path.write_text(account.private_key + "\n", encoding="utf-8")
            key_path.chmod(0o600)
            args = argparse.Namespace(
                private_key=None,
                private_key_env=None,
                private_key_file=str(key_path),
            )
            self.assertEqual(
                client_handlers._load_private_key_from_args(args),
                account.private_key,
            )

    def test_load_private_key_rejects_too_open_file(self) -> None:
        account = Ed25519Account.generate()
        with tempfile.TemporaryDirectory() as tmp_dir:
            key_path = Path(tmp_dir) / "wallet.key"
            key_path.write_text(account.private_key + "\n", encoding="utf-8")
            key_path.chmod(0o644)
            args = argparse.Namespace(
                private_key=None,
                private_key_env=None,
                private_key_file=str(key_path),
            )
            with self.assertRaisesRegex(PermissionError, "permissions are too open"):
                client_handlers._load_private_key_from_args(args)

    def test_load_private_key_from_env(self) -> None:
        account = Ed25519Account.generate()
        args = argparse.Namespace(
            private_key=None,
            private_key_env="XIAN_PRIVATE_KEY",
            private_key_file=None,
        )
        with patch.dict(
            "os.environ",
            {"XIAN_PRIVATE_KEY": account.private_key},
        ):
            self.assertEqual(
                client_handlers._load_private_key_from_args(args),
                account.private_key,
            )

    def test_load_private_key_from_stdin(self) -> None:
        account = Ed25519Account.generate()
        args = argparse.Namespace(
            private_key=None,
            private_key_env=None,
            private_key_file=None,
            private_key_stdin=True,
        )
        with patch("sys.stdin", io.StringIO(account.private_key + "\n")):
            self.assertEqual(
                client_handlers._load_private_key_from_args(args),
                account.private_key,
            )

    def test_load_private_key_requires_single_source(self) -> None:
        account = Ed25519Account.generate()
        with tempfile.TemporaryDirectory() as tmp_dir:
            key_path = Path(tmp_dir) / "wallet.key"
            key_path.write_text(account.private_key + "\n", encoding="utf-8")
            key_path.chmod(0o600)
            args = argparse.Namespace(
                private_key=None,
                private_key_env="XIAN_PRIVATE_KEY",
                private_key_file=str(key_path),
            )
            with patch.dict(
                "os.environ",
                {"XIAN_PRIVATE_KEY": account.private_key},
            ):
                with self.assertRaisesRegex(ValueError, "provide only one"):
                    client_handlers._load_private_key_from_args(args)

    def test_load_private_key_requires_value(self) -> None:
        args = argparse.Namespace(
            private_key=None,
            private_key_env=None,
            private_key_file=None,
        )
        with self.assertRaisesRegex(ValueError, "private key is required"):
            client_handlers._load_private_key_from_args(args)

    def test_make_client_constructs_xian(self) -> None:
        args = argparse.Namespace(
            node_url="http://node.example",
            chain_id="xian-local-1",
        )
        wallet = object()
        with patch(
            "xian_cli.client.handlers.Xian",
            return_value="client",
        ) as ctor:
            client = client_handlers._make_client(args, wallet=wallet)

        self.assertEqual(client, "client")
        ctor.assert_called_once_with(
            "http://node.example",
            chain_id="xian-local-1",
            config=XianClientConfig(vm_profile="xian_vm_v2"),
            wallet=wallet,
        )

    def test_client_preserves_json_fraction_digits(self) -> None:

        values = client_handlers._parse_json_object(
            '{"amount":9007199254740993.000000000000000000000000000001}',
            flag_name="--kwargs-json",
        )
        self.assertEqual(
            values["amount"], Decimal("9007199254740993.000000000000000000000000000001")
        )

    def test_parse_json_object_rejects_invalid_json(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be valid JSON"):
            client_handlers._parse_json_object(
                "{bad",
                flag_name="--kwargs-json",
            )

    def test_client_wallet_generate_refuses_to_discard_the_private_key(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as refused,
        ):
            main(["client", "wallet", "generate"])

        self.assertEqual(refused.exception.code, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("--private-key-out", stderr.getvalue())

    def test_client_wallet_generate_can_write_private_key(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = Path(tmp_dir) / "wallet.key"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "wallet",
                        "generate",
                        "--private-key-out",
                        str(out_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertNotIn("private_key", payload)
            self.assertEqual(len(out_path.read_text(encoding="utf-8").strip()), 64)
            self.assertEqual(payload["private_key_path"], str(out_path.resolve()))
            if os.name != "nt":
                self.assertEqual(oct(out_path.stat().st_mode & 0o777), "0o600")

    def test_client_wallet_generate_keeps_an_existing_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = Path(tmp_dir) / "wallet.key"
            out_path.write_text("old", encoding="utf-8")
            with self.assertRaises(FileExistsError) as refused:
                main(["client", "wallet", "generate", "--private-key-out", str(out_path)])

            self.assertEqual(
                str(refused.exception), f"{out_path} already exists; choose another path"
            )
            self.assertEqual(out_path.read_text(encoding="utf-8"), "old")

    def test_client_query_nonce(self) -> None:
        with patch(
            "xian_cli.client.handlers.tx_api.get_nonce_async",
            AsyncMock(return_value=12),
        ) as get_nonce:
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "nonce",
                        "--node-url",
                        "http://node.example",
                        "alice",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload, {"address": "alice", "next_nonce": 12})
        get_nonce.assert_awaited_once_with("http://node.example", "alice")

    def test_client_query_balance_serializes_runtime_types(self) -> None:
        fake_client = _FakeContextClient(balance=ContractingDecimal("12.50"))
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "balance",
                        "--node-url",
                        "http://node.example",
                        "alice",
                        "--contract",
                        "currency",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["balance"], "12.5")
        self.assertEqual(payload["address"], "alice")
        self.assertEqual(payload["contract"], "currency")

    def test_client_query_tx_serializes_receipt_dataclass(self) -> None:
        receipt = TransactionReceipt.from_lookup(
            {
                "success": True,
                "tx_hash": "ABC123",
                "message": {"ok": True},
                "transaction": {"hash": "ABC123"},
                "execution": {"status_code": 0},
            }
        )
        fake_client = _FakeContextClient(tx=receipt)
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "tx",
                        "--node-url",
                        "http://node.example",
                        "ABC123",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["success"])
        self.assertEqual(payload["tx_hash"], "ABC123")
        self.assertEqual(payload["execution"]["status_code"], 0)

    def test_client_query_indexed_tx_serializes_canonical_tx_hash(self) -> None:
        indexed_tx = IndexedTransaction.from_dict(
            {
                "tx_hash": "ABC123",
                "block_height": 7,
                "sender": "alice",
                "nonce": 2,
                "contract": "currency",
                "function": "transfer",
                "success": True,
            }
        )
        fake_client = _FakeContextClient(indexed_tx=indexed_tx)
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "indexed-tx",
                        "--node-url",
                        "http://node.example",
                        "ABC123",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["tx_hash"], "ABC123")
        self.assertNotIn("hash", payload["raw"])

    def test_client_query_txs_by_sender_serializes_canonical_tx_hash(self) -> None:
        fake_client = _FakeContextClient(
            txs_by_sender=[
                IndexedTransaction.from_dict(
                    {
                        "tx_hash": "ABC123",
                        "block_height": 7,
                        "sender": "alice",
                        "contract": "currency",
                        "function": "transfer",
                    }
                )
            ]
        )
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "txs-by-sender",
                        "--node-url",
                        "http://node.example",
                        "alice",
                        "--limit",
                        "5",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload[0]["tx_hash"], "ABC123")
        self.assertNotIn("hash", payload[0]["raw"])

    def test_client_query_txs_by_contract_serializes_canonical_tx_hash(self) -> None:
        fake_client = _FakeContextClient(
            txs_by_contract=[
                IndexedTransaction.from_dict(
                    {
                        "tx_hash": "DEF456",
                        "block_height": 8,
                        "sender": "alice",
                        "contract": "currency",
                        "function": "transfer",
                    }
                )
            ]
        )
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "txs-by-contract",
                        "--node-url",
                        "http://node.example",
                        "currency",
                        "--offset",
                        "1",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload[0]["tx_hash"], "DEF456")
        self.assertNotIn("hash", payload[0]["raw"])

    def test_client_query_block_by_height_serializes_dataclass(self) -> None:
        block = IndexedBlock.from_dict(
            {
                "height": 7,
                "hash": "BLOCK123",
                "tx_count": 2,
                "app_hash": "APP123",
                "block_time_iso": "2026-01-02T03:04:05Z",
            }
        )
        fake_client = _FakeContextClient(block=block)
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "block",
                        "--node-url",
                        "http://node.example",
                        "--height",
                        "7",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["height"], 7)
        self.assertEqual(payload["block_hash"], "BLOCK123")

    def test_client_query_block_by_hash_uses_hash_lookup(self) -> None:
        block = IndexedBlock.from_dict({"height": 7, "hash": "BLOCK123"})
        fake_client = _FakeContextClient(block=block)
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "query",
                        "block",
                        "--node-url",
                        "http://node.example",
                        "--block-hash",
                        "BLOCK123",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["block_hash"], "BLOCK123")

    def test_client_call_passes_json_kwargs(self) -> None:
        fake_client = _FakeContextClient(call={"ok": True})
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "call",
                        "--node-url",
                        "http://node.example",
                        "currency",
                        "balance_of",
                        "--kwargs-json",
                        '{"address":"alice"}',
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["result"], {"ok": True})
        self.assertEqual(
            fake_client.call_calls,
            [("currency", "balance_of", {"address": "alice"})],
        )

    def test_client_call_rejects_non_object_kwargs(self) -> None:
        with self.assertRaisesRegex(ValueError, "must decode to a JSON object"):
            main(
                [
                    "client",
                    "call",
                    "--node-url",
                    "http://node.example",
                    "currency",
                    "balance_of",
                    "--kwargs-json",
                    '["alice"]',
                ]
            )

    def test_client_simulate_returns_payload(self) -> None:
        fake_client = _FakeContextClient(simulate={"status": 0, "chi_used": 17})
        with patch(
            "xian_cli.client.handlers._make_client",
            return_value=fake_client,
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "simulate",
                        "--node-url",
                        "http://node.example",
                        "currency",
                        "transfer",
                        "--kwargs-json",
                        '{"amount":1,"to":"bob"}',
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["status"], 0)
        self.assertEqual(payload["chi_used"], 17)

    def _run_client(self, client: Any, *argv: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch("xian_cli.client.handlers._make_client", return_value=client),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_code = main(["client", *argv, "--node-url", "http://node.example"])
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_client_simulate_fails_when_the_call_fails(self) -> None:
        failed = {"status": 1, "result": "AssertionError('Not enough coins')", "chi_used": 17}
        for simulation, expected in ((failed, 1), ({**failed, "status": 0}, 0)):
            with self.subTest(simulation=simulation):
                exit_code, stdout, stderr = self._run_client(
                    _FakeContextClient(simulate=simulation), "simulate", "currency", "transfer"
                )
                self.assertEqual(exit_code, expected)
                self.assertEqual(json.loads(stdout), simulation)
                self.assertEqual(stderr, "")

    def test_client_query_balance_hints_at_an_address_that_cannot_exist(self) -> None:
        for address, hinted in (
            (RECIPIENT, False),
            ("con_deployed", False),
            (RECIPIENT[:-1], True),
            (RECIPIENT.upper(), True),
            ("con_missing", True),
            ("con_deployed/x", True),
        ):
            with self.subTest(address=address):
                exit_code, stdout, stderr = self._run_client(
                    _FakeContextClient(balance=0), "query", "balance", address
                )
                self.assertEqual(exit_code, 0)
                self.assertEqual(
                    json.loads(stdout), {"address": address, "contract": "currency", "balance": 0}
                )
                self.assertEqual("deployed contract" in stderr, hinted, stderr)
                self.assertEqual(repr(address) in stderr, hinted, stderr)

    def test_client_query_balance_answers_when_the_contract_lookup_fails(self) -> None:
        client = _FakeContextClient(balance=0)
        client.get_contract_source = Mock(side_effect=RuntimeError("node is busy"))
        exit_code, stdout, stderr = self._run_client(client, "query", "balance", "con_missing")
        self.assertEqual((exit_code, json.loads(stdout)["balance"], stderr), (0, 0, ""))

    def test_client_tx_send_uses_submission_args(self) -> None:
        fake_client = _FakeContextClient(
            send_tx={
                "submitted": True,
                "admission": "accepted",
                "tx_hash": "ABC123",
                "mode": "checktx",
            }
        )
        with (
            patch(
                "xian_cli.client.handlers._make_client",
                return_value=fake_client,
            ),
            patch(
                "xian_cli.client.handlers._build_wallet",
                return_value=object(),
            ),
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "tx",
                        "send",
                        "--node-url",
                        "http://node.example",
                        "currency",
                        "approve",
                        "--kwargs-json",
                        '{"to":"bob","amount":7}',
                        "--mode",
                        "checktx",
                        "--wait-for-tx",
                        "--timeout-seconds",
                        "5",
                        "--chi",
                        "123",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["tx_hash"], "ABC123")
        self.assertEqual(len(fake_client.send_tx_calls), 1)
        call = fake_client.send_tx_calls[0]
        self.assertEqual(call["contract"], "currency")
        self.assertEqual(call["function"], "approve")
        self.assertEqual(call["kwargs"], {"to": "bob", "amount": 7})
        self.assertEqual(call["mode"], "checktx")
        self.assertTrue(call["wait_for_tx"])
        self.assertEqual(call["timeout_seconds"], 5.0)
        self.assertEqual(call["chi"], 123)

    def test_client_tx_send_forwards_only_options_the_sdk_accepts(self) -> None:
        # Automatic chi is the SDK's fixed rule (estimate + 2-chi margin); the
        # SDK has no headroom options, so the CLI must not forward any.
        fake_client = _FakeContextClient(
            send_tx={"submitted": True, "admission": "accepted", "tx_hash": "ABC123"}
        )
        with (
            patch("xian_cli.client.handlers._make_client", return_value=fake_client),
            patch("xian_cli.client.handlers._build_wallet", return_value=object()),
            redirect_stdout(io.StringIO()),
        ):
            exit_code = main(
                [
                    "client",
                    "tx",
                    "send",
                    "--node-url",
                    "http://node.example",
                    "currency",
                    "approve",
                    "--kwargs-json",
                    '{"to":"bob","amount":7}',
                ]
            )

        self.assertEqual(exit_code, 0)
        accepted = inspect.signature(XianAsync.send_tx).parameters
        self.assertLessEqual(set(fake_client.send_tx_calls[0]), set(accepted))
        self.assertIsNone(fake_client.send_tx_calls[0]["chi"])

    def test_client_tx_exit_code_reports_the_transaction_outcome(self) -> None:
        # Scripts (set -e) rely on the exit code: a rejected or failed
        # transaction must not exit 0, and the JSON result is still printed.
        cases = (
            ("admitted, not awaited", {"submitted": True, "admission": "accepted"}, 0),
            ("async, outcome unknown", {"submitted": True, "admission": "unknown"}, 0),
            (
                "executed",
                {"admission": "unknown", "finalized": True, "receipt": {"success": True}},
                0,
            ),
            ("rejected by CheckTx", {"submitted": True, "admission": "rejected"}, 1),
            (
                "no CheckTx response because submission refused",
                {"submitted": False, "admission": "unknown"},
                1,
            ),
            (
                "executed and failed",
                {"admission": "unknown", "finalized": True, "receipt": {"success": False}},
                1,
            ),
            (
                "commit not finalized",
                {"mode": "commit", "admission": "accepted", "finalized": False},
                1,
            ),
            (
                "commit has no receipt",
                {"mode": "commit", "admission": "accepted", "finalized": True},
                1,
            ),
        )
        for name, result, expected in cases:
            for command in (
                ["send", "currency", "approve", "--kwargs-json", '{"to":"bob","amount":7}'],
                ["transfer", RECIPIENT, "1"],
            ):
                fake_client = _FakeContextClient(send_tx=result)
                stdout = io.StringIO()
                with (
                    self.subTest(name=name, command=command[0]),
                    patch("xian_cli.client.handlers._make_client", return_value=fake_client),
                    patch("xian_cli.client.handlers._build_wallet", return_value=object()),
                    redirect_stdout(stdout),
                ):
                    exit_code = main(
                        ["client", "tx", *command[:1], "--node-url", "http://n", *command[1:]]
                    )
                    self.assertEqual(exit_code, expected)
                    self.assertEqual(json.loads(stdout.getvalue()), result)

    def test_an_interrupted_submission_warns_that_it_may_have_been_sent(self) -> None:
        source = _write_source(self)
        interrupt = MagicMock(side_effect=KeyboardInterrupt)
        fake_client = _FakeContextClient()
        fake_client.send_tx = fake_client.submit_contract = interrupt
        for command in (
            ["send", "currency", "approve", "--kwargs-json", "{}"],
            ["transfer", RECIPIENT, "1"],
            ["submit-source", source],
        ):
            stderr = io.StringIO()
            argv = ["xian", "client", "tx", command[0], "--node-url", "http://n", *command[1:]]
            with (
                self.subTest(command=command[0]),
                patch("xian_cli.client.handlers._make_client", return_value=fake_client),
                patch("xian_cli.client.handlers._build_wallet", return_value=object()),
                patch("sys.argv", argv),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 130)
                self.assertIn("may have been sent", stderr.getvalue())

    def test_client_tx_transfer_names_the_amount_it_cannot_read(self) -> None:
        for amount in ("1,5", "1.000,50", "", "NaN", "0." + "0" * 30 + "1"):
            with self.subTest(amount=amount), self.assertRaises(ValueError) as error:
                main(["client", "tx", "transfer", "--node-url", "http://n", RECIPIENT, amount])
            self.assertIn(f"invalid amount {amount!r}", str(error.exception))

    def test_client_tx_transfer_rejects_nonpositive_amounts_before_signing(self) -> None:
        fake = _FakeContextClient(send_tx={"submitted": True, "mode": "async"})
        for amount in ("0", "-0", "0.0000", "-1", "-0." + "0" * 29 + "1"):
            with (
                self.subTest(amount=amount),
                patch("xian_cli.client.handlers._build_wallet") as wallet,
                patch("xian_cli.client.handlers._make_client", return_value=fake) as client,
                redirect_stdout(io.StringIO()),
            ):
                with self.assertRaisesRegex(ValueError, "positive"):
                    main(
                        [
                            "client",
                            "tx",
                            "transfer",
                            "--node-url",
                            "http://n",
                            RECIPIENT,
                            amount,
                            "--chi",
                            "6000",
                        ]
                    )
                wallet.assert_not_called()
                client.assert_not_called()

    def test_client_tx_rejects_removed_chi_headroom_flags(self) -> None:
        for flag, value in (("--chi-margin", "0.5"), ("--min-chi-headroom", "100")):
            with self.subTest(flag=flag), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["client", "tx", "send", "currency", "approve", flag, value])
                self.assertEqual(raised.exception.code, 2)

    def test_duplicate_payment_arguments_are_rejected_before_signing(self) -> None:
        fake = _FakeContextClient(send_tx={"submitted": True, "mode": "async"})
        for raw in ('{"amount":1,"amount":999}', '{"order":{"to":"bob","to":"eve"}}'):
            with (
                self.subTest(raw=raw),
                patch("xian_cli.client.handlers._build_wallet") as wallet,
                patch("xian_cli.client.handlers._make_client", return_value=fake) as client,
                redirect_stdout(io.StringIO()),
            ):
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    main(["client", "tx", "send", "currency", "transfer", "--kwargs-json", raw])
                wallet.assert_not_called()
                client.assert_not_called()

    def test_client_tx_submit_source_infers_module_name(self) -> None:
        fake_client = _FakeContextClient(
            submit_contract={
                "submitted": True,
                "admission": "accepted",
                "tx_hash": "DEF456",
                "mode": "checktx",
            }
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            source_path = Path(tmp_dir) / "con_counter.s.py"
            source_path.write_text(
                "counter = Variable()\n",
                encoding="utf-8",
            )

            with (
                patch(
                    "xian_cli.client.handlers._make_client",
                    return_value=fake_client,
                ),
                patch(
                    "xian_cli.client.handlers._build_wallet",
                    return_value=object(),
                ),
            ):
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    exit_code = main(
                        [
                            "client",
                            "tx",
                            "submit-source",
                            "--node-url",
                            "http://node.example",
                            str(source_path),
                            "--args-json",
                            '{"seed":7}',
                            "--mode",
                            "checktx",
                            "--nonce",
                            "42",
                        ]
                    )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["tx_hash"], "DEF456")
        self.assertEqual(len(fake_client.submit_contract_calls), 1)
        call = fake_client.submit_contract_calls[0]
        self.assertEqual(call["name"], "con_counter")
        self.assertEqual(call["args"], {"seed": 7})
        self.assertEqual(call["mode"], "checktx")
        self.assertEqual(call["nonce"], 42)
        self.assertEqual(call["code"], "counter = Variable()\n")

    def test_client_tx_submit_source_preserves_utf8_input_and_line_endings(self) -> None:
        path = Path(_write_source(self)).with_name("con_token.py")
        raw = "@export\r\ndef quote():\r    return '€'\n".encode()
        path.write_bytes(raw)
        for args in ([str(path)], ["-", "--name", "con_token"]):
            fake = _FakeContextClient(submit_contract={"submitted": True, "admission": "accepted"})
            stdin = io.BytesIO(raw if args[0] == "-" else b"")
            with (
                self.subTest(args=args),
                io.TextIOWrapper(stdin, encoding="latin-1", newline=None) as pipe,
                patch("sys.stdin", pipe),
                patch("xian_cli.client.handlers._build_wallet", return_value=object()),
                patch("xian_cli.client.handlers._make_client", return_value=fake),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main(["client", "tx", "submit-source", *args]), 0)
                [call] = fake.submit_contract_calls
                self.assertEqual(call["name"], "con_token")
                self.assertEqual(call["code"].encode("utf-8"), raw)

    def test_client_tx_submit_source_rejects_invalid_input_before_loading_wallet(self) -> None:
        path = Path(_write_source(self))
        for raw, error in [(b"# \xff\r\n", UnicodeDecodeError), (b" \r\n", ValueError)]:
            path.write_bytes(raw)
            for args in ([str(path)], ["-", "--name", "con_token"]):
                with (
                    self.subTest(args=args, raw=raw),
                    io.TextIOWrapper(io.BytesIO(raw), encoding="latin-1") as pipe,
                    patch("sys.stdin", pipe),
                    patch("xian_cli.client.handlers._build_wallet") as wallet,
                    patch("xian_cli.client.handlers._make_client") as client,
                    self.assertRaises(error),
                ):
                    main(["client", "tx", "submit-source", *args])
                wallet.assert_not_called()
                client.assert_not_called()

    def test_client_tx_submit_source_requires_name_for_stdin(self) -> None:
        fake_client = _FakeContextClient(submit_contract={})
        with (
            patch(
                "xian_cli.client.handlers._make_client",
                return_value=fake_client,
            ),
            patch(
                "xian_cli.client.handlers._build_wallet",
                return_value=object(),
            ),
            patch("sys.stdin", io.StringIO("counter = Variable()\n")),
        ):
            with self.assertRaisesRegex(ValueError, "--name is required"):
                main(
                    [
                        "client",
                        "tx",
                        "submit-source",
                        "--node-url",
                        "http://node.example",
                        "-",
                    ]
                )

        self.assertEqual(fake_client.submit_contract_calls, [])

    def test_client_tx_transfer(self) -> None:
        fake_client = _FakeContextClient(
            send_tx={
                "submitted": True,
                "admission": "unknown",
                "tx_hash": "XYZ789",
                "mode": "async",
            }
        )
        with (
            patch(
                "xian_cli.client.handlers._make_client",
                return_value=fake_client,
            ),
            patch(
                "xian_cli.client.handlers._build_wallet",
                return_value=object(),
            ),
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "tx",
                        "transfer",
                        "--node-url",
                        "http://node.example",
                        RECIPIENT,
                        "1.000000000000000000000000000001",
                        "--token",
                        "currency",
                        "--nonce",
                        "42",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["tx_hash"], "XYZ789")
        self.assertEqual(len(fake_client.send_tx_calls), 1)
        call = fake_client.send_tx_calls[0]
        self.assertEqual(call["contract"], "currency")
        self.assertEqual(call["function"], "transfer")
        self.assertEqual(call["kwargs"]["to"], RECIPIENT)
        self.assertEqual(str(call["kwargs"]["amount"]), "1.000000000000000000000000000001")
        self.assertEqual(call["nonce"], 42)

    def test_client_tx_transfer_accepts_only_an_address_or_a_deployed_contract(self) -> None:
        def transfer(recipient: str) -> _FakeContextClient:
            client = _FakeContextClient(send_tx={"submitted": True, "admission": "accepted"})
            with (
                patch("xian_cli.client.handlers._make_client", return_value=client),
                patch("xian_cli.client.handlers._build_wallet", return_value=object()),
                redirect_stdout(io.StringIO()),
            ):
                try:
                    main(["client", "tx", "transfer", "--node-url", "http://n", recipient, "1"])
                except ValueError as error:
                    self.assertIn("invalid recipient", str(error))
            return client

        for recipient in (RECIPIENT, "con_deployed"):
            with self.subTest(recipient=recipient):
                (call,) = transfer(recipient).send_tx_calls
                self.assertEqual(call["kwargs"]["to"], recipient)
        for recipient in (
            "bob",
            "con_missing",
            RECIPIENT[:-1],
            RECIPIENT.upper(),
            "0x" + RECIPIENT,
            RECIPIENT + "\n",
            "con_deployed/x",
            "",
        ):
            with self.subTest(recipient=recipient):
                self.assertEqual(transfer(recipient).send_tx_calls, [])

    def test_client_tx_transfer_uses_private_key_env(self) -> None:
        account = Ed25519Account.generate()
        fake_client = _FakeContextClient(
            send_tx={
                "submitted": True,
                "admission": "unknown",
                "tx_hash": "XYZ789",
                "mode": "async",
            }
        )
        with (
            patch(
                "xian_cli.client.handlers._make_client",
                return_value=fake_client,
            ),
            patch.dict(
                "os.environ",
                {
                    "XIAN_PRIVATE_KEY": account.private_key,
                    "XIAN_NODE_URL": "http://node.example",
                },
            ),
        ):
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "client",
                        "tx",
                        "transfer",
                        "--private-key-env",
                        "XIAN_PRIVATE_KEY",
                        RECIPIENT,
                        "2",
                    ]
                )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["tx_hash"], "XYZ789")

    def test_client_tx_send_requires_private_key(self) -> None:
        with self.assertRaisesRegex(ValueError, "private key is required"):
            main(
                [
                    "client",
                    "tx",
                    "send",
                    "--node-url",
                    "http://node.example",
                    "currency",
                    "approve",
                ]
            )

    def test_console_main_reports_operational_errors_without_traceback(
        self,
    ) -> None:
        stderr = io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                ["xian", "client", "query", "balance", "alice"],
            ),
            redirect_stderr(stderr),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        error = stderr.getvalue()
        self.assertIn("xian: error:", error)
        self.assertIn("node URL is required", error)
        self.assertNotIn("Traceback", error)

    def test_console_rejects_inexact_or_oversized_decimals_before_loading_a_wallet(self) -> None:
        send = ["send", "currency", "approve", "--kwargs-json"]
        cases = (
            (["transfer", "bob", "1e61"], "decimal exceeds the supported range"),
            ([*send, '{"amount":1e9999999999999999999}'], "decimal exceeds the supported range"),
            ([*send, '{"amount":1e-31}'], "decimal is not exactly representable at scale 30"),
        )
        for command, message in cases:
            stderr = io.StringIO()
            with (
                self.subTest(command=command),
                patch.object(sys, "argv", ["xian", "client", "tx", *command]),
                patch("xian_cli.client.handlers._build_wallet") as wallet,
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 1)
                self.assertIn(f"xian: error: {message}", stderr.getvalue())
                wallet.assert_not_called()

    def test_console_main_preserves_transaction_identity_on_receipt_timeout(self) -> None:
        tx_hash = "A" * 64
        stderr = io.StringIO()
        argv = ["xian", "client", "tx", "transfer", RECIPIENT, "1", "--wait-for-tx"]
        timeout = TxTimeoutError("Timed out waiting for transaction", details={"tx_hash": tx_hash})
        fake_client = _FakeContextClient()
        with (
            patch.object(sys, "argv", argv),
            patch("xian_cli.client.handlers._build_wallet", return_value=object()),
            patch("xian_cli.client.handlers._make_client", return_value=fake_client),
            patch.object(fake_client, "send_tx", side_effect=timeout),
            redirect_stderr(stderr),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        self.assertIn(
            f"xian: error: Timed out waiting for transaction (transaction {tx_hash})",
            stderr.getvalue(),
        )
        self.assertNotIn("Traceback", stderr.getvalue())


class ClientOutputTests(unittest.TestCase):
    def test_to_jsonable_handles_runtime_types_and_bytes(self) -> None:
        receipt = TransactionReceipt.from_lookup(
            {
                "success": True,
                "tx_hash": "ABC123",
                "message": ContractingDecimal("1.5"),
                "transaction": {"created": Datetime(2026, 1, 2, 3, 4, 5)},
                "execution": {"payload": b"hello", "raw": b"\xff"},
            }
        )

        payload = cli_output.to_jsonable(receipt)
        self.assertEqual(payload["message"], "1.5")
        self.assertEqual(
            payload["transaction"]["created"],
            "2026-01-02 03:04:05",
        )
        self.assertEqual(payload["execution"]["payload"], "hello")
        self.assertEqual(payload["execution"]["raw"], "ff")

    def test_outputs_exact_decimal_and_large_integer(self) -> None:
        self.assertEqual(
            cli_output.to_jsonable([Decimal("1e-30"), 1 << 53]),
            ["0." + "0" * 29 + "1", {"__big_int__": "9007199254740992"}],
        )

    def test_emit_json_writes_newline_terminated_json(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            cli_output.emit_json({"ok": True})

        self.assertEqual(stdout.getvalue(), '{\n  "ok": true\n}\n')

    def test_emit_json_returns_the_same_receipt_it_writes(self) -> None:
        receipt = TransactionReceipt.from_lookup(
            {"success": True, "message": Decimal("1.25"), "execution": {"payload": b"hello"}}
        )
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            emitted = cli_output.emit_json(receipt)

        self.assertEqual(emitted, json.loads(stdout.getvalue()))
        self.assertEqual(emitted["message"], "1.25")
        self.assertEqual(emitted["execution"], {"payload": "hello"})

    def test_to_jsonable_handles_lists_and_tuples(self) -> None:
        payload = cli_output.to_jsonable({"items": [1, ("a", b"\xff")]})
        self.assertEqual(payload, {"items": [1, ["a", "ff"]]})


class ConfigRepoTests(unittest.TestCase):
    def test_read_network_manifest_accepts_bundle_built_genesis(self) -> None:
        manifest = read_network_manifest(CANONICAL_LOCAL_MANIFEST)
        self.assertEqual(manifest["genesis"]["kind"], "bundle")
        self.assertEqual(manifest["genesis"]["bundle"], "local")
        self.assertEqual(
            manifest["genesis"]["genesis_time"],
            "2026-03-30T00:00:00.000000Z",
        )

    def test_read_network_manifest_accepts_privacy_policy_surfaces(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            manifest_path = Path(tmp_dir) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    _manifest_payload(
                        name="privacy-test",
                        chain_id="xian-privacy-1",
                        genesis={
                            "kind": "bundle",
                            "bundle": "local",
                            "genesis_time": ("2026-03-30T00:00:00.000000Z"),
                        },
                        node_image_mode="local_build",
                        privacy_artifact_catalog={
                            "path": "./privacy/artifacts.json",
                            "sha256": "a" * 64,
                        },
                        shielded_history_policy={
                            "feed_version": 1,
                            "compatibility_commitment": "versioned",
                            "retention_class": "archive",
                            "bds_snapshot_support": True,
                            "operator_notice": ("retain encrypted payload history"),
                        },
                        privacy_submission_policy={
                            "disclosure_policy": "user_controlled",
                            "shared_relayer_auth_required": True,
                            "hidden_sender_submission_mode": "relayer_optional",
                            "operator_notice": ("shared relayers require operator auth"),
                        },
                        runtime_features={"zk": True},
                    )
                ),
                encoding="utf-8",
            )

            manifest = read_network_manifest(manifest_path)

        self.assertEqual(
            manifest["privacy_artifact_catalog"]["path"],
            "./privacy/artifacts.json",
        )
        self.assertEqual(
            manifest["shielded_history_policy"]["compatibility_commitment"],
            "versioned",
        )
        self.assertEqual(
            manifest["privacy_submission_policy"]["hidden_sender_submission_mode"],
            "relayer_optional",
        )
        self.assertEqual(manifest["runtime_features"], {"zk": True})

    def test_read_network_manifest_rejects_incomplete_registry_image_config(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            manifest_path = Path(tmp_dir) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    _manifest_payload(
                        node_image_mode="registry",
                    )
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "requires node_integrated_image"):
                read_network_manifest(manifest_path)

    def test_network_package_operator_bundle_forwards_runtime_features_to_genesis(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            network_dir = base_dir / "networks" / "mainnet"
            network_dir.mkdir(parents=True)
            manifest_path = network_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    _manifest_payload(
                        name="mainnet",
                        chain_id="xian-mainnet-1",
                        genesis={
                            "kind": "bundle",
                            "bundle": "mainnet",
                            "genesis_time": "2026-06-21T00:00:00.000000Z",
                        },
                        node_image_mode="local_build",
                        runtime_features={"zk": True},
                    )
                ),
                encoding="utf-8",
            )
            fake_genesis = {
                "chain_id": "xian-mainnet-1",
                "validators": [],
                "abci_genesis": {"genesis": [{"key": "con_counter.count", "value": 2**53}]},
            }
            build_bundle = unittest.mock.Mock(return_value=fake_genesis)
            genesis_builder = type(
                "GenesisBuilder",
                (),
                {"build_bundle_network_genesis": staticmethod(build_bundle)},
            )()

            stdout = io.StringIO()
            with patch(
                "xian_cli.commands.network.get_genesis_builder_module",
                return_value=genesis_builder,
            ):
                with redirect_stdout(stdout):
                    exit_code = main(
                        [
                            "network",
                            "package-operator-bundle",
                            "mainnet",
                            "--base-dir",
                            str(base_dir),
                        ]
                    )

            self.assertEqual(exit_code, 0)
            build_bundle.assert_called_once()
            self.assertEqual(
                build_bundle.call_args.kwargs["runtime_features"],
                {"zk": True},
            )
            result = json.loads(stdout.getvalue())
            bundled_manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
            self.assertEqual(bundled_manifest["runtime_features"], {"zk": True})
            genesis_file = Path(result["genesis_path"])
            self.assertEqual(
                json.loads(genesis_file.read_text())["abci_genesis"]["genesis"][0]["value"],
                {"__big_int__": str(2**53)},
            )

    def test_doctor_returns_nonzero_when_workspace_check_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "doctor",
                        "--base-dir",
                        str(base_dir),
                        "--configs-dir",
                        str(base_dir / "missing-configs"),
                        "--stack-dir",
                        str(base_dir / "missing-stack"),
                    ]
                )

            self.assertEqual(exit_code, 1)
            result = json.loads(stdout.getvalue())
            self.assertFalse(result["ok"])
            failed_checks = {check["name"]: check for check in result["checks"] if not check["ok"]}
            self.assertIn("configs_dir", failed_checks)
            self.assertIn("stack_dir", failed_checks)
            self.assertIn(
                "does not exist",
                failed_checks["configs_dir"]["detail"],
            )

    def test_resolve_stack_dir_uses_workspace_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            resolved = resolve_stack_dir(Path(tmp_dir))

        expected = (Path(__file__).resolve().parents[2] / "xian-stack").resolve()
        self.assertEqual(resolved, expected)

    def test_resolve_stack_dir_rejects_missing_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing = Path(tmp_dir) / "missing-stack"

            with self.assertRaisesRegex(
                FileNotFoundError,
                "xian-stack directory does not exist",
            ):
                resolve_stack_dir(Path(tmp_dir), explicit=missing)

    def test_read_network_manifest_requires_supported_integer_schema_version(self) -> None:
        manifest = json.loads(CANONICAL_LOCAL_MANIFEST.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp_dir:
            manifest_path = Path(tmp_dir) / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(read_network_manifest(manifest_path)["schema_version"], 1)
            for version in (True, 1.0, 2):
                with self.subTest(version=version):
                    manifest["schema_version"] = version
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "unsupported schema_version"):
                        read_network_manifest(manifest_path)

    def test_read_network_manifest_requires_explicit_schema_version(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            manifest_path = Path(tmp_dir) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "name": "mainnet",
                        "chain_id": "xian-local-1",
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "unsupported schema_version"):
                read_network_manifest(manifest_path)

    def test_read_network_manifest_rejects_invalid_free_fee_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            manifest_path = Path(tmp_dir) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    _manifest_payload(
                        genesis={
                            "kind": "bundle",
                            "bundle": "local",
                            "genesis_time": "2026-01-01T00:00:00Z",
                        },
                        fee_policy={
                            "tx_fee_mode": "free_metered",
                            "max_tx_chi": 1000,
                            "max_block_chi": 999,
                        },
                    )
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                ValueError,
                "max_block_chi must be greater than or equal to max_tx_chi",
            ):
                read_network_manifest(manifest_path)

    def test_contract_bundle_validate_checks_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            bundle_dir = Path(tmp_dir)
            source_path = bundle_dir / "contracts" / "con_demo.s.py"
            source_path.parent.mkdir()
            source = "value = Variable()\n"
            source_path.write_text(source, encoding="utf-8")
            bundle_path = bundle_dir / "contract-bundle.json"
            bundle_path.write_text(
                json.dumps(
                    {
                        "schema": "xian.contract_bundle.v1",
                        "schema_version": 1,
                        "name": "demo",
                        "display_name": "Demo",
                        "version": "0.1.0",
                        "contracts": [
                            {
                                "name": "con_demo",
                                "role": "demo",
                                "path": "contracts/con_demo.s.py",
                                "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
                                "deploy_order": 10,
                                "default_chi": 100000,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(["contract", "bundle", "validate", str(bundle_path)])

            self.assertEqual(exit_code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["name"], "demo")
            self.assertEqual(payload["contracts"][0]["role"], "demo")

    def test_contract_build_artifacts_emits_xian_vm_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            source_path = Path(tmp_dir) / "con_counter.s.py"
            source_path.write_text(
                "\n".join(
                    [
                        "counter = Variable()",
                        "",
                        "@construct",
                        "def seed():",
                        "    counter.set(0)",
                        "",
                        "@export",
                        "def get():",
                        "    return counter.get()",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(["contract", "build-artifacts", str(source_path)])

            self.assertEqual(exit_code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["format"], "xian_contract_artifact_v1")
            self.assertEqual(payload["module_name"], "con_counter")
            self.assertEqual(payload["vm_profile"], "xian_vm_v2")
            self.assertIn("vm_ir_json", payload)
            self.assertIn("vm_ir_sha256", payload["hashes"])

    def test_contract_build_artifacts_writes_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            source_path = tmp_path / "counter.py"
            output_path = tmp_path / "artifacts.json"
            source_path.write_text(
                "\n".join(
                    [
                        "counter = Variable()",
                        "",
                        "@export",
                        "def get():",
                        "    return counter.get()",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "contract",
                        "build-artifacts",
                        str(source_path),
                        "--name",
                        "con_counter",
                        "--output",
                        str(output_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertEqual(stdout.getvalue(), "")
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["module_name"], "con_counter")
            self.assertEqual(payload["vm_profile"], "xian_vm_v2")

    def test_contract_build_preserves_original_utf8_and_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "con_quote.s.py"
            for newline in ("\r\n", "\r"):
                source = newline.join(["@export", "def quote():", "    return '€'", ""])
                raw = source.encode("utf-8")
                path.write_bytes(raw)
                for args in ([str(path)], ["-", "--name", "con_quote"]):
                    with self.subTest(newline=newline, args=args):
                        stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", newline=None)
                        stdout = io.StringIO()
                        with patch("sys.stdin", stdin), redirect_stdout(stdout):
                            self.assertEqual(main(["contract", "build-artifacts", *args]), 0)
                        artifact = json.loads(stdout.getvalue())
                        self.assertEqual(
                            artifact["hashes"]["input_source_sha256"],
                            hashlib.sha256(raw).hexdigest(),
                        )

    def test_contract_build_artifacts_requires_name_before_reading_stdin(self) -> None:
        stdin = io.StringIO("@export\ndef ping():\n    return 1\n")
        with patch("sys.stdin", stdin), self.assertRaisesRegex(ValueError, "--name is required"):
            main(["contract", "build-artifacts", "-"])
        self.assertEqual(stdin.tell(), 0)

    def test_contract_build_artifacts_reads_stdin_and_preserves_hashes(
        self,
    ) -> None:
        source = "\n".join(
            [
                "balances = Hash(default_value=0)",
                "allowances = Hash(default_value=0)",
                "",
                "@construct",
                "def seed(owner: str, supply: int):",
                "    balances[owner] = supply",
                "",
                "@export",
                "def approve(spender: str, amount: int):",
                "    assert amount > 0, 'amount must be positive!'",
                "    allowances[ctx.caller, spender] = amount",
                "    return allowances[ctx.caller, spender]",
                "",
                "@export",
                "def transfer_from(owner: str, to: str, amount: int):",
                "    assert allowances[owner, ctx.caller] >= amount, (",
                "        'allowance too low!'",
                "    )",
                "    assert balances[owner] >= amount, 'balance too low!'",
                "    allowances[owner, ctx.caller] -= amount",
                "    balances[owner] -= amount",
                "    balances[to] += amount",
                "    return balances[to]",
                "",
            ]
        )

        stdout = io.StringIO()
        with patch("sys.stdin", io.StringIO(source)), redirect_stdout(stdout):
            exit_code = main(
                [
                    "contract",
                    "build-artifacts",
                    "-",
                    "--name",
                    "con_allowance_probe",
                ]
            )

        self.assertEqual(exit_code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["format"], "xian_contract_artifact_v1")
        self.assertEqual(payload["module_name"], "con_allowance_probe")
        self.assertNotIn("runtime_code", payload)
        self.assertEqual(
            payload["hashes"]["source_sha256"],
            hashlib.sha256(payload["source"].encode()).hexdigest(),
        )
        self.assertEqual(
            payload["hashes"]["vm_ir_sha256"],
            hashlib.sha256(payload["vm_ir_json"].encode()).hexdigest(),
        )

    def test_contract_build_artifacts_uses_the_compiler_core_alone(self) -> None:
        # build-artifacts needs xian-tech-compiler-core, not xian-tech-contracting.
        source = "@export\ndef ping() -> str:\n    return 'pong'\n"
        script = (
            "import io, json, sys\n"
            "from contextlib import redirect_stdout\n"
            "sys.modules['contracting'] = None\n"
            "import xian_compiler_core\n"
            "from xian_cli.cli import main\n"
            f"sys.stdin = io.StringIO({source!r})\n"
            "out = io.StringIO()\n"
            "with redirect_stdout(out):\n"
            "    code = main(['contract', 'build-artifacts', '-', '--name', 'con_ping'])\n"
            "assert code == 0\n"
            f"expected = xian_compiler_core.compile_contract_artifact('con_ping', {source!r})\n"
            "assert json.loads(out.getvalue()) == expected\n"
        )
        subprocess.run([sys.executable, "-c", script], check=True)

    def test_contract_build_artifacts_has_no_lint_switch(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            main(["contract", "build-artifacts", "-", "--name", "con_ping", "--no-lint"])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--no-lint", stderr.getvalue())

    def test_resolve_configs_dir_uses_workspace_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            resolved = resolve_configs_dir(Path(tmp_dir))

        expected = (WORKSPACE_ROOT / "xian-configs").resolve()
        self.assertEqual(resolved, expected)

    def test_resolve_configs_dir_rejects_missing_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing = Path(tmp_dir) / "missing-configs"

            with self.assertRaisesRegex(
                FileNotFoundError,
                "xian-configs directory does not exist",
            ):
                resolve_configs_dir(Path(tmp_dir), explicit=missing)

    def test_resolve_network_manifest_path_prefers_local_network_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            manifest_path = base_dir / "networks" / "mainnet" / "manifest.json"
            manifest_path.parent.mkdir(parents=True)
            manifest_path.write_text("{}", encoding="utf-8")

            resolved = resolve_network_manifest_path(
                base_dir=base_dir,
                network_name="mainnet",
            )

        self.assertEqual(resolved, manifest_path.resolve())

    def test_resolve_network_manifest_path_prefers_canonical_configs_repo(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            configs_dir = base_dir / "xian-configs"
            manifest_path = configs_dir / "networks" / "mainnet" / "manifest.json"
            manifest_path.parent.mkdir(parents=True)
            manifest_path.write_text("{}", encoding="utf-8")

            resolved = resolve_network_manifest_path(
                base_dir=base_dir,
                network_name="mainnet",
                configs_dir=configs_dir,
            )

        self.assertEqual(resolved, manifest_path.resolve())
