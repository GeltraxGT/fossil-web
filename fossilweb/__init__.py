"""Fossil Web: append-only, time-addressable web resources.

Every version of a resource is fossilised into a hash-chained store;
URLs gain a time dimension (``example.com/page@2026-12-12``) and
nothing ever silently changes. See :mod:`fossilweb.core` for the
design notes and CONTRACT.md for the binding API.
"""

from .core import (
    DiffResult,
    Fossil,
    FossilError,
    FossilNotFound,
    FossilStore,
    IntegrityError,
    Resolution,
    parse_address,
    parse_time,
)

__all__ = [
    "FossilStore",
    "Fossil",
    "Resolution",
    "DiffResult",
    "FossilError",
    "FossilNotFound",
    "IntegrityError",
    "parse_address",
    "parse_time",
]

__version__ = "0.1.0"
