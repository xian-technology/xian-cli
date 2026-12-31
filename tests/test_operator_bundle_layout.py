"""Files and archive of `xian network package-operator-bundle`."""

import hashlib
import io
import json
import tarfile
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from xian_cli.cli import main
from xian_cli.commands.network import _archive_operator_bundle

CONFIGS_DIR = Path(__file__).resolve().parents[2] / "xian-configs"
BUNDLE_FILES = [
    "networks/shared/manifest.json",
    "networks/shared/genesis.json",
    "README.md",
]


def run_cli(*argv: str) -> dict:
    stdout = io.StringIO()
    with redirect_stdout(stdout):
        assert main(list(argv)) == 0
    return json.loads(stdout.getvalue())


def create_network(base_dir: Path) -> None:
    network = base_dir / "networks/shared"
    network.mkdir(parents=True)
    (network / "genesis.json").write_text(json.dumps({"chain_id": "shared-1"}))
    (network / "manifest.json").write_text(
        json.dumps(
            {
                "name": "shared",
                "chain_id": "shared-1",
                "schema_version": 1,
                "genesis": {"kind": "source", "source": "./genesis.json"},
            }
        )
    )


def package(base_dir: Path, *extra: str) -> dict:
    return run_cli(
        "network",
        "package-operator-bundle",
        "shared",
        "--base-dir",
        str(base_dir),
        "--configs-dir",
        str(CONFIGS_DIR),
        *extra,
    )


def test_relative_output_is_under_the_base_dir_and_must_be_a_directory(tmp_path):
    create_network(tmp_path)
    (tmp_path / "taken").write_text("not a directory")

    with pytest.raises(FileExistsError, match="bundle output is not a directory"):
        package(tmp_path, "--output", "taken")

    result = package(tmp_path, "--output", "out/bundle")
    assert result["bundle_dir"] == str((tmp_path / "out" / "bundle").resolve())


@pytest.mark.parametrize("absolute", [True, False])
def test_refresh_does_not_follow_a_linked_bundle_directory(tmp_path, absolute):
    create_network(tmp_path)
    original = package(tmp_path, "--output", "approved", "--archive")
    genesis = Path(original["genesis_path"])
    archive = Path(original["archive_path"])
    before = genesis.read_bytes(), archive.read_bytes()
    link = tmp_path / "alias"
    link.symlink_to(tmp_path / "approved", target_is_directory=True)
    (tmp_path / "networks/shared/genesis.json").write_text('{"chain_id":"shared-1","v":2}')

    with pytest.raises(ValueError, match="symlink"):
        package(tmp_path, "--output", str(link) if absolute else link.name, "--archive", "--force")
    assert (genesis.read_bytes(), archive.read_bytes()) == before


def test_absolute_output_resolves_the_archive_root_before_naming_members(tmp_path):
    create_network(tmp_path)
    nested = tmp_path / "approved" / "nested"
    nested.mkdir(parents=True)
    result = package(tmp_path, "--output", str(nested / ".."), "--archive")
    with tarfile.open(result["archive_path"]) as tar:
        assert set(tar.getnames()) == {
            f"approved/{name}" for name in [*BUNDLE_FILES, "operator-bundle.json"]
        }
    assert Path(result["archive_path"]) == tmp_path / "approved.tar.gz"


def test_refresh_does_not_replace_the_source_manifest(tmp_path):
    create_network(tmp_path)
    manifest = tmp_path / "networks/shared/manifest.json"
    before = manifest.read_bytes()
    with pytest.raises(ValueError, match="source manifest"):
        package(tmp_path, "--output", ".", "--force")
    assert manifest.read_bytes() == before
    assert not (tmp_path / "README.md").exists()


@pytest.mark.parametrize(
    ("name", "extra"),
    [
        ("manifest.json", '"chain_id":"other"'),
        ("genesis.json", '"chain_id":"other"'),
        ("genesis.json", '"balances":{"alice":1,"alice":2}'),
        ("genesis.json", '"balances":{"alice":NaN}'),
        ("genesis.json", '"balances":{"alice":1e999}'),
    ],
)
def test_ambiguous_network_inputs_never_reach_the_archive(tmp_path, name, extra):
    create_network(tmp_path)
    source = tmp_path / "networks/shared" / name
    source.write_text("{" + extra + "," + source.read_text()[1:])
    with pytest.raises(ValueError, match="duplicate key|finite JSON number"):
        package(tmp_path, "--archive")
    assert not (tmp_path / "dist/shared-operator-bundle.tar.gz").exists()


