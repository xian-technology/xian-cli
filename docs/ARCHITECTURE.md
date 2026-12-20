# Architecture

`src/xian_cli/cli.py` dispatches the handlers registered in `parser.py`.
Each command owns its argument translation and output.

- `commands/localnet.py` uses `runtime.py` to send JSON requests to `xian-stack`.
- `commands/network.py` reads manifests through `config_repo.py` and `models.py`,
  resolves genesis with `xian-abci` and packages the operator handoff.
- `commands/malachite.py` prepares a private node home and verifies its
  identity with the native consensus executable.
- `commands/validator.py` prepares local signing seeds and enrollment proofs.
- `commands/doctor.py` checks workspace paths and runtime imports.
- `commands/catalog.py` validates contract bundles and calls the native compiler.
- `client/` uses `xian-py` for wallet, query, simulation and transaction operations.

See the [lifecycle contract](LIFECYCLE_CONTRACT.md) for operator artifacts,
trust boundaries and the backend request format.
