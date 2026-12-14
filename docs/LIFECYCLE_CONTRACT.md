# Xian CLI Lifecycle Contract

## Goal

`xian-cli` is the operator-facing control plane for Xian nodes and networks. It should own the workflow, persist the operator's source-of-truth files, and call lower-level code from `xian-abci` and `xian-stack`. Operators should not need to shell into containers or replay Make targets manually.

## User-Facing Command Surface

The external UX should stay smaller than the internal lifecycle.

Primary Malachite commands:

- `xian network localnet init/start/status/logs/stop`
- `xian network package-operator-bundle`
- `xian node malachite prepare`

`network package-operator-bundle` materializes a contract bundle or copies
an existing Malachite genesis file byte for byte. Relative source paths
resolve beside the manifest first, then under the workspace base directory.
The source must identify the manifest chain. The pin covers the exact bytes
that the native node receives, including whitespace and line endings.

`node malachite prepare` verifies the exact genesis file against a trusted
SHA-256 before creating a private home for the native release. Preparation emits
public deployment metadata and keeps private key files in the home. Use
the native `xian-deploy` playbook for deployment lifecycle operations.

Historical commands require the matching archived CometBFT Stack checkout:

- `xian keys validator generate`
- `xian keys validator prove`
- `xian network template list`
- `xian network template show`
- `xian network create`
- `xian network join`
- `xian node init`
- `xian node start`
- `xian node stop`
- `xian node status`
- `xian node endpoints`
- `xian node health`
- `xian recovery validate`
- `xian recovery apply`
- `xian snapshot export`
- `xian snapshot restore`
- `xian doctor`

Command intent:

- `network template list/show` surfaces canonical or local starter templates
  that prefill network and node-profile defaults.
- `network create` defines a new network manifest and may bootstrap the first
  local node for that network, including a multi-validator local genesis when
  the operator declares additional initial validators.
- `network join` defines a local node profile for an existing network and may
  initialize the node immediately.
- `node init` performs all preparation stages needed before startup.
- `node status` reports local bootstrap state, backend runtime state, and
  optional live RPC status.
- `snapshot export` writes a signed full-node-store archive and manifest from a stopped nonvalidator.
- `snapshot restore` applies the effective snapshot source to an initialized
  node home.
- `doctor` checks workspace prerequisites and optional node prerequisites.
- `node start` launches the runtime and verifies health.

`node init` should hide most of the current manual steps. It is the boundary between persisted intent and generated runtime state.

### Malachite Localnet

`network localnet` initializes and manages a fresh native development network.
The stack writes the localnet metadata, genesis, and per-validator homes under
the selected `--home`. `start`, `status`, `logs`, and `stop` operate on that
same home. Four validators are created by default. Configuration and process
lifecycle belong to `xian-stack`.

The `genesis_profile` option selects `standard` (the default), `strict`, or
`matrict`. The last two profiles create paid genesis with version-2 accounts
and a homogeneous ML-DSA-65 validator set. Only `matrict` enables the private
pool. These profiles return `founder_account_file` in their status. The
`standard` profile returns `founder_key_file` for its Ed25519 founder.

The CLI uses schema 1 of the stack backend request, with command names
`malachite-localnet-init`, `malachite-localnet-start`, `malachite-localnet-status`,
`malachite-localnet-logs`, and `malachite-localnet-stop`. The options object
contains explicitly supplied options in snake case. The CLI resolves path
options from the invoking directory before passing them to the stack.

### Historical CometBFT Bootstrap and Upstream Provenance

Manifest-backed nodes support stock CometBFT and the release-pinned ABCI flush-timer fix. Bootstrap through replay from genesis
or a verified full-node-store snapshot. Managed CometBFT configuration sets
`[statesync].enable = false`. Initialization validates an existing `config.toml`
before overwriting it, and startup validates it before launching the runtime,
including with `--skip-health-check`. `node health` and `doctor` report invalid
or unreadable configuration under `cometbft_config` and exit nonzero.

Node endpoints and runtime requests expose the configured services. The CLI
rejects unknown keys in profiles and network manifests. New local
private-payment networks distribute a materialized genesis with the pool ID
and feature state.

