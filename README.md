# xian-cli

`xian-cli` is the operator-facing and automation-facing control plane for
Xian. It owns manifests, node profiles, lifecycle commands, health checks,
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
  CLI --> Configs["xian-configs manifests and templates"]
  CLI --> Stack["xian-stack backend"]
  CLI --> SDK["xian-py client"]
  Configs --> Profiles["Network and node profiles"]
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
Transfer the prepared home privately and deploy the signed Malachite image
with the [native deployment playbook](../xian-deploy/playbooks/malachite.yml).

Use `xian network package-operator-bundle` to export the release recipe and
exact genesis bytes for a Malachite manifest. A source genesis must match
the manifest chain ID and any pinned SHA-256, including its original file
formatting. The bundled manifest records the SHA-256 so operators can
compare it against the coordinator's trusted pin before preparing a home.

## Historical CometBFT Workflows

These commands require the matching archived Stack checkout. Pass it with
`--stack-dir`. For Malachite, use `xian network localnet` or prepare a fresh
home with `xian node malachite prepare` and use the native deployment playbook.

Guided node setup:

```bash
uv run xian setup node
```

For scripted review without changing files:

```bash
uv run xian setup node --mode join --network mainnet --name validator-1 --plan
```

Validator key generation validates both output files before writing either.
Existing key or metadata files require `--force`; unsafe secret-file permissions
or symlinks are refused before replacing any key material.

Create a local network from a template:

```bash
uv run xian network template list
uv run xian network create local-dev --chain-id xian-local-1 \
  --template single-node-dev --generate-validator-key --init-node
uv run xian node start local-dev
uv run xian node status local-dev
```

`single-node-dev` is the full self-contained development profile. It enables
BDS/Postgres, the read-only GraphQL endpoint and GraphiQL browser UI, the node
dashboard, Prometheus, and Grafana. Host-facing endpoints stay on loopback;
inspect their effective URLs with `xian node endpoints local-dev`. Periodic
five-second blocks keep contract time advancing while the node is idle.

The local MatRiCT+ pool uses ordinary signed transactions and its own
committed genesis capability.

A profile's `advanced.metrics.host` and `advanced.metrics.port` are the host
address and port the stack publishes the node's app metrics on
(`XIAN_APP_METRICS_HOST`/`XIAN_APP_METRICS_PORT`, default `127.0.0.1:9108`, so
local only). Inside the container the node always listens on `0.0.0.0:9108`. A
non-loopback host needs the stack's public-metrics opt-in.

The transaction fee policy is chain state chosen at genesis, not node
configuration. Every fee mode carries hard chi caps: `--max-tx-chi` (default
200,000) bounds `chi_supplied` per transaction and `--max-block-chi` (default
3,000,000) bounds the block's total. On a running chain, validators can
change the caps through a governed `__fee_policy` state patch. For a metered 0-fee local network, pass
`--tx-fee-mode free_metered` to `network create` or `setup node --mode local`;
the cap flags work the same in both modes. A bundle network records
the policy as `fee_policy` in its manifest and every `node init` builds it into
genesis; a generated genesis carries it directly. Joining nodes cannot choose
it, and node profiles or `xian.toml` that set fee keys are rejected.

Node profiles start with the shared node defaults, apply template choices and
explicit flags, and save the resolved values. Existing explicit profile values
stay fixed; fields omitted from a profile receive the installed release's defaults.

Block production defaults come from the selected network template or manifest.
For on-demand local development, use `--block-policy-mode on_demand`; for
scheduled empty blocks, pass both a mode and empty-block interval:

```bash
uv run xian setup node --mode local --network local-dev \
  --block-policy-mode periodic --block-policy-interval 1s
```

The interval controls CometBFT empty-block scheduling. It is not an exact
finalized block-time target: observed cadence is still bounded by normal
CometBFT consensus timing, especially `timeout_commit`, and block execution
time.

Join a manifest-backed shared network with the lean `validator` template (the
node and monitoring; BDS, GraphQL and the dashboard stay off):

```bash
uv run xian network join mainnet-node --network mainnet \
  --template validator --generate-validator-key \
  --init-node
uv run xian node start mainnet-node
uv run xian node health mainnet-node
uv run xian node endpoints mainnet-node
```

Package a clean operator handoff bundle for a network manifest:

```bash
uv run xian network package-operator-bundle mainnet \
  --bootstrap-seed '<node_id>@<public-host>:26656' \
  --archive
```

The bundle pins the shipped genesis with `genesis_sha256` (manifest,
`operator-bundle.json`, README); `node init` refuses any genesis whose
installed `config/genesis.json` hashes differently. Publish that value through
a separate channel so participants can check the bundle they received.

Inspect or recover a configured node:

```bash
uv run xian doctor mainnet-node
uv run xian doctor mainnet-node --skip-live-checks
uv run xian snapshot restore mainnet-node
```

Application logs default to seven-day retention, 50 MiB segments and a
250 MiB total budget. Use `--app-log-max-file-mb` and
`--app-log-max-total-mb` on setup/create/join to override the local node profile.
The total must be at least the segment limit; disk pressure from logging may
remove older records before seven days. See the node logging guide in
`xian-docs-web/node/managing.md` for diagnostic and container-log boundaries.

Advanced runtime settings cover CometBFT and application metrics. Numeric
timing and ratio options in node profiles and templates must be finite.

Xian pins its CometBFT source and optional ABCI flush-timer patch in the release manifest. Bootstrap through ordinary replay from
genesis or a verified full-node-store snapshot. `node init` and `node start`
require P2P application state sync to be disabled in the installed CometBFT
configuration. `--skip-health-check` skips the startup RPC wait and still
validates this configuration. `node health` and `doctor` report validation
under `cometbft_config`.

