from __future__ import annotations

import json

import pytest

from xian_cli.cli import main


@pytest.fixture
def stack_script(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    script = tmp_path / "xian-stack" / "scripts" / "backend.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "assert sys.argv[1:] == ['--request-json', '-']\n"
        "print('backend diagnostic', file=sys.stderr)\n"
        "print(json.dumps({'request': json.load(sys.stdin), 'cwd': str(Path.cwd())}))\n"
    )
    return script


def test_localnet_requires_an_action(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["network", "localnet"])

    assert exc.value.code == 2
    assert "init,start,stop,status,logs" in capsys.readouterr().err


def test_localnet_init_passes_absolute_paths_to_the_stack(stack_script, tmp_path, capsys):
    assert (
        main(
            [
                "network",
                "localnet",
                "init",
                "--home",
                "fresh chain",
                "--nodes",
                "4",
                "--chain-id",
                "xian-malachite-test-1",
                "--port-offset",
                "300",
                "--configs-dir",
                "checkout configs",
                "--abci-dir",
                "checkout abci",
            ]
        )
        == 0
    )
    output = capsys.readouterr()
    assert output.err == ""
    result = json.loads(output.out)
    assert result["cwd"] == str(stack_script.parents[1])
    assert result["request"] == {
        "schema_version": 1,
        "command": "malachite-localnet-init",
        "options": {
            "home": str(tmp_path / "fresh chain"),
            "nodes": 4,
            "chain_id": "xian-malachite-test-1",
            "port_offset": 300,
            "configs_dir": str(tmp_path / "checkout configs"),
            "abci_dir": str(tmp_path / "checkout abci"),
        },
    }


@pytest.mark.parametrize("profile", ["standard", "strict", "matrict"])
def test_localnet_init_can_select_a_genesis_profile(stack_script, capsys, profile):
    assert main(["network", "localnet", "init", "--genesis-profile", profile]) == 0
    assert json.loads(capsys.readouterr().out)["request"]["options"] == {"genesis_profile": profile}


@pytest.mark.parametrize("action", ["start", "status", "logs", "stop"])
def test_localnet_actions_accept_an_explicit_stack_dir(stack_script, capsys, action):
    renamed_stack = stack_script.parents[1].rename(stack_script.parents[2] / "local stack")

    assert main(["network", "localnet", action, "--stack-dir", "local stack"]) == 0

    assert json.loads(capsys.readouterr().out) == {
        "request": {"schema_version": 1, "command": f"malachite-localnet-{action}", "options": {}},
        "cwd": str(renamed_stack),
    }


def test_localnet_start_passes_binary_overrides(stack_script, tmp_path, capsys):
    assert (
        main(
            [
                "network",
                "localnet",
                "start",
                "--node-bin",
                "bin/malachite",
                "--app-bin",
                "bin/xian-abci",
                "--timeout-seconds",
                "5",
            ]
        )
        == 0
    )
    request = json.loads(capsys.readouterr().out)["request"]
    assert request["command"] == "malachite-localnet-start"
    assert request["options"] == {
        "node_bin": str(tmp_path / "bin/malachite"),
        "app_bin": str(tmp_path / "bin/xian-abci"),
        "timeout_seconds": 5.0,
    }


def test_localnet_logs_passes_selection(stack_script, capsys):
    assert main(["network", "localnet", "logs", "--node", "0", "--lines", "20"]) == 0
    request = json.loads(capsys.readouterr().out)["request"]
    assert request["command"] == "malachite-localnet-logs"
    assert request["options"] == {"node": 0, "lines": 20}


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_localnet_reports_backend_error(stack_script, stream):
    stack_script.write_text(
        f"import sys\nprint('validator did not become ready', file=sys.{stream})\nsys.exit(1)\n"
    )

    with pytest.raises(RuntimeError, match="start.*validator did not become ready"):
        main(["network", "localnet", "start"])


@pytest.mark.parametrize("response", ["not-json", "[]"])
def test_localnet_rejects_invalid_backend_report(stack_script, response):
    stack_script.write_text(f"print({response!r})\n")

    with pytest.raises(ValueError, match="invalid JSON"):
        main(["network", "localnet", "status"])


def test_localnet_start_opts_into_intentkit(stack_script, capsys):
    assert (
        main(
            [
                "network",
                "localnet",
                "start",
                "--intentkit",
                "--intentkit-port",
                "48000",
                "--intentkit-api-port",
                "48080",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["request"]["options"] == {
        "intentkit": True,
        "intentkit_port": 48000,
        "intentkit_api_port": 48080,
    }