Release manifest schema 1 preserves the upstream source URL, archive digest
and optional lowercase 40-hex source commit. An absent
`build.cometbft_abci_flush_patch_sha256` selects the stock binary. The only
accepted patch is the reviewed ABCI flush-timer change on its exact upstream
archive and commit. Parsing rejects retired history and snapshot patch fields.
For registry nodes, status exposes the expected and observed `cometbft version`
strings under `summary.cometbft_binary` when the backend is running. Health
and live doctor fail if the observed build disagrees, or an explicitly requested
timer build cannot be observed. Older backends can report an unverified stock
build (`ok: null`). A live runtime without a configured release manifest also
reports its observed version with `expected_version: null` and `ok: null`. CometBFT RPC reports the upstream protocol version and
cannot distinguish these builds. The image digest anchors release identity.

## Internal Lifecycle Stages

### 1. Key Material

- Owner: `xian-cli`
- Helpers: `xian-abci` for CometBFT validator key formatting, `xian-py` for wallet utilities when needed
- Inputs: existing private key or request to generate one
- Outputs: validator key bundle and metadata

This stage produces the validator material required for `priv_validator_key.json`. Private keys must not be embedded in network manifests.

### 2. Network Manifest

- Owner: `xian-cli`
- Source of truth: network manifest JSON, either local or canonical from `xian-configs`
- Inputs: chain ID, genesis declaration, P2P seeds, optional snapshot
  source, and block-time policy
- Outputs: immutable network-level description

This stage defines facts about a network, not about a specific node.

### 3. Node Profile

- Owner: `xian-cli`
- Source of truth: node profile JSON
- Inputs: network reference, moniker, key references, services, advanced runtime
  settings, home path, and optional local block-policy override
- Outputs: local node intent

This stage defines machine-local choices. It should reference keys and networks, not duplicate them.

Resolution policy:

- local manifests should be written at `./networks/<name>/manifest.json`
- local templates may be written at `./templates/<name>.json`
- `network join` should resolve the referenced network manifest immediately
- template resolution should prefer a local `./templates/<name>.json` file and
  otherwise fall back to `xian-configs/templates/<name>.json`
- generated profiles use `xian-stack`
- node-local overrides such as extra P2P seeds, snapshot URL overrides, and
  genesis overrides belong in the node profile
- node initialization combines manifest P2P seeds and persistent peers with
  additional entries from the node profile, preserving manifest entries first
- `network create` may write a colocated `genesis.json` beside the manifest
- Generated V2 genesis state uses the node's wire encoding, including
  `__fixed__` for decimals and `__big_int__` for integers outside the safe JSON range.
- `network join --init-node` should immediately hand the new profile into the
  same node initialization path used by `node init`

### 4. Runtime Preparation

- Owner: `xian-cli`
- Backend: `xian-stack` first
- Inputs: node profile and selected runtime backend
- Outputs: prepared execution environment

For the current stack, this means building or starting the Docker runtime and ensuring the mounted CometBFT home is available.

### 5. Genesis Acquisition or Generation

- Owner: `xian-cli`
- Helpers: `xian-abci`
- Inputs:
  - join flow: genesis source URL/file or deterministic bundle manifest, optional snapshot URL
  - create flow: contract bundle, founder key, network bundle, validator set inputs
- Outputs: materialized CometBFT genesis and optional snapshot payload

Joining an existing network and creating a new network are different paths, but they converge on the same artifact: a valid `genesis.json` in the node home.

### 6. CometBFT Home Initialization

- Owner: `xian-cli`
- Backend: runtime target, with CometBFT as the tool
- Inputs: node profile and target home path
- Outputs: initialized CometBFT home tree

This stage creates the default CometBFT files such as `config.toml`, `genesis.json`, `node_key.json`, and `priv_validator_state.json` when absent.

### 7. Config Rendering

- Owner: `xian-cli`
- Helpers: `xian-abci`
- Inputs: network manifest, node profile, generated keys, initialized home
- Outputs:
  - rendered `config.toml`
  - copied or generated `genesis.json`
  - `priv_validator_key.json`
  - pruning, BDS, RPC, and seed configuration

This is the manifest-driven render phase that replaced the earlier manual
`configure.py` workflow.

### 8. Snapshot Restore

- Owner: `xian-cli`
- Helpers: `xian-abci`
- Inputs: initialized node home and effective snapshot source
- Outputs: restored chain state files inside the node home

Snapshot restore is a distinct stage because it depends on an initialized home
but happens before process startup. Snapshot source precedence should stay
explicit and stable:

1. explicit CLI override
2. node profile `snapshot_url`
3. network manifest `snapshot_url`

`snapshot restore` and `node init --restore-snapshot` ask the `xian-stack`
backend for the node's runtime state first and refuse to run while its runtime
containers are up, even if the node processes are crash-looping. Stop the node
with `xian node stop <name>` before restoring.

