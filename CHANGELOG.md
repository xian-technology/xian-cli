# Changelog

The headings set the next version, see the
[changelog rules](https://github.com/xian-technology/xian-meta/blob/main/docs/REPO_CONVENTIONS.md#changelog).
Earlier releases are on [GitHub](https://github.com/xian-technology/xian-cli/releases).

## Unreleased

## 0.7.0 - 2027-01-01

### Added

- `xian node malachite prepare --max-history-gb` sets a best-effort budget
  for block and receipt history on validators and replicas.

### Fixed

- `xian_cli.__version__` reports the installed version, matching `xian --version`.
- `xian client tx submit-source` preserves UTF-8 source and line endings
  from files and pipes, matching the input to offline compilation.
- `xian contract build-artifacts` preserves CRLF and CR line endings
  when hashing UTF-8 files and piped source, so the artifact validates
  against the original input.
- Operator inputs reject duplicate JSON keys and non-finite numbers.
  Earlier values could disappear when parsing a peer pin or chain ID.
- Packaging normalizes absolute paths before naming archive members and
  refuses a symlinked bundle root or an output that replaces the source
  manifest. A trailing `..` could put files outside the archive directory.
- Refreshing an operator bundle rejects linked output files and directories
  before writing. A linked genesis could overwrite another operator's copy
  and leave an archive that depended on a local path.
- Key imports, transaction signing and wallet upgrades use the exact file
  path or environment variable name. Removing spaces could select another key.
- A failed operator bundle export no longer publishes a partial `.tar.gz`
  or truncates the previous archive when using `--force`.
- Client commands reject duplicate JSON argument keys. Previously the last
  amount or recipient with the same key silently replaced earlier values.
- Transaction submissions and wallet upgrades reject invalid wait settings
  before signing. Transactions also reject negative chi and nonce values.
- `xian client tx transfer` refuses zero and negative amounts before signing
  so a rejected transfer cannot cost the sender a fee.
- `xian network package-operator-bundle` refuses to distribute a manifest
  whose protocol upgrade timing differs from its genesis.
- Operator bundles keep the original genesis path or download URL private.
  If you shared an earlier bundle that included a signed URL, revoke the URL.
- Packaging checks the privacy catalog path and hash before replacing bundle
  files. A catalog can no longer overwrite the pinned genesis with `--force`.
- `xian snapshot publish` preserves unrelated `.staging` directories. Inspect
  and move aside any unmarked staging directory left by an older publisher.

## 0.6.0 - 2026-12-28

### Breaking

- `xian client wallet generate` requires `--private-key-out`. Without it the
  key was thrown away and the address was useless.
- `xian client simulate` ends with exit code 1 when the simulated call fails. The
  JSON is the same. A script that expects 0 must allow for it.

### Added

- `xian client wallet upgrade` moves an old address to new keys on a network that
  lists it. It can be stopped and repeated at any point.
- `xian client query balance` gives a hint on stderr when the address is neither
  an address nor a deployed contract. A mistyped one has the balance 0.
- `xian node status` and `health` show `application_version`, the release of the
  application, beside that of the node. They differ when only one was updated.

### Fixed

- `xian node storage` works while the node and its database run. It stopped with
  "No such file or directory" when they removed a file at that moment.
- Ctrl-C during `xian client tx` says that the transaction may have been sent
  already. It said only "interrupted", and a second try would pay twice.
- `xian client tx transfer` names an amount it cannot read, such as `1,5`, and
  asks for a decimal point.
- `xian client tx transfer` refuses a recipient that is neither an address nor
  a deployed contract.
- When the output of `xian client wallet generate` exists already, the error no
  longer names `--force`, an option that this command does not have.
- Replacing a validator key keeps the old one until the new file is complete.
- The name in a network manifest can't place files outside the operator
  bundle.
- Operator bundles no longer contain the local path and login name of the
  person who packed them, and a wrong privacy catalog is noticed when packing.
- A snapshot publication that was killed no longer leaves a full copy on disk.
- A `--node-url` that is no HTTP(S) address and a JSON file that cannot be read
  are named in the error. Before, the message was only the wrong text itself or
  a JSON parser position.
