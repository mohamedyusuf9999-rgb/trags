"""Safe, text-free-by-default errors for XLIFF import and export."""

from __future__ import annotations


class XliffError(ValueError):
    """Base class for XLIFF problems. Messages must never embed client text."""


class UnsupportedXliffError(XliffError):
    """The file is valid XML but uses a structure this lossless editor rejects."""


class InvalidXliffError(XliffError):
    """The file is not well-formed XLIFF or has an invalid structure."""


class ExportError(XliffError):
    """An export could not be safely produced."""
