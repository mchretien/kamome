"""kamome: self-hosted manga-to-Kindle pipeline."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("kamome")
except PackageNotFoundError:  # pragma: no cover - running from a raw checkout
    __version__ = "0.0.0"

__all__ = ["__version__"]