The normal configured network snapshot flow accepts signed manifest versions 2 (Ed25519) and 3 (ML-DSA-65)
with `snapshot_kind: "full_node_store"`. The canonical `xian-abci` verifier binds
chain/genesis, height, application hash, block hash, archive and unpacked sizes,
and the full application/CometBFT checkpoint before publication. The archive
contains `data/` and `xian/`; recipient keys/configuration and signing state
are preserved. `snapshot_signing_keys` is an explicit trusted-publisher
boundary, not proof of replay from genesis. Legacy v1 manifests, unpinned raw or
incomplete archives, and application-only SnapshotManager exports are rejected
for node bootstrap; offline application import/export APIs remain separate.
On a classical home, explicitly trusted `expected_sha256` backend/recovery-plan input can
instead authorize a raw full-store archive, subject to the same complete
verification and resource limits. A self-declared archive hash is not trusted.

A network list containing ML-DSA-65 pins sets the approved signer set. A
profile can narrow that set. Pin every fresh recipient before a post-genesis
registry upgrade. PQ pins, ML-DSA-65 validator genesis and account registry
homes require signed v3 manifests. An independent archive checksum then binds
a specific published checkpoint as well.

`snapshot export` takes the same node context flags as restore plus required
`--archive-output`, `--manifest-output`, `--snapshot-url` (the publication URL),
and `--signing-key-file`. It writes local output only, dispatching the selected
node image's offline exporter and readonly inspector. Key bytes are handled by
the lower-level exporter, never embedded in CLI arguments or output.

Export, restore and recovery require a positively known stopped runtime. Failed
status queries and partially running, paused, restarting or unknown Compose
services are refused; a known-empty fresh runtime is allowed. Recovery checks
this after the optional stop command, before reading the home for backup or
restoring; `--skip-stop` does not bypass the proof. The image-backed native
inspector receives staged data, database backend and recipient genesis so the
central verifier can compare CometBFT's cached genesis as well as local files.

`recovery apply` backs up the complete node home before restoring unless
`--skip-backup` is set. Backups contain private validator and node keys: on POSIX
systems the backup directory uses mode `0700` and each archive uses mode `0600`.
Every backup has a unique filename, including repeated recovery attempts within
the same second.

Recovery plans keep an explicit manual incident policy: `target_height`,
`trusted_block_hash`, and `trusted_app_hash` are not automatically compared to
the restored checkpoint. The plan layer checks chain consistency and, when
live RPC is available, that the live height is at least the target. The canonical
verifier checks the archive's own full-store checkpoint and trust inputs.
Operators must compare that checkpoint with the incident plan before using
`--yes` or starting the restored node; JSON output retains
`requires_manual_hash_confirmation: true` and the manual hash fields.

### 9. Process Start and Health Checks

- Owner: `xian-cli`
- Backend: `xian-stack`
- Inputs: prepared runtime plus rendered node home
- Outputs: running node and health report

This stage starts CometBFT, the ABCI process, and optional BDS components, then verifies health through process status and RPC checks.

## Artifact Contract

### Network Manifest

The network manifest is the network-level source of truth. Target fields:

```json
{
  "schema_version": 1,
  "name": "devnet",
  "chain_id": "xian-devnet-1",
  "genesis": {
    "kind": "bundle",
    "bundle": "devnet",
    "genesis_time": "2026-03-30T00:00:00.000000Z"
  },
  "genesis_sha256": null,
  "snapshot_url": null,
  "p2p": {
    "seeds": [],
    "persistent_peers": []
  },
  "block_policy_mode": "idle_interval",
  "block_policy_interval": "5s"
}
```

Resolution policy:

- prefer a local `./networks/<name>/manifest.json` manifest when present
- otherwise resolve the canonical manifest from the sibling
  `xian-configs/networks/<name>/manifest.json`

### Node Profile

The node profile is the machine-local source of truth. Application logging
controls include `app_log_retention_days` (7), `app_log_rotation_hours` (1),
`app_log_max_file_mb` (50) and `app_log_max_total_mb` (250). The size values
are positive integer MiB; total must be at least the segment limit. Older
profiles/templates receive these defaults. Explicit setup/create/join flags
override template values and are rendered into the node configuration.

Target fields:

