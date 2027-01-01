# xian-cli

[![CI](https://github.com/xian-technology/xian-cli/actions/workflows/validate.yml/badge.svg)](https://github.com/xian-technology/xian-cli/actions/workflows/validate.yml)
[![PyPI](https://img.shields.io/pypi/v/xian-tech-cli.svg)](https://pypi.org/project/xian-tech-cli/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/xian-technology/xian-cli/blob/main/LICENSE)

`xian-cli` is the command line for running and automating Xian networks. It
starts local networks, prepares nodes for deployment, checks their health, and
sends queries and transactions with JSON output for scripts.

Install it from PyPI as
[`xian-tech-cli`](https://pypi.org/project/xian-tech-cli/); the command is
`xian`. The [user documentation](https://docs.xian.technology/tools/xian-cli)
walks through the common tasks. For a personal wallet in the terminal, use
[`xian-wallet-cli`](https://github.com/xian-technology/xian-wallet-cli).

## Overview

```mermaid
flowchart LR
  Operator["Operator or automation"] --> CLI["xian CLI"]
  CLI --> Configs["xian-configs manifests"]
  CLI --> Stack["xian-stack backend"]
  CLI --> SDK["xian-py client"]
  Configs --> Bundles["Operator bundles"]
  Stack --> Runtime["Local node runtime"]
  SDK --> Node["Running Xian node"]
  Runtime --> Node
```

| Goal | Primary commands | Works with |
| --- | --- | --- |
| Run a local network | `xian network localnet init/start/status/logs/stop` | `xian-stack`, `xian-abci` |
| Hand a network to operators | `xian network package-operator-bundle` | `xian-configs` |
| Prepare a node for deployment | `xian node malachite prepare` | `xian-abci`, `xian-deploy` |
| Check and maintain a node | `xian node status/health/peers/storage/inspect/prune` | a node's RPC or its stopped store |
| Move or recover state | `xian snapshot`, `xian recovery validate` | `xian-abci` |
| Create validator keys | `xian keys validator generate/prove` | — |
| Query and send transactions | `xian client wallet/query/call/simulate/tx` | `xian-py` |
| Check contracts and bundles | `xian contract build-artifacts`, `xian contract bundle validate` | product and contract repos |
| Check the workspace | `xian doctor` | sibling checkouts |

Commands that run or prepare nodes need
[`xian-stack`](https://github.com/xian-technology/xian-stack) and the manifests
from [`xian-configs`](https://github.com/xian-technology/xian-configs). They are
found as sibling checkouts or through `--stack-dir` and `--configs-dir`.

## Quick Start

You need Python 3.14 and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install xian-tech-cli
xian --help
```

The bootstrap installers do the same. Set `XIAN_CLI_VERSION` first to pin a
release.

```bash
curl -fsSL https://raw.githubusercontent.com/xian-technology/xian-cli/main/scripts/install.sh | sh
```

```powershell
irm https://raw.githubusercontent.com/xian-technology/xian-cli/main/scripts/install.ps1 | iex
```

To work on the CLI itself, clone it into a sibling-repo workspace:

```bash
uv sync --group dev
uv run xian --help
```

## Local Networks

Run these from the directory that holds the matching `xian-cli`, `xian-abci` and
`xian-stack` checkouts:

```bash
cargo build --locked --release --manifest-path xian-abci/malachite-node/Cargo.toml
uv run --project xian-cli xian network localnet init --home ./malachite-dev
uv run --project xian-cli xian network localnet start --home ./malachite-dev
uv run --project xian-cli xian network localnet status --home ./malachite-dev
uv run --project xian-cli xian network localnet stop --home ./malachite-dev
```

The localnet starts four validators by default and binds RPC to loopback.

- `--genesis-profile strict` at init creates a paid network with hybrid accounts
  and ML-DSA-65 validators. `matrict` also enables the experimental private pool.
- `--intentkit` at start runs IntentKit v4 in Docker beside the validators.
  Status reports its UI and API URLs. Stop keeps the Docker volumes and the
  encryption key in `<home>/intentkit/stack.env`. See the
  [IntentKit guide](https://docs.xian.technology/tools/xian-intentkit).

The [Malachite localnet guide](https://docs.xian.technology/node/malachite-localnet)
covers prerequisites, ports and logs.

## Preparing a Node

Every host of a multi-host network uses the same reviewed genesis.

Use unique JSON keys and finite numbers in manifests, genesis and peer
rosters. Keep the bundle separate from the source manifest and participant
data. Packaging rejects symlinks at the output directory and on generated
paths, as well as hard-linked files, even with `--force`. Use a fresh `--output`
directory if you have linked an older bundle into another deployment.

1. On each host, generate a networking key with
   `xian-malachite keygen --output <path>` and a transport key with
   `xian-malachite peer-keygen --output ./peer-tls.key`. Collect the public peer
   IDs and `peer_tls_pin` values, and verify each one independently.
2. Write `peer-roster.json`: a JSON array of the trusted remote peers. Each
   object has `peer_id`, `pin` (the 64-digit hexadecimal TLS pin) and optionally
   `relay` (IP and port). Use `[]` for an isolated node. A consensus address ends
   in `/p2p/<peer_id>`, and each relay destination must match its entry.
3. Prepare the home:

```bash
xian node malachite prepare \
  --home ./prepared-node --moniker replica-1 \
  --genesis ./genesis.json --genesis-sha256 "$GENESIS_SHA256" \
  --private-ip "$PRIVATE_IP" --network-key ./network.key \
  --peer-tls-key ./peer-tls.key --peer-roster ./peer-roster.json \
  --peer "$CONSENSUS_PEER" --relay-peer "$TRANSACTION_PEER"
```

4. Record the printed `config_sha256` and `peer_tls_pin` in the private
   deployment inventory, transfer the home privately, and deploy it with the
   [Malachite playbook](https://github.com/xian-technology/xian-deploy/blob/main/playbooks/malachite.yml).

Pass private regular files (mode 0600) to `--network-key`, `--peer-tls-key` and
`--validator-key`. Preparation rejects symlinked seeds and group or other access.
`--validator-key` is optional and enables signing with a separate key.

For validator key imports, client signing and wallet upgrades, pass the
exact key file path or environment variable name. Spaces are part of the
name. The CLI ignores surrounding whitespace in the key itself.

The default `--runtime integrated` layout works with the signed Malachite image.
For private qualification with the Python-free validator image, add
`--runtime native`: it places the exact genesis at the root of the new home.
Then initialize the application on the target with the image's `init` command, or
`init-snapshot` for full-store recovery into a fresh non-signing replica. The
[validator image guide](https://github.com/xian-technology/xian-stack/blob/main/docs/VALIDATOR_IMAGE.md)
covers permissions and startup. Keep the two layouts and their signing histories
separate.

### Operator bundles

`xian network package-operator-bundle` exports the release recipe and exact
genesis bytes for a Malachite manifest. A source genesis must match the
manifest's chain ID and any pinned SHA-256, including its original file
formatting. The bundled manifest records the SHA-256, so operators can compare it
with the coordinator's trusted pin before they prepare a home.

### Validator keys

Generate a private hex seed in a fresh directory, with the suite the genesis
specifies. This example uses ML-DSA-65:

```bash
xian keys validator generate --validator-key-type ml_dsa_65 --out-dir ./private
xian keys validator prove --key-file ./private/validator.key \
  --chain-id "$CHAIN_ID" --account "$ACCOUNT"
```

Generation prints the public key, suite and path. Keep `validator.key` private,
separate from the account credential, and pass it to
`node malachite prepare --validator-key` on the signing host. `prove` is for
ML-DSA-65 enrollment with `validators.register`: it prints
`consensus_public_key` and `consensus_proof` for that chain and account.

## Operating a Node

```bash
xian node status --node-url http://127.0.0.1:26657
xian node health --expect-chain-id "$CHAIN_ID"
xian node peers
xian node storage --home ./prepared-node > sample.json
# After a representative period of activity
xian node storage --home ./prepared-node --previous sample.json
```

[Node status and maintenance](https://github.com/xian-technology/xian-cli/blob/main/docs/LIFECYCLE_CONTRACT.md#node-status-and-maintenance)
describes the health criteria, local store growth and the pruning procedure.
Preparation keeps all history by default. Enable rolling retention only with an
independent archive, and check the release and the archive's coverage before you
change the configuration or prune manually. For example, on a signing node
add `--retention-profile validator --max-history-gb 100 --archive-confirmed`
to preparation to target 100 decimal GB of block and receipt history.
The node keeps required evidence even when that exceeds the budget.

[Certified snapshots](https://github.com/xian-technology/xian-cli/blob/main/docs/SNAPSHOTS.md) export, verify, publish and restore a
checkpoint. `xian recovery validate` rehearses a restore on a disposable replica.

## Queries and Transactions

```bash
xian client wallet generate --private-key-out ./wallet.key
xian client query balance --node-url http://127.0.0.1:26657 <address>
xian client query nonce --node-url http://127.0.0.1:26657 <address>
xian client query indexed-tx --node-url http://127.0.0.1:26657 <tx-hash>
xian client tx transfer \
  --node-url http://127.0.0.1:26657 \
  --private-key-env XIAN_PRIVATE_KEY \
  <recipient> 1.25
```

On a network that lists old addresses, a holder moves one to new keys:

```bash
xian client wallet upgrade --node-url http://127.0.0.1:26657 --chain-id ID --out my-new-keys
```

It asks for the old private key or recovery phrase and a new password. The encrypted
keys are saved and opened again before anything is sent. If the command stops, run it
again with the same folder: it keeps the keys and never pays twice.

A simulated call that fails ends with exit code 1, like a failed transaction. The JSON
says why. `query balance` answers 0 for an unknown account and gives a hint when the
address cannot be one.

`tx transfer` sends a positive amount to an account address (64 lowercase
hex characters) or a deployed contract. It refuses zero and negative amounts
before signing to avoid fees on failed transfers. It also refuses any other
recipient, since tokens sent to a mistyped name are lost.

Deploy a contract from source through the same signed transaction path:

```bash
xian client tx submit-source ./contracts/con_counter.s.py \
  --node-url http://127.0.0.1:26657 \
  --private-key-env XIAN_PRIVATE_KEY \
  --mode commit
```

Use a UTF-8 file or pipe UTF-8 bytes with `submit-source - --name con_counter`.
Submission preserves the original line endings, including CRLF and bare CR,
just like `contract build-artifacts`. If you supply a private key through
standard input, read the contract from a file.

**Results.** `xian client tx` always prints JSON. `admission` is the observed
CheckTx response: `accepted`, `rejected` or `unknown`. Read `finalized` and
`receipt.success` for execution. The command exits with status 1 when the node
refused the transaction, when it executed and failed (its fee is still paid), or
when a `--mode commit` wait ended without a receipt.

**Exact numbers.** Calls use `xian_vm_v2`. In `--kwargs-json` and `--args-json`,
fractional JSON numbers are read directly as decimals. Quote the JSON to keep
every digit: `--kwargs-json '{"amount":0.000000000000000000000000000001}'`. Typed
`__fixed__` wrappers are accepted too.
Each JSON object must have unique keys, including inside nested arguments.

**Submission options.** Use a positive finite `--timeout-seconds` for transactions
and wallet upgrades. A transaction's `--poll-interval-seconds` must be finite
and can be zero. Negative polling intervals, nonces and chi budgets are refused
before the CLI opens a wallet.

**Hybrid accounts.** For `xian client tx`, select an encrypted active credential
with `--active-backup-file` and `--backup-password-env`, and pass the expected
chain ID. The sender remains the credential's original account address. Keep the
master backup offline. An active file without a policy marker can be bound to the
confirmed chain policy with `--account-policy-version 1` or `2`.

## Contracts and Bundles

Validate a hash-pinned bundle, then run the installer of the repo that owns the
product:

```bash
uv run xian contract bundle validate ../xian-dex/contract-bundle.json
cd ../xian-dex
uv run python scripts/bootstrap_dex.py --recipe local-demo
```

Build Xian VM artifacts from source for offline inspection or CI checks:

```bash
xian contract build-artifacts ./contracts/con_counter.s.py \
  --output ./dist/con_counter.artifacts.json
```

This calls the Rust compiler core (`xian-tech-compiler-core`) directly, so the
output is byte-identical to `xian_compiler_core.compile_contract_artifact` and to
the WASM `@xian-tech/compiler` in the IDE. Use UTF-8 for files and piped
input. The artifact records the original input hash, including line endings.
The compiler always applies its lint rules as part of admission.

## Principles

- **Operator UX lives here.** Deterministic node logic stays in `xian-abci`, and
  local runtime orchestration stays in `xian-stack`. This repo ties them
  together.
- **Verify before preparing.** Check the exact genesis bytes and peer identities
  before a home is created.
- **JSON first for automation.** Client and inspection commands print
  machine-readable output. Scripts should not parse human status text.
- **Products own their bootstrap.** The CLI has generic bundle and transaction
  helpers; installers live with the product.

## Key Directories

- `src/xian_cli/` — commands, models, manifest handling and backend integration
  - `cli.py`, `parser.py` — argument parsing and command dispatch
  - `commands/` — network, node, snapshot, validator and doctor commands
  - `client/` — wallet, query, call, simulate and transaction commands
  - `config_repo.py`, `models.py` — network manifest resolution and validation
  - `abci_bridge.py`, `runtime.py` — node-runtime integration
  - `contract_bundles.py` — hash-pinned contract-bundle validation
- `scripts/` — installers and the release smoke test
- `tests/` — CLI behavior and manifest validation coverage
- `docs/` — architecture, lifecycle contract, snapshots, distribution, backlog

## Validation

Run from the sibling workspace with `xian-abci`, `xian-configs`,
`xian-contracting`, `xian-py` and `xian-stack` checked out.

```bash
uv sync --group dev
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

## Related Docs

- [AGENTS.md](https://github.com/xian-technology/xian-cli/blob/main/AGENTS.md) — guidance for AI agents and contributors
- [docs/README.md](https://github.com/xian-technology/xian-cli/blob/main/docs/README.md) — index of internal docs
- [docs/ARCHITECTURE.md](https://github.com/xian-technology/xian-cli/blob/main/docs/ARCHITECTURE.md) — components and dependency direction
- [docs/BACKLOG.md](https://github.com/xian-technology/xian-cli/blob/main/docs/BACKLOG.md) — open work and follow-ups
- [docs/LIFECYCLE_CONTRACT.md](https://github.com/xian-technology/xian-cli/blob/main/docs/LIFECYCLE_CONTRACT.md) — the node-lifecycle contract the CLI enforces
- [docs/SNAPSHOTS.md](https://github.com/xian-technology/xian-cli/blob/main/docs/SNAPSHOTS.md) — certified snapshot operations
- [docs/DISTRIBUTION.md](https://github.com/xian-technology/xian-cli/blob/main/docs/DISTRIBUTION.md) — packaging, install paths and release channels

## License

MIT, see [LICENSE](https://github.com/xian-technology/xian-cli/blob/main/LICENSE).
