"""Load node dependencies only for commands that use them."""

from importlib import import_module


def _load_xian_module(module_name: str):
    try:
        return import_module(f"xian.{module_name}")
    except ModuleNotFoundError as exc:
        if exc.name != "xian":
            raise
        raise RuntimeError(
            "install xian-tech-abci in the current environment for genesis helpers"
        ) from exc


def get_node_setup_module():
    return _load_xian_module("node_setup")


def get_genesis_builder_module():
    return _load_xian_module("genesis_builder")