def test_archive_holds_the_bundle_and_is_not_overwritten_without_force(tmp_path):
    create_network(tmp_path)

    result = package(tmp_path, "--archive")

    archive = Path(result["archive_path"])
    assert archive == tmp_path / "dist" / "shared-operator-bundle.tar.gz"
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
    assert {f"shared-operator-bundle/{name}" for name in BUNDLE_FILES} <= names
    with pytest.raises(FileExistsError, match="pass --force to overwrite"):
        package(tmp_path, "--archive")
    assert package(tmp_path, "--archive", "--force")["archive_path"] == str(archive)


@pytest.mark.parametrize("replacing", [False, True])
def test_interrupted_archive_never_publishes_partial_operator_files(
    tmp_path, monkeypatch, replacing
):
    create_network(tmp_path)
    archive = tmp_path / "dist" / "shared-operator-bundle.tar.gz"
    if replacing:
        package(tmp_path, "--archive")
        previous = archive.read_bytes()

    def interrupt(*args, **kwargs):
        raise OSError("storage full")

    monkeypatch.setattr(tarfile.TarFile, "add", interrupt)
    with pytest.raises(OSError, match="storage full"):
        package(tmp_path, "--archive", *(["--force"] if replacing else []))
    if replacing:
        assert archive.read_bytes() == previous
    else:
        assert not archive.exists()


def test_archive_without_an_unpacked_folder_still_requires_force(tmp_path):
    create_network(tmp_path)
    archive = tmp_path / "dist" / "shared-operator-bundle.tar.gz"
    archive.parent.mkdir()
    archive.write_bytes(b"previous archive")
    with pytest.raises(FileExistsError, match="pass --force"):
        package(tmp_path, "--archive")
    assert archive.read_bytes() == b"previous archive"


def test_archiving_an_explicit_directory_entry_does_not_collect_participant_files(tmp_path):
    bundle = tmp_path / "bundle"
    network = bundle / "networks" / "shared"
    network.mkdir(parents=True)
    (network / "validator.key").write_text("private fixture")
    archive = _archive_operator_bundle(bundle, ["networks/shared"], force=False)
    with tarfile.open(archive) as tar:
        assert tar.getnames() == ["bundle/networks/shared"]


def test_repackaging_excludes_files_created_by_a_participant(tmp_path):
    create_network(tmp_path)
    bundle_dir = Path(package(tmp_path)["bundle_dir"])
    for name in ("keys/joined/validator.key", "nodes/joined/node.json"):
        path = bundle_dir / name
        path.parent.mkdir(parents=True)
        path.write_text("participant data")

    result = package(tmp_path, "--archive", "--force")

    with tarfile.open(result["archive_path"]) as tar:
        files = {entry.name for entry in tar if entry.isfile()}
    assert files == {
        f"shared-operator-bundle/{name}" for name in [*BUNDLE_FILES, "operator-bundle.json"]
    }
    assert (bundle_dir / "keys/joined/validator.key").read_text() == "participant data"


@pytest.mark.parametrize("kind", ["file", "missing", "directory", "hardlink"])
def test_repackaging_cannot_write_through_linked_outputs(tmp_path, kind):
    create_network(tmp_path)
    original = package(tmp_path, "--archive")
    archive = Path(original["archive_path"])
    genesis = Path(original["genesis_path"])
    network = genesis.parent
    participant = tmp_path / "previous"
    if kind == "directory":
        network.rename(participant)
        network.symlink_to(participant, target_is_directory=True)
    else:
        genesis.rename(participant)
        if kind == "missing":
            participant.unlink()
        if kind == "hardlink":
            genesis.hardlink_to(participant)
        else:
            genesis.symlink_to(participant)

    before_manifest = (network / "manifest.json").read_bytes()
    before_archive = archive.read_bytes()
    before_genesis = genesis.read_bytes() if genesis.exists() else None
    (tmp_path / "networks/shared/genesis.json").write_text('{"chain_id": "shared-1","v": 2}')
    with pytest.raises(ValueError, match="link"):
        package(tmp_path, "--archive", "--force")
    assert (network / "manifest.json").read_bytes() == before_manifest
    assert archive.read_bytes() == before_archive
    assert (genesis.read_bytes() if genesis.exists() else None) == before_genesis


