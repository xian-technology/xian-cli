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
bytes. A bundle genesis must specify a genesis time. The CLI asks
`xian-abci` to materialize it with the selected runtime features and fee policy.
A supplied SHA-256 must match the bytes being shipped. The output manifest
references the bundled genesis and records its SHA-256.

The archive lists only the generated manifest, genesis, operator notes,
bundle metadata and optional privacy artifact catalog. Each operator must
confirm the genesis digest and peer identities independently.

## Prepared hosts

`xian node malachite prepare` creates a fresh private directory. It installs
the verified genesis at `app/config/genesis.json`, writes `node.json` and
checks the configuration with `xian-malachite`. Each node needs distinct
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