Node profiles accept CometBFT and metrics settings in the `advanced` section.

`xian snapshot restore` and `node init --restore-snapshot` consume a signed
full-node-store manifest from `snapshot_url`, verified against the configured
trusted `snapshot_signing_keys`. The node verifier binds its chain and genesis,
application root and height, and complete CometBFT stores/checkpoint before
publishing data. Recipient node/validator keys and signing state stay local.
This bootstrap trusts the configured snapshot signer; it is not independent
replay of every block. Application-only `xian-state-snapshot` exports are offline
data APIs and cannot bootstrap a node.

Release manifest schema 1 preserves the upstream commit, source URL and SHA256.
Omitting `build.cometbft_abci_flush_patch_sha256` selects stock CometBFT.
Providing it selects the pinned timer patch. For a registry node, `node status`,
`node health` and live `doctor` compare the version printed by the integrated
container to that intent. Health and doctor fail on a mismatch. The status
summary reports `cometbft_binary.ok` as null when a historical stock build
cannot be checked. The version string is diagnostic. For release authenticity,
verify the image digest through the trusted release channel.

Create a signed full-store archive from a stopped nonvalidator home:

```bash
uv run xian node stop snapshot-source
uv run xian snapshot export snapshot-source \
  --archive-output ./node-store.tar.gz \
  --manifest-output ./node-store.manifest.json \
  --snapshot-url https://snapshots.example/node-store.tar.gz \
  --signing-key-file /private/publisher.key
```

For ML-DSA-65, run `python -m xian.snapshot_attestation /private/publisher.key`
in the node Python environment on an offline publisher. Independently install the
printed `ml-dsa-65:<public-key-hex>` pin in `snapshot_signing_keys`. The exporter
reads the private, owner-only key file and writes a signed v3 manifest and local
archive. Classic publishers can use an owner-only 32-byte Ed25519 seed in hex
for v2 manifests. It uses the profile's current node image for native
store inspection, so a host Go binary is not required. Both export and restore
require a successful stopped-runtime status check; unknown status, paused or
restarting containers are refused. A known-empty
fresh home can be restored after its own genesis/configuration/keys are initialized.

On classical homes, existing `recovery apply` plans may supply an independently trusted archive
SHA256 as a lower-level alternative to a signed manifest. The canonical verifier
still requires complete full-store/genesis/application/native-history/resource
checks. A PQ pin, ML-DSA-65 consensus genesis or account registry requires a signed v3 manifest. A plan checksum then additionally pins one archive. `--skip-stop`
skips issuing the stop command, not the stopped-runtime proof.

Recovery plans keep an explicit manual incident policy: `target_height`,
`trusted_block_hash`, and `trusted_app_hash` are not automatically compared to
the restored checkpoint. The plan layer checks chain consistency and, when
live RPC is available, that the live height is at least the target. The canonical
verifier checks the archive's own full-store checkpoint and trust inputs.
Operators must compare that checkpoint with the incident plan before using
`--yes` or starting the restored node; JSON output retains
`requires_manual_hash_confirmation: true` and the manual hash fields.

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
- **Explicit artifacts, not hidden state.** Manifests and node profiles are
  human-readable files. The CLI inspects, generates, and updates them; it
  does not invent state outside them.
- **Templates accelerate, never lock in.** Templates shorten common network
  setups, but an operator who knows what they are doing should still be able to
  work directly with manifests, profiles, and node homes.
- **Diagnostics are first-class.** Health, endpoint discovery, and `doctor`
  paths are core features, not afterthoughts.
- **JSON-first for automation.** Client commands and inspection commands emit
  machine-readable output suitable for scripts and CI.

## Key Directories

- `src/xian_cli/` — commands, models, manifest handling, and backend
  integration.
  - `cli.py`, `parser.py` — argument parsing and command dispatch.
  - `client/` — wallet, query, call, simulate, and transaction commands.
  - `config_repo.py`, `models.py` — manifest and profile schemas.
  - `abci_bridge.py`, `runtime.py` — node-runtime integration.
  - `contract_bundles.py` — hash-pinned contract-bundle validation.
- `scripts/` — install / packaging helpers (e.g. `install.sh`, `install.ps1`).
- `tests/` — CLI behavior and manifest / profile validation coverage.
- `docs/` — architecture, lifecycle contract, distribution notes, backlog.

## Capabilities

- native localnet initialization, start, status, logs, and stop
- hash-verified Malachite node preparation and operator bundles
- workspace diagnostics and historical profile inspection
- Xian VM artifact generation from contract source for offline inspection
- hash-pinned contract-bundle validation
- wallet, query, call / simulate, and transaction automation via `xian-py`

For `xian client tx` commands, select an encrypted active credential with
`--active-backup-file` and `--backup-password-env`. Pass the expected chain ID.
The sender remains the credential’s original account address. Keep the master
backup offline. Historical active files without a policy marker can be bound
to the confirmed chain wire policy using `--account-policy-version 1` or `2`.

## Command Groups

- `xian keys ...` — generate validator and account material
- `xian network localnet ...` — manage a native local development network
- `xian network package-operator-bundle ...` — package a shareable operator handoff
- `xian node malachite prepare ...` — prepare a native node home with exact genesis bytes
- `xian client ...` — wallet, query, call / simulate, and transaction automation
  including source-backed contract submission
- `xian contract build-artifacts ...` — build Xian VM artifacts for inspection
- `xian contract bundle ...` — validate hash-pinned contract bundles
- `xian doctor` — inspect workspace prerequisites

## Validation

Keep `xian-meta` in the sibling workspace for the shared node profile fixtures.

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