def test_archive_includes_only_manifest_catalog(tmp_path):
    create_network(tmp_path)
    folder = tmp_path / "networks/shared"
    catalog = folder / "privacy" / "artifacts.json"
    catalog.parent.mkdir()
    catalog.write_bytes(b"{}")
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["privacy_artifact_catalog"] = {
        "path": "privacy/artifacts.json",
        "sha256": hashlib.sha256(catalog.read_bytes()).hexdigest(),
    }
    path.write_text(json.dumps(manifest))
    result = package(tmp_path, "--archive")
    with tarfile.open(result["archive_path"]) as tar:
        assert (
            tar.extractfile("shared-operator-bundle/networks/shared/privacy/artifacts.json").read()
            == b"{}"
        )


@pytest.mark.parametrize("source_kind", ["relative", "absolute", "signed_url"])
def test_bundle_does_not_tell_who_packaged_it_or_where(tmp_path, source_kind, monkeypatch):
    create_network(tmp_path)
    network = tmp_path / "networks/shared"
    manifest_path = network / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    source_path = network / "genesis.json"
    if source_kind == "absolute":
        manifest["genesis"]["source"] = str(source_path)
    elif source_kind == "signed_url":
        manifest["genesis"]["source"] = "https://example.invalid/genesis.json?token=private"
        monkeypatch.setattr(
            "xian_cli.commands.network.urlopen", lambda url, timeout: source_path.open("rb")
        )
    manifest_path.write_text(json.dumps(manifest))
    result = package(tmp_path, "--archive")

    with tarfile.open(result["archive_path"]) as tar:
        entries = tar.getmembers()
        texts = [tar.extractfile(entry).read() for entry in entries]
    assert {(entry.uid, entry.gid, entry.uname, entry.gname) for entry in entries} == {
        (0, 0, "", "")
    }
    assert not any(str(tmp_path).encode() in text for text in texts)
    assert not any(b"token=private" in text for text in texts)
    metadata = json.loads((Path(result["bundle_dir"]) / "operator-bundle.json").read_text())
    assert metadata["source_genesis"] == "./genesis.json"


def test_bundle_refuses_a_catalog_that_differs_from_its_manifest(tmp_path):
    create_network(tmp_path)
    original = package(tmp_path)
    pinned = Path(original["manifest_path"]).read_bytes()
    genesis = Path(original["genesis_path"]).read_bytes()
    folder = tmp_path / "networks/shared"
    (folder / "genesis.json").write_bytes(genesis + b"\n")
    (folder / "artifacts.json").write_bytes(b"{}")
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["privacy_artifact_catalog"] = {"path": "artifacts.json", "sha256": "0" * 64}
    path.write_text(json.dumps(manifest))

    with pytest.raises(ValueError, match="artifacts.json sha256 mismatch"):
        package(tmp_path, "--force")
    assert Path(original["manifest_path"]).read_bytes() == pinned
    assert Path(original["genesis_path"]).read_bytes() == genesis


@pytest.mark.parametrize(
    "ref", ["./genesis.json", "manifest.json", "GENESIS.JSON", "../outside.json", "/file", "."]
)
def test_catalog_must_have_its_own_path_inside_the_network_even_with_force(tmp_path, ref):
    create_network(tmp_path)
    folder = tmp_path / "networks/shared"
    (folder / "genesis.json").rename(folder / "approved.json")
    catalog = b'{"artifacts": []}'
    (folder / "genesis.json").write_bytes(catalog)
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["genesis"]["source"] = "./approved.json"
    manifest["privacy_artifact_catalog"] = {
        "path": ref,
        "sha256": hashlib.sha256(catalog).hexdigest(),
    }
    path.write_text(json.dumps(manifest))

    with pytest.raises(ValueError, match="catalog path"):
        package(tmp_path, "--archive", "--force")
    assert not (tmp_path / "dist/shared-operator-bundle.tar.gz").exists()


@pytest.mark.parametrize("name", ["../../outside", "/outside", "..", "a/b", "a b"])
def test_network_name_cannot_leave_the_bundle(tmp_path, name):
    create_network(tmp_path)
    path = tmp_path / "networks/shared/manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "name": name}))

    with pytest.raises(ValueError, match="network manifest name"):
        package(tmp_path, "--output", "out/bundle", "--force")
    assert not (tmp_path / "out").exists()
