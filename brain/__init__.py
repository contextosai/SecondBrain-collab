"""SecondBrain - Local-first knowledge management."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("secondbrain-os")
except PackageNotFoundError:
    __version__ = "0.0.0-dev"
