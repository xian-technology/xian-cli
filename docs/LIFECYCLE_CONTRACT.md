# Node lifecycle contract

## Development localnets

`xian network localnet` delegates each action to the matching
`malachite-localnet-*` command in `xian-stack/scripts/backend.py`. The CLI
resolves command-line paths before changing the working directory. It sends a
schema version 1 JSON object with `command` and `options` on stdin and expects
one JSON object on stdout. Backend errors and malformed responses fail the
command.

Initialize a fresh home with `init`. Choose `standard`, `strict`, or `matrict`
at initialization. Use the same home for `start`, `status`, `logs`, and `stop`.
Keep the generated local signing material in that home.

## Operator bundles

`xian network package-operator-bundle NAME` resolves the network manifest
in order of precedence.

1. An explicit `--network-manifest` path
2. `networks/NAME/manifest.json` in the selected workspace
3. The canonical manifest under `xian-configs/networks/NAME/`

The network manifest uses schema version 1. Its optional
`node_release_manifest` uses schema version 2, selects Malachite and pins
source commits, build inputs, the native Cargo lockfile and image name.

A source genesis must match the declared chain ID and retains its exact
bytes. Use each JSON key once per object, including in nested balances.
Bundle creation and home preparation reject duplicate keys and non-finite
numbers. A bundle genesis must specify a genesis time. The CLI asks
`xian-abci` to materialize it with the selected runtime features and fee policy.
For either input, a manifest's `execution_schedule` must match the minimum
upgrade lead and cancellation cutoff in the genesis execution policy.
A supplied SHA-256 must match the bytes being shipped. The output manifest
references the bundled genesis and records its SHA-256.
For a source genesis, `source_genesis` in `operator-bundle.json` uses that same
manifest-relative reference. Keep the original file path or download URL in
the coordinator's private records.

The archive lists only the generated manifest, genesis, operator notes,
bundle metadata and optional privacy artifact catalog. Give the catalog its
own relative path under the network directory. The CLI checks its pin and
reserves `manifest.json` and `genesis.json` before replacing files, including
when you pass `--force`. Each operator must confirm the genesis digest and
peer identities independently.

The CLI checks every generated file before replacing existing outputs.
Keep both the output directory and the generated paths inside it free
of symlinks. Do not hard-link these files to other copies or use the
source manifest as a generated file. Use a fresh
`--output` directory if an existing bundle contains linked outputs.
Unrelated participant files remain untouched.

The CLI publishes a requested `.tar.gz` only after compression finishes.
If archiving fails, the previous archive remains available. The unpacked
directory may already contain newer files. Rerun packaging before distributing it.

## Prepared hosts

`xian node malachite prepare` creates a fresh private directory, installs the
verified genesis, writes `node.json` and checks the configuration with
`xian-malachite`. Select the layout to match the target image.

| Runtime | Genesis relative to the home | Application socket inside the container |
| --- | --- | --- |
| `integrated` (default) | `app/config/genesis.json` | `/run/xian/malachite.sock` |
| `native` | `genesis.json` | `/var/lib/xian/malachite/app/replay.sock` |

For `--runtime native`, transfer the complete prepared home to the target
and use the [validator image](../../xian-stack/docs/VALIDATOR_IMAGE.md) to
create `app/` once. Use `init` for fresh genesis or checkpoint replay.
Use `init-snapshot` for a new non-signing full-store destination. Reuse
the existing volume for restarts. Preparing a home never migrates an
existing installation or restores signing history.

Each node needs distinct
network and peer TLS keys. A validator supplies either a local signing seed
or a remote signer public key. An unsigned replica supplies neither.

Use `xian keys validator generate` for a local validator seed. The command
writes one private file, `validator.key`, and reports its path and public
identity. Use `xian keys validator prove` for an ML-DSA-65 registration
proof bound to the chain ID and the staking account.

Record the public identity, peer TLS pin, genesis digest and configuration
digest in the deployment inventory. Deploy through `xian-deploy`. Follow
the [certified recovery guide](../../xian-docs-web/node/recovery-plans.md)
for replacement hosts and signing state.

## Certified snapshots

Use [snapshot operations](SNAPSHOTS.md) to export from a stopped replica
with an independent successor witness. Publication runs a disposable restore
before rotating the catalog. For recovery, provide the checkpoint and archive
commitments from an independently trusted channel. Only a fresh non-signing
replica may receive the state. Keep signing keys and journals separate.

