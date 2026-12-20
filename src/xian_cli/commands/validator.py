"""Generate Malachite validator seeds and prove enrollment to validators.register."""

import argparse
import re
import secrets

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from xian_cli.output import emit_json
from xian_cli.secret_files import load_secret_from_args, read_secret_text, secure_write_text


def _seed(value: str) -> bytes:
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError("expected a 32-byte hexadecimal validator seed")
    return bytes.fromhex(value)


def keys_validator_prove(args: argparse.Namespace) -> int:
    if not args.chain_id or not args.chain_id.isprintable():
        raise ValueError("expected a nonempty printable chain ID")
    if not re.fullmatch("[0-9a-f]{64}", args.account):
        raise ValueError("expected a lowercase hexadecimal validator account")
    seed = _seed(read_secret_text(args.key_file).strip())
    key = MLDSA65PrivateKey.from_seed_bytes(seed)
    public = key.public_key().public_bytes_raw().hex()
    transcript = "\n".join(("xian-validator-key-v1", args.chain_id, args.account, public))
    emit_json(
        {"consensus_public_key": public, "consensus_proof": key.sign(transcript.encode()).hex()}
    )
    return 0


def keys_validator_generate(args: argparse.Namespace) -> int:
    if args.out_dir is None:
        raise ValueError(
            "validator private key material must be written with --out-dir; "
            "refusing to print private key material to stdout"
        )
    private_key = load_secret_from_args(
        args,
        env_attr="private_key_env",
        file_attr="private_key_file",
        stdin_attr="private_key_stdin",
        secret_name="validator private key",
        env_flag="--private-key-env",
        file_flag="--private-key-file",
        stdin_flag="--private-key-stdin",
        required=False,
    )
    seed = secrets.token_bytes(32) if private_key is None else _seed(private_key)
    suite = args.validator_key_type or "ed25519"
    key = (
        MLDSA65PrivateKey.from_seed_bytes(seed)
        if suite == "ml_dsa_65"
        else Ed25519PrivateKey.from_private_bytes(seed)
    )
    path = args.out_dir.resolve() / "validator.key"
    secure_write_text(path, seed.hex() + "\n", force=args.force)
    emit_json(
        {
            "validator_key_path": str(path),
            "validator_key_type": suite,
            "validator_public_key_hex": key.public_key().public_bytes_raw().hex(),
        }
    )
    return 0
