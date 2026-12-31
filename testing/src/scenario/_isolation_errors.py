# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Errors for running charms in worker processes.

``IsolationError`` moves to ``scenario.errors`` when the API that raises it is
public. ``HookFailedError`` is for the caller to handle as a failed hook, so it
stays private.
"""

from __future__ import annotations


class IsolationError(RuntimeError):
    """A charm couldn't be run in its worker process.

    For example, the worker crashed or timed out, or the charm couldn't be
    imported. The message includes the worker's traceback, if it sent one.
    """


class HookFailedError(RuntimeError):
    """The charm raised while handling an event in its worker process.

    Unlike after an :class:`IsolationError`, the worker carries on running
    events. The charm's traceback is in :attr:`traceback`.
    """

    def __init__(self, traceback: str):
        super().__init__(f'The charm failed in its worker:\n{traceback}')
        self.traceback = traceback
