from importlib import metadata

__all__ = ["__version__"]

try:
    __version__ = metadata.version("xian-tech-cli")
except metadata.PackageNotFoundError:
    __version__ = "unknown"
