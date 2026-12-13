"""Errors shared by every layer."""

from __future__ import annotations


class ProcessingError(Exception):
    """A failure whose message is safe to show to the end user.

    Every layer treats this as "explain this to the user and move on"; anything
    else is logged as a bug.
    """