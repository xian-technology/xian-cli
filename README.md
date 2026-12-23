# xian-cli

`xian-cli` is the operator-facing and automation-facing control plane for
Xian. It owns manifests, operator bundles, node preparation,
local bootstrap flows, and JSON-first client commands without turning
`xian-abci`, `xian-py`, or `xian-stack` into user-facing tools.

The published PyPI package is `xian-tech-cli`. The installed console command
remains `xian`. Runtime-heavy commands expect access to `xian-stack` and
canonical manifests from `xian-configs`, either through the default sibling
workspace layout or explicit `--stack-dir` and `--configs-dir` flags.

## Control Plane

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

## Quick Start

Local development in a sibling-repo workspace:

```bash
uv sync --group dev
uv run xian --help
```

Isolated operator install from a published release:

```bash
uv tool install xian-tech-cli
xian --help
```

Bootstrap installer (requires `uv`):

```bash
curl -fsSL https://raw.githubusercontent.com/xian-technology/xian-cli/main/scripts/install.sh | sh
```

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/xian-technology/xian-cli/main/scripts/install.ps1 | iex
```

Set `XIAN_CLI_VERSION` before either installer to pin a specific release.

### Common Workflows

Run a fresh Malachite development network from the sibling workspace root
with the matching `xian-abci` and `xian-stack` checkouts:

```bash
cargo build --locked --release --manifest-path xian-abci/malachite-node/Cargo.toml
uv run --project xian-cli xian network localnet init --home ./malachite-dev
uv run --project xian-cli xian network localnet start --home ./malachite-dev
uv run --project xian-cli xian network localnet status --home ./malachite-dev
uv run --project xian-cli xian network localnet stop --home ./malachite-dev
```

Add `--intentkit` to `network localnet start` to run IntentKit v4 in Docker
alongside the native validators. Status reports the local UI and API URLs.
Stop retains the Docker volumes and the encryption key in
`<home>/intentkit/stack.env`. See the [IntentKit guide](../xian-docs-web/tools/xian-intentkit.md).

The localnet starts four validators by default and binds RPC to loopback.
Set `--genesis-profile strict` at init to create a paid, hybrid-account
network with ML-DSA-65 validators. The `matrict` profile also enables the
experimental private pool.
See the [Malachite localnet guide](../xian-docs-web/node/malachite-localnet.md)
for prerequisites, ports and logs.

For a fresh multi-host Malachite network, use the same reviewed genesis on
every host. Use `xian-malachite keygen --output <path>` on each host to
generate a networking key and collect its public peer ID before setting up
the peer lists. Generate a separate key on each host with
`xian-malachite peer-keygen --output ./peer-tls.key`. Independently verify
each public peer ID and `peer_tls_pin`. Prepare a JSON array containing only
trusted remote peers in `peer-roster.json`. Each object has `peer_id`,
`pin` (the 64-digit hexadecimal TLS pin) and optionally `relay` (IP and port).
Use `[]` for an isolated node. A consensus address ends in `/p2p/<peer_id>`
and each relay destination must match its binding. Record the emitted
`config_sha256` and `peer_tls_pin` in the private deployment inventory.

```bash
xian node malachite prepare \
  --home ./prepared-node --moniker replica-1 \
  --genesis ./genesis.json --genesis-sha256 "$GENESIS_SHA256" \
  --private-ip "$PRIVATE_IP" --network-key ./network.key \
  --peer-tls-key ./peer-tls.key --peer-roster ./peer-roster.json \
  --peer "$CONSENSUS_PEER" --relay-peer "$TRANSACTION_PEER"
