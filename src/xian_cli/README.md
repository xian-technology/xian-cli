# xian_cli

## Purpose

This package contains the `xian-cli` command surface and the supporting models
behind network manifests and backend integration.

## Contents

- `cli.py`: the top-level command parser and workflow implementation
- `commands/`: focused command implementations
  - `catalog.py`: contract tools
  - `network.py`: operator bundle packaging
  - `localnet.py`: local validator management
  - `malachite.py`: native node preparation
  - `validator.py`: local seed generation and enrollment proofs
  - `doctor.py`: workspace diagnostics
- `client/`: automation-oriented wallet/query/transaction commands backed by
  `xian-py`, including source-backed contract submission
- `node_status.py`: node health from several independent RPC reads
- `snapshot_catalog.py`: publication of verified snapshots
- `storage.py`: store growth and free disk space
- `secret_files.py`: private file modes for keys
- `models.py`: network manifest validation
- `config_repo.py`: canonical network manifest resolution
- `contract_bundles.py`: hash-pinned contract bundle validation helpers
- `contract_source.py`: UTF-8 source input and module names shared by offline
  compilation and signed submission
- `contract build-artifacts`: offline artifact generation through
  `xian_compiler_core` (no `xian-tech-contracting` import)
- `runtime.py`: local runtime backend integration
- `abci_bridge.py`: direct integration points with backend node tooling

```mermaid
flowchart LR
  CLI["cli.py"] --> ConfigRepo["config_repo.py"]
  CLI --> Commands["commands/*"]
  Commands --> Runtime["runtime.py"]
  Commands --> ConfigRepo
  CLI --> Client["client commands"]
  ConfigRepo --> Models["models.py"]
  ConfigRepo --> Bundles["contract_bundles.py"]
  Runtime --> Stack["xian-stack backend"]
  Client --> SDK["xian-py"]
  Bundles --> Configs["xian-configs"]
```

## Notes

- Keep this package orchestration-focused.
- The `xian client ...` namespace is the supported place for JSON-first end
  user automation without duplicating SDK logic.
- Reusable deterministic node logic belongs in `xian-abci`.
- Docker/runtime implementation details belong in `xian-stack`.
- This package should describe operator workflows clearly even when those
  workflows delegate to sibling repos.