## Node status and maintenance

### Live diagnostics

`xian node status`, `health` and `peers` use the RPC endpoint specified by
`--node-url`, defaulting to `http://127.0.0.1:26657`. They never merge local
store observations into remote results. Use the private RPC of a single
node. The probes run sequentially and can observe different heights.

`status` emits JSON including `healthy`, `issues`, the chain and signer
observations, peer count, readiness and BDS status. It returns zero after
reporting, even during an outage. Use `health` for the same report with a
nonzero exit on failure. Both accept `--expect-chain-id` and `--require-bds`.
Use `peers` to see the individual connections from `net_info`.

Health requires a valid native identity, synchronized positive height, a
successful `ready` response at or beyond that height and a valid peer
report. An isolated single-validator network may have zero peers. An active
validator must have a live signing session. A gap of more than ten
committed heights since its last local precommit or the start of its current
participation window also fails health. This is a local observation. It
does not determine whether peers received votes or justify penalties.

Without `--require-bds`, BDS is informational. An unavailable or disabled
index reports `available: false`. When required, the worker and database
must be healthy, the index verified, the alerts clear and the indexed height
equal to the indexer's observed chain tip with zero lag and no regression
from the status probe. Health also requires a signed `index_height_delta`
of zero. A negative delta means the index is ahead even though `height_lag`
reports zero. The report includes both fields during catch-up.

### Storage measurements

`xian node storage --home PATH` measures logical file bytes for the consensus
`data_dir` from `node.json`, application LMDB at `app/xian/lmdb`, and the BDS
spool at `app/xian/bds-spool`. Supply `--spool-dir PATH` for a custom spool
or `--postgres-dir PATH` for a local PostgreSQL data directory. Missing
stores return null bytes. The scan skips symlinks inside stores, rejects
overlapping roots and reports each backing device once.

Save the JSON and pass it to the next run using `--previous FILE` with the
same paths. `growth_bytes_per_second` uses each store's logical sizes.
`seconds_to_full` extrapolates the loss of free bytes across the entire
device, including unrelated disk use. It is null without a comparable older
measurement or when free space is stable or increasing. Compaction, sparse
files and other workloads can affect these estimates.

### Retention and manual pruning

`xian node malachite prepare` defaults to archive retention. For automatic
pruning add `--retention-profile replica --keep-blocks N --archive-confirmed`
on an unsigned replica, or select `validator` for a local or remote signer.
N must be at least two. Confirm an independent archive serves historical
blocks and receipts before opting in. The node respects evidence policy
and the BDS checkpoint and may retain more blocks than requested.

To prune only when the encoded blocks and receipts exceed a budget, use
`--retention-profile validator --max-history-gb 100 --archive-confirmed`
with a signer. Use `replica` on unsigned nodes. The budget takes positive
whole decimal GB. Add `--keep-blocks N` to protect at least N recent blocks
(default two with a budget). Indexes, live state, logs and database overhead
need separate disk space. Online pruning reuses space inside the database.
Monitor free space even when a budget is set.

`xian node inspect --home PATH` checks the stopped consensus store against
the configured genesis and reports its committed checkpoint, pending work
and retained history. Manual pruning is restricted to stopped, non-signing
replicas. Use `--node-bin PATH` on either command to select the native
executable. Confirm the application home and socket correspond to the same
replica, and keep the socket private.

For the native image, stop the replica and use its `prune-history` command
with `--retain-from` and `--dry-run` or `--archive-confirmed`. The image
starts its own application for each invocation.

For the integrated runtime, follow these steps.

1. Stop the node and inspect its store.
2. In a separate terminal, start `xian-abci --malachite-home "$HOME_DIR/app" --socket "$SOCKET"`
   with the `abci_addr` from `node.json` (resolve relative paths under the
   node home). For a prepared home this defaults to `/run/xian/malachite.sock`.
3. Run `xian node prune --home "$HOME_DIR" --retain-from "$HEIGHT" --dry-run`.
   Inspect the proposed cutoff and verify archival coverage independently.
4. The application exits when the consensus connection closes. Start a
   fresh application as in step 2 before **each** preview or apply command.
5. Apply with `xian node prune --home "$HOME_DIR" --retain-from "$HEIGHT" --archive-confirmed`.
   Inspect the stopped store again before restarting. Manual pruning can
   compact the database. Allow enough time for it to finish.