```

Pass private regular files (mode 0600) directly to `--network-key`, `--peer-tls-key` and
`--validator-key`. Preparation rejects symlinked seeds and group or other
access. An optional `--validator-key` enables signing with a separate key.
Transfer the home privately. The default `--runtime integrated` layout
continues to work with the signed Malachite image and the
[deployment playbook](../xian-deploy/playbooks/malachite.yml).

For private qualification with the Python-free validator image, add
`--runtime native` to the preparation command above. This places the exact
genesis at the root of the new home. Initialize the application on the
target with the image's `init` command, or `init-snapshot` for full-store
recovery into a fresh non-signing replica. Follow the
[validator image guide](../xian-stack/docs/VALIDATOR_IMAGE.md) for permissions
and startup. Keep the two layouts and their signing histories separate.

Use `xian network package-operator-bundle` to export the release recipe and
exact genesis bytes for a Malachite manifest. A source genesis must match
the manifest chain ID and any pinned SHA-256, including its original file
formatting. The bundled manifest records the SHA-256 so operators can
compare it against the coordinator's trusted pin before preparing a home.

### Node operations

Read [node status and maintenance](docs/LIFECYCLE_CONTRACT.md#node-status-and-maintenance)
for health criteria, local store growth and the pruning procedure. Separate
[certified snapshot operations](docs/SNAPSHOTS.md) export, verify, publish
and restore a checkpoint.

```bash
xian node status --node-url http://127.0.0.1:26657
xian node health --expect-chain-id "$CHAIN_ID"
xian node peers
xian node storage --home ./prepared-node > sample.json
# After a representative period of activity
xian node storage --home ./prepared-node --previous sample.json
```

Preparation retains all history by default. Only enable rolling retention
with an independent archive. Check the release and the archive's coverage
before changing the configuration or running manual pruning.

### Validator keys

For a locally held consensus key, generate a private hex seed in a fresh
directory. Choose the suite specified by genesis. This example uses ML-DSA-65.

```bash
xian keys validator generate --validator-key-type ml_dsa_65 --out-dir ./private
xian keys validator prove --key-file ./private/validator.key \
  --chain-id "$CHAIN_ID" --account "$ACCOUNT"
```

Generation prints the public key, suite and path. Keep `validator.key` private
and pass it to `node malachite prepare --validator-key` on the signing host.
The proof command is for ML-DSA-65 enrollment with `validators.register`.
It prints `consensus_public_key` and `consensus_proof` for the specified chain
and account. Keep the validator seed separate from the account credential.

### Client commands

Wallet, query, and transaction automation against a running node:

```bash
uv run xian client wallet generate --private-key-out ./wallet.key
uv run xian client query nonce --node-url http://127.0.0.1:26657 <address>
uv run xian client query indexed-tx --node-url http://127.0.0.1:26657 <tx-hash>
uv run xian client tx transfer \
  --node-url http://127.0.0.1:26657 \
  --private-key-env XIAN_PRIVATE_KEY \
  <recipient> 1.25
```

`tx transfer` sends to an account address (64 lowercase hex characters) or a
deployed contract. It refuses any other recipient, since tokens sent to a
mistyped name are lost.

Transaction JSON reports the observed CheckTx response in `admission` as
`accepted`, `rejected`, or `unknown`. Use `finalized` and `receipt.success`
to check execution. Transaction commands exit with status 1 for a refused
submission, a failed execution, or a commit-mode result without a receipt.

## Operator Journeys

Use `xian-cli` when you want a stable human-facing command surface. The CLI
reads committed assets from `xian-configs`, delegates runtime-heavy local
operations to `xian-stack`, and uses `xian-py` for wallet / RPC automation.

| Goal | Primary commands | Backing repo |
| --- | --- | --- |
| Run a local network | `xian network localnet init/start/status/logs/stop` | `xian-stack`, `xian-abci` |
| Package operator handoff | `xian network package-operator-bundle ...` | `xian-cli`, `xian-configs` |
| Prepare a deployment | `xian node malachite prepare ...` | `xian-abci`, `xian-deploy` |
| Check workspace prerequisites | `xian doctor` | `xian-cli`, `xian-stack`, `xian-configs` |
| Validate deployment bundles | `xian contract bundle validate ...` | product or contract repos |
| Submit contract source | `xian client tx submit-source ...` | product or contract repos, `xian-py` |
| Script chain interactions | `xian client query/call/simulate/tx ...` | `xian-py` |

Product repos own product bootstrap. Use the CLI for generic bundle and
transaction helpers, then run the product repo's installer:

```bash
uv run xian contract bundle validate ../xian-dex/contract-bundle.json
cd ../xian-dex
uv run python scripts/bootstrap_dex.py --recipe local-demo
```

Validate a hash-pinned contract bundle directly:

```bash
uv run xian contract bundle validate ../xian-dex/contract-bundle.json
```

Build Xian VM artifacts from source for offline inspection or CI checks:

```bash
uv run xian contract build-artifacts ./contracts/con_counter.s.py \
  --output ./dist/con_counter.artifacts.json
