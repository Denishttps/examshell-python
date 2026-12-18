"""examshell — interactive 42-style exam practice shell."""

from importlib import metadata

try:
    __version__ = metadata.version("examshell-python")
except metadata.PackageNotFoundError:  # running from a source tree
    __version__ = "0.0.0"