```json
{
  "schema_version": 1,
  "name": "validator-1",
  "network": "devnet",
  "moniker": "validator-1",
  "validator_key_ref": "./keys/validator-1/validator_key_info.json",
  "home": "~/.cometbft",
  "p2p": {
    "seeds": [],
    "persistent_peers": []
  },
  "services": {
    "bds": {
      "enabled": false
    },
    "monitoring": {
      "enabled": false
    },
    "intentkit": {
      "enabled": false,
      "network_id": "xian-devnet",
      "host": "127.0.0.1",
      "port": 38000,
      "api_port": 38080
    },
    "dex_automation": {
      "enabled": false,
      "host": "127.0.0.1",
      "port": 38280,
      "config": null
    }
  },
  "pruning_enabled": false,
  "blocks_to_keep": 100000,
  "block_policy_mode": "on_demand",
  "block_policy_interval": "0s"
}
```

Rules:

- manifests and profiles must declare `schema_version: 1`. The
  [shared node profile contract](https://github.com/xian-technology/xian-meta/blob/main/docs/NODE_PROFILE_CONTRACT.md)
  defines JSON types and remote deployment requirements.
- network manifests do not contain private keys
- node profiles reference keys; they do not inline them
- numeric polling intervals, refresh periods, and
  acceptance ratios must be finite; each option also enforces its own range
- `block_policy_mode` is network-owned by default and may be overridden
  intentionally in the node profile
- `on_demand` means no idle empty blocks; `idle_interval` means empty blocks
  only after an idle interval; `periodic` means scheduled empty blocks are
  enabled
- contract `now` always comes from finalized block time; the policy only
  changes whether time advances while the chain is idle
- `network create` may generate a local `genesis.json`, but that file remains a
  derived network artifact rather than a place to hide node-local state
- canonical bundle manifests build genesis deterministically from a contract
  bundle plus a fixed `genesis_time`; they do not carry a checked-in
  `genesis.json`
- `network create` without generated or external genesis records a bundle
  genesis with the creation time as its fixed `genesis_time`, so every node
  that joins the manifest materializes the same genesis
- `node init` refuses a bundle genesis without `genesis_time` instead of
  sampling the current time on each node
- `genesis_sha256` pins the network's genesis: the SHA-256 of the exact
  `config/genesis.json` bytes `node init` installs (the node's canonical wire
  encoding of the genesis document plus a trailing newline), so any formatting
  of the same document matches and `sha256sum <home>/config/genesis.json`
  prints the pin. When the manifest pins it, `node init` (and therefore
  `network join --init-node` and the operator bundle join scripts) checks the
  resolved genesis before writing anything to the home and refuses a mismatch,
  also when a node profile overrides the genesis source. `network create` pins
  every genesis it fixes (generated `genesis.json` or bundle with its creation
  `genesis_time`); an external `--genesis-source` stays unpinned until its
  publisher sets the field. `network package-operator-bundle` refuses a genesis
  that does not match the source manifest's pin and writes the shipped
  genesis's hash into the bundled manifest, `operator-bundle.json`, and the
  bundle README, so participants can compare it with the value published
  through a separate channel
- the fee policy (`tx_fee_mode`, `max_tx_chi`, `max_block_chi`) is genesis
  state: `network create` resolves each field from its flag, then the
  template, then the node's default (paid_metered, 200,000, 500,000), checks it
  with the node's rules (`max_tx_chi <= max_block_chi <= 10,000,000`), and
  records the canonical form, which always carries both caps, as the bundle
  manifest's `fee_policy` or writes it into a generated genesis; `node init` passes the manifest
  `fee_policy` to the bundle genesis builder. A `source` genesis manifest must
  not carry `fee_policy`, and node profiles must not set fee keys
- ordinary node settings use the same shared baseline as runtime configuration;
  templates specify intentional overrides, and explicit CLI flags win. Profile
  creation saves the resolved values. Loading an existing profile preserves
  explicit values; omitted fields receive the installed release's shared
  defaults. An explicit `"simulation_max_chi": null` keeps the chain cap in charge
- BDS profile host/user/RPC placeholders continue to defer to the backend;
  password paths belong to the backend. Metrics profile host/port values
  describe host publication, independently of the container listener
- templates may provide defaults for tracing, bootstrap validator names, BDS,
  dashboard exposure, monitoring,
  `xian-intentkit` exposure, `xian-dex-automation` exposure, and pruning, but
  explicit CLI flags should still win
- `intentkit_network_id` selects the Xian network slot inside
  `xian-intentkit`; canonical networks map to `xian-mainnet`, `xian-testnet`,
  or `xian-devnet`, while local and private stack-managed networks default to
  `xian-localnet`
- stack-managed `xian-intentkit` uses the node's resolved RPC endpoint and
  chain ID to generate `xian-intentkit/deployment/.env`
- stack-managed `xian-dex-automation` uses the node's resolved RPC endpoint,
  a generated local service-wallet key file, and a generated config unless the
  profile points `dex_automation_config` at an explicit path
- `network join` may generate validator key material, but it should still write
  files under the workspace and store only a reference in the profile
- node profiles should not duplicate network-owned seeds, snapshot URLs, or
  genesis sources unless the operator is intentionally applying a local override
- generated runtime files are derived artifacts, not source-of-truth documents
- `network join` may optionally execute node initialization immediately, but it
  must still persist the profile before derived runtime files are created

## Cross-Repo Interface Contract

### `xian-cli`

- owns manifests, profiles, orchestration decisions, health checks, and user UX

### `xian-abci`

- should expose importable helpers for:
  - validator key formatting
  - genesis generation
  - genesis merge/update
  - CometBFT config rendering
  - snapshot import/export support

### `xian-stack`

- should expose stable runtime operations for:
  - validate
  - smoke
  - smoke-cli
  - start
  - stop
  - status
  - optional stack-managed `xian-intentkit` bring-up and shutdown through the
    same start/stop/status/endpoints/health surface
  - optional stack-managed `xian-dex-automation` bring-up and shutdown through
    the same start/stop/status/endpoints/health surface
  - localnet-init
  - localnet-build
  - localnet-up
  - localnet-down
  - localnet-status

### `xian-intentkit`

- remains an independent repo with its own Compose topology and env contract
- should not be copied into `xian-stack`; the stack owns only the thin adapter
  layer, generated env handoff, and published local ports

### `xian-dex-automation`

- remains an independent repo with its own Python service, local admin UI, and
  config contract
- should not be copied into `xian-stack`; the stack owns only the thin adapter,
  generated local config/key material, process lifecycle, and published local
  port

These are now exposed through the machine-readable `scripts/backend.py`
wrapper in `xian-stack`. Internally that wrapper may still call `make` and
`docker compose`, but the wrapper is the backend contract that `xian-cli`
consumes.

### `xian-contracting`

- no direct operator lifecycle ownership
- supports `xian-abci` through runtime behavior and genesis/state semantics

### `xian-py`

- no direct node startup ownership
- acceptable dependency for wallet/key utilities where appropriate

## Current Refactor Targets

The current implementation already supports:

1. canonical manifest resolution from `xian-configs`
2. validator key generation during `network join`
3. optional node initialization during `network join`
4. explicit snapshot restore as a separate command or as part of `node init`
5. creation-side bootstrap through `network create --bootstrap-node`
6. explicit `node status` and `doctor` inspection flows
7. multi-validator local network creation through repeated `--validator`
8. stable backend status integration through `xian-stack node-status`

The next implementation passes should focus on keeping this contract small and
stable while expanding what sits behind it, especially richer canonical network
metadata in `xian-configs`.


## ML-DSA-65 validators

Install the `xian-validator-key` binary built by the same pinned CometBFT 0.40.0
image as your node. The helper receives private material over stdin. Generated
FilePV and seed metadata are both private files, and either can sign votes.

For a fresh network, pass `--validator-key-type ml_dsa_65`, one
`--validator-account NAME=ADDRESS` for each named initial signer, and a
separate `--founder-private-key-file`. Each address has 64 lowercase hex
characters. To require hybrid authorization from the first transaction, pass
`--account-registry PATH` containing the public `policy` object with
`version` 2 and a positive `transition_chi`, and a `records` object keyed by
account address. Pre-provision records for every funded address, founder,
validator and reward recipient. Keep signing and recovery secrets outside
that file. The CLI writes the resulting genesis hash to the network manifest.

A joining operator who generates a key uses the suite in the manifest's
pinned genesis. For an externally managed unpinned genesis, select its suite
explicitly with `--validator-key-type`. Node initialization checks that the
key matches the genesis suite before writing the home. Use an empty home for
a new chain with a different suite.

For enrollment after genesis, generate the key and produce the two public
arguments for the validator account's signed `validators.register` call.

```sh
xian keys validator generate --validator-key-type ml_dsa_65 --out-dir ./keys/signer
xian keys validator prove --key-file ./keys/signer/priv_validator_key.json \
  --chain-id "$CHAIN_ID" --account "$MEMBER_ADDRESS"
```

A registered member keeps its consensus binding, including after exit so that
evidence still resolves. To replace a consensus key, register a successor
member, wait for its voting power to become effective and verify that it
signs commits before retiring the old signer. Preserve each FilePV signing
state across restarts and restores.