```

The command calls the Rust compiler core (`xian_compiler_core`, package
`xian-tech-compiler-core`) directly, so its output is byte-identical to
`xian_compiler_core.compile_contract_artifact` and to the WASM
`@xian-tech/compiler` used by the IDE. The compiler always applies its lint
rules; they are part of admission.

Artifact inspection, client calls, simulations, transfers and deployments use
`xian_vm_v2`. In `--kwargs-json` and
`--args-json`, fractional JSON numbers are read directly as decimals. Use a
quoted `--kwargs-json '{"amount":0.000000000000000000000000000001}'` to
preserve each source digit. Typed `__fixed__` wrappers are also accepted.

Submit contract source through the same signed transaction surface as other
client automation:

```bash
uv run xian client tx submit-source ./contracts/con_counter.s.py \
  --node-url http://127.0.0.1:26657 \
  --private-key-env XIAN_PRIVATE_KEY \
  --mode commit
```

For scripts and CI, prefer commands that emit JSON and avoid parsing human
status text. `xian client tx ...` always prints its JSON result and exits 1
when the node refused the transaction, when it executed and failed (its fee is
still paid), or when a `--mode commit` wait ended without finalization:

```bash
uv run xian client query balance \
  --node-url http://127.0.0.1:26657 \
  <address>
```

## Principles

- **Operator UX lives here.** Deterministic node logic stays in `xian-abci`,
  and local runtime orchestration stays in `xian-stack`. This repo is the
  control plane that ties them together.
- Verify the exact genesis bytes and peer identities before preparing a home.
- Use `doctor` for workspace checks and `network localnet status` for running validators.
- **JSON-first for automation.** Client commands and inspection commands emit
  machine-readable output suitable for scripts and CI.

## Key Directories

- `src/xian_cli/` — commands, models, manifest handling, and backend
  integration.
  - `cli.py`, `parser.py` — argument parsing and command dispatch.
  - `client/` — wallet, query, call, simulate, and transaction commands.
  - `config_repo.py`, `models.py` — network manifest validation.
  - `abci_bridge.py`, `runtime.py` — node-runtime integration.
  - `contract_bundles.py` — hash-pinned contract-bundle validation.
- `scripts/` — install / packaging helpers (e.g. `install.sh`, `install.ps1`).
- `tests/` — CLI behavior and manifest validation coverage.
- `docs/` — architecture, lifecycle contract, distribution notes, backlog.

## Capabilities

- native localnet initialization, start, status, logs, and stop
- hash-verified Malachite node preparation and operator bundles
- workspace diagnostics
- Xian VM artifact generation from contract source for offline inspection
- hash-pinned contract-bundle validation
- wallet, query, call / simulate, and transaction automation via `xian-py`

For `xian client tx` commands, select an encrypted active credential with
`--active-backup-file` and `--backup-password-env`. Pass the expected chain ID.
The sender remains the credential’s original account address. Keep the master
backup offline. Historical active files without a policy marker can be bound
to the confirmed chain wire policy using `--account-policy-version 1` or `2`.

## Command Groups

- `xian keys ...` — generate validator seeds and prove enrollment
- `xian network localnet ...` — manage a native local development network
- `xian network package-operator-bundle ...` — package a shareable operator handoff
- `xian node malachite prepare ...` — prepare a native node home with exact genesis bytes
- `xian node status`, `health`, `peers` — query a live RPC endpoint
- `xian node storage`, `inspect`, `prune` — measure disk usage or manage a stopped store
- `xian snapshot ...` — witness, export, verify, publish and restore certified snapshots
- `xian recovery validate` — rehearse a restore on a disposable replica
- `xian client ...` — wallet, query, call / simulate, and transaction automation
  including source-backed contract submission
- `xian contract build-artifacts ...` — build Xian VM artifacts for inspection
- `xian contract bundle ...` — validate hash-pinned contract bundles
- `xian doctor` — inspect workspace prerequisites

## Validation

Run from the sibling workspace with `xian-abci`, `xian-configs`, `xian-contracting`,
`xian-py` and `xian-stack` checked out.

```bash
uv sync --group dev
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

## Related Docs

- [AGENTS.md](AGENTS.md) — repo-specific guidance for AI agents and contributors
- [docs/README.md](docs/README.md) — index of internal docs
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — major components and dependency direction
- [docs/BACKLOG.md](docs/BACKLOG.md) — open work and follow-ups
- [docs/LIFECYCLE_CONTRACT.md](docs/LIFECYCLE_CONTRACT.md) — node-lifecycle contract that the CLI enforces
- [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md) — packaging, install paths, and release-channel rules
