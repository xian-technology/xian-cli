# Tests

## Purpose

Tests of the CLI commands and of the contract between the CLI and the node runtime.

## Contents

- `test_cli.py`, `test_entrypoints.py` — commands and how they start
- `test_malachite_*.py`, `test_node_operations.py`, `test_native_commands.py` — localnets,
  node preparation and node commands
- `test_certified_snapshots.py` — snapshot operations
- `test_manifest_execution_schedule.py`, `test_genesis_fee_policy.py` — manifests and genesis
- `test_contract_bundle_source.py`, `test_operator_bundle_layout.py` — contract and operator
  bundles
- `test_hybrid_signer.py` — signing with hybrid accounts

## Next

- Start with the tests closest to the command or model you are changing.
