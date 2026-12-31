# Certified snapshot operations

Use the approved CLI, `xian-malachite` and `xian-abci` from the same
release. Commands accept `--node-bin` and, where needed, `--app-bin` if
the executables are outside PATH. Supply a prepared node home containing
`node.json` and `app/config/genesis.json`.

For the Python-free image, prepare with `--runtime native`. Its target-side
`init` or `init-snapshot` creates the application copy of the root genesis.
Use `init-snapshot` on a fresh non-signing destination **before** restoring.
Use the [image commands](../../xian-stack/docs/VALIDATOR_IMAGE.md#recovery-from-a-certified-snapshot)
directly on the target. For a CLI-driven offline drill with matching host
binaries, pass `--app-bin xian-replay` to export, publish, verify, restore
and recovery validation. The default inspector remains `xian-abci`.

## Export a snapshot

Stop a **non-signing source replica** at committed height H. Use an
independent archival witness that committed H+1 on the same genesis.
Stop the witness before reading its store. Preserve the validator quorum
by using dedicated replicas.

```bash
xian snapshot export --home "$SOURCE" --witness-home "$WITNESS" \
  --output "$OUTPUT/state.bin"
```

For separate hosts, run the first command on the witness and transfer only
the witness file to the source. Obtain H from the stopped source store with
`xian node inspect --home "$SOURCE"`.

```bash
xian snapshot witness --home "$WITNESS" --snapshot-height "$H" \
  --output "$OUTPUT/successor.bin"
xian snapshot export --home "$SOURCE" --witness "$OUTPUT/successor.bin" \
  --output "$OUTPUT/state.bin"
```

The native exporter refuses an existing output file. Retain the JSON report
and authenticate its chain ID, height, block hash, application root and
archive SHA-256 through the operator trust channel. The native archive
contains public consensus and application data. Keep validator keys, WAL
and signing journals out of distribution.

## Publish from a scheduled job

Schedule the following command after the source and witness have reached
the required heights and both stores have stopped. The CLI leaves service
management to the job supervisor. A separate witness file also works.
Use an operator-owned directory on a local POSIX filesystem supporting
directory locks, hard links and atomic rename. Provide space for the staged
export and the restored stores in addition to the retained archives.

```bash
xian snapshot publish --home "$SOURCE" --witness-home "$WITNESS" \
  --directory "$CATALOG" --keep 3 --scratch-dir "$SCRATCH"
```

Each invocation exports one archive and rehearses a native installation in
a new temporary replica. The installer checks the checkpoint, certificates,
history, digest and LMDB root. This drill ends before networking starts.
The command then replaces `index.json` atomically. Its `snapshots` list
contains the newest checkpoint first, with relative filenames. Serve only
listed archives. The index is a discovery mechanism. Consumers must
authenticate the checkpoint independently.

Only one publisher may operate at once. A competing run exits with an error.
Keep `.staging` in the catalog directory reserved for the publisher. A retry
cleans up an interrupted export only when the publisher's marker is present.
If an older version left an unmarked `.staging` directory, inspect it and
move it aside before retrying. Do not create the marker manually.
Repeated identical exports reuse the same file. The publisher rejects
another chain, a lower height or conflicting commitments at the current
height. Before rotating, it validates the filenames and digests of prior
generations, including archives that will remain in the catalog. Budget the
read time for these checks. A missing, altered or symlinked prior generation
blocks rotation. Restore its original bytes from a trusted copy and retry.
If those bytes are lost, preserve the old catalog for investigation and
publish to a new directory. After publication, the job removes only expired
entries at their derived filenames. Other files are left untouched.
An interruption can leave unlisted files. Retry the job and review any
remaining unlisted files manually. Keep a separate historical archive
before pruning source history.

### Example systemd timer

For a host receiving pre-staged, stopped replicas, install these example
units under `/etc/systemd/system`. Adapt the account and paths first.
Arrange for fresh source and witness homes before the scheduled run and
do not modify either while it runs. The timer never starts or stops nodes.
Make the scratch and catalog directories writable by the job user. Expose
only the catalog through your approved distribution process.

`xian-snapshot.service`

```ini
[Unit]
Description=Publish a verified Xian state snapshot

[Service]
Type=oneshot
User=xian
UMask=0077
Environment=PATH=/opt/xian/bin:/usr/bin:/bin
ExecStart=/opt/xian/bin/xian snapshot publish --home /srv/xian/source --witness-home /srv/xian/witness --directory /srv/xian/catalog --keep 3 --scratch-dir /srv/xian/scratch
```

`xian-snapshot.timer`

```ini
[Unit]
Description=Run the Xian snapshot publication drill daily

[Timer]
OnCalendar=*-*-* 03:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

Run `systemctl daemon-reload`, test with `systemctl start xian-snapshot.service`
and check `journalctl -u xian-snapshot.service`. Enable the schedule with
`systemctl enable --now xian-snapshot.timer`. Alert on nonzero exits and stale
published heights. Successful retries of an unchanged generation do not
advance the chain checkpoint.

## Rehearse and install

Prepare a fresh replica with independently generated networking keys,
the approved genesis and the trusted peer roster. Stop both processes.
Check the checkpoint descriptor using the
[recovery trust procedure](../../xian-docs-web/node/recovery-plans.md#authenticate-a-checkpoint).
Take every commitment below from that authenticated record.

```bash
set -- --home "$REPLICA" --archive "$ARCHIVE" --chain-id "$CHAIN_ID" \
  --height "$HEIGHT" --block-hash "$BLOCK_HASH" --app-hash "$APP_HASH" \
  --sha256 "$ARCHIVE_SHA256"

xian snapshot verify "$@" --scratch-dir "$SCRATCH"
xian snapshot restore "$@"
```

`xian recovery validate` is an alias for `xian snapshot verify`.
Verification uses the selected genesis in a disposable home with a fresh
networking seed. Choose a scratch directory with enough free space outside
the target home, or omit `--scratch-dir` to use the system temporary directory.

Restore writes inside the selected home. It rejects signer configurations
and destinations outside that home. The native installer checks the archive
again and refuses to replace conflicting stores. After interruption, retry
with the same inputs. Provision approved state patches and start the replica
through the normal supervisor. Check `xian node health` and compare blocks,
receipts and application roots against an independent validator. Follow
the [separate signer procedure](../../xian-docs-web/node/recovery-plans.md#malachite-validator-signing-and-recovery)
for validator recovery. A state archive cannot recover lost signing history.
